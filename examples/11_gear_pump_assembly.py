# -*- coding: utf-8 -*-
"""Full 11-part, 18-instance Single-Stage Gear Pump (v6 spec) showcase.

Rebuilds all 11 unique parts (``P01``-``P11``) from
``简易单级齿轮泵_跨软件三维建模自然语言说明 v6.txt`` using native CATIA V5
sketch/feature tools:
  - P01 泵体: 30-seg exact-tangency S01 outer contour (36 mm), 8-shape cavity
    (2x R20 arcs + X=±14 vertical chords, depth 18), rear Ø28/Ø32/Ø27 hubs,
    front/rear S11 mounting feet, Ø18/Ø12 center bore, M10x2 ports (+ Ø2 thru),
    Ø12 dowel blind hole, 2x oil-sight counterbores BOTH on -Y wall (v5 fix),
    4 chamfers, 4 fillets (best-effort with honest reporting), and 6x M6 holes.
  - P02 泵盖: v6 deterministic S03 stadium (R33 at y=±19.5, X=±33, 66x105x12),
    S04 R14 boss (h=11), 2x Ø12 dowel holes, 6x Ø7 thru + Ø13x1 counterbores,
    boss top/root R3 fillets.
  - P03 垫片: S03 outer contour (t=2) + central R20 stadium opening + 6x Ø7.
  - P04 短轴: Ø12x40, 1x45° chamfers, radial 4x18 oblong through-slot.
  - P05 长轴: S06 157 mm stepped revolved shaft + keyway + radial oblong slot.
  - P06 楔键: 4x4x18 S08 rounded key + 1:100 top wedge + 8x 0.25 chamfers.
  - P07 外齿轮: Ø40x18 blank + S05 4-arc tooth space x14 + Ø12 bore + 4x1.8
    keyway overlapping bore wall (v4 H02 fix).
  - P08 填料压盖: revolved Ø18/Ø22 stepped gland + Ø13 bore.
  - P09 填料: revolved Ø18 packing ring with chamfers + Ø12 bore.
  - P10 压盖螺母: hex R18.5/af32.043 x24 + Ø24/Ø29/Ø13 stepped bore + 45° ends.
  - P11 螺栓 M6x20: hex head R5.6465/af9.78 x4.15 + Ø6x20 shank + end/head cuts.

Places all 18 instances (``I001``-``I018``) in v4 functional assembly coordinates,
runs two-stage BVH ``catia_assembly_audit`` BEFORE colorizing, optionally executes
``--stroke-check`` (1:1 meshing rotation sweep + v1.15.0 L4 gland-compression
offset edit & 6-DOF probe), applies an industrial palette, and captures a tree-free
isometric hero render.
"""

from __future__ import annotations

import argparse
import csv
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

PART_SLUGS: dict[str, str] = {
    "P01": "GP6_P01_Body",
    "P02": "GP6_P02_Cover",
    "P03": "GP6_P03_Gasket",
    "P04": "GP6_P04_ShortShaft",
    "P05": "GP6_P05_LongShaft",
    "P06": "GP6_P06_WedgeKey",
    "P07": "GP6_P07_Gear",
    "P08": "GP6_P08_Gland",
    "P09": "GP6_P09_Packing",
    "P10": "GP6_P10_GlandNut",
    "P11": "GP6_P11_BoltM6",
}

PART_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "P01": (71, 85, 105),     # Cast-iron slate body
    "P02": (100, 116, 139),   # Machined steel cover
    "P03": (180, 130, 70),    # Cork/fiber gasket
    "P04": (203, 213, 225),   # Polished short shaft
    "P05": (226, 232, 240),   # Polished long drive shaft
    "P06": (234, 88, 12),     # Hardened steel wedge key
    "P07": (46, 134, 171),    # Steel-blue gears (driven overridden to brass)
    "P08": (148, 163, 184),   # Gland sleeve
    "P09": (55, 65, 81),      # Dark PTFE/graphite packing
    "P10": (217, 166, 33),    # Brass gland nut
    "P11": (160, 174, 192),   # Zinc bolts
}

# Reference volumes from TXT v6 (P01 verified in G10; others analytic/nominal checks).
REF_VOLUMES_MM3: dict[str, float] = {
    "P01": 191550.0,
}

# v4 Chapter 8 functional assembly envelope (mm)
REF_ASM_BBOX_SPAN_MM = (102.102, 113.551, 185.000)


# ---------------------------------------------------------------------------
# Pure-math exact contours (S01, S02, S03, S04, S05, S06, S08, S09, S10, S11)
# ---------------------------------------------------------------------------

def _pt_on_line(c1: tuple[float, float], c2: tuple[float, float], r1: float) -> tuple[float, float]:
    dx, dy = c2[0] - c1[0], c2[1] - c1[1]
    d = math.hypot(dx, dy)
    return (c1[0] + dx * (r1 / d), c1[1] + dy * (r1 / d))


def _arc_mid(
    center: tuple[float, float],
    radius: float,
    p1: tuple[float, float],
    p2: tuple[float, float],
    ccw: bool,
) -> tuple[float, float]:
    a1 = math.atan2(p1[1] - center[1], p1[0] - center[0])
    a2 = math.atan2(p2[1] - center[1], p2[0] - center[0])
    delta = (a2 - a1) % (2.0 * math.pi)
    if not ccw:
        delta = delta - 2.0 * math.pi
    am = a1 + 0.5 * delta
    return (center[0] + radius * math.cos(am), center[1] + radius * math.sin(am))


def _arc_seg(
    c: tuple[float, float],
    r: float,
    p1: tuple[float, float],
    p2: tuple[float, float],
    ccw: bool,
) -> dict[str, Any]:
    return {
        "kind": "arc",
        "center": c,
        "radius": r,
        "start": p1,
        "end": p2,
        "mid": _arc_mid(c, r, p1, p2, ccw),
        "ccw": ccw,
    }


def _line_seg(p1: tuple[float, float], p2: tuple[float, float]) -> dict[str, Any]:
    return {"kind": "line", "start": p1, "end": p2}


