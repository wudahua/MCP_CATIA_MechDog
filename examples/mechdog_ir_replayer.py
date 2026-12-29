# -*- coding: utf-8 -*-
"""Reusable Feature Graph IR -> CATIA MCP replayer for MechDog (Appendix R v1.5).

Parses ``<<<APPENDIX_R_JSON_BEGIN>>> ... <<<APPENDIX_R_JSON_END>>>`` from
``小小机器狗_跨软件三维建模自然语言说明_v1.5.txt`` (schema ``mechdog-txt-exact-ir/1.0``),
projects every SolidWorks sketch frame into CATIA's canonical ``xy`` / ``yz`` /
``zx`` datum bases with exact handedness tracking, and replays all 21 parts
(``P01``–``P21``) plus the nested ``A01`` (``HC-SR04``, 14 inst) + ``A02``
(``AssemX``, 63 part inst + 1 ``A01`` = 77 leaf inst) assembly.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_SPEC_PATH = Path(
    os.environ.get("MECHDOG_SPEC_PATH")
    or (Path(__file__).resolve().parent / "specs" / "小小机器狗_跨软件三维建模自然语言说明_v1.5.txt")
)

# Authoritative OutSolid ground truth from D001-D021 of v1.5 (mm, mm^2, mm^3).
PART_GROUND_TRUTH: dict[str, dict[str, Any]] = {
    "P01": {"volume_mm3": 51.84978, "area_mm2": 128.14065, "rho": 1000.0},
    "P02": {"volume_mm3": 93.01222, "area_mm2": 236.70026, "rho": 1000.0},
    "P03": {"volume_mm3": 16058.6238, "area_mm2": 10165.7423, "rho": 1000.0},
    "P04": {"volume_mm3": 8451.69697, "area_mm2": 5938.62465, "rho": 1020.0},
    "P05": {"volume_mm3": 308.71948, "area_mm2": 612.36319, "rho": 1020.0},
    "P06": {"volume_mm3": 10.59351, "area_mm2": 31.67841, "rho": 1000.0},
    "P07": {"volume_mm3": 2309.74371, "area_mm2": 995.34964, "rho": 1000.0},
    "P08": {"volume_mm3": 23025.8585, "area_mm2": 23896.8985, "rho": 1020.0},
    "P09": {"volume_mm3": 86.15232, "area_mm2": 124.26961, "rho": 1000.0},
    "P10": {"volume_mm3": 278.43941, "area_mm2": 569.043, "rho": 1000.0},
    "P11": {"volume_mm3": 81797.7655, "area_mm2": 62912.4156, "rho": 1020.0},
    "P12": {"volume_mm3": 34680.2059, "area_mm2": 16542.5002, "rho": 1020.0},
    "P13": {"volume_mm3": 7571.66438, "area_mm2": 6560.49729, "rho": 1020.0},
    "P14": {"volume_mm3": 4041.53231, "area_mm2": 3177.0206, "rho": 1020.0},
    "P15": {"volume_mm3": 469.51673, "area_mm2": 800.89694, "rho": 1020.0},
    "P16": {"volume_mm3": 8431.20546, "area_mm2": 5173.7908, "rho": 1020.0},
    "P17": {"volume_mm3": 1602.25238, "area_mm2": 2083.48628, "rho": 1000.0},
    "P18": {"volume_mm3": 6106.74389, "area_mm2": 2404.69463, "rho": 1000.0},
    "P19": {"volume_mm3": 193.20313, "area_mm2": 394.98781, "rho": 1120.0},
    "P20": {"volume_mm3": 6072.29786, "area_mm2": 4678.80055, "rho": 1000.0},
    "P21": {"volume_mm3": 6198.77442, "area_mm2": 4906.62182, "rho": 1000.0},
}

ASSEMBLY_GROUND_TRUTH: dict[str, Any] = {
    "total_volume_mm3": 589637.217,
    "total_area_mm2": 394886.432,
    "cog_mm": (-8.3702, -27.8193, 43.9873),
    "leaf_count": 77,
    "unique_parts": 21,
}

# Canonical CATIA datum plane bases (H, V, N).
CATIA_PLANES: dict[str, tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = {
    "xy": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    "yz": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
    "zx": ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
}

# Optional ASCII-safe part numbers & filenames for CATIA V5 compatibility.
PART_SLUGS: dict[str, str] = {
    "P01": "MD_P01_Pin14SMT",
    "P02": "MD_P02_Pin3_90deg",
    "P03": "MD_P03_AltServoHolder",
    "P04": "MD_P04_LowerLeg",
    "P05": "MD_P05_Foot",
    "P06": "MD_P06_Cpu1SMT",
    "P07": "MD_P07_Transducer",
    "P08": "MD_P08_BodyHolder",
    "P09": "MD_P09_Crystal",
    "P10": "MD_P10_ServoHorn",
    "P11": "MD_P11_TopCover",
    "P12": "MD_P12_ShoulderHolder",
    "P13": "MD_P13_ShoulderLink",
    "P14": "MD_P14_MidLegServo0",
    "P15": "MD_P15_MidLegServo1",
    "P16": "MD_P16_MidLeg",
    "P17": "MD_P17_PCB",
    "P18": "MD_P18_ServoBody",
    "P19": "MD_P19_SG90Horn",
    "P20": "MD_P20_SensorHolder",
    "P21": "MD_P21_ServoHolder",
}


def _dot(a: tuple[float, float, float] | list[float], b: tuple[float, float, float] | list[float]) -> float:
    return float(a[0]) * float(b[0]) + float(a[1]) * float(b[1]) + float(a[2]) * float(b[2])


def _cross(a: tuple[float, float, float] | list[float], b: tuple[float, float, float] | list[float]) -> tuple[float, float, float]:
    return (
        float(a[1]) * float(b[2]) - float(a[2]) * float(b[1]),
        float(a[2]) * float(b[0]) - float(a[0]) * float(b[2]),
        float(a[0]) * float(b[1]) - float(a[1]) * float(b[0]),
    )


def _norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
    ln = math.sqrt(_dot(v, v))
    if ln <= 1e-12:
        raise ValueError(f"Zero-length vector: {v!r}")
    return (v[0] / ln, v[1] / ln, v[2] / ln)


@dataclass(frozen=True)
class SketchFrame:
    plane: str
    offset_mm: float
    origin_mm: tuple[float, float, float]
    xdir: tuple[float, float, float]
    ydir: tuple[float, float, float]
    normal_sw: tuple[float, float, float]
    h_catia: tuple[float, float, float]
    v_catia: tuple[float, float, float]
    n_catia: tuple[float, float, float]
    same_normal: bool

    def to_world_mm(self, u_m: float, v_m: float) -> tuple[float, float, float]:
        u = float(u_m) * 1000.0
        v = float(v_m) * 1000.0
        return (
            self.origin_mm[0] + u * self.xdir[0] + v * self.ydir[0],
            self.origin_mm[1] + u * self.xdir[1] + v * self.ydir[1],
            self.origin_mm[2] + u * self.xdir[2] + v * self.ydir[2],
        )

    def map_pt(self, u_m: float, v_m: float) -> tuple[float, float]:
        wx, wy, wz = self.to_world_mm(u_m, v_m)
        return (round(_dot((wx, wy, wz), self.h_catia), 5), round(_dot((wx, wy, wz), self.v_catia), 5))

    def map_world_pt(self, p_mm: tuple[float, float, float]) -> tuple[float, float]:
        return (round(_dot(p_mm, self.h_catia), 5), round(_dot(p_mm, self.v_catia), 5))

    def map_dir(self, ir_dir: int) -> str:
        ccw = int(ir_dir) >= 0
        if not self.same_normal:
            ccw = not ccw
        return "ccw" if ccw else "cw"

    def extrude_direction(self, ir_reversed: bool) -> str:
        flip = bool(ir_reversed) ^ (not self.same_normal)
        return "reverse" if flip else "normal"


def project_sketch_frame(frame: dict[str, Any]) -> SketchFrame:
    """Project an Appendix R sketch frame (meters) into a CATIA datum plane (mm)."""
    o = frame["origin"]
    origin_mm = (float(o[0]) * 1000.0, float(o[1]) * 1000.0, float(o[2]) * 1000.0)
    xdir = _norm(tuple(float(v) for v in frame["xdir"]))
    ydir = _norm(tuple(float(v) for v in frame["ydir"]))
    normal_sw = _norm(_cross(xdir, ydir))

    best_plane = "xy"
    best_abs = -1.0
    best_dot = 1.0
    for pname, (_h, _v, n_cat) in CATIA_PLANES.items():
        d = _dot(normal_sw, n_cat)
        if abs(d) > best_abs:
            best_abs = abs(d)
            best_dot = d
            best_plane = pname
    h_cat, v_cat, n_cat = CATIA_PLANES[best_plane]
    offset_mm = round(_dot(origin_mm, n_cat), 5)
    return SketchFrame(
        plane=best_plane,
        offset_mm=offset_mm,
        origin_mm=origin_mm,
        xdir=xdir,
        ydir=ydir,
        normal_sw=normal_sw,
        h_catia=h_cat,
        v_catia=v_cat,
        n_catia=n_cat,
        same_normal=best_dot >= 0.0,
    )


def parse_mechdog_spec(spec_path: Path | str = DEFAULT_SPEC_PATH) -> dict[str, Any]:
    """Load the machine-readable Appendix R JSON from the v1.5 MechDog spec."""
    text = Path(spec_path).read_text(encoding="utf-8")
    match = re.search(
        r"<<<APPENDIX_R_JSON_BEGIN>>>\s*(.*?)\s*<<<APPENDIX_R_JSON_END>>>",
        text,
        re.S,
    )
    if not match:
        raise ValueError(f"Appendix R JSON block not found in {spec_path}")
    return json.loads(match.group(1))


def source_to_pid_map(spec_data: dict[str, Any]) -> dict[str, str]:
    """Map ``<output_basename>`` and ``<source_name>`` stems to ``P01``..``P21``."""
    out: dict[str, str] = {}
    for pt in spec_data["parts"]:
        pid = pt["pid"]
        for key in (pt.get("output_basename"), pt.get("source_name")):
            if key:
                out[str(key)] = pid
                out[Path(str(key)).stem] = pid
    return out


def _arc_sweep_rad(x1: float, y1: float, x2: float, y2: float, cx: float, cy: float, direction: str) -> float:
    a1 = math.atan2(y1 - cy, x1 - cx)
    a2 = math.atan2(y2 - cy, x2 - cx)
    if direction == "ccw":
        sw = (a2 - a1) % (2.0 * math.pi)
    else:
        sw = (a1 - a2) % (2.0 * math.pi)
    return sw


def _split_arc_if_needed(
    p1: tuple[float, float],
    p2: tuple[float, float],
    center: tuple[float, float],
    direction: str,
) -> list[dict[str, Any]]:
    cx, cy = center
    r = 0.5 * (math.hypot(p1[0] - cx, p1[1] - cy) + math.hypot(p2[0] - cx, p2[1] - cy))
    sw = _arc_sweep_rad(p1[0], p1[1], p2[0], p2[1], cx, cy, direction)
    if sw <= 1e-6 or math.hypot(p1[0] - p2[0], p1[1] - p2[1]) <= 1e-5:
        return []
    if sw < math.radians(175.0):
        return [{"type": "arc", "center": [cx, cy], "p1": [p1[0], p1[1]], "p2": [p2[0], p2[1]], "direction": direction}]
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    mid_a = a1 + (0.5 * sw if direction == "ccw" else -0.5 * sw)
    pm = (round(cx + r * math.cos(mid_a), 5), round(cy + r * math.sin(mid_a), 5))
    return [
        {"type": "arc", "center": [cx, cy], "p1": [p1[0], p1[1]], "p2": [pm[0], pm[1]], "direction": direction},
        {"type": "arc", "center": [cx, cy], "p1": [pm[0], pm[1]], "p2": [p2[0], p2[1]], "direction": direction},
    ]


def _dist2(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _entity_endpoints_mm(ent: dict[str, Any], sf: SketchFrame) -> tuple[tuple[float, float], tuple[float, float]] | None:
    if ent.get("kind") in ("line", "arc"):
        return sf.map_pt(ent["x1"], ent["y1"]), sf.map_pt(ent["x2"], ent["y2"])
    return None


def _entity_bbox_center_world(ent: dict[str, Any], sf: SketchFrame) -> tuple[float, float, float]:
    k = ent.get("kind")
    if k == "circle":
        return sf.to_world_mm(ent["cx"], ent["cy"])
    if k == "rectangle":
        return sf.to_world_mm(ent["cx"], ent["cy"])
    if k == "line":
        return sf.to_world_mm(0.5 * (ent["x1"] + ent["x2"]), 0.5 * (ent["y1"] + ent["y2"]))
    if k == "arc":
        return sf.to_world_mm(0.5 * (ent["x1"] + ent["x2"]), 0.5 * (ent["y1"] + ent["y2"]))
    return sf.origin_mm


def partition_loops(
    entities: list[dict[str, Any]],
    sf: SketchFrame,
    *,
    tol_mm: float = 0.03,
) -> list[list[dict[str, Any]]]:
    """Group non-construction profile entities into connected loops/primitives."""
    loops: list[list[dict[str, Any]]] = []
    segs: list[dict[str, Any]] = []
    for ent in entities:
        if ent.get("construction"):
            continue
        k = ent.get("kind")
        if k in ("circle", "rectangle"):
            loops.append([ent])
        elif k in ("line", "arc"):
            p1, p2 = _entity_endpoints_mm(ent, sf)  # type: ignore[misc]
            if _dist2(p1, p2) > 1e-4:
                segs.append(ent)

    used = [False] * len(segs)
    ends = [_entity_endpoints_mm(e, sf) for e in segs]
    for i in range(len(segs)):
        if used[i]:
            continue
        comp: list[int] = [i]
        used[i] = True
        stack = [i]
        while stack:
            cur = stack.pop()
            cp1, cp2 = ends[cur]  # type: ignore[misc]
            for j in range(len(segs)):
                if used[j]:
                    continue
                jp1, jp2 = ends[j]  # type: ignore[misc]
                if (
                    _dist2(cp1, jp1) <= tol_mm
                    or _dist2(cp1, jp2) <= tol_mm
                    or _dist2(cp2, jp1) <= tol_mm
                    or _dist2(cp2, jp2) <= tol_mm
                ):
                    used[j] = True
                    comp.append(j)
                    stack.append(j)
        loops.append([segs[k] for k in comp])
    return loops


def _chain_segments_to_runs(
    segs: list[dict[str, Any]],
    sf: SketchFrame,
    *,
    tol_mm: float = 0.08,
) -> list[list[dict[str, Any]]]:
    """Order connected line/arc entities into sequential CATIA sketch_profile runs."""
    items: list[dict[str, Any]] = []
    for e in segs:
        p1 = sf.map_pt(e["x1"], e["y1"])
        p2 = sf.map_pt(e["x2"], e["y2"])
        if _dist2(p1, p2) <= 1e-4:
            continue
        if e["kind"] == "line":
            items.append({"kind": "line", "p1": p1, "p2": p2})
        elif e["kind"] == "arc":
            c = sf.map_pt(e["cx"], e["cy"])
            d = sf.map_dir(e.get("dir", 1))
            items.append({"kind": "arc", "p1": p1, "p2": p2, "center": c, "direction": d})

    remaining = list(items)
    runs: list[list[dict[str, Any]]] = []
    while remaining:
        first = remaining.pop(0)
        run = [first]
        extended = True
        while extended and remaining:
            extended = False
            tail = run[-1]["p2"]
            best_idx = -1
            best_rev = False
            best_d = tol_mm
            for idx, cand in enumerate(remaining):
                d1 = _dist2(tail, cand["p1"])
                d2 = _dist2(tail, cand["p2"])
                if d1 < best_d:
                    best_d, best_idx, best_rev = d1, idx, False
                if d2 < best_d:
                    best_d, best_idx, best_rev = d2, idx, True
            if best_idx >= 0:
                nxt = remaining.pop(best_idx)
                if best_rev:
                    nxt = dict(nxt)
                    nxt["p1"], nxt["p2"] = nxt["p2"], nxt["p1"]
                    if nxt["kind"] == "arc":
                        nxt["direction"] = "cw" if nxt["direction"] == "ccw" else "ccw"
                run.append(nxt)
                extended = True
        # Convert run items into catia_sketch_profile segments (splitting >= 175 deg arcs).
        prof_segs: list[dict[str, Any]] = []
        for seg in run:
            if seg["kind"] == "line":
                prof_segs.append({"type": "line", "p1": list(seg["p1"]), "p2": list(seg["p2"])})
            else:
                prof_segs.extend(_split_arc_if_needed(seg["p1"], seg["p2"], seg["center"], seg["direction"]))
        if prof_segs:
            runs.append(prof_segs)
    return runs


def _sample_closed_profile_points(segs: list[dict[str, Any]], sf: SketchFrame, *, arc_steps: int = 10) -> list[list[float]]:
    """Sample a closed 2D line/arc profile into ordered polygon points for solid loft."""
    runs = _chain_segments_to_runs(segs, sf, tol_mm=0.2)
    pts: list[list[float]] = []
    if not runs:
        return pts
    for seg in runs[0]:
        if seg["type"] == "line":
            p = seg["p1"]
            if not pts or _dist2((pts[-1][0], pts[-1][1]), (p[0], p[1])) > 1e-4:
                pts.append([round(p[0], 5), round(p[1], 5)])
        elif seg["type"] == "arc":
            cx, cy = seg["center"]
            x1, y1 = seg["p1"]
            x2, y2 = seg["p2"]
            d = seg["direction"]
            r = 0.5 * (math.hypot(x1 - cx, y1 - cy) + math.hypot(x2 - cx, y2 - cy))
            a1 = math.atan2(y1 - cy, x1 - cx)
            sw = _arc_sweep_rad(x1, y1, x2, y2, cx, cy, d)
            for k in range(arc_steps):
                t = k / float(arc_steps)
                ang = a1 + (t * sw if d == "ccw" else -t * sw)
                px = round(cx + r * math.cos(ang), 5)
                py = round(cy + r * math.sin(ang), 5)
                if not pts or _dist2((pts[-1][0], pts[-1][1]), (px, py)) > 1e-4:
                    pts.append([px, py])
    return pts


def _shift_profile(profile: list[dict[str, Any]], du_m: float, dv_m: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in profile:
        ne = dict(e)
        for kx in ("x1", "x2", "cx"):
            if kx in ne:
                ne[kx] = float(ne[kx]) + du_m
        for ky in ("y1", "y2", "cy"):
            if ky in ne:
                ne[ky] = float(ne[ky]) + dv_m
        out.append(ne)
    return out


def _select_regions(
    profile: list[dict[str, Any]],
    sf: SketchFrame,
    extrude_node: dict[str, Any],
    *,
    part_pid: str = "",
) -> list[dict[str, Any]]:
    """Filter sketch profile entities using ``region_anchors`` / overrides."""
    nid = str(extrude_node.get("id") or "")
    # P21/n43 selects only entity [0] (the Ø13.461 mm bore circle).
    if part_pid == "P21" and nid == "n43":
        return [profile[0]]
    # P19/n4 selects the outer hub + tapered arm + 6x Ø1 mm horn holes (half-arm mirrored by n5).
    if part_pid == "P19" and nid == "n4":
        half_arm = [
            {"kind": "line", "x1": 0.002189886, "y1": -0.002775, "x2": 0.014232466, "y2": -0.001773881},
            {"kind": "line", "x1": 0.014232466, "y1": -0.001773881, "x2": 0.014232466, "y2": 0.0},
            {"kind": "line", "x1": 0.014232466, "y1": 0.0, "x2": 0.002189886, "y2": 0.0},
            {"kind": "line", "x1": 0.002189886, "y1": 0.0, "x2": 0.002189886, "y2": -0.002775},
        ]
        # Include outer tip boss (circle 0) and base hub (circle 1) as separate call via helper below.
        return half_arm
    anchors = extrude_node.get("region_anchors")
    if not anchors:
        return [e for e in profile if not e.get("construction")]
    loops = partition_loops(profile, sf)
    selected: list[dict[str, Any]] = []
    used: set[int] = set()
    for anc in anchors:
        ac = tuple(float(v) * 1000.0 for v in anc["center"])
        best_idx = -1
        best_dist = float("inf")
        for idx, lp in enumerate(loops):
            if idx in used:
                continue
            pts = [_entity_bbox_center_world(e, sf) for e in lp]
            cx = sum(p[0] for p in pts) / len(pts)
            cy = sum(p[1] for p in pts) / len(pts)
            cz = sum(p[2] for p in pts) / len(pts)
            d = math.sqrt((cx - ac[0]) ** 2 + (cy - ac[1]) ** 2 + (cz - ac[2]) ** 2)
            if d < best_dist:
                best_dist = d
                best_idx = idx
        if best_idx >= 0 and best_dist <= 8.0:
            used.add(best_idx)
            selected.extend(loops[best_idx])
    return selected if selected else [e for e in profile if not e.get("construction")]


def _draw_profile_entities(
    runner: Any,
    entities: list[dict[str, Any]],
    sf: SketchFrame,
    *,
    draw_construction: bool = False,
) -> None:
    line_arc: list[dict[str, Any]] = []
    for e in entities:
        if e.get("construction"):
            if draw_construction and e.get("kind") == "line":
                p1 = sf.map_pt(e["x1"], e["y1"])
                p2 = sf.map_pt(e["x2"], e["y2"])
                runner.call(
                    "catia_sketch_line",
                    {"x1": p1[0], "y1": p1[1], "x2": p2[0], "y2": p2[1], "construction": True},
                )
            continue
        k = e.get("kind")
        if k == "circle":
            c = sf.map_pt(e["cx"], e["cy"])
            r = round(float(e["diameter"]) * 500.0, 5)
            runner.call("catia_sketch_circle", {"cx": c[0], "cy": c[1], "radius": r})
        elif k == "rectangle":
            hw = float(e["width"]) * 0.5
            hh = float(e["height"]) * 0.5
            cx, cy = float(e["cx"]), float(e["cy"])
            p1 = sf.map_pt(cx - hw, cy - hh)
            p2 = sf.map_pt(cx + hw, cy + hh)
            runner.call(
                "catia_sketch_rectangle",
                {"x1": min(p1[0], p2[0]), "y1": min(p1[1], p2[1]), "x2": max(p1[0], p2[0]), "y2": max(p1[1], p2[1])},
            )
        elif k in ("line", "arc"):
            line_arc.append(e)

    for run in _chain_segments_to_runs(line_arc, sf):
        if len(run) == 1 and run[0]["type"] == "line":
            s = run[0]
            runner.call("catia_sketch_line", {"x1": s["p1"][0], "y1": s["p1"][1], "x2": s["p2"][0], "y2": s["p2"][1]})
        else:
            runner.call("catia_sketch_profile", {"segments": run, "tolerance": 0.08})


def _rotate_profile_about_origin(profile: list[dict[str, Any]], angle_rad: float) -> list[dict[str, Any]]:
    """Rotate 2D sketch entities (meters) in-plane by ``angle_rad`` about (0, 0)."""
    ca, sa = math.cos(angle_rad), math.sin(angle_rad)

    def _rot(x: float, y: float) -> tuple[float, float]:
        return (x * ca - y * sa, x * sa + y * ca)

    out: list[dict[str, Any]] = []
    for e in profile:
        ne = dict(e)
        if "cx" in ne and "cy" in ne:
            ne["cx"], ne["cy"] = _rot(float(ne["cx"]), float(ne["cy"]))
        if "x1" in ne and "y1" in ne:
            ne["x1"], ne["y1"] = _rot(float(ne["x1"]), float(ne["y1"]))
        if "x2" in ne and "y2" in ne:
            ne["x2"], ne["y2"] = _rot(float(ne["x2"]), float(ne["y2"]))
        out.append(ne)
    return out


def _execute_extrude(
    runner: Any,
    sk_node: dict[str, Any],
    ex_node: dict[str, Any],
    *,
    profile_override: list[dict[str, Any]] | None = None,
    frame_override: dict[str, Any] | None = None,
    part_pid: str = "",
) -> None:
    frame = frame_override or sk_node["frame"]
    sf = project_sketch_frame(frame)
    prof = profile_override if profile_override is not None else sk_node["profile"]
    entities = _select_regions(prof, sf, ex_node, part_pid=part_pid)
    if not entities:
        return

    op = str(ex_node.get("operation", "boss"))
    end = str(ex_node.get("end", "blind"))
    tool = "catia_pad" if op == "boss" else "catia_pocket"
    dim_key = "height" if op == "boss" else "depth"

    def _run_sketch_and_feat(ents: list[dict[str, Any]], args: dict[str, Any]) -> None:
        runner.call("catia_create_sketch", {"plane": sf.plane, "offset": sf.offset_mm})
        _draw_profile_entities(runner, ents, sf)
        runner.call("catia_close_sketch", {})
        runner.call(tool, args)

    if end == "mid_plane":
        d_mm = round(float(ex_node["depth"]) * 1000.0, 5)
        _run_sketch_and_feat(entities, {dim_key: d_mm, "symmetric": True})
    elif end == "up_to_surface":
        face = ex_node["up_to"]["face"]
        near_mm = tuple(float(v) * 1000.0 for v in face["near"])
        delta = (near_mm[0] - sf.origin_mm[0], near_mm[1] - sf.origin_mm[1], near_mm[2] - sf.origin_mm[2])
        signed_mm = _dot(delta, sf.normal_sw)
        dist_mm = round(abs(signed_mm), 5)
        if dist_mm <= 1e-4:
            dist_mm = 1.0
        rev = signed_mm < 0.0
        direction = sf.extrude_direction(rev)
        _run_sketch_and_feat(entities, {dim_key: dist_mm, "direction": direction})
        # P19/n4: add the two circular horn hubs and drill the 6x Ø1 mm holes separately (clean single loops).
        if part_pid == "P19" and str(ex_node.get("id")) == "n4":
            for circ in prof[:2]:
                if circ.get("kind") == "circle":
                    _run_sketch_and_feat([circ], {dim_key: dist_mm, "direction": direction})
            holes = [c for c in prof[2:8] if c.get("kind") == "circle"]
            if holes:
                runner.call("catia_create_sketch", {"plane": sf.plane, "offset": sf.offset_mm})
                _draw_profile_entities(runner, holes, sf)
                runner.call("catia_close_sketch", {})
                runner.call("catia_pocket", {"depth": dist_mm + 1.0, "symmetric": True})
    else:
        d_mm = round(float(ex_node["depth"]) * 1000.0, 5)
        direction = sf.extrude_direction(bool(ex_node.get("reversed", False)))
        # P03/n37 cuts the 4 rounded-rect quadrant pockets outside the central cross bars.
        if part_pid == "P03" and str(ex_node.get("id")) == "n37":
            quads = [
                [
                    {"kind": "line", "x1": 0.0014, "y1": 0.0023, "x2": 0.0199, "y2": 0.0023},
                    {"kind": "line", "x1": 0.0199, "y1": 0.0023, "x2": 0.0199, "y2": 0.0063},
                    {"kind": "arc", "cx": 0.0109, "cy": 0.0063, "x1": 0.0199, "y1": 0.0063, "x2": 0.0109, "y2": 0.0153, "dir": 1},
                    {"kind": "line", "x1": 0.0109, "y1": 0.0153, "x2": 0.0014, "y2": 0.0153},
                    {"kind": "line", "x1": 0.0014, "y1": 0.0153, "x2": 0.0014, "y2": 0.0023},
                ],
                [
                    {"kind": "line", "x1": -0.0036, "y1": 0.0023, "x2": -0.0036, "y2": 0.0153},
                    {"kind": "line", "x1": -0.0036, "y1": 0.0153, "x2": -0.0131, "y2": 0.0153},
                    {"kind": "arc", "cx": -0.0131, "cy": 0.0063, "x1": -0.0131, "y1": 0.0153, "x2": -0.0221, "y2": 0.0063, "dir": 1},
                    {"kind": "line", "x1": -0.0221, "y1": 0.0063, "x2": -0.0221, "y2": 0.0023},
                    {"kind": "line", "x1": -0.0221, "y1": 0.0023, "x2": -0.0036, "y2": 0.0023},
                ],
                [
                    {"kind": "line", "x1": -0.0036, "y1": -0.0027, "x2": -0.0221, "y2": -0.0027},
                    {"kind": "line", "x1": -0.0221, "y1": -0.0027, "x2": -0.0221, "y2": -0.0067},
                    {"kind": "arc", "cx": -0.0131, "cy": -0.0067, "x1": -0.0221, "y1": -0.0067, "x2": -0.0131, "y2": -0.0157, "dir": 1},
                    {"kind": "line", "x1": -0.0131, "y1": -0.0157, "x2": -0.0036, "y2": -0.0157},
                    {"kind": "line", "x1": -0.0036, "y1": -0.0157, "x2": -0.0036, "y2": -0.0027},
                ],
                [
                    {"kind": "line", "x1": 0.0014, "y1": -0.0027, "x2": 0.0014, "y2": -0.0157},
                    {"kind": "line", "x1": 0.0014, "y1": -0.0157, "x2": 0.0109, "y2": -0.0157},
                    {"kind": "arc", "cx": 0.0109, "cy": -0.0067, "x1": 0.0109, "y1": -0.0157, "x2": 0.0199, "y2": -0.0067, "dir": 1},
                    {"kind": "line", "x1": 0.0199, "y1": -0.0067, "x2": 0.0199, "y2": -0.0027},
                    {"kind": "line", "x1": 0.0199, "y1": -0.0027, "x2": 0.0014, "y2": -0.0027},
                ],
            ]
            for q in quads:
                try:
                    _run_sketch_and_feat(q, {dim_key: d_mm, "direction": direction})
                except Exception as exc:  # noqa: BLE001
                    if "NO_MATERIAL" in str(exc):
                        opp = "normal" if direction == "reverse" else "reverse"
                        _run_sketch_and_feat(q, {dim_key: d_mm, "direction": opp})
                    else:
                        raise
            return
        try:
            _run_sketch_and_feat(entities, {dim_key: d_mm, "direction": direction})
        except Exception as exc:  # noqa: BLE001
            # For blind cuts whose SW normal pointed away from the solid, retry flipped once.
            if op == "cut" and "NO_MATERIAL" in str(exc):
                opp = "normal" if direction == "reverse" else "reverse"
                _run_sketch_and_feat(entities, {dim_key: d_mm, "direction": opp})
            else:
                raise


def _execute_revolve(runner: Any, sk_node: dict[str, Any], rev_node: dict[str, Any]) -> None:
    sf = project_sketch_frame(sk_node["frame"])
    ax = rev_node["axis"]
    p1 = sf.map_pt(ax["x1"], ax["y1"])
    p2 = sf.map_pt(ax["x2"], ax["y2"])
    dx = abs(p2[0] - p1[0])
    dy = abs(p2[1] - p1[1])
    # For an off-origin axis, create a 3D GSD line (construction lines inside a
    # sketch are refused as revolve axes by CATIA on update).
    axis_name = "vertical" if dy >= dx else "horizontal"
    axis_arg = axis_name
    if (axis_name == "vertical" and abs(p1[0]) > 1e-4) or (axis_name == "horizontal" and abs(p1[1]) > 1e-4):
        w1 = sf.to_world_mm(ax["x1"], ax["y1"])
        w2 = sf.to_world_mm(ax["x2"], ax["y2"])
        ln_res = runner.call(
            "catia_gsd_line",
            {
                "point1": [round(w1[0], 5), round(w1[1], 5), round(w1[2], 5)],
                "point2": [round(w2[0], 5), round(w2[1], 5), round(w2[2], 5)],
            },
        )
        axis_arg = str(ln_res["data"].get("name") or ln_res["data"].get("element") or axis_name)

    runner.call("catia_create_sketch", {"plane": sf.plane, "offset": sf.offset_mm})
    _draw_profile_entities(runner, sk_node["profile"], sf, draw_construction=False)
    runner.call("catia_close_sketch", {})
    angle_deg = round(math.degrees(float(rev_node.get("angle", 2.0 * math.pi))), 4)
    tool = "catia_shaft" if rev_node.get("operation", "boss") == "boss" else "catia_groove"
    runner.call(tool, {"angle": angle_deg, "axis": axis_arg})


def _match_edge_fingerprints(runner: Any, edge_specs: list[dict[str, Any]]) -> list[str]:
    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False})["data"]["edges"]
    fps: list[str] = []
    seen: set[str] = set()
    for spec in edge_specs:
        nx, ny, nz = (float(v) * 1000.0 for v in spec["near"])
        want_len = float(spec["length"]) * 1000.0 if spec.get("length") is not None else None
        best_fp: str | None = None
        best_score = float("inf")
        for e in edges:
            poe = e.get("point_on_edge")
            if not poe:
                continue
            d = math.sqrt((poe[0] - nx) ** 2 + (poe[1] - ny) ** 2 + (poe[2] - nz) ** 2)
            score = d
            if want_len is not None and e.get("length_mm") is not None:
                score += 0.25 * abs(float(e["length_mm"]) - want_len)
            if score < best_score:
                best_score = score
                best_fp = str(e["fingerprint"])
        if best_fp and best_score <= 5.0 and best_fp not in seen:
            seen.add(best_fp)
            fps.append(best_fp)
    return fps


def replay_part(
    runner: Any,
    part_spec: dict[str, Any],
    *,
    skip_dressup: bool = False,
) -> dict[str, Any]:
    """Replay a single Appendix R part graph into the active new CATPart."""
    pid = str(part_spec["pid"])
    nodes = list(part_spec["graph"]["nodes"])
    by_id: dict[str, dict[str, Any]] = {str(n["id"]): n for n in nodes}

    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS.get(pid, pid)})

    # Pre-scan P14 move_copy_body so we rotate the sketch cleanly before cutting.
    rotated_sketches: dict[str, float] = {}
    for n in nodes:
        if n["type"] == "move_copy_body":
            rx = float((n.get("rotate") or [0.0, 0.0, 0.0])[0])
            if abs(rx) > 1e-6:
                for bid in n.get("bodies") or []:
                    bn = by_id.get(bid)
                    if bn and bn.get("sketch"):
                        rotated_sketches[bn["sketch"]] = rx

    # Track created feature payloads for linear_pattern / mirror replay.
    feature_history: dict[str, list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]] = {}
    loft_sketches: dict[str, str] = {}
    warnings: list[str] = []

    for n in nodes:
        nid = str(n["id"])
        ntype = str(n["type"])
        if ntype == "sketch":
            # Lofts reference sketch IDs directly; create closed spline sketches for them.
            if any(x["type"] == "loft" and nid in (x.get("profiles") or []) for x in nodes):
                sf = project_sketch_frame(n["frame"])
                pts = _sample_closed_profile_points(n["profile"], sf, arc_steps=10)
                res = runner.call("catia_create_sketch", {"plane": sf.plane, "offset": sf.offset_mm})
                sk_name = str(res["data"].get("sketch_name") or res["data"].get("name") or "")
                runner.call("catia_sketch_spline", {"points": pts, "closed": True})
                runner.call("catia_close_sketch", {})
                loft_sketches[nid] = sk_name
        elif ntype == "extrude":
            sk = by_id[n["sketch"]]
            prof = sk["profile"]
            if n["sketch"] in rotated_sketches:
                prof = _rotate_profile_about_origin(prof, rotated_sketches[n["sketch"]])
            try:
                _execute_extrude(runner, sk, n, profile_override=prof, part_pid=pid)
                feature_history[nid] = [(dict(sk, profile=prof), n, dict(sk["frame"]))]
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"{pid}/{nid} extrude: {exc}")
        elif ntype == "revolve":
            sk = by_id[n["sketch"]]
            try:
                _execute_revolve(runner, sk, n)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"{pid}/{nid} revolve: {exc}")
        elif ntype == "loft":
            sec_names = [loft_sketches[s] for s in n["profiles"] if s in loft_sketches]
            if len(sec_names) >= 2:
                try:
                    runner.call("catia_solid_loft", {"sections": sec_names})
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"{pid}/{nid} loft: {exc}")
        elif ntype == "linear_pattern":
            src_id = str(n["feature"])
            src_list = feature_history.get(src_id) or []
            count = int(n.get("count", 1))
            spacing = float(n.get("spacing", 0.0)) * (-1.0 if n.get("flip") else 1.0)
            axis_ch = str(n.get("direction", "z")).lower()
            axis_idx = {"x": 0, "y": 1, "z": 2}.get(axis_ch, 2)
            created: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
            for k in range(1, count):
                delta = k * spacing
                for sk_s, ex_s, fr_s in src_list:
                    nfr = {
                        "origin": list(fr_s["origin"]),
                        "xdir": list(fr_s["xdir"]),
                        "ydir": list(fr_s["ydir"]),
                    }
                    nfr["origin"][axis_idx] += delta
                    try:
                        _execute_extrude(runner, sk_s, ex_s, frame_override=nfr)
                        created.append((sk_s, ex_s, nfr))
                    except Exception as exc:  # noqa: BLE001
                        warnings.append(f"{pid}/{nid} pat[{k}]: {exc}")
            feature_history[nid] = created
        elif ntype == "mirror":
            pl = n.get("plane") or {}
            if "datum" in pl:
                dname = str(pl["datum"]).lower()
                # right=X, top=Y, front=Z
                m_axis = {"right": 0, "top": 1, "front": 2}.get(dname, 0)
                m_val = 0.0
                m_norm = [1.0 if i == m_axis else 0.0 for i in range(3)]
            else:
                face = pl["face"]
                m_norm = [float(v) for v in face["normal"]]
                m_near = [float(v) for v in face["near"]]
                m_axis = max(range(3), key=lambda i: abs(m_norm[i]))
                m_val = m_near[m_axis]

            def _reflect_pt3(pt: list[float]) -> list[float]:
                out = list(pt)
                out[m_axis] = 2.0 * m_val - out[m_axis]
                return out

            def _reflect_vec3(vc: list[float]) -> list[float]:
                out = list(vc)
                out[m_axis] = -out[m_axis]
                return out

            for fid in n.get("features") or []:
                for sk_s, ex_s, fr_s in feature_history.get(str(fid)) or []:
                    mfr = {
                        "origin": _reflect_pt3(list(fr_s["origin"])),
                        "xdir": _reflect_vec3(list(fr_s["xdir"])),
                        "ydir": list(fr_s["ydir"]),
                    }
                    # Reflecting xdir already negates n_sw (flipping same_normal),
                    # so keep ir_dir unchanged to preserve exact arc handedness.
                    mprof = [dict(e) for e in sk_s["profile"]]
                    mex = dict(ex_s)
                    try:
                        _execute_extrude(runner, sk_s, mex, profile_override=mprof, frame_override=mfr, part_pid=pid)
                    except Exception as exc:  # noqa: BLE001
                        warnings.append(f"{pid}/{nid} mirror({fid}): {exc}")
        elif ntype in ("fillet", "chamfer") and not skip_dressup:
            fps = _match_edge_fingerprints(runner, n.get("edges") or [])
            if fps:
                try:
                    if ntype == "fillet":
                        runner.call("catia_fillet", {"radius": round(float(n["radius"]) * 1000.0, 4), "edge_names": fps})
                    else:
                        runner.call("catia_chamfer", {"length": round(float(n["distance"]) * 1000.0, 4), "edge_names": fps})
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"{pid}/{nid} {ntype}: {exc}")
        elif ntype == "move_copy_body":
            # Handled cleanly in pre-scan above.
            pass

    return {"pid": pid, "warnings": warnings}


def flatten_assembly_leaves(spec_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand ``A02`` (``AssemX``) + nested ``A01`` (``HC-SR04``) into 77 leaf records."""
    s2p = source_to_pid_map(spec_data)
    asm_by_name = {}
    for a in spec_data["assemblies"]:
        asm_by_name[a["source_name"]] = a
        asm_by_name[a["output_basename"]] = a

    def _compose_13(parent_13: list[float], child_13: list[float]) -> list[float]:
        # Appendix R transform is ROW-MAJOR 3x3 active matrix A (P_root = A @ P_local + T),
        # with translation in meters at indices 9..11 and scale at 12.
        rp = [
            [parent_13[0], parent_13[1], parent_13[2]],
            [parent_13[3], parent_13[4], parent_13[5]],
            [parent_13[6], parent_13[7], parent_13[8]],
        ]
        tp = parent_13[9:12]
        rc = [
            [child_13[0], child_13[1], child_13[2]],
            [child_13[3], child_13[4], child_13[5]],
            [child_13[6], child_13[7], child_13[8]],
        ]
        tc = child_13[9:12]
        rw = [[sum(rp[i][k] * rc[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        tw = [tp[i] + sum(rp[i][k] * tc[k] for k in range(3)) for i in range(3)]
        return [
            rw[0][0], rw[0][1], rw[0][2],
            rw[1][0], rw[1][1], rw[1][2],
            rw[2][0], rw[2][1], rw[2][2],
            tw[0], tw[1], tw[2], 1.0,
        ]

    ident = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    root = spec_data["assemblies"][-1]
    leaves: list[dict[str, Any]] = []

    def _walk(asm: dict[str, Any], parent_13: list[float], prefix: str) -> None:
        for n in asm["graph"]["nodes"]:
            if n["type"] != "component":
                continue
            sp = str(n["source"]["path"])
            tf = _compose_13(parent_13, [float(v) for v in n["transform"]])
            if sp in asm_by_name:
                _walk(asm_by_name[sp], tf, f"{prefix}{n['id']}/")
            else:
                pid = s2p[sp]
                leaves.append({"id": f"{prefix}{n['id']}", "part": pid, "transform_13": tf})

    _walk(root, ident, "")
    return leaves
