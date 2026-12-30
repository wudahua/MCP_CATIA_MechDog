# -*- coding: utf-8 -*-
"""Full 9-part Hydraulic Cylinder (v2.5 spec) native CATIA V5 builder.

Scope: **automated native modeling only** (``.CATPart`` + ``.CATProduct`` +
per-part/assembly volume, area, COG, world bbox & 12-bolt-hole coaxiality
verification against v2.5 spec targets). No interference audit, no
kinematics/L4 stroke sweep, and no rendered screenshots are produced.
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

# Spec v2.5 targets (mm^3, mm^2, mm)
SPEC_TARGETS: dict[str, dict[str, Any]] = {
    "P01_Cylinder_Body": {"vol": 1450450.0, "area": 239916.0, "cog": (0.0, 0.0, 178.941)},
    "P02_Piston_Rod": {"vol": 1218450.0, "area": 94463.4, "cog": (0.0, 0.0, 240.580)},
    "P03_Piston": {"vol": 216858.0, "area": 38672.2, "cog": (0.0, 0.0, -26.835)},
    "P04_Piston_Cap": {"vol": 35978.9, "area": 15033.5, "cog": (0.0, 0.0, 19.212)},
    "P05_Cylinder_Cap": {"vol": 308931.0, "area": 59697.0, "cog": (19.629, 0.0, 0.0)},
    "P06_Front_Cap": {"vol": 798986.0, "area": 107974.0, "cog": (-0.007, -1.307, 20.282)},
    "P07_Front_Ear_Ring": {"vol": 577212.0, "area": 59603.0, "cog": (-0.417, 0.463, 25.400)},
    "P08_Rear_Ear_Ring": {"vol": 641972.0, "area": 63753.0, "cog": (0.578, -5.924, 25.400)},
    "P09_End_Cap": {"vol": 531656.0, "area": 52266.2, "cog": (-0.360, -1.920, 23.303)},
}

ASSEMBLY_TARGET_VOL_MM3 = 5780493.9
ASSEMBLY_TARGET_COG_MM = (-0.379, 0.032, 324.467)

# Section 8.2 row-major R (3x3) and T (mm): P_asm = R * P_local + T
# Cylinder Cap uses v2.3 R23 corrected phi = 147.00 deg.
ASSEMBLY_POSES: list[tuple[str, list[list[float]], list[float], tuple[float, float]]] = [
    (
        "P01_Cylinder_Body",
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        [0.0, 0.0, 0.0],
        (0.0, 362.5),
    ),
    (
        "P09_End_Cap",
        [[0.0, 1.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
        [0.0, 0.0, -43.3],
        (-43.3, 8.7),
    ),
    (
        "P08_Rear_Ear_Ring",
        [[-1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, -1.0, 0.0]],
        [0.0, 25.4, -118.3],
        (-191.3, -43.3),
    ),
    (
        "P02_Piston_Rod",
        [[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0]],
        [0.0, 0.0, 786.5],
        (256.5, 791.5),
    ),
    (
        "P03_Piston",
        [[0.077537, 0.996990, 0.0], [0.996990, -0.077537, 0.0], [0.0, 0.0, -1.0]],
        [0.0, 0.0, 294.5],
        (294.5, 349.5),
    ),
    (
        "P04_Piston_Cap",
        [[-0.465384, 0.885109, 0.0], [-0.885109, -0.465384, 0.0], [0.0, 0.0, 1.0]],
        [0.0, 0.0, 349.5],
        (349.5, 389.5),
    ),
    (
        "P05_Cylinder_Cap",
        [[0.0, -0.544639, -0.838671], [0.0, -0.838671, 0.544639], [-1.0, 0.0, 0.0]],
        [0.0, 0.0, 402.5],
        (352.5, 402.5),
    ),
    (
        "P06_Front_Cap",
        [[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0]],
        [0.0, 0.0, 444.5],
        (369.5, 486.5),
    ),
    (
        "P07_Front_Ear_Ring",
        [[-1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]],
        [0.0, -25.4, 854.5],
        (786.5, 929.5),
    ),
]


def _close_parent_before_child(app: Any) -> None:
    """Close open CATIA docs safely (Products before Parts)."""
    for _ in range(max(int(app.Documents.Count), 0) + 4):
        if int(app.Documents.Count) == 0:
            break
        closed = False
        for i in range(int(app.Documents.Count), 0, -1):
            d = app.Documents.Item(i)
            if str(d.Name).lower().endswith(".catproduct"):
                d.Close()
                closed = True
                break
        if not closed:
            app.Documents.Item(int(app.Documents.Count)).Close()


def _orthonormalize_cols(r: list[list[float]]) -> tuple[list[float], list[float], list[float]]:
    """Extract & orthonormalize columns (local X, Y, Z axes in world frame)."""
    def _norm(v: list[float]) -> list[float]:
        n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        return [v[0] / n, v[1] / n, v[2] / n]

    def _dot(a: list[float], b: list[float]) -> float:
        return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

    def _cross(a: list[float], b: list[float]) -> list[float]:
        return [
            a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0],
        ]

    u = _norm([r[0][0], r[1][0], r[2][0]])
    v_raw = [r[0][1], r[1][1], r[2][1]]
    duv = _dot(u, v_raw)
    v = _norm([v_raw[i] - duv * u[i] for i in range(3)])
    w = _cross(u, v)
    return u, v, w


def _new_part(app: Any, name: str) -> tuple[Any, Any, Any, Any]:
    doc = app.Documents.Add("Part")
    doc.Activate()
    part = doc.Part
    part.MainBody.Name = name
    try:
        doc.Product.PartNumber = name
    except Exception:
        pass
    part.InWorkObject = part.MainBody
    return doc, part, part.ShapeFactory, part.HybridShapeFactory


def _datum_sketch(
    part: Any,
    origin: tuple[float, float, float],
    u_dir: tuple[float, float, float],
    v_dir: tuple[float, float, float],
    name: str,
) -> Any:
    """Create a sketch with exact guaranteed (origin, H=u_dir, V=v_dir) via Plane3Points."""
    hsf = part.HybridShapeFactory
    body = part.MainBody
    hb = None
    for i in range(1, int(part.HybridBodies.Count) + 1):
        cand = part.HybridBodies.Item(i)
        if str(cand.Name) == "Sketches":
            hb = cand
            break
    if hb is None:
        hb = part.HybridBodies.Add()
        hb.Name = "Sketches"
    p0 = hsf.AddNewPointCoord(float(origin[0]), float(origin[1]), float(origin[2]))
    p1 = hsf.AddNewPointCoord(float(origin[0] + u_dir[0] * 10.0), float(origin[1] + u_dir[1] * 10.0), float(origin[2] + u_dir[2] * 10.0))
    p2 = hsf.AddNewPointCoord(float(origin[0] + v_dir[0] * 10.0), float(origin[1] + v_dir[1] * 10.0), float(origin[2] + v_dir[2] * 10.0))
    for p in (p0, p1, p2):
        hb.AppendHybridShape(p)
        part.UpdateObject(p)
    pln = hsf.AddNewPlane3Points(
        part.CreateReferenceFromObject(p0),
        part.CreateReferenceFromObject(p1),
        part.CreateReferenceFromObject(p2),
    )
    hb.AppendHybridShape(pln)
    part.UpdateObject(pln)
    sk = hb.HybridSketches.Add(part.CreateReferenceFromObject(pln))
    sk.Name = name
    sk.SetAbsoluteAxisData([
        float(origin[0]), float(origin[1]), float(origin[2]),
        float(u_dir[0]), float(u_dir[1]), float(u_dir[2]),
        float(v_dir[0]), float(v_dir[1]), float(v_dir[2]),
    ])
    part.UpdateObject(sk)
    part.InWorkObject = body
    return sk


def _sk_xy(part: Any, z: float, name: str) -> Any:
    return _datum_sketch(part, (0.0, 0.0, z), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), name)


def _sk_xz(part: Any, y: float, name: str) -> Any:
    """u=+X, v=+Z at Y=y."""
    return _datum_sketch(part, (0.0, y, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), name)


def _sk_yz(part: Any, x: float, name: str) -> Any:
    """u=+Y, v=+Z at X=x."""
    return _datum_sketch(part, (x, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), name)


def _sk_revolve_z(part: Any, name: str) -> Any:
    """Revolve plane with u=+Z (axial), v=+X (radial)."""
    return _datum_sketch(part, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), name)


def _sk_revolve_x(part: Any, name: str) -> Any:
    """Revolve plane with u=+X (axial), v=+Y (radial)."""
    return _datum_sketch(part, (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), name)


def _sym_pad(part: Any, sf: Any, sk: Any, total_len: float) -> Any:
    part.InWorkObject = part.MainBody
    pad = sf.AddNewPad(sk, total_len / 2.0)
    pad.SecondLimit.Dimension.Value = total_len / 2.0
    part.Update()
    return pad


def _sym_pocket(part: Any, sf: Any, sk: Any, total_len: float) -> Any:
    part.InWorkObject = part.MainBody
    pkt = sf.AddNewPocket(sk, total_len / 2.0)
    pkt.SecondLimit.Dimension.Value = total_len / 2.0
    part.Update()
    return pkt


def _draw_circle(sk: Any, cx: float, cy: float, r: float) -> None:
    f2d = sk.OpenEdition()
    f2d.CreateClosedCircle(cx, cy, r)
    sk.CloseEdition()


def _draw_ring(sk: Any, r_out: float, r_in: float) -> None:
    f2d = sk.OpenEdition()
    f2d.CreateClosedCircle(0.0, 0.0, r_out)
    f2d.CreateClosedCircle(0.0, 0.0, r_in)
    sk.CloseEdition()


def _draw_rect(sk: Any, u0: float, u1: float, v0: float, v1: float) -> None:
    f2d = sk.OpenEdition()
    f2d.CreateLine(u0, v0, u1, v0)
    f2d.CreateLine(u1, v0, u1, v1)
    f2d.CreateLine(u1, v1, u0, v1)
    f2d.CreateLine(u0, v1, u0, v0)
    sk.CloseEdition()


def _draw_revolve_poly(sk: Any, pts: list[tuple[float, float]], axis_u0: float, axis_u1: float) -> None:
    f2d = sk.OpenEdition()
    n = len(pts)
    for i in range(n):
        p0 = pts[i]
        p1 = pts[(i + 1) % n]
        f2d.CreateLine(p0[0], p0[1], p1[0], p1[1])
    axis_ln = f2d.CreateLine(axis_u0, 0.0, axis_u1, 0.0)
    axis_ln.Construction = True
    sk.CenterLine = axis_ln
    sk.CloseEdition()


def _measure_part(doc: Any, part: Any) -> dict[str, Any]:
    spa = doc.GetWorkbench("SPAWorkbench")
    ref = part.CreateReferenceFromObject(part.MainBody)
    m = spa.GetMeasurable(ref)
    vol_mm3 = float(m.Volume) * 1e9
    area_mm2 = float(m.Area) * 1e6
    vb = "Public Function hc_cog(m)\nDim c(2)\nm.GetCOG c\nhc_cog = c\nEnd Function\n"
    cg = doc.Application.SystemService.Evaluate(vb, 0, "hc_cog", [m])
    cog_mm = [float(cg[i]) for i in range(3)]
    return {
        "volume_mm3": round(vol_mm3, 2),
        "area_mm2": round(area_mm2, 2),
        "cog_mm": [round(v, 4) for v in cog_mm],
    }


def _select_edges(doc: Any, part: Any, predicate: Any) -> list[Any]:
    """Query edges of MainBody via Selection.Search and filter by (mid_mm, length_mm)."""
    from catia_mcp.topo_search import search_topology

    vb = "Public Function hc_ep(m)\nDim p(8)\nm.GetPointsOnCurve p\nhc_ep = p\nEnd Function\n"
    app = doc.Application
    spa = doc.GetWorkbench("SPAWorkbench")
    sel = doc.Selection
    sel.Clear()
    sel.Add(part.MainBody)
    search_topology(sel, "Edge")
    hits: list[Any] = []
    n = int(sel.Count)
    for i in range(1, n + 1):
        try:
            ref = sel.Item(i).Reference
            meas = spa.GetMeasurable(ref)
            length_mm = float(meas.Length)
            pts = app.SystemService.Evaluate(vb, 0, "hc_ep", [meas])
            mid_mm = (float(pts[3]), float(pts[4]), float(pts[5]))
            if predicate(mid_mm, length_mm):
                hits.append(ref)
        except Exception:
            continue
    sel.Clear()
    return hits


def _fillet_matching(doc: Any, part: Any, radius_mm: float, predicate: Any) -> int:
    hits = _select_edges(doc, part, predicate)
    if not hits:
        return 0
    sf = part.ShapeFactory
    part.InWorkObject = part.MainBody
    fil = sf.AddNewSolidEdgeFilletWithConstantRadius(hits[0], 1, radius_mm)
    for h in hits[1:]:
        fil.AddObjectToFillet(h)
    try:
        part.Update()
    except Exception:
        try:
            sel = doc.Selection
            sel.Clear()
            sel.Add(fil)
            sel.Delete()
            part.Update()
        except Exception:
            pass
        raise
    return len(hits)


def _chamfer_matching(doc: Any, part: Any, length_mm: float, angle_deg: float, predicate: Any) -> int:
    hits = _select_edges(doc, part, predicate)
    if not hits:
        return 0
    sf = part.ShapeFactory
    part.InWorkObject = part.MainBody
    # Mode=1: catLengthAngleChamfer, Propagation=1: catTangencyChamfer (0 on B30 = tangent)
    ch = sf.AddNewChamfer(hits[0], 0, 1, 0, length_mm, angle_deg)
    for h in hits[1:]:
        ch.AddElementToChamfer(h)
    try:
        part.Update()
    except Exception:
        try:
            sel = doc.Selection
            sel.Clear()
            sel.Add(ch)
            sel.Delete()
            part.Update()
        except Exception:
            pass
        raise
    return len(hits)


def _save_and_measure(doc: Any, part: Any, save_path: Path) -> dict[str, Any]:
    part.Update()
    doc.SaveAs(str(save_path))
    m = _measure_part(doc, part)
    doc.Close()
    return m


# ────────────────────────────────────────────────────────────
# Individual part builders (P01–P09, spec v2.5)
# ────────────────────────────────────────────────────────────

def _build_p01_cylinder_body(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P01_Cylinder_Body")
    sk1 = _sk_xy(part, 181.25, "sk_body")
    _draw_ring(sk1, 114.3 / 2.0, 88.9 / 2.0)
    part.Update()
    _sym_pad(part, sf, sk1, 362.5)

    sk2 = _sk_xy(part, 357.5, "sk_cbore")
    _draw_ring(sk2, 101.6 / 2.0, 88.9 / 2.0)
    part.Update()
    _sym_pocket(part, sf, sk2, 10.0)
    return _save_and_measure(doc, part, path)


def _build_p02_piston_rod(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P02_Piston_Rod")
    # Single revolution captures stepped profile + 3x 1x45 deg chamfers cleanly
    pts = [
        (-5.0, 0.0),
        (-5.0, 5.0),
        (0.0, 5.0),
        (0.0, 28.575),
        (396.0, 28.575),
        (397.0, 27.575),
        (397.0, 24.5),
        (451.0, 24.5),
        (452.0, 23.5),
        (452.0, 20.64),
        (492.0, 20.64),
        (492.0, 18.9),
        (529.0, 18.9),
        (530.0, 17.9),
        (530.0, 0.0),
    ]
    sk = _sk_revolve_z(part, "sk_rod")
    _draw_revolve_poly(sk, pts, -10.0, 540.0)
    part.Update()
    sf.AddNewShaft(sk)
    return _save_and_measure(doc, part, path)


def _build_p03_piston(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P03_Piston")
    # B08 16-pt profile mapped to z in [-55, 0], with 4x 1x45 deg outer/inner chamfers
    pts = [
        (-1.0, 20.625),
        (0.0, 21.625),
        (0.0, 43.175),
        (-1.0, 44.175),
        (-5.0, 44.175),
        (-5.0, 41.175),
        (-20.0, 41.175),
        (-20.0, 44.175),
        (-24.25, 44.175),
        (-24.25, 36.175),
        (-30.75, 36.175),
        (-30.75, 44.175),
        (-35.0, 44.175),
        (-35.0, 41.175),
        (-50.0, 41.175),
        (-50.0, 44.175),
        (-54.0, 44.175),
        (-55.0, 43.175),
        (-55.0, 25.5),   # Ø49 cbore mouth with 1x45 deg chamfer
        (-54.0, 24.5),
        (-40.0, 24.5),
        (-40.0, 20.625),
    ]
    sk = _sk_revolve_z(part, "sk_piston")
    _draw_revolve_poly(sk, pts, -60.0, 5.0)
    part.Update()
    sf.AddNewShaft(sk)

    # 2 x Ø8 x 9 blind holes at (±33, 0), z in [-9, 0]
    sk_h = _sk_xy(part, -4.5, "sk_pin_holes")
    f2d = sk_h.OpenEdition()
    f2d.CreateClosedCircle(33.0, 0.0, 4.0)
    f2d.CreateClosedCircle(-33.0, 0.0, 4.0)
    sk_h.CloseEdition()
    part.Update()
    _sym_pocket(part, sf, sk_h, 9.0)
    return _save_and_measure(doc, part, path)


def _build_p04_piston_cap(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P04_Piston_Cap")
    # 7x20 deg chamfer at z=40: axial=7, radial drop=7*tan(20 deg)=2.547792 mm -> r=27.452208
    dr = 7.0 * math.tan(math.radians(20.0))
    pts = [
        (0.0, 24.5),
        (40.0, 24.5),
        (40.0, 30.0 - dr),
        (33.0, 30.0),
        (0.0, 30.0),
    ]
    sk = _sk_revolve_z(part, "sk_pcap")
    _draw_revolve_poly(sk, pts, -5.0, 45.0)
    part.Update()
    sf.AddNewShaft(sk)
    part.Update()

    # R1 fillets at top edge (r~27.452, z=40) and bottom outer edge (r=30, z=0)
    r_top = 30.0 - dr
    _fillet_matching(
        doc, part, 1.0,
        lambda mid, ln: (
            (abs(mid[2] - 40.0) < 0.2 and abs(ln - 2.0 * math.pi * r_top) < 1.5)
            or (abs(mid[2] - 0.0) < 0.2 and abs(ln - 2.0 * math.pi * 30.0) < 1.5)
        ),
    )
    return _save_and_measure(doc, part, path)


def _build_p05_cylinder_cap(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P05_Cylinder_Cap")
    # Axis = +X! Profile (x, r) per B12
    pts = [
        (0.0, 48.25),
        (40.0, 48.25),
        (40.0, 57.15),
        (23.0, 72.5),
        (0.0, 72.5),
    ]
    sk = _sk_revolve_x(part, "sk_ccap_rev")
    _draw_revolve_poly(sk, pts, -5.0, 45.0)
    part.Update()
    sf.AddNewShaft(sk)
    part.Update()

    # R10 at cone/OD junction (x=23, r=72.5)
    _fillet_matching(
        doc, part, 10.0,
        lambda mid, ln: abs(mid[0] - 23.0) < 0.5 and abs(ln - 2.0 * math.pi * 72.5) < 2.0,
    )

    # Ø101.06 / Ø88.9 boss, x in [40, 50]
    sk2 = _sk_yz(part, 45.0, "sk_ccap_boss")
    _draw_ring(sk2, 101.06 / 2.0, 88.9 / 2.0)
    part.Update()
    _sym_pad(part, sf, sk2, 10.0)

    # 12 x Ø10.7 blind holes along +X, x in [0, 19.4], B14 / R30: beta = -1.575 + k*30 deg
    sk3 = _sk_yz(part, 9.7, "sk_ccap_holes")
    f2d = sk3.OpenEdition()
    for k in range(12):
        ang = math.radians(-1.575 + k * 30.0)
        f2d.CreateClosedCircle(62.5 * math.cos(ang), 62.5 * math.sin(ang), 5.35)
    sk3.CloseEdition()
    part.Update()
    _sym_pocket(part, sf, sk3, 19.4)

    # 1x45 deg chamfers on 12 hole mouths at x=0
    _chamfer_matching(
        doc, part, 1.0, 45.0,
        lambda mid, ln: abs(mid[0] - 0.0) < 0.2 and abs(ln - 2.0 * math.pi * 5.35) < 1.0,
    )
    return _save_and_measure(doc, part, path)


def _build_p06_front_cap(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P06_Front_Cap")
    # Single clean revolution for main body: rear cone sleeve (-42..0), flange Ø145 (0..42),
    # neck Ø96.4 (42..75) with O-ring groove Ø84.4 (52.5..65), bore Ø57.2, rear cbore Ø70x8 (-42..-34),
    # and 2x45 deg chamfer at (z=75, r=28.6).
    pts = [
        (-42.0, 35.0),
        (-34.0, 35.0),
        (-34.0, 28.6),
        (73.0, 28.6),
        (75.0, 30.6),
        (75.0, 48.2),
        (65.0, 48.2),
        (65.0, 42.2),
        (52.5, 42.2),
        (52.5, 48.2),
        (42.0, 48.2),
        (42.0, 72.5),
        (0.0, 72.5),
        (0.0, 47.6),
        (-42.0, 41.5),
    ]
    sk_rev = _sk_revolve_z(part, "sk_fcap_rev")
    _draw_revolve_poly(sk_rev, pts, -50.0, 80.0)
    part.Update()
    sf.AddNewShaft(sk_rev)
    part.Update()

    # R5 fillet at rear sleeve/flange inner corner (z=0, r=47.6)
    _fillet_matching(
        doc, part, 5.0,
        lambda mid, ln: abs(mid[2] - 0.0) < 0.3 and abs(ln - 2.0 * math.pi * 47.6) < 2.0,
    )

    # 12 x Ø10.7 through holes (z in [0, 42]), R30 local angle alpha = 91.4156 + k*30 deg (k=0 is B26 pin!)
    sk_h = _sk_xy(part, 21.0, "sk_fcap_bolts")
    f2d = sk_h.OpenEdition()
    for k in range(1, 12):  # k=0 is filled solid by locator pin boss B26
        ang = math.radians(91.4156 + k * 30.0)
        f2d.CreateClosedCircle(62.5 * math.cos(ang), 62.5 * math.sin(ang), 5.35)
    sk_h.CloseEdition()
    part.Update()
    _sym_pocket(part, sf, sk_h, 46.0)

    # Top (+Y) rect cavity: x in [-25.5, 25.5], z in [-11.769, 62.569], y in [68.4, 92.0]
    sk_cav = _sk_xz(part, 80.2, "sk_fcap_cavity")
    _draw_rect(sk_cav, -25.5, 25.5, -11.769, 62.569)
    part.Update()
    _sym_pocket(part, sf, sk_cav, 23.6)

    # Shallow recess Ø38 @ (0, z=+20.303), y in [66.8, 68.4]
    sk_rec = _sk_xz(part, 67.6, "sk_fcap_recess")
    _draw_circle(sk_rec, 0.0, 20.303, 19.0)
    part.Update()
    _sym_pocket(part, sf, sk_rec, 1.6)

    # Stepped port (2024 col, all centered (0, z=+20.303)).
    # Note: sk_fcap_cavity (y in [68.4, 92.0], box 51x74.338) + sk_fcap_recess
    # (y in [66.8, 68.4], Ø38) already cover the entire Ø38 port over y in
    # [66.8, 89.8], so the former sk_fcap_p38 cut removed 0 mm3 and was dropped.
    for nm, y_mid, depth, rad in [
        ("sk_fcap_p248", 55.3, 23.0, 12.4),
        ("sk_fcap_p15", 32.3, 23.0, 7.5),
    ]:
        sk_p = _sk_xz(part, y_mid, nm)
        _draw_circle(sk_p, 0.0, 20.303, rad)
        part.Update()
        _sym_pocket(part, sf, sk_p, depth)

    # Front Ø6 x 48 @ (0, 39, 75), z in [27, 75] + 1x45 deg chamfer at z=75
    sk_f6 = _sk_xy(part, 51.0, "sk_fcap_f6")
    _draw_circle(sk_f6, 0.0, 39.0, 3.0)
    part.Update()
    _sym_pocket(part, sf, sk_f6, 48.0)

    _chamfer_matching(
        doc, part, 1.0, 45.0,
        lambda mid, ln: abs(mid[2] - 75.0) < 0.2 and abs(ln - 2.0 * math.pi * 3.0) < 0.8,
    )

    # Cross oil hole Ø4 x 8.2 @ (0, 44.1, 70), y in [40.0, 48.2]
    sk_c4 = _sk_xz(part, 44.1, "sk_fcap_c4")
    _draw_circle(sk_c4, 0.0, 70.0, 2.0)
    part.Update()
    _sym_pocket(part, sf, sk_c4, 8.2)
    return _save_and_measure(doc, part, path)


def _build_p07_front_ear_ring(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P07_Front_Ear_Ring")
    # Main ring Ø146 / Ø80.9, z in [0, 50.8]
    sk1 = _sk_xy(part, 25.4, "sk_fear_ring")
    _draw_ring(sk1, 73.0, 40.45)
    part.Update()
    _sym_pad(part, sf, sk1, 50.8)

    # R3 fillets on Ø146 edges (z=0, 50.8)
    _fillet_matching(
        doc, part, 3.0,
        lambda mid, ln: abs(ln - 2.0 * math.pi * 73.0) < 2.0 and (abs(mid[2]) < 0.2 or abs(mid[2] - 50.8) < 0.2),
    )

    # 2x45 deg chamfers on Ø80.9 edges (z=0, 50.8)
    _chamfer_matching(
        doc, part, 2.0, 45.0,
        lambda mid, ln: abs(ln - 2.0 * math.pi * 40.45) < 2.0 and (abs(mid[2]) < 0.2 or abs(mid[2] - 50.8) < 0.2),
    )

    # Top ear boss Ø37 @ (0, z=25.4), y in [69.5, 75.0]
    sk_boss = _sk_xz(part, 72.25, "sk_fear_top_boss")
    _draw_circle(sk_boss, 0.0, 25.4, 18.5)
    part.Update()
    _sym_pad(part, sf, sk_boss, 5.5)

    # Ear hole Ø22 @ (0, z=25.4), y in [61.0, 75.0]
    sk_h22 = _sk_xz(part, 68.0, "sk_fear_h22")
    _draw_circle(sk_h22, 0.0, 25.4, 11.0)
    part.Update()
    _sym_pocket(part, sf, sk_h22, 14.0)

    # Ear through hole Ø9 @ (0, z=25.4), y in [24.0, 61.0]
    sk_h9 = _sk_xz(part, 42.5, "sk_fear_h9")
    _draw_circle(sk_h9, 0.0, 25.4, 4.5)
    part.Update()
    _sym_pocket(part, sf, sk_h9, 37.0)

    # Bottom outer crescent notch (R25/R32): x in ±30.819, z in [-11.769, 62.569], y in [-105, -68]
    sk_notch = _sk_xz(part, -86.5, "sk_fear_notch")
    _draw_rect(sk_notch, -30.819, 30.819, -11.769, 62.569)
    part.Update()
    _sym_pocket(part, sf, sk_notch, 37.0)

    # Bottom Ø10 hole @ (0, z=25.4), y in [-68, -63]
    sk_h10 = _sk_xz(part, -65.5, "sk_fear_h10")
    _draw_circle(sk_h10, 0.0, 25.4, 5.0)
    part.Update()
    _sym_pocket(part, sf, sk_h10, 5.0)

    # ONLY 1 side boss Ø36 (R32/R36): axis X, (y=-32, z=25.4), x in [-68, -53]
    sk_sboss = _sk_yz(part, -60.5, "sk_fear_side_boss")
    _draw_circle(sk_sboss, -32.0, 25.4, 18.0)
    part.Update()
    _sym_pad(part, sf, sk_sboss, 15.0)
    return _save_and_measure(doc, part, path)


def _build_p08_rear_ear_ring(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P08_Rear_Ear_Ring")
    # Outer arc R73 from (-68.425, -25.437) CW over top to (68.425, -25.437), flat bottom y=-75, x in ±50
    sk1 = _sk_xy(part, 25.4, "sk_rear_body")
    f2d = sk1.OpenEdition()
    ang_start = math.atan2(-25.437, 68.425)  # ~ -20.39 deg
    ang_end = math.atan2(-25.437, -68.425)   # ~ 200.39 deg
    f2d.CreateCircle(0.0, 0.0, 73.0, ang_start, ang_end)
    f2d.CreateLine(-68.425, -25.437, -50.0, -75.0)
    f2d.CreateLine(-50.0, -75.0, 50.0, -75.0)
    f2d.CreateLine(50.0, -75.0, 68.425, -25.437)
    f2d.CreateClosedCircle(0.0, 0.0, 40.45)
    sk1.CloseEdition()
    part.Update()
    _sym_pad(part, sf, sk1, 50.8)

    # R5 fillets on 6 outer contour edges (2 arcs + 4 slopes, applied per-edge safely)
    for z_val in (0.0, 50.8):
        for pred in [
            lambda mid, ln, z=z_val: abs(mid[2] - z) < 0.2 and mid[1] > 40.0 and ln > 200.0,
            lambda mid, ln, z=z_val: abs(mid[2] - z) < 0.2 and mid[0] < -55.0 and mid[1] < -40.0,
            lambda mid, ln, z=z_val: abs(mid[2] - z) < 0.2 and mid[0] > 55.0 and mid[1] < -40.0,
        ]:
            try:
                _fillet_matching(doc, part, 5.0, pred)
            except Exception:
                pass

    # TWO side bosses Ø36 (R36): axis X, (y=-33, z=25.4), x in [-68, -58.8] and [58.8, 68]
    for nm, x_mid in [("sk_rear_sb_neg", -63.4), ("sk_rear_sb_pos", 63.4)]:
        sk_sb = _sk_yz(part, x_mid, nm)
        _draw_circle(sk_sb, -33.0, 25.4, 18.0)
        part.Update()
        _sym_pad(part, sf, sk_sb, 9.2)

    # Coaxial holes Ø21 (x in [-68, -54]) and Ø9 (x in [-54, -24])
    sk_h21 = _sk_yz(part, -61.0, "sk_rear_h21")
    _draw_circle(sk_h21, -33.0, 25.4, 10.5)
    part.Update()
    _sym_pocket(part, sf, sk_h21, 14.0)

    sk_h9 = _sk_yz(part, -46.0, "sk_rear_h9")
    _draw_circle(sk_h9, -33.0, 25.4, 4.5)
    part.Update()
    _sym_pocket(part, sf, sk_h9, 44.0)
    return _save_and_measure(doc, part, path)


def _build_p09_end_cap(app: Any, path: Path) -> dict[str, Any]:
    doc, part, sf, _ = _new_part(app, "P09_End_Cap")
    # Revolution: Ø127 (0..43.3), Ø88.9 (43.3..52.0), center bore Ø38.2 (14..52),
    # 2x45 deg chamfers at (z=52, r=44.45) and (z=52, r=19.1)
    pts = [
        (0.0, 0.0),
        (14.0, 0.0),
        (14.0, 19.1),
        (50.0, 19.1),
        (52.0, 21.1),
        (52.0, 42.45),
        (50.0, 44.45),
        (43.3, 44.45),
        (43.3, 63.5),
        (0.0, 63.5),
    ]
    sk_rev = _sk_revolve_z(part, "sk_ecap_rev")
    _draw_revolve_poly(sk_rev, pts, -5.0, 58.0)
    part.Update()
    sf.AddNewShaft(sk_rev)
    part.Update()

    # R2 fillets on Ø127 outer edges (z=0, 43.3)
    _fillet_matching(
        doc, part, 2.0,
        lambda mid, ln: abs(ln - 2.0 * math.pi * 63.5) < 2.0 and (abs(mid[2]) < 0.2 or abs(mid[2] - 43.3) < 0.2),
    )

    # Top rect slot: x in [-27.5, 27.5], z in [-3.712, 47.012], y in [59.4, 92.6]
    sk_slot = _sk_xz(part, 76.0, "sk_ecap_slot")
    _draw_rect(sk_slot, -27.5, 27.5, -3.712, 47.012)
    part.Update()
    _sym_pocket(part, sf, sk_slot, 33.2)

    # Stepped port along Y
    for nm, y_mid, depth, z_c, rad in [
        ("sk_ecap_p38", 59.4, 3.2, 21.65, 19.0),
        ("sk_ecap_p248", 46.3, 23.0, 21.516, 12.4),
        ("sk_ecap_p15", 23.3, 23.0, 21.516, 7.5),
    ]:
        sk_p = _sk_xz(part, y_mid, nm)
        _draw_circle(sk_p, 0.0, z_c, rad)
        part.Update()
        _sym_pocket(part, sf, sk_p, depth)

    # Cross oil hole Ø11 (R24b/R32): (y=0, z=+21.65), x in [0, 63.5]
    sk_c11 = _sk_yz(part, 31.75, "sk_ecap_c11")
    _draw_circle(sk_c11, 0.0, 21.65, 5.5)
    part.Update()
    _sym_pocket(part, sf, sk_c11, 63.5)

    # Single Ø5 x 28 hole @ (32, 0), z in [24, 52]
    sk_h5 = _sk_xy(part, 38.0, "sk_ecap_h5")
    _draw_circle(sk_h5, 32.0, 0.0, 2.5)
    part.Update()
    _sym_pocket(part, sf, sk_h5, 28.0)
    return _save_and_measure(doc, part, path)


def build_hydraulic_cylinder(*, out_dir: Path | None = None, keep_open: bool = False) -> dict[str, Any]:
    from catia_mcp.server import CATIAMCPServer

    t0 = time.perf_counter()
    owns_tmp = out_dir is None
    work_dir = Path(out_dir).resolve() if out_dir else Path(tempfile.mkdtemp(prefix="catia_hcyl_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    parts_dir = work_dir / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    srv = CATIAMCPServer(profile="full")
    srv.connection.connect()
    app = srv.connection.app
    prev_alerts = getattr(app, "DisplayFileAlerts", True)
    try:
        app.DisplayFileAlerts = False
    except Exception:
        pass
    report: dict[str, Any] = {"work_dir": str(work_dir), "parts": {}}
    try:
        _close_parent_before_child(app)
        builders: list[tuple[str, Any]] = [
            ("P01_Cylinder_Body", _build_p01_cylinder_body),
            ("P02_Piston_Rod", _build_p02_piston_rod),
            ("P03_Piston", _build_p03_piston),
            ("P04_Piston_Cap", _build_p04_piston_cap),
            ("P05_Cylinder_Cap", _build_p05_cylinder_cap),
            ("P06_Front_Cap", _build_p06_front_cap),
            ("P07_Front_Ear_Ring", _build_p07_front_ear_ring),
            ("P08_Rear_Ear_Ring", _build_p08_rear_ear_ring),
            ("P09_End_Cap", _build_p09_end_cap),
        ]
        part_paths: dict[str, str] = {}
        for pname, fn in builders:
            fpath = parts_dir / f"{pname}.CATPart"
            if fpath.exists():
                fpath.unlink(missing_ok=True)
            m = fn(app, fpath)
            tgt = SPEC_TARGETS[pname]
            dv_pct = (m["volume_mm3"] - tgt["vol"]) / tgt["vol"] * 100.0
            da_pct = (m["area_mm2"] - tgt["area"]) / tgt["area"] * 100.0
            dcog = max(abs(m["cog_mm"][i] - tgt["cog"][i]) for i in range(3))
            m.update({
                "target_vol_mm3": tgt["vol"],
                "target_area_mm2": tgt["area"],
                "target_cog_mm": list(tgt["cog"]),
                "dv_pct": round(dv_pct, 5),
                "da_pct": round(da_pct, 5),
                "max_dcog_mm": round(dcog, 4),
            })
            report["parts"][pname] = m
            part_paths[pname] = str(fpath)
            print(
                f"PART {pname:20s}: V={m['volume_mm3']:11.2f} (dV={dv_pct:+.4f}%) "
                f"A={m['area_mm2']:10.1f} (dA={da_pct:+.4f}%) COG={m['cog_mm']} dCG={dcog:.3f}"
            )

        # Assemble 9 parts into .CATProduct using column-major SetComponents
        prod_doc = app.Documents.Add("Product")
        prod_doc.Activate()
        root = prod_doc.Product
        root.PartNumber = "Hydraulic_Cylinder_v2_5"
        products = root.Products

        total_vol = 0.0
        cog_sum = [0.0, 0.0, 0.0]
        pose_checks: dict[str, Any] = {}
        for pname, r_mat, t_mm, z_exp in ASSEMBLY_POSES:
            u, v, w = _orthonormalize_cols(r_mat)
            products.AddComponentsFromFiles([part_paths[pname]], "All")
            comp = products.Item(int(products.Count))
            comp.Name = pname
            comp.Position.SetComponents([
                u[0], u[1], u[2],
                v[0], v[1], v[2],
                w[0], w[1], w[2],
                t_mm[0], t_mm[1], t_mm[2],
            ])
            pv = report["parts"][pname]["volume_mm3"]
            pc = report["parts"][pname]["cog_mm"]
            wx = t_mm[0] + u[0] * pc[0] + v[0] * pc[1] + w[0] * pc[2]
            wy = t_mm[1] + u[1] * pc[0] + v[1] * pc[1] + w[1] * pc[2]
            wz = t_mm[2] + u[2] * pc[0] + v[2] * pc[1] + w[2] * pc[2]
            total_vol += pv
            cog_sum[0] += pv * wx
            cog_sum[1] += pv * wy
            cog_sum[2] += pv * wz
            pose_checks[pname] = {"world_cog_mm": [round(wx, 4), round(wy, 4), round(wz, 4)], "expected_z": list(z_exp)}

        root.Update()
        asm_path = work_dir / "Hydraulic_Cylinder_v2_5.CATProduct"
        prod_doc.SaveAs(str(asm_path))

        # Verify 12-bolt-hole coaxiality between P05 and P06 in world frame
        r_p05, t_p05 = ASSEMBLY_POSES[6][1], ASSEMBLY_POSES[6][2]
        r_p06, t_p06 = ASSEMBLY_POSES[7][1], ASSEMBLY_POSES[7][2]
        u5, v5, w5 = _orthonormalize_cols(r_p05)
        u6, v6, w6 = _orthonormalize_cols(r_p06)
        ang5 = sorted(
            math.degrees(math.atan2(
                t_p05[1] + v5[1] * 62.5 * math.cos(math.radians(-1.575 + k * 30.0)) + w5[1] * 62.5 * math.sin(math.radians(-1.575 + k * 30.0)),
                t_p05[0] + v5[0] * 62.5 * math.cos(math.radians(-1.575 + k * 30.0)) + w5[0] * 62.5 * math.sin(math.radians(-1.575 + k * 30.0)),
            )) % 360.0
            for k in range(12)
        )
        ang6 = sorted(
            math.degrees(math.atan2(
                t_p06[1] + u6[1] * 62.5 * math.cos(math.radians(91.4156 + k * 30.0)) + v6[1] * 62.5 * math.sin(math.radians(91.4156 + k * 30.0)),
                t_p06[0] + u6[0] * 62.5 * math.cos(math.radians(91.4156 + k * 30.0)) + v6[0] * 62.5 * math.sin(math.radians(91.4156 + k * 30.0)),
            )) % 360.0
            for k in range(12)
        )
        max_hole_ang_err_deg = max(min(abs(a - b), 360.0 - abs(a - b)) for a, b in zip(ang5, ang6))

        asm_cog = [round(cog_sum[i] / total_vol, 4) for i in range(3)]
        asm_dv_pct = (total_vol - ASSEMBLY_TARGET_VOL_MM3) / ASSEMBLY_TARGET_VOL_MM3 * 100.0
        asm_dcog = max(abs(asm_cog[i] - ASSEMBLY_TARGET_COG_MM[i]) for i in range(3))
        report["assembly"] = {
            "path": str(asm_path),
            "instance_count": int(products.Count),
            "unique_parts": len(builders),
            "total_vol_mm3": round(total_vol, 2),
            "target_vol_mm3": ASSEMBLY_TARGET_VOL_MM3,
            "dv_pct": round(asm_dv_pct, 5),
            "cog_mm": asm_cog,
            "target_cog_mm": list(ASSEMBLY_TARGET_COG_MM),
            "max_dcog_mm": round(asm_dcog, 4),
            "max_hole_ang_err_deg": round(max_hole_ang_err_deg, 5),
            "pose_checks": pose_checks,
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
        print(
            f"ASM: {int(products.Count)} parts, V={total_vol:.2f} mm3 (dV={asm_dv_pct:+.4f}%), "
            f"COG={asm_cog} (dCG={asm_dcog:.4f} mm), hole_err={max_hole_ang_err_deg:.5f} deg, "
            f"elapsed={report['assembly']['elapsed_s']}s"
        )
        (work_dir / "hydraulic_cylinder_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return report
    finally:
        try:
            app.DisplayFileAlerts = prev_alerts
        except Exception:
            pass
        if not keep_open:
            _close_parent_before_child(app)
            if owns_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
        report["catia_open_docs"] = int(app.Documents.Count)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Hydraulic Cylinder v2.5 (9 parts) natively in CATIA V5.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (defaults to temp dir)")
    parser.add_argument("--keep-open", action="store_true", help="Leave .CATProduct open after saving")
    args = parser.parse_args(argv)
    rep = build_hydraulic_cylinder(out_dir=args.out_dir, keep_open=args.keep_open)
    print("CATIA_OPEN_DOCS:", rep.get("catia_open_docs"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