def build_s01_body_outline() -> list[dict[str, Any]]:
    """Exact tangency 30-segment closed outline for P01 Pump Body (Z=0, CCW)."""
    c_up = (0.0, 35.0)
    c_lo = (0.0, 0.0)
    c_top = (0.0, 60.0)
    c_ear_ur = (25.0, 35.0)
    c_ear_ul = (-25.0, 35.0)
    c_ear_lr = (25.0, 0.0)
    c_ear_ll = (-25.0, 0.0)

    # Top R10 external tangent to c_top (R10) and c_up (R27)
    y_t = (37.0**2 - 20.0**2 + 25.0**2) / (2.0 * 25.0) + 35.0
    x_t = math.sqrt(20.0**2 - (y_t - 60.0) ** 2)
    c_tr = (x_t, y_t)
    c_tl = (-x_t, y_t)

    # Mid R10 external tangent to c_up (R27) and c_ear_ur (R8)
    x_m = (37.0**2 - 18.0**2 + 25.0**2) / (2.0 * 25.0)
    y_mu = 35.0 + math.sqrt(37.0**2 - x_m**2)
    y_ml = -math.sqrt(37.0**2 - x_m**2)
    c_mur = (x_m, y_mu)
    c_mul = (-x_m, y_mu)
    c_mlr = (x_m, y_ml)
    c_mll = (-x_m, y_ml)

    # Lower R10 external tangent to c_lo (R27) at TXT x=±24, exact y_b=-sqrt(37^2-24^2)
    x_b = 24.0
    y_b = -math.sqrt(37.0**2 - x_b**2)
    c_br = (x_b, y_b)
    c_bl = (-x_b, y_b)
    dx_foot = math.sqrt(10.0**2 - (y_b + 35.5) ** 2)

    p0 = _pt_on_line(c_up, c_tr, 27.0)
    p1 = _pt_on_line(c_tr, c_top, 10.0)
    p2 = (-p1[0], p1[1])
    p3 = (-p0[0], p0[1])
    p4 = _pt_on_line(c_up, c_mul, 27.0)
    p5 = _pt_on_line(c_mul, c_ear_ul, 10.0)
    p6 = (-33.0, 35.0)
    p7 = (-33.0, 0.0)
    p8 = _pt_on_line(c_ear_ll, c_mll, 8.0)
    p9 = _pt_on_line(c_mll, c_lo, 10.0)
    p10 = _pt_on_line(c_lo, c_bl, 27.0)
    p11 = (-(x_b - dx_foot), -35.5)
    p12 = (-48.0, -35.5)
    p13 = (-51.0, -38.5)
    p14 = (-51.0, -43.5)
    p15 = (-20.0, -43.5)
    p16 = (-18.0, -41.5)
    p17 = (18.0, -41.5)
    p18 = (20.0, -43.5)
    p19 = (51.0, -43.5)
    p20 = (51.0, -38.5)
    p21 = (48.0, -35.5)
    p22 = (x_b - dx_foot, -35.5)
    p23 = (-p10[0], p10[1])
    p24 = (-p9[0], p9[1])
    p25 = (-p8[0], p8[1])
    p26 = (33.0, 0.0)
    p27 = (33.0, 35.0)
    p28 = (-p5[0], p5[1])
    p29 = (-p4[0], p4[1])

    return [
        _arc_seg(c_up, 27.0, p0, p1 if False else _pt_on_line(c_up, c_tr, 27.0), True) if False else
        _arc_seg(c_up, 27.0, p29, p0, True),
        _arc_seg(c_tr, 10.0, p0, p1, False),
        _arc_seg(c_top, 10.0, p1, p2, True),
        _arc_seg(c_tl, 10.0, p2, p3, False),
        _arc_seg(c_up, 27.0, p3, p4, True),
        _arc_seg(c_mul, 10.0, p4, p5, False),
        _arc_seg(c_ear_ul, 8.0, p5, p6, True),
        _line_seg(p6, p7),
        _arc_seg(c_ear_ll, 8.0, p7, p8, True),
        _arc_seg(c_mll, 10.0, p8, p9, False),
        _arc_seg(c_lo, 27.0, p9, p10, True),
        _arc_seg(c_bl, 10.0, p10, p11, False),
        _line_seg(p11, p12),
        _arc_seg((-48.0, -38.5), 3.0, p12, p13, True),
        _line_seg(p13, p14),
        _line_seg(p14, p15),
        _arc_seg((-18.0, -43.5), 2.0, p15, p16, False),  # 90° short arc!
        _line_seg(p16, p17),
        _arc_seg((18.0, -43.5), 2.0, p17, p18, False),   # 90° short arc!
        _line_seg(p18, p19),
        _line_seg(p19, p20),
        _arc_seg((48.0, -38.5), 3.0, p20, p21, True),
        _line_seg(p21, p22),
        _arc_seg(c_br, 10.0, p22, p23, False),
        _arc_seg(c_lo, 27.0, p23, p24, True),
        _arc_seg(c_mlr, 10.0, p24, p25, False),
        _arc_seg(c_ear_lr, 8.0, p25, p26, True),
        _line_seg(p26, p27),
        _arc_seg(c_ear_ur, 8.0, p27, p28, True),
        _arc_seg(c_mur, 10.0, p28, p29, False),
    ]


def build_s11_foot_outline() -> list[dict[str, Any]]:
    """Exact 12-segment closed mounting foot outline (S11, both Z=0 and Z=36)."""
    return [
        _arc_seg((-48.0, -38.5), 3.0, (-48.0, -35.5), (-51.0, -38.5), True),
        _line_seg((-51.0, -38.5), (-51.0, -43.5)),
        _line_seg((-51.0, -43.5), (-20.0, -43.5)),
        _arc_seg((-18.0, -43.5), 2.0, (-20.0, -43.5), (-18.0, -41.5), False),
        _line_seg((-18.0, -41.5), (18.0, -41.5)),
        _arc_seg((18.0, -43.5), 2.0, (18.0, -41.5), (20.0, -43.5), False),
        _line_seg((20.0, -43.5), (51.0, -43.5)),
        _line_seg((51.0, -43.5), (51.0, -38.5)),
        _arc_seg((48.0, -38.5), 3.0, (51.0, -38.5), (48.0, -35.5), True),
        _line_seg((48.0, -35.5), (-48.0, -35.5)),
    ]


def build_s02_gear_cavity() -> list[dict[str, Any]]:
    """Exact lens-stadium dual-R20 cavity with vertical chords X=±14 (S02)."""
    dy = math.sqrt(20.0**2 - 14.0**2)
    y_hi = 35.0 - dy  # 20.717143
    y_lo = dy         # 14.282857
    return [
        _arc_seg((0.0, 35.0), 20.0, (14.0, y_hi), (-14.0, y_hi), True),
        _line_seg((-14.0, y_hi), (-14.0, y_lo)),
        _arc_seg((0.0, 0.0), 20.0, (-14.0, y_lo), (14.0, y_lo), True),
        _line_seg((14.0, y_lo), (14.0, y_hi)),
    ]


def build_stadium_outline(y_half: float, radius: float) -> list[dict[str, Any]]:
    """Deterministic vertical stadium centered at (0,0)."""
    return [
        _arc_seg((0.0, y_half), radius, (radius, y_half), (-radius, y_half), True),
        _line_seg((-radius, y_half), (-radius, -y_half)),
        _arc_seg((0.0, -y_half), radius, (-radius, -y_half), (radius, -y_half), True),
        _line_seg((radius, -y_half), (radius, y_half)),
    ]


def build_s05_tooth_space() -> list[dict[str, Any]]:
    """Exact 4-arc tooth space from TXT S05 (closed, centered along +Y)."""
    # Exact intersections between root circle R=14.374, tip circle R=20.025,
    # and side arcs centered at (±8.338, 14.174) radius R_side:
    r_root = 14.3735  # Ø28.747 / 2
    r_tip = 20.025    # Ø40.050 / 2
    c_l = (-8.338, 14.174)
    c_r = (8.338, 14.174)
    # Match exact TXT side radius as mean distance to root/tip intersections
    p_rl = (-1.340, math.sqrt(r_root**2 - 1.340**2))
    p_tl = (-3.954, math.sqrt(r_tip**2 - 3.954**2))
    p_rr = (-p_rl[0], p_rl[1])
    p_tr = (-p_tl[0], p_tl[1])
    # Compute exact side-arc center equidistant from p_rl and p_tl with radius=7.0
    def _circle_from_2pts_r(a, b, rad, pick_left=True):
        mx, my = 0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1])
        dx, dy = b[0] - a[0], b[1] - a[1]
        d = math.hypot(dx, dy)
        h = math.sqrt(max(0.0, rad**2 - (0.5 * d) ** 2))
        nx, ny = -dy / d, dx / d
        c1 = (mx + h * nx, my + h * ny)
        c2 = (mx - h * nx, my - h * ny)
        return min(c1, c2, key=lambda c: c[0]) if pick_left else max(c1, c2, key=lambda c: c[0])

    r_side = 7.0
    c_l = _circle_from_2pts_r(p_rl, p_tl, r_side, pick_left=True)
    c_r = (-c_l[0], c_l[1])
    # Extend tip arc slightly past r=20.0 to ensure clean cut through Ø40 blank
    r_cut = 21.0
    def _ray_to_r(c, r_s, r_out, sign_x):
        dx, dy = c[0], c[1]
        d = math.hypot(dx, dy)
        a = (r_out**2 - r_s**2 + d**2) / (2.0 * d)
        h = math.sqrt(max(0.0, r_out**2 - a**2))
        xm, ym = a * dx / d, a * dy / d
        nx, ny = -dy / d, dx / d
        c1 = (xm + h * nx, ym + h * ny)
        c2 = (xm - h * nx, ym - h * ny)
        return max(c1, c2, key=lambda p: p[1])

    p_tl_ext = _ray_to_r(c_l, r_side, r_cut, -1)
    p_tr_ext = (-p_tl_ext[0], p_tl_ext[1])
    return [
        _arc_seg((0.0, 0.0), r_root, p_rl, p_rr, False),
        _arc_seg(c_r, r_side, p_rr, p_tr_ext, False),
        _arc_seg((0.0, 0.0), r_cut, p_tr_ext, p_tl_ext, True),
        _arc_seg(c_l, r_side, p_tl_ext, p_rl, False),
    ]


def contour_closure_error(segs: list[dict[str, Any]]) -> float:
    """Maximum endpoint gap across a closed segment loop (including wrap-around)."""
    worst = 0.0
    n = len(segs)
    for i in range(n):
        p_end = segs[i]["end"]
        p_next = segs[(i + 1) % n]["start"]
        worst = max(worst, math.hypot(p_end[0] - p_next[0], p_end[1] - p_next[1]))
    return worst


def contour_radial_error(segs: list[dict[str, Any]]) -> float:
    """Maximum |dist(endpoint, center) - radius| across all arc segments."""
    worst = 0.0
    for s in segs:
        if s["kind"] == "arc":
            cx, cy = s["center"]
            r = s["radius"]
            for key in ("start", "end", "mid"):
                px, py = s[key]
                worst = max(worst, abs(math.hypot(px - cx, py - cy) - r))
    return worst


def _hex_vertices(radius: float) -> list[tuple[float, float]]:
    """Flat-side-along-X hexagon matching TXT S09/S10 (vertices at ±90°, ±30°, ±150°)."""
    return [
        (radius * math.cos(math.radians(a)), radius * math.sin(math.radians(a)))
        for a in (30.0, 90.0, 150.0, 210.0, 270.0, 330.0)
    ]


def _mat_from_cols(
    x_col: tuple[float, float, float],
    y_col: tuple[float, float, float],
    z_col: tuple[float, float, float],
) -> list[list[float]]:
    return [
        [x_col[0], y_col[0], z_col[0]],
        [x_col[1], y_col[1], z_col[1]],
        [x_col[2], y_col[2], z_col[2]],
    ]


def _matmul3(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [
        [sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]


def _rot_z(deg: float) -> list[list[float]]:
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    return [[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]]


def _mat_det(m: list[list[float]]) -> float:
    return (
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    )


def _mat_vec(m: list[list[float]], v: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _orthonormalize_cols(
    x_col: tuple[float, float, float],
    y_col: tuple[float, float, float],
    z_col: tuple[float, float, float],
) -> list[list[float]]:
    def _norm(v):
        n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2)
        return (v[0] / n, v[1] / n, v[2] / n)

    def _dot(a, b):
        return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

    def _cross(a, b):
        return (
            a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0],
        )

    xu = _norm(x_col)
    d = _dot(y_col, xu)
    yu = _norm((y_col[0] - d * xu[0], y_col[1] - d * xu[1], y_col[2] - d * xu[2]))
    zu = _cross(xu, yu)
    del z_col
    return _mat_from_cols(xu, yu, zu)


def assembly_instances_v4() -> list[dict[str, Any]]:
    """All 18 functional assembly instances (I001-I018) from TXT v6 Chapter 8."""
    eye = _mat_from_cols((1, 0, 0), (0, 1, 0), (0, 0, 1))
    r_g1 = _orthonormalize_cols((0, 0, 1), (-0.556974, 0.830530, 0), (-0.830530, -0.556974, 0))
    r_g2 = _orthonormalize_cols((0, 0, -1), (0.327102, 0.944989, 0), (0.944989, -0.327102, 0))
    r_short = _orthonormalize_cols((0, 1, 0), (1, 0, 0), (0, 0, -1))
    r_bolt = _orthonormalize_cols((0, 0, -1), (0, 1, 0), (1, 0, 0))
    r_nut = _orthonormalize_cols((0.923728, 0.383049, 0), (0.383049, -0.923728, 0), (0, 0, -1))
    r_long = _orthonormalize_cols((0, 0, -1), (-0.830530, -0.556974, 0), (-0.556974, 0.830530, 0))

    items = [
        {"id": "I001", "pid": "P01", "name": "Body", "pos": (0.0, 0.0, 0.0), "rot": eye, "fixed": True},
        {"id": "I002", "pid": "P03", "name": "Gasket", "pos": (0.0, 17.5, 36.0), "rot": eye},
        {"id": "I003", "pid": "P02", "name": "Cover", "pos": (0.0, 17.5, 38.0), "rot": eye},
        {"id": "I004", "pid": "P04", "name": "ShortShaft", "pos": (0.0, 35.0, 47.0), "rot": r_short},
        {"id": "I005", "pid": "P07", "name": "GearA", "pos": (0.0, 0.0, 18.0), "rot": r_g1},
        {"id": "I006", "pid": "P07", "name": "GearB", "pos": (0.0, 35.0, 36.0), "rot": r_g2},
        {"id": "I007", "pid": "P06", "name": "KeyA", "pos": (-5.731, -3.843, 34.0), "rot": r_g1},
        {"id": "I008", "pid": "P06", "name": "KeyB", "pos": (6.520, 35.0 - 2.257, 20.0), "rot": r_g2},
        {"id": "I009", "pid": "P11", "name": "Bolt1", "pos": (0.0, 60.0, 54.15), "rot": r_bolt},
        {"id": "I010", "pid": "P11", "name": "Bolt2", "pos": (25.0, 35.0, 54.15), "rot": r_bolt},
        {"id": "I011", "pid": "P11", "name": "Bolt3", "pos": (-25.0, 35.0, 54.15), "rot": r_bolt},
        {"id": "I012", "pid": "P11", "name": "Bolt4", "pos": (-25.0, 0.0, 54.15), "rot": r_bolt},
        {"id": "I013", "pid": "P11", "name": "Bolt5", "pos": (25.0, 0.0, 54.15), "rot": r_bolt},
        {"id": "I014", "pid": "P11", "name": "Bolt6", "pos": (0.0, -25.0, 54.15), "rot": r_bolt},
        {"id": "I015", "pid": "P10", "name": "GlandNut", "pos": (0.0, 0.0, -100.0), "rot": r_nut},
        {"id": "I016", "pid": "P08", "name": "Gland", "pos": (0.0, 0.0, -83.236), "rot": r_bolt},
        {"id": "I017", "pid": "P09", "name": "Packing", "pos": (0.0, 0.0, -58.0), "rot": r_bolt},
        {"id": "I018", "pid": "P05", "name": "LongShaft", "pos": (0.0, 0.0, 47.0), "rot": r_long},
    ]
    return items


# ---------------------------------------------------------------------------
# Sketch & CATIA helper wrappers
# ---------------------------------------------------------------------------

def _draw_segments(runner: Any, segs: list[dict[str, Any]]) -> None:
    """Draw mixed line/arc closed contour into the active sketch."""
    for s in segs:
        if s["kind"] == "line":
            x1, y1 = s["start"]
            x2, y2 = s["end"]
            if math.hypot(x2 - x1, y2 - y1) < 1e-6:
                continue
            runner.call("catia_sketch_line", {"x1": x1, "y1": y1, "x2": x2, "y2": y2})
        elif s["kind"] == "arc":
            cx, cy = s["center"]
            r = s["radius"]
            x1, y1 = s["start"]
            x2, y2 = s["end"]
            a1 = math.atan2(y1 - cy, x1 - cx)
            a2 = math.atan2(y2 - cy, x2 - cx)
            delta_ccw = (a2 - a1) % (2.0 * math.pi)
            sweep = delta_ccw if s["ccw"] else ((2.0 * math.pi - delta_ccw) % (2.0 * math.pi))
            runner.call("catia_sketch_arc", {
                "cx": cx,
                "cy": cy,
                "radius": r,
                "p1": [x1, y1],
                "p2": [x2, y2],
                "direction": "ccw" if s["ccw"] else "cw",
                "major": sweep > math.pi + 1e-6,
            })


def _draw_polygon(runner: Any, pts: list[tuple[float, float]]) -> None:
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        runner.call("catia_sketch_line", {"x1": x1, "y1": y1, "x2": x2, "y2": y2})


def _sketch_on_frame(
    runner: Any,
    origin: list[float],
    u: list[float],
    v: list[float],
) -> None:
    runner.call("catia_create_sketch", {
        "plane": {"type": "frame", "origin": origin, "u": u, "v": v}
    })


def _draw_revolve_profile_and_axis(
    runner: Any,
    pts: list[tuple[float, float]],
    *,
    plane: str = "xy",
    axis_start: tuple[float, float] = (0.0, 0.0),
    axis_end: tuple[float, float] = (100.0, 0.0),
    origin: list[float] | None = None,
    u: list[float] | None = None,
    v: list[float] | None = None,
) -> None:
    if origin is not None and u is not None and v is not None:
        _sketch_on_frame(runner, origin, u, v)
    else:
        runner.call("catia_create_sketch", {"plane": plane})
    _draw_polygon(runner, pts)
    runner.call("catia_sketch_line", {
        "x1": axis_start[0],
        "y1": axis_start[1],
        "x2": axis_end[0],
        "y2": axis_end[1],
        "construction": True,
    })
    runner.call("catia_close_sketch", {})


def _try_fillet_point(runner: Any, near: list[float], radius: float, *, max_dist: float = 0.8) -> bool:
    try:
        r = runner.srv._tool_router["catia_fillet"].execute("catia_fillet", {
            "radius": radius,
            "edge_anchors": [near],
            "anchor_tol": max_dist,
            "on_anchor_miss": "fail",
        })
        if isinstance(r, str):
            r = json.loads(r)
        if isinstance(r, dict) and r.get("ok"):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _try_chamfer_circle(
    runner: Any,
    near: list[float],
    length: float,
    angle_deg: float = 45.0,
    *,
    max_dist: float = 1.0,
) -> bool:
    try:
        r = runner.srv._tool_router["catia_chamfer"].execute("catia_chamfer", {
            "length": length,
            "angle": angle_deg,
            "edge_anchors": [near],
            "anchor_tol": max_dist,
            "on_anchor_miss": "fail",
        })
        if isinstance(r, str):
            r = json.loads(r)
        if isinstance(r, dict) and r.get("ok"):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _drill_cone_cut(
    runner: Any,
    *,
    origin: list[float],
    u: list[float],
    v: list[float],
    radius: float,
    depth: float,
    tip_angle_deg: float = 118.0,
    flip_axis: bool = False,
) -> None:
    """Cut a cylindrical blind hole + 118° conical tip via revolved groove."""
    tip_len = radius / math.tan(math.radians(tip_angle_deg * 0.5))
    s = -1.0 if flip_axis else 1.0
    # Sketch local X = radial (0..radius), local Y = along hole axis (s*0..s*(depth+tip))
    pts = [
        (0.0, 0.0),
        (radius, 0.0),
        (radius, s * depth),
        (0.0, s * (depth + tip_len)),
    ]
    _sketch_on_frame(runner, origin, u, v)
    _draw_polygon(runner, pts)
    runner.call("catia_sketch_line", {
        "x1": 0.0,
        "y1": -5.0,
        "x2": 0.0,
        "y2": s * (depth + tip_len + 5.0),
        "construction": True,
    })
    runner.call("catia_close_sketch", {})
    runner.call("catia_groove", {"angle": 360.0, "axis": "vertical"})


def _finish_part(runner: Any, pid: str, save_path: Path, warnings: list[str]) -> dict[str, Any]:
    m = runner.call("catia_get_inertia", {})["data"]
    vol = float(m.get("volume_mm3", 0.0))
    area = float(m.get("area_mm2", 0.0))
    cog = m.get("center_of_gravity_mm")
    runner.call("catia_save_document", {"file_path": str(save_path), "overwrite": True})
    runner.call("catia_close_document", {"save": False})
    ref = REF_VOLUMES_MM3.get(pid)
    dv_pct = (vol - ref) / ref * 100.0 if ref else None
    print(
        f"  [{pid}] {PART_SLUGS[pid]}: V={vol:.2f} mm3"
        + (f" (ΔV={dv_pct:+.3f}%)" if dv_pct is not None else "")
        + f" · A={area:.2f} mm2"
        + (f" · warnings={len(warnings)}" if warnings else "")
    )
    return {
        "pid": pid,
        "part_number": PART_SLUGS[pid],
        "volume_mm3": vol,
        "area_mm2": area,
        "cog_mm": cog,
        "ref_volume_mm3": ref,
        "dv_pct": dv_pct,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Builders for P01 - P11
# ---------------------------------------------------------------------------

def _build_p01_body(runner: Any, save_path: Path) -> dict[str, Any]:
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P01"]})

    # 1. Outer contour S01 extruded +Z 36 mm
    runner.call("catia_create_sketch", {"plane": "xy"})
    _draw_segments(runner, build_s01_body_outline())
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 36.0})

    # 2. Inner 8-shape cavity S02 cut from Z=36 -> Z=18 (frame n=+Z -> reverse=-Z)
    _sketch_on_frame(runner, [0.0, 0.0, 36.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    _draw_segments(runner, build_s02_gear_cavity())
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 18.0, "direction": "reverse", "auto_flip": True})

    # 3. M10x2 ports along X at (Y=17.5, Z=21.0) + Ø2 thru to X=±14
    for sx in (1.0, -1.0):
        # Ø2 thru from X=±33 inward to ±14 (frame n=±X -> reverse=inward)
        _sketch_on_frame(runner, [sx * 33.0, 17.5, 21.0], [0.0, 1.0, 0.0], [0.0, 0.0, sx])
        runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 1.0})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 20.0, "direction": "reverse", "auto_flip": True})
        # Ø8.5 blind 12 + 118° cone inward from X=±33
        _drill_cone_cut(
            runner,
            origin=[sx * 33.0, 17.5, 21.0],
            u=[0.0, 1.0, 0.0],
            v=[-sx, 0.0, 0.0],
            radius=4.25,
            depth=12.0,
            tip_angle_deg=118.0,
        )

    # 4-6. Rear hubs using +Z frames (u=[1,0,0], v=[0,1,0], matching S01 pad direction)
    #   Ø28x8: Z=-8 -> 0 at (0, 35)
    _sketch_on_frame(runner, [0.0, 0.0, -8.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 35.0, "radius": 14.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 8.0, "direction": "normal"})

    #   Ø32x24: Z=-24 -> 0 at (0, 0)
    _sketch_on_frame(runner, [0.0, 0.0, -24.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 16.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 24.0, "direction": "normal"})

    #   Ø27x25: Z=-49 -> -24 at (0, 0)
    _sketch_on_frame(runner, [0.0, 0.0, -49.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 13.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 25.0, "direction": "normal"})

    # 7-8. Front (Z=36..41) & rear (Z=-5..0) mounting feet S11
    foot_segs = build_s11_foot_outline()
    _sketch_on_frame(runner, [0.0, 0.0, 36.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    _draw_segments(runner, foot_segs)
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 5.0, "direction": "normal"})

    _sketch_on_frame(runner, [0.0, 0.0, -5.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    _draw_segments(runner, foot_segs)
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 5.0, "direction": "normal"})

    # 9-10. Center bore Ø18x42 (Z=-49->-7) + Ø12 thru (frame n=+Z -> normal=+Z)
    _sketch_on_frame(runner, [0.0, 0.0, -49.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 9.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 42.0, "direction": "normal", "auto_flip": True})

    _sketch_on_frame(runner, [0.0, 0.0, -7.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 6.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 60.0, "direction": "normal", "auto_flip": True})

    # 11. Dowel blind hole at (0, 35, Z=18) -> -Z 16 + 118° cone
    _drill_cone_cut(
        runner,
        origin=[0.0, 35.0, 18.0],
        u=[1.0, 0.0, 0.0],
        v=[0.0, 0.0, -1.0],
        radius=6.0,
        depth=16.0,
        tip_angle_deg=118.0,
    )

    # 12. Oil-sight counterbores x2: BOTH on -Y wall (X=±35.5, Z=18, v5 fix; frame n=+Y -> reverse=-Y)
    for sx in (1.0, -1.0):
        # Ø22 counterbore depth 2 from Y=-35.5 -> -37.5
        _sketch_on_frame(runner, [sx * 35.5, -35.5, 18.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0])
        runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 11.0})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 2.0, "direction": "reverse", "auto_flip": True})
        # Ø11 thru to Y=-43.5
        _sketch_on_frame(runner, [sx * 35.5, -37.5, 18.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0])
        runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 5.5})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 10.0, "direction": "reverse", "auto_flip": True})

    # 13. Chamfers (TXT v3/v6 C01) & Fillets (best-effort; report any B30 refusal honestly)
    for label, near, d, ang in (
        ("ch_d32_2p5", [16.0, 0.0, -24.0], 2.5, 45.0),
        ("ch_d27_2", [13.5, 0.0, -49.0], 2.0, 45.0),
        ("ch_d12_3x30", [6.0, 0.0, -7.0], 3.0, 30.0),
        ("ch_d18_1", [9.0, 0.0, -49.0], 1.0, 45.0),
    ):
        if not _try_chamfer_circle(runner, near, d, ang):
            warns.append(f"chamfer skipped: {label}")

    for label, near, rad in (
        ("fil_hub_d28_root", [14.0, 35.0, 0.0], 2.0),
        ("fil_hub_d32_root", [16.0, 0.0, 0.0], 2.0),
        ("fil_hub_d28_end", [14.0, 35.0, -8.0], 3.0),
    ):
        if not _try_fillet_point(runner, near, rad):
            warns.append(f"fillet skipped: {label}")

    # 14. 6x M6 tapped holes (Ø5 blind 16 + 118° cone) from Z=36 inward
    m6_centers = [
        (0.0, -25.0),
        (0.0, 60.0),
        (25.0, 35.0),
        (25.0, 0.0),
        (-25.0, 0.0),
        (-25.0, 35.0),
    ]
    for cx, cy in m6_centers:
        _drill_cone_cut(
            runner,
            origin=[cx, cy, 36.0],
            u=[1.0, 0.0, 0.0],
            v=[0.0, 0.0, -1.0],
            radius=2.5,
            depth=16.0,
            tip_angle_deg=118.0,
        )

    return _finish_part(runner, "P01", save_path, warns)


def _build_p02_cover(runner: Any, save_path: Path) -> dict[str, Any]:
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P02"]})

    # 1. Deterministic S03 stadium plate (R33 at ±19.5, 66x105x12)
    runner.call("catia_create_sketch", {"plane": "xy"})
    _draw_segments(runner, build_stadium_outline(19.5, 33.0))
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 12.0})

    # 2. Central S04 R14 boss (h=11, Z=12..23)
    _sketch_on_frame(runner, [0.0, 0.0, 12.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    _draw_segments(runner, build_stadium_outline(17.5, 14.0))
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 11.0})

    # 3. 2x Ø12 dowel blind holes (Z=0 -> +Z 16 + 118° cone)
    for cy in (17.5, -17.5):
        _drill_cone_cut(
            runner,
            origin=[0.0, cy, 0.0],
            u=[1.0, 0.0, 0.0],
            v=[0.0, 0.0, 1.0],
            radius=6.0,
            depth=16.0,
            tip_angle_deg=118.0,
        )

    # 4-5. 6x Ø7 thru + Ø13x1 counterbore (from Z=12; frame n=+Z -> reverse=-Z)
    centers = [(0.0, 42.5), (25.0, 17.5), (-25.0, 17.5), (-25.0, -17.5), (25.0, -17.5), (0.0, -42.5)]
    _sketch_on_frame(runner, [0.0, 0.0, 12.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    for cx, cy in centers:
        runner.call("catia_sketch_circle", {"cx": cx, "cy": cy, "radius": 3.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 14.0, "direction": "reverse", "auto_flip": True})

    _sketch_on_frame(runner, [0.0, 0.0, 12.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    for cx, cy in centers:
        runner.call("catia_sketch_circle", {"cx": cx, "cy": cy, "radius": 6.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 1.0, "direction": "reverse", "auto_flip": True})

    for label, near in (("boss_top_r3", [14.0, 0.0, 23.0]), ("boss_root_r3", [14.0, 0.0, 12.0])):
        if not _try_fillet_point(runner, near, 3.0):
            warns.append(f"fillet skipped: {label}")

    return _finish_part(runner, "P02", save_path, warns)


def _build_p03_gasket(runner: Any, save_path: Path) -> dict[str, Any]:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P03"]})
    runner.call("catia_create_sketch", {"plane": "xy"})
    _draw_segments(runner, build_stadium_outline(19.5, 33.0))
    _draw_segments(runner, build_stadium_outline(17.5, 20.0))
    for cx, cy in [(0.0, 42.5), (25.0, 17.5), (-25.0, 17.5), (-25.0, -17.5), (25.0, -17.5), (0.0, -42.5)]:
        runner.call("catia_sketch_circle", {"cx": cx, "cy": cy, "radius": 3.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 2.0})
    return _finish_part(runner, "P03", save_path, [])


def _build_p04_short_shaft(runner: Any, save_path: Path) -> dict[str, Any]:
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P04"]})
    # Ø12x40 along +Z, chamfer 1x45° both ends, radial oblong 4x18 slot at Z=13..27
    _draw_revolve_profile_and_axis(
        runner,
        [(0.0, 0.0), (5.0, 0.0), (6.0, 1.0), (6.0, 39.0), (5.0, 40.0), (0.0, 40.0)],
        origin=[0.0, 0.0, 0.0],
        u=[1.0, 0.0, 0.0],
        v=[0.0, 0.0, 1.0],
        axis_start=(0.0, -2.0),
        axis_end=(0.0, 42.0),
    )
    runner.call("catia_shaft", {"angle": 360.0, "axis": "vertical"})

    # Oblong through-slot in YZ plane cutting along X (total depth 16 mm)
    slot_segs = build_stadium_outline(7.0, 2.0)  # two centers ±7 (total 18), width 4
    _sketch_on_frame(runner, [0.0, 0.0, 20.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
    _draw_segments(runner, slot_segs)
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 16.0, "symmetric": True})
    return _finish_part(runner, "P04", save_path, warns)


def _build_p05_long_shaft(runner: Any, save_path: Path) -> dict[str, Any]:
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P05"]})

    # S06 revolved profile along +X (length 157)
    _draw_revolve_profile_and_axis(
        runner,
        [
            (0.0, 0.0),
            (157.0, 0.0),
            (157.0, 4.0),
            (156.0, 5.0),
            (119.0, 5.0),
            (119.0, 6.0),
            (1.0, 6.0),
            (0.0, 5.0),
        ],
        plane="xy",
        axis_start=(-2.0, 0.0),
        axis_end=(160.0, 0.0),
    )
    runner.call("catia_shaft", {"angle": 360.0})

    # Keyway on Ø10 end: x=135..157, depth 1 (y=4..6), width 10 total symmetric across Z
    runner.call("catia_create_sketch", {"plane": "xy"})
    _draw_polygon(runner, [(135.0, 5.0), (136.0, 4.0), (156.0, 4.0), (157.0, 5.0), (157.0, 6.5), (135.0, 6.5)])
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 10.0, "symmetric": True})

    # Oblong through-slot on Ø12 end: centers x=13, 27, R2 (width 4)
    _sketch_on_frame(runner, [20.0, 3.5, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0])
    _draw_segments(runner, build_stadium_outline(7.0, 2.0))
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 24.0, "symmetric": True})
    return _finish_part(runner, "P05", save_path, warns)


def _build_p06_wedge_key(runner: Any, save_path: Path) -> dict[str, Any]:
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P06"]})

    # S08 rounded key: centers (0,0) and (-14,0), R2, thickness 4 symmetric in Z
    segs = [
        _arc_seg((0.0, 0.0), 2.0, (0.0, -2.0), (0.0, 2.0), True),
        _line_seg((0.0, 2.0), (-14.0, 2.0)),
        _arc_seg((-14.0, 0.0), 2.0, (-14.0, 2.0), (-14.0, -2.0), True),
        _line_seg((-14.0, -2.0), (0.0, -2.0)),
    ]
    runner.call("catia_create_sketch", {"plane": "xy"})
    _draw_segments(runner, segs)
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 4.0, "symmetric": True})

    # 1:100 top wedge slope (0.18 mm over 18 mm length)
    runner.call("catia_create_sketch", {"plane": "xz"})
    _draw_polygon(runner, [(-16.0, 2.0), (2.0, 1.82), (2.0, 3.0), (-16.0, 3.0)])
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 6.0, "symmetric": True})

    # Best-effort top/bottom 0.25x45 chamfers
    for near in ([-7.0, 2.0, -2.0], [-7.0, -2.0, -2.0]):
        if not _try_chamfer_circle(runner, near, 0.25, 45.0):
            warns.append(f"chamfer skipped near {near}")

    return _finish_part(runner, "P06", save_path, warns)


def _build_p07_gear(runner: Any, save_path: Path) -> dict[str, Any]:
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P07"]})

    # 1. Revolved blank Ø40 x 18 along +X (0..18)
    _draw_revolve_profile_and_axis(
        runner,
        [(0.0, 0.0), (18.0, 0.0), (18.0, 20.0), (0.0, 20.0)],
        plane="xy",
        axis_start=(-2.0, 0.0),
        axis_end=(20.0, 0.0),
    )
    runner.call("catia_shaft", {"angle": 360.0})

    # 2. Single S05 4-arc tooth space cut thru X=0..18 (frame n=+X -> normal=+X)
    _sketch_on_frame(runner, [0.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
    _draw_segments(runner, build_s05_tooth_space())
    runner.call("catia_close_sketch", {})
    tooth_cut = runner.call("catia_pocket", {"depth": 20.0, "direction": "normal", "auto_flip": True})
    tooth_data = tooth_cut.get("data") or {}
    seed_name = tooth_data.get("feature_name") or tooth_data.get("feature")

    # 3. Circular pattern x14 around X axis
    if seed_name:
        runner.call("catia_circ_pattern", {
            "feature_name": seed_name,
            "count": 14,
            "axis": "x",
            "angular_spacing": 360.0 / 14.0,
        })
    else:
        warns.append("circ_pattern skipped: no seed name")

    # 4. Ø12 center bore (frame n=+X -> normal=+X)
    _sketch_on_frame(runner, [0.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 6.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 20.0, "direction": "normal", "auto_flip": True})

    # 5. 4x1.8 keyway overlapping bore wall (v4 H02: y=5.5..7.8; frame n=+X -> reverse=-X)
    _sketch_on_frame(runner, [18.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
    runner.call("catia_sketch_rectangle", {"x1": -2.0, "y1": 5.5, "x2": 2.0, "y2": 7.8})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 20.0, "direction": "reverse", "auto_flip": True})

    return _finish_part(runner, "P07", save_path, warns)


def _build_p08_gland(runner: Any, save_path: Path) -> dict[str, Any]:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P08"]})
    # TXT D081 exact revolved cross-section along +X (x=7.264..31.264)
    _draw_revolve_profile_and_axis(
        runner,
        [
            (7.264, 6.5),
            (7.264, 9.0),
            (27.264, 9.0),
            (29.264, 11.0),
            (31.264, 11.0),
            (31.264, 9.0),
            (28.764, 6.5),
        ],
        plane="xy",
        axis_start=(0.0, 0.0),
        axis_end=(35.0, 0.0),
    )
    runner.call("catia_shaft", {"angle": 360.0})
    return _finish_part(runner, "P08", save_path, [])


def _build_p09_packing(runner: Any, save_path: Path) -> dict[str, Any]:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P09"]})
    # TXT D091 exact revolved cross-section along +X (x=0..32.232)
    _draw_revolve_profile_and_axis(
        runner,
        [
            (0.0, 6.0),
            (1.732, 9.0),
            (29.232, 9.0),
            (30.500, 8.5),
            (32.232, 6.0),
        ],
        plane="xy",
        axis_start=(-2.0, 0.0),
        axis_end=(35.0, 0.0),
    )
    runner.call("catia_shaft", {"angle": 360.0})
    return _finish_part(runner, "P09", save_path, [])


def _build_p10_gland_nut(runner: Any, save_path: Path) -> dict[str, Any]:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P10"]})
    runner.call("catia_create_sketch", {"plane": "xy"})
    _draw_polygon(runner, _hex_vertices(18.5))
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 24.0})

    # Stepped internal bore Ø24(0..18) -> Ø29(18..21) -> Ø13(21..24)
    _draw_revolve_profile_and_axis(
        runner,
        [
            (0.0, 0.0),
            (12.0, 0.0),
            (12.0, 18.0),
            (14.5, 18.0),
            (14.5, 21.0),
            (6.5, 21.0),
            (6.5, 24.0),
            (0.0, 24.0),
        ],
        origin=[0.0, 0.0, 0.0],
        u=[1.0, 0.0, 0.0],
        v=[0.0, 0.0, 1.0],
        axis_start=(0.0, -2.0),
        axis_end=(0.0, 26.0),
    )
    runner.call("catia_groove", {"angle": 360.0, "axis": "vertical"})

    # Both ends 45° outer chamfers via revolved triangles (D104)
    for z_end, sgn in ((0.0, 1.0), (24.0, -1.0)):
        _draw_revolve_profile_and_axis(
            runner,
            [
                (16.022, z_end),
                (21.758, z_end),
                (21.758, z_end + sgn * 5.736),
            ],
            origin=[0.0, 0.0, 0.0],
            u=[1.0, 0.0, 0.0],
            v=[0.0, 0.0, 1.0],
            axis_start=(0.0, -5.0),
            axis_end=(0.0, 30.0),
        )
        runner.call("catia_groove", {"angle": 360.0, "axis": "vertical"})

    return _finish_part(runner, "P10", save_path, [])


def _build_p11_bolt_m6(runner: Any, save_path: Path) -> dict[str, Any]:
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["P11"]})

    # Hex head along +X (0..4.15), R=5.6465
    _sketch_on_frame(runner, [0.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
    _draw_polygon(runner, _hex_vertices(5.6465))
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 4.15})

    # Shank Ø6 x 20 (x=4.15..24.15) with 0.3x45° tip chamfer
    _draw_revolve_profile_and_axis(
        runner,
        [
            (4.15, 0.0),
            (24.15, 0.0),
            (24.15, 2.7),
            (23.85, 3.0),
            (4.15, 3.0),
        ],
        plane="xy",
        axis_start=(-1.0, 0.0),
        axis_end=(26.0, 0.0),
    )
    runner.call("catia_shaft", {"angle": 360.0})

    # Head top 20° chamfer cone
    dx_t = 1.8 * math.tan(math.radians(20.0))
    _draw_revolve_profile_and_axis(
        runner,
        [(0.0, 4.89), (0.0, 6.2), (dx_t + 0.5, 6.2)],
        plane="xy",
        axis_start=(-1.0, 0.0),
        axis_end=(26.0, 0.0),
    )
    runner.call("catia_groove", {"angle": 360.0})

    return _finish_part(runner, "P11", save_path, warns)


BUILDERS = {
    "P01": _build_p01_body,
    "P02": _build_p02_cover,
    "P03": _build_p03_gasket,
    "P04": _build_p04_short_shaft,
    "P05": _build_p05_long_shaft,
    "P06": _build_p06_wedge_key,
    "P07": _build_p07_gear,
    "P08": _build_p08_gland,
    "P09": _build_p09_packing,
    "P10": _build_p10_gland_nut,
    "P11": _build_p11_bolt_m6,
}


# ---------------------------------------------------------------------------
# Colorize, stroke check, report helpers
# ---------------------------------------------------------------------------

def _close_all_safe(app: Any, docs_before: int, root_doc: Any = None) -> None:
    if root_doc is not None:
        try:
            root_doc.Close()
        except Exception:  # noqa: BLE001
            pass
    for pass_ext in (".catproduct", ".catpart"):
        for _ in range(128):
            try:
                cnt = int(app.Documents.Count)
            except Exception:  # noqa: BLE001
                return
            if cnt <= docs_before:
                break
            closed = False
            for idx in range(cnt, 0, -1):
                try:
                    d = app.Documents.Item(idx)
                    if str(getattr(d, "Name", "") or "").lower().endswith(pass_ext):
                        d.Close()
                        closed = True
                        break
                except Exception:  # noqa: BLE001
                    continue
            if not closed:
                break


def _colorize_pump(srv: Any, product: Any, inst_names: dict[str, str]) -> None:
    from catia_mcp.colours import APPLY

    doc = srv.connection.active_document
    sel = doc.Selection
    children = product.Products
    for idx in range(1, int(children.Count) + 1):
        ch = children.Item(idx)
        name = str(getattr(ch, "Name", "") or "")
        rgb = None
        if name == inst_names.get("I006"):
            rgb = (217, 166, 33)  # Driven gear in brass
        else:
            for pid, slug in PART_SLUGS.items():
                if slug in name:
                    rgb = PART_COLORS_RGB[pid]
                    break
        if rgb is None:
            continue
        try:
            sel.Clear()
            sel.Add(ch)
            sel.VisProperties.SetRealColor(rgb[0], rgb[1], rgb[2], APPLY)
        except Exception:  # noqa: BLE001
            pass
    try:
        sel.Clear()
    except Exception:  # noqa: BLE001
        pass


def _call_router(router: dict[str, Any], name: str, args: dict[str, Any]) -> dict[str, Any]:
    res = router[name].execute(name, args)
    return json.loads(res) if isinstance(res, str) else res


def _run_l4_gland_compression_check(srv: Any, body_path: Path, gland_path: Path, work_dir: Path) -> dict[str, Any]:
    """Build a minimal 2-part constrained subassembly (Body + Gland) and run v1.15.0 L4 loop."""
    router = srv._tool_router
    app = srv.connection.app
    docs_before = int(app.Documents.Count)
    l4_path = work_dir / "GP6_L4_Gland_Stroke.CATProduct"
    asm_doc = None
    try:
        _call_router(router, "catia_new_product", {})
        asm_doc = srv.connection.active_document
        asm_doc.Product.PartNumber = "GP6_L4_Gland_Stroke"
        r1 = _call_router(router, "catia_add_component", {"file_path": str(body_path), "count": 1})
        r2 = _call_router(router, "catia_add_component", {"file_path": str(gland_path), "count": 1})
        body_inst = r1["data"]["component"]
        gland_inst = r2["data"]["component"]

        _call_router(router, "catia_set_component_transform", {
            "component_name": gland_inst,
            "rotation_rows": _orthonormalize_cols((0, 0, -1), (0, 1, 0), (1, 0, 0)),
            "translation": [0.0, 0.0, -83.236],
        })
        _call_router(router, "catia_add_assembly_constraint", {
            "type": "fix",
            "element1": {"component": body_inst, "kind": "component"},
            "name": "Fix_Body",
        })
        for pl in ("yz", "zx"):
            _call_router(router, "catia_add_assembly_constraint", {
                "type": "coincidence",
                "element1": {"component": body_inst, "kind": "datum", "plane": pl},
                "element2": {"component": gland_inst, "kind": "datum", "plane": pl},
                "name": f"Coinc_{pl}",
            })
        off_res = _call_router(router, "catia_add_assembly_constraint", {
            "type": "offset",
            "element1": {"component": body_inst, "kind": "datum", "plane": "xy"},
            "element2": {"component": gland_inst, "kind": "datum", "plane": "xy"},
            "value": -83.236,
            "name": "Gland_Axial_Offset",
        })
        if not off_res.get("ok"):
            return {"ok": False, "error": f"Failed to create offset constraint: {off_res}"}

        _call_router(router, "catia_save_document", {"file_path": str(l4_path), "overwrite": True})
        _close_all_safe(app, docs_before, asm_doc)
        asm_doc = None
        srv.connection.documents.Open(str(l4_path))

        insp = _call_router(router, "catia_inspect_editable_parameters", {"editable_only": True})
        offs = [c for c in insp["data"]["constraints"] if c.get("type_code") == 1]
        if not offs:
            return {"ok": False, "error": f"No editable offset constraint found: {insp['data']}"}
        cst_name = offs[0]["name"]
        init_val = float(offs[0]["value"])

        # Adjust gland axial compression stroke +2.0 mm inward (-83.236 -> -81.236) and back to -85.236
        # Keep sign matching CATIA's readback sign.
        sgn = -1.0 if init_val < 0 else 1.0
        target_in = round(init_val - sgn * 2.0, 3)
        target_out = round(init_val + sgn * 2.0, 3)
        e1 = _call_router(router, "catia_l4_edit_parameter", {
            "target_kind": "assembly_constraint",
            "name": cst_name,
            "value": target_in,
            "expected_before": init_val,
            "before_tol": 0.05,
            "verify_reload": True,
        })
        e2 = _call_router(router, "catia_l4_edit_parameter", {
            "target_kind": "assembly_constraint",
            "name": cst_name,
            "value": target_out,
            "expected_before": target_in,
            "before_tol": 0.05,
            "verify_reload": True,
        })
        dof = _call_router(router, "catia_probe_assembly_dofs", {
            "component_name": gland_inst,
            "suppress_constraint": cst_name,
        })
        return {
            "ok": bool(e1["ok"] and e2["ok"] and dof["ok"]),
            "constraint": cst_name,
            "initial_mm": init_val,
            "stroke_in_mm": e1["data"].get("readback_after"),
            "stroke_out_mm": e2["data"].get("readback_after"),
            "free_dofs_when_suppressed": dof["data"].get("free_dofs"),
            "dof_reset_err_mm": dof["data"].get("reset_max_err_mm"),
        }
    finally:
        _close_all_safe(app, docs_before, asm_doc)


def _write_markdown_report(path: Path, summary: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 《简易单级齿轮泵 v6》CATIA V5-6R2020 (B30 SP0) 全原生重建与行程审计报告",
        "",
        f"- 生成日期：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 唯一零件数：**11**（`P01`–`P11`） · 装配实例数：**18**（`I001`–`I018`，v4 功能位姿）",
        f"- 总体积：**`{summary['assembly_volume_mm3']:.2f} mm³`** · 审计判定：**`{summary['audit_verdict']}`**",
        f"- BVH 窄相：真干涉 **`{summary['true_interferences']}`** · 名义配合 **`{summary['nominal_fits']}`** · 消除假阳性 **`{summary['aabb_fp_eliminated']}`**",
        f"- 结束状态：`CATIA_OPEN_DOCS == {summary['docs_after']}`",
        "",
        "## 一、逐件构建结果",
        "",
        "| 编号 | 零件号 | 体积 (mm³) | 表面积 (mm²) | 备注 / 告警 |",
        "| --- | --- | ---: | ---: | --- |",
    ]
    for p in summary["parts"]:
        note = "; ".join(p.get("warnings") or []) or "OK"
        lines.append(f"| {p['pid']} | `{p['part_number']}` | {p['volume_mm3']:.2f} | {p['area_mm2']:.2f} | {note} |")

    if summary.get("mesh_rotation_stations"):
        lines.extend([
            "",
            "## 二、齿轮副 1:1 啮合旋转行程复核",
            "",
            "| 驱动角 `Δθ` (°) | 从动角 (°) | 真干涉 | 名义配合 | 审计判定 |",
            "| ---: | ---: | ---: | ---: | --- |",
        ])
        for st in summary["mesh_rotation_stations"]:
            lines.append(
                f"| {st['drive_deg']:+.1f} | {st['driven_deg']:+.1f} | {st['true_interferences']} "
                f"| {st['nominal_fits']} | `{st['verdict']}` |"
            )

    if summary.get("l4_gland_stroke"):
        g = summary["l4_gland_stroke"]
        lines.extend([
            "",
            "## 三、轴封填料压盖 `v1.15.0` L4 轴向行程与 6-DOF 闭环",
            "",
            f"- 约束名：`{g.get('constraint')}` · 初始值：`{g.get('initial_mm')}` mm",
            f"- 重载改参行程：`{g.get('initial_mm')}` → **`{g.get('stroke_in_mm')}`** → **`{g.get('stroke_out_mm')}`** mm",
            f"- 抑制约束自由度：`{g.get('free_dofs_when_suppressed')}` · 复位误差：**`{g.get('dof_reset_err_mm')} mm`**",
        ])

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_showcase(
    *,
    report_path: Path | None = None,
    bom_csv_path: Path | None = None,
    json_path: Path | None = None,
    save_dir: Path | None = None,
    reuse_parts: bool = False,
    colorize: bool = True,
    screenshot_path: Path | None = None,
    stroke_check: bool = False,
    keep_open: bool = False,
) -> int:
    if str(REPO_ROOT / "benchmarks") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "benchmarks"))
    import run_benchmark as rb
    from catia_mcp.server import CATIAMCPServer

    t0 = time.perf_counter()
    own_tmp = save_dir is None
    work_dir = Path(save_dir).resolve() if save_dir else Path(tempfile.mkdtemp(prefix="catia_gearpump_v6_"))
    work_dir.mkdir(parents=True, exist_ok=True)

    srv = CATIAMCPServer(profile="full")
    srv.connection.ensure_connected()
    docs_before = rb._doc_count(srv)
    runner = rb.CountingRunner(srv)
    asm_doc = None
    part_paths: dict[str, Path] = {}
    part_results: list[dict[str, Any]] = []
    try:
        for pid in ("P01", "P02", "P03", "P04", "P05", "P06", "P07", "P08", "P09", "P10", "P11"):
            pp = work_dir / f"{PART_SLUGS[pid]}.CATPart"
            part_paths[pid] = pp
            if reuse_parts and pp.is_file():
                srv.connection.documents.Open(str(pp))
                m = runner.call("catia_get_inertia", {})["data"]
                runner.call("catia_close_document", {"save": False})
                part_results.append({
                    "pid": pid,
                    "part_number": PART_SLUGS[pid],
                    "volume_mm3": float(m.get("volume_mm3", 0.0)),
                    "area_mm2": float(m.get("area_mm2", 0.0)),
                    "cog_mm": m.get("center_of_gravity_mm"),
                    "warnings": ["reused"],
                })
            else:
                part_results.append(BUILDERS[pid](runner, pp))

        # Assemble 18 functional instances
        runner.call("catia_new_product", {})
        asm_doc = srv.connection.active_document
        asm_doc.Product.PartNumber = "GP6_GearPump_18inst"

        instances = assembly_instances_v4()
        inst_names: dict[str, str] = {}
        # Group adds by pid for speed
        grouped: dict[str, list[dict[str, Any]]] = {}
        for inst in instances:
            grouped.setdefault(inst["pid"], []).append(inst)
        for pid, items in grouped.items():
            res = runner.call("catia_add_component", {"file_path": str(part_paths[pid]), "count": len(items)})["data"]
            if "instances" in res and isinstance(res["instances"], list):
                names = [str(x["name"] if isinstance(x, dict) else x) for x in res["instances"]]
            else:
                names = [str(res["component"])]
            for inst, nm in zip(items, names):
                inst_names[inst["id"]] = nm
                runner.call("catia_set_component_transform", {
                    "component_name": nm,
                    "rotation_rows": inst["rot"],
                    "translation": list(inst["pos"]),
                })

        asm_path = work_dir / "GP6_GearPump_18inst.CATProduct"
        runner.call("catia_save_document", {"file_path": str(asm_path), "overwrite": True})

        # Audit BEFORE colorizing
        audit_res = runner.call("catia_assembly_audit", {
            "interference_tol_mm": 0.05,
            "verify_overlaps": True,
        })
        ad = audit_res.get("data", {})
        cs = ad.get("clearance_summary") or {}
        inert = runner.call("catia_get_inertia", {})["data"]

        audit_stats = {
            "verdict": ad.get("verdict"),
            "true_interferences": int(cs.get("true_interferences", 0)),
            "nominal_fits": int(cs.get("nominal_fits", 0)),
            "aabb_fp_eliminated": int(cs.get("aabb_false_positives_eliminated", 0)),
        }
        print(f"[AUDIT] V={inert.get('volume_mm3', 0):.2f} mm3 | {audit_stats}")

        mesh_stations: list[dict[str, Any]] = []
        l4_gland: dict[str, Any] | None = None
        if stroke_check:
            drive_ids = ("I005", "I018", "I007")
            driven_ids = ("I006", "I004", "I008")
            inst_by_id = {x["id"]: x for x in instances}
            pivot_a = (0.0, 0.0)
            pivot_b = (0.0, 35.0)
            for deg in (0.0, 9.0, 18.0):
                for group, pvt, ang in ((drive_ids, pivot_a, deg), (driven_ids, pivot_b, -deg)):
                    rz = _rot_z(ang)
                    for iid in group:
                        item = inst_by_id[iid]
                        px, py, pz = item["pos"]
                        rel = (px - pvt[0], py - pvt[1], pz)
                        rel_r = _mat_vec(rz, rel)
                        new_pos = [pvt[0] + rel_r[0], pvt[1] + rel_r[1], rel_r[2]]
                        new_rot = _matmul3(rz, item["rot"])
                        runner.call("catia_set_component_transform", {
                            "component_name": inst_names[iid],
                            "rotation_rows": new_rot,
                            "translation": new_pos,
                        })
                st_a = runner.call("catia_assembly_audit", {
                    "interference_tol_mm": 0.05,
                    "verify_overlaps": True,
                })["data"]
                st_cs = st_a.get("clearance_summary") or {}
                rec = {
                    "drive_deg": deg,
                    "driven_deg": -deg,
                    "true_interferences": int(st_cs.get("true_interferences", 0)),
                    "nominal_fits": int(st_cs.get("nominal_fits", 0)),
                    "verdict": st_a.get("verdict"),
                }
                mesh_stations.append(rec)
                print(f"[STROKE] {rec}")

            # Reset gear pair back to 0° before screenshot
            for iid in drive_ids + driven_ids:
                item = inst_by_id[iid]
                runner.call("catia_set_component_transform", {
                    "component_name": inst_names[iid],
                    "rotation_rows": item["rot"],
                    "translation": list(item["pos"]),
                })

        if colorize:
            _colorize_pump(srv, asm_doc.Product, inst_names)

        if screenshot_path is not None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            win = srv.connection.app.ActiveWindow
            try:
                win.Layout = 1  # catWindowGeomOnly (tree-free)
            except Exception:  # noqa: BLE001
                pass
            viewer = win.ActiveViewer
            viewer.RenderingMode = 1
            vp = viewer.Viewpoint3D
            vp.PutSightDirection([1.0, -1.0, -0.7])
            vp.PutUpDirection([0.0, 0.0, 1.0])
            viewer.Reframe()
            viewer.CaptureToFile(4, str(screenshot_path.resolve()))
            print(f"[SHOT] saved {screenshot_path}")

        if not keep_open:
            _close_all_safe(srv.connection.app, docs_before, asm_doc)
            asm_doc = None

        if stroke_check:
            l4_gland = _run_l4_gland_compression_check(srv, part_paths["P01"], part_paths["P08"], work_dir)
            print(f"[L4_GLAND] {l4_gland}")

        docs_after = rb._doc_count(srv)
        summary = {
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "parts": part_results,
            "instance_count": len(instances),
            "assembly_volume_mm3": float(inert.get("volume_mm3", 0.0)),
            "assembly_area_mm2": float(inert.get("area_mm2", 0.0)),
            "assembly_cog_mm": inert.get("center_of_gravity_mm"),
            "audit_verdict": audit_stats["verdict"],
            "true_interferences": audit_stats["true_interferences"],
            "nominal_fits": audit_stats["nominal_fits"],
            "aabb_fp_eliminated": audit_stats["aabb_fp_eliminated"],
            "mesh_rotation_stations": mesh_stations,
            "l4_gland_stroke": l4_gland,
            "docs_before": docs_before,
            "docs_after": docs_after,
        }
        if report_path is not None:
            _write_markdown_report(report_path, summary)
        if json_path is not None:
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        if bom_csv_path is not None:
            bom_csv_path.parent.mkdir(parents=True, exist_ok=True)
            with bom_csv_path.open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["pid", "part_number", "qty", "volume_mm3"])
                for p in part_results:
                    w.writerow([p["pid"], p["part_number"], len(grouped.get(p["pid"], [])), f"{p['volume_mm3']:.2f}"])
        print(f"CATIA_OPEN_DOCS={docs_after} ELAPSED={summary['elapsed_s']}s")
        return 0 if docs_after == docs_before else 1
    finally:
        if not keep_open:
            _close_all_safe(srv.connection.app, docs_before, asm_doc)
        if own_tmp:
            shutil.rmtree(work_dir, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Single-Stage Gear Pump v6 (11 parts / 18 inst) CATIA showcase")
    ap.add_argument("--info", action="store_true", help="Print offline spec summary and contour closure check")
    ap.add_argument("--save-dir", type=Path, default=None)
    ap.add_argument("--reuse-parts", action="store_true")
    ap.add_argument("--colorize", action="store_true")
    ap.add_argument("--stroke-check", action="store_true")
    ap.add_argument("--screenshot", type=Path, default=None)
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--bom-csv", type=Path, default=None)
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--keep-open", action="store_true")
    args = ap.parse_args()

    if args.info:
        s01 = build_s01_body_outline()
        s11 = build_s11_foot_outline()
        s02 = build_s02_gear_cavity()
        s05 = build_s05_tooth_space()
        insts = assembly_instances_v4()
        info = {
            "unique_parts": len(PART_SLUGS),
            "instances": len(insts),
            "s01_segments": len(s01),
            "s01_closure_err_mm": contour_closure_error(s01),
            "s01_radial_err_mm": contour_radial_error(s01),
            "s11_segments": len(s11),
            "s11_closure_err_mm": contour_closure_error(s11),
            "s02_closure_err_mm": contour_closure_error(s02),
            "s05_closure_err_mm": contour_closure_error(s05),
            "min_det": min(_mat_det(x["rot"]) for x in insts),
            "max_det": max(_mat_det(x["rot"]) for x in insts),
            "ref_asm_bbox_span_mm": REF_ASM_BBOX_SPAN_MM,
        }
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0

    return run_showcase(
        report_path=args.report,
        bom_csv_path=args.bom_csv,
        json_path=args.json,
        save_dir=args.save_dir,
        reuse_parts=args.reuse_parts,
        colorize=args.colorize,
        screenshot_path=args.screenshot,
        stroke_check=args.stroke_check,
        keep_open=args.keep_open,
    )


if __name__ == "__main__":
    raise SystemExit(main())
