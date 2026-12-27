"""Full 6-part, 29-instance Inline-4 Engine Crankshaft-Piston showcase (直列四缸发动机曲柄活塞机构).

Rebuilds all 6 native CATIA V5 parts from
``直列四缸发动机曲柄活塞机构_跨软件三维建模自然语言说明_v1.7.txt`` (zero CAD/IR dependency):
  - P01 Piston (4x): 11-point dome spline + 3 ring grooves + pin bore + cavities + exact S13 arch window
  - P02 Crankshaft (1x): 589 mm forged shaft, 5x Ø72 journals, 4x Ø54 crank pins (±44 mm), 8x lens webs,
    Ø144 flange with 6x Ø10 holes, and 18/18 R3 fillets via edge fingerprints
  - P03 Piston Ring (12x): Ø85/Ø79 × 4.3 mm
  - P04 Connecting Rod Cap (4x): R27 half-bore + 25/20 asymmetric chamfers + 2x R10 + S12 slots + Ø9 holes + R3
  - P05 Wrist Pin (4x): Ø33.8 × 82 mm + 2×45° chamfers along local Z
  - P06 Connecting Rod (4x): S06 (major A13 split into 2×134.9° arcs) + S14 (R22.5 top arc) + S08 slots +
    D-bosses + Ø9 bolt holes + 10x R3 fillets per D059

Places all 29 instances verbatim using column-major ``transform_13`` (``translation_unit="m"``) from 附录 D(3),
runs BVH-accelerated ``catia_assembly_audit`` BEFORE colorizing (so saved docs stay clean for mesh caching),
optionally colorizes and captures a tree-free render (``hide_tree=True, clean="solid_only"``), and exports
Markdown audit, BOM CSV, and JSON summary reports.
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

REPO_ROOT = Path(__file__).resolve().parent.parent

PART_GROUND_TRUTH: dict[str, dict[str, float]] = {
    "P01": {"volume_mm3": 155790.0, "area_mm2": 58171.1},
    "P02": {"volume_mm3": 3221710.0, "area_mm2": 352010.0},
    "P03": {"volume_mm3": 3323.18, "area_mm2": 3761.11},
    "P04": {"volume_mm3": 121018.0, "area_mm2": 20317.9},
    "P05": {"volume_mm3": 73168.2, "area_mm2": 10242.6},
    "P06": {"volume_mm3": 126262.9, "area_mm2": 37389.0},  # v1.7 CATIA V5 R30 reference (SW: 128842 / 37891.4)
}

ASSEMBLY_GROUND_TRUTH: dict[str, Any] = {
    "instance_count": 29,
    "unique_parts": 6,
    "total_volume_mm3": 5176860.96,  # Sum of SW part volumes
    "catia_ref_volume_mm3": 5166544.56,  # Using v1.7 CATIA P06
}

# Verbatim column-major 13-tuples from v1.7 附录 D(3) (translation in metres, scale = 1.0)
INSTANCES: list[dict[str, Any]] = [
    {"id": "c1", "part": "P01", "transform_13": [1.0, 0.0, 0.0, 0.0, 0.998561631, 0.053615949, 0.0, -0.053615949, 0.998561631, -0.140673179, 0.330694522, -0.151228558, 1.0]},
    {"id": "c2", "part": "P02", "transform_13": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, -0.638173179, 0.174960395, -0.130474555, 1.0]},
    {"id": "c3", "part": "P03", "transform_13": [0.956616698, 0.015620976, -0.290930366, 0.0, 0.998561631, 0.053615949, 0.291349434, -0.051289912, 0.95524073, -0.140673179, 0.35885396, -0.149716588, 1.0]},
    {"id": "c4", "part": "P04", "transform_13": [0.0, 0.093136074, 0.995653389, 0.0, 0.995653389, -0.093136074, -1.0, 0.0, 0.0, -0.121673179, 0.130960395, -0.130474555, 1.0]},
    {"id": "c5", "part": "P05", "transform_13": [-0.012540479, -0.535839632, 0.844226643, -0.007045379, 0.844319426, 0.535793868, -0.999896544, 0.000771215, -0.014363363, -0.09965823, 0.33129497, -0.149383257, 1.0]},
    {"id": "c6", "part": "P06", "transform_13": [0.0, -0.093136074, -0.995653389, 0.0, 0.995653389, -0.093136074, 1.0, 0.0, 0.0, -0.159673179, 0.130960395, -0.130474555, 1.0]},
    {"id": "c7", "part": "P03", "transform_13": [0.761725227, 0.034737784, -0.646968288, 0.0, 0.998561631, 0.053615949, 0.647900208, -0.040840621, 0.760629585, -0.140673179, 0.370437275, -0.149094643, 1.0]},
    {"id": "c8", "part": "P03", "transform_13": [0.956616698, 0.015620976, -0.290930366, 0.0, 0.998561631, 0.053615949, 0.291349434, -0.051289912, 0.95524073, -0.140673179, 0.38202059, -0.148472698, 1.0]},
    {"id": "c9", "part": "P01", "transform_13": [1.0, 0.0, 0.0, 0.0, 0.995173716, 0.098128866, 0.0, -0.098128866, 0.995173716, -0.253673179, 0.391023547, -0.028737767, 1.0]},
    {"id": "c10", "part": "P03", "transform_13": [0.937152401, -0.034239154, 0.347236313, 0.0, 0.995173716, 0.098128866, -0.348920301, -0.091961703, 0.932629438, -0.253673179, 0.419087446, -0.025970533, 1.0]},
    {"id": "c11", "part": "P04", "transform_13": [0.0, -0.515991902, 0.856593461, 0.0, 0.856593461, 0.515991902, -1.0, 0.0, 0.0, -0.234673179, 0.218960395, -0.130474555, 1.0]},
    {"id": "c12", "part": "P06", "transform_13": [0.0, 0.515991902, -0.856593461, 0.0, 0.856593461, 0.515991902, 1.0, 0.0, 0.0, -0.272673179, 0.218960395, -0.130474555, 1.0]},
    {"id": "c13", "part": "P03", "transform_13": [0.761725227, 0.063577713, -0.644773257, 0.0, 0.995173716, 0.098128866, 0.647900208, -0.074747233, 0.758048925, -0.253673179, 0.430631461, -0.024832238, 1.0]},
    {"id": "c14", "part": "P03", "transform_13": [0.956616698, 0.02858979, -0.289943299, 0.0, 0.995173716, 0.098128866, 0.291349434, -0.093871712, 0.951999795, -0.253673179, 0.442175476, -0.023693943, 1.0]},
    {"id": "c15", "part": "P05", "transform_13": [0.002377134, 0.999451741, -0.033023714, 0.017995139, -0.033061213, -0.999291314, -0.999835249, 0.001781183, -0.018063864, -0.212665356, 0.391314576, -0.026733815, 1.0]},
    {"id": "c16", "part": "P01", "transform_13": [1.0, 0.0, 0.0, 0.0, 0.889233405, 0.457453771, 0.0, -0.457453771, 0.889233405, -0.367673179, 0.377313846, -0.256535764, 1.0]},
    {"id": "c17", "part": "P03", "transform_13": [0.956616698, 0.133278897, -0.259077649, 0.0, 0.889233405, 0.457453771, 0.291349434, -0.437607916, 0.850655523, -0.367673179, 0.402390228, -0.243635567, 1.0]},
    {"id": "c18", "part": "P04", "transform_13": [0.0, 0.616126762, 0.78764701, 0.0, 0.78764701, -0.616126762, -1.0, 0.0, 0.0, -0.348673179, 0.218960395, -0.130474555, 1.0]},
    {"id": "c19", "part": "P06", "transform_13": [0.0, -0.616126762, -0.78764701, 0.0, 0.78764701, -0.616126762, 1.0, 0.0, 0.0, -0.386673179, 0.218960395, -0.130474555, 1.0]},
    {"id": "c20", "part": "P03", "transform_13": [0.761725227, 0.296384393, -0.576134507, 0.0, 0.889233405, 0.457453771, 0.647900208, -0.348454077, 0.677351517, -0.367673179, 0.412705336, -0.238329104, 1.0]},
    {"id": "c21", "part": "P03", "transform_13": [0.956616698, 0.133278897, -0.259077649, 0.0, 0.889233405, 0.457453771, 0.291349434, -0.437607916, 0.850655523, -0.367673179, 0.423020443, -0.23302264, 1.0]},
    {"id": "c22", "part": "P05", "transform_13": [-0.017565358, -0.752793572, 0.658022261, -0.006960516, 0.658199918, 0.752811012, -0.999821489, 0.00864322, -0.016801349, -0.326657139, 0.377583835, -0.254728628, 1.0]},
    {"id": "c23", "part": "P01", "transform_13": [1.0, 0.0, 0.0, 0.0, 0.747449874, 0.664318211, 0.0, -0.664318211, 0.747449874, -0.482673179, 0.265559151, 0.019458814, 1.0]},
    {"id": "c24", "part": "P03", "transform_13": [0.956616698, 0.193548735, -0.217769098, 0.0, 0.747449874, 0.664318211, 0.291349434, -0.635497893, 0.715023031, -0.482673179, 0.286637237, 0.038192588, 1.0]},
    {"id": "c25", "part": "P04", "transform_13": [0.0, -0.750998285, 0.660304154, 0.0, 0.660304154, 0.750998285, -1.0, 0.0, 0.0, -0.463673179, 0.130960395, -0.130474555, 1.0]},
    {"id": "c26", "part": "P06", "transform_13": [0.0, 0.750998285, -0.660304154, 0.0, 0.660304154, 0.750998285, 1.0, 0.0, 0.0, -0.501673179, 0.130960395, -0.130474555, 1.0]},
    {"id": "c27", "part": "P03", "transform_13": [0.923736672, 0.254452572, -0.286294339, 0.0, 0.747449874, 0.664318211, 0.383028145, -0.613655093, 0.69044686, -0.482673179, 0.295307656, 0.045898679, 1.0]},
    {"id": "c28", "part": "P03", "transform_13": [0.956616698, 0.193548735, -0.217769098, 0.0, 0.747449874, 0.664318211, 0.291349434, -0.635497893, 0.715023031, -0.482673179, 0.303978074, 0.05360477, 1.0]},
    {"id": "c29", "part": "P05", "transform_13": [0.0, -0.810941172, 0.585127692, 0.0, 0.585127692, 0.810941172, -1.0, 0.0, 0.0, -0.441636432, 0.263813591, 0.0206263, 1.0]},
]


def _close_quiet(doc: Any) -> None:
    if doc is None:
        return
    try:
        doc.Close()
    except Exception:  # noqa: BLE001
        pass


def _build_p01_piston(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "I4_P01_Piston"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    pts = [
        (0.0, -27.0), (42.5, -27.0), (42.5, 28.2), (39.5, 28.2),
        (39.5, 32.5), (42.5, 32.5), (42.5, 39.8), (39.5, 39.8),
        (39.5, 44.1), (42.5, 44.1), (42.5, 51.4), (39.5, 51.4),
        (39.5, 55.7), (42.5, 55.7), (42.5, 63.0),
    ]
    dome = [
        (42.5, 63.0), (38.25, 64.158), (34.0, 65.138), (29.75, 65.95),
        (25.5, 66.606), (21.25, 67.116), (17.0, 67.494), (12.75, 67.753),
        (8.5, 67.911), (4.25, 67.984), (0.0, 68.0),
    ]
    segs = [{"type": "line", "p1": list(pts[i]), "p2": list(pts[i + 1])} for i in range(len(pts) - 1)]
    segs.append({"type": "line", "p1": [0.0, 68.0], "p2": [0.0, -27.0]})
    runner.call("catia_sketch_profile", {"segments": segs})
    runner.call("catia_sketch_spline", {"points": [list(p) for p in dome], "closed": False})
    runner.call("catia_close_sketch", {})
    runner.call("catia_shaft", {"angle": 360.0, "axis": "vertical"})

    # OP02: Ø38 pin bore along X
    runner.call("catia_create_sketch", {"plane": "yz"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 19.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 100.0, "symmetric": True})

    # OP03: Skirt inner cavity rectangle on zx plane (H=Z, V=X, normal=+Y)
    runner.call("catia_create_sketch", {"plane": "zx", "offset": -27.0})
    runner.call("catia_sketch_rectangle", {"x1": -22.5, "y1": -19.0, "x2": 22.5, "y2": 19.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 85.0, "direction": "normal"})

    # OP04: Ø76 inner cavity y=+23..+60.3
    runner.call("catia_create_sketch", {"plane": "zx", "offset": 23.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 38.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 37.3, "direction": "normal"})

    # OP05: Exact S13 open-bottom arch window
    s3 = math.sqrt(3.0)
    yc = -37.0 + 15.0 * s3
    yt = -37.0 + 20.0 * s3
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "line", "p1": [-25.0, -34.0], "p2": [25.0, -34.0]},
                {"type": "line", "p1": [25.0, -34.0], "p2": [25.0, yc]},
                {"type": "arc", "center": [15.0, yc], "p1": [25.0, yc], "p2": [20.0, yt], "direction": "ccw"},
                {"type": "arc", "center": [0.0, -37.0], "p1": [20.0, yt], "p2": [-20.0, yt], "direction": "ccw"},
                {"type": "arc", "center": [-15.0, yc], "p1": [-20.0, yt], "p2": [-25.0, yc], "direction": "ccw"},
                {"type": "line", "p1": [-25.0, yc], "p2": [-25.0, -34.0]},
            ]
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 100.0, "symmetric": True})


def _build_p02_crankshaft(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "I4_P02_Crankshaft"})

    def web_segs(sgn: int) -> list[dict[str, Any]]:
        yc = sgn * 43.997
        if sgn > 0:
            return [
                {"type": "arc", "center": [yc, 0.0], "p1": [54.225, 34.518], "p2": [54.225, -34.518], "direction": "cw"},
                {"type": "line", "p1": [54.225, -34.518], "p2": [-47.231, -64.570]},
                {"type": "arc", "center": [0.0, 0.0], "p1": [-47.231, -64.570], "p2": [-47.231, 64.570], "direction": "cw"},
                {"type": "line", "p1": [-47.231, 64.570], "p2": [54.225, 34.518]},
            ]
        return [
            {"type": "arc", "center": [yc, 0.0], "p1": [-54.225, -34.518], "p2": [-54.225, 34.518], "direction": "cw"},
            {"type": "line", "p1": [-54.225, 34.518], "p2": [47.231, 64.570]},
            {"type": "arc", "center": [0.0, 0.0], "p1": [47.231, 64.570], "p2": [47.231, -64.570], "direction": "cw"},
            {"type": "line", "p1": [47.231, -64.570], "p2": [-54.225, -34.518]},
        ]

    def pad_cyl(x0: float, length: float, r: float, cy: float = 0.0) -> None:
        runner.call("catia_create_sketch", {"plane": "yz", "offset": x0})
        runner.call("catia_sketch_circle", {"cx": cy, "cy": 0.0, "radius": r})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pad", {"height": length, "direction": "normal"})

    def pad_web(x0: float, sgn: int) -> None:
        runner.call("catia_create_sketch", {"plane": "yz", "offset": x0})
        runner.call("catia_sketch_profile", {"segments": web_segs(sgn), "tolerance": 0.05})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pad", {"height": 15.0, "direction": "normal"})

    pad_cyl(0.0, 80.0, 16.0)
    for x0 in (80.0, 194.0, 308.0, 422.0, 536.0):
        pad_cyl(x0, 38.0, 36.0)
    for x0, cy in ((133.0, -44.0), (247.0, 44.0), (361.0, 44.0), (475.0, -44.0)):
        pad_cyl(x0, 46.0, 27.0, cy=cy)
    for x0, sgn in ((118.0, 1), (179.0, 1), (232.0, -1), (293.0, -1), (346.0, -1), (407.0, -1), (460.0, 1), (521.0, 1)):
        pad_web(x0, sgn)

    # Rear flange Ø144 × 15 with 6× Ø10 holes on R55
    runner.call("catia_create_sketch", {"plane": "yz", "offset": 574.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 72.0})
    for k in range(6):
        ang = math.radians(90.0 + 60.0 * k)
        runner.call("catia_sketch_circle", {"cx": 55.0 * math.cos(ang), "cy": 55.0 * math.sin(ang), "radius": 5.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 15.0, "direction": "normal"})

    # 18/18 R3 fillets using edge fingerprints
    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False, "min_length": 99.0, "max_length": 228.0})["data"]["edges"]
    xs_72 = (118.0, 194.0, 232.0, 308.0, 346.0, 422.0, 460.0, 536.0)
    xs_54 = (133.0, 179.0, 247.0, 293.0, 361.0, 407.0, 475.0, 521.0)
    xs_32 = (0.0, 80.0)
    fps: list[str] = []
    for e in edges:
        length = float(e.get("length_mm", 0.0))
        pt = e.get("point_on_edge")
        if not pt:
            continue
        x = pt[0]
        if abs(length - 226.195) < 1.0 and any(abs(x - tx) < 0.5 for tx in xs_72):
            fps.append(e["fingerprint"])
        elif abs(length - 169.646) < 1.0 and any(abs(x - tx) < 0.5 for tx in xs_54):
            fps.append(e["fingerprint"])
        elif abs(length - 100.531) < 1.0 and any(abs(x - tx) < 0.5 for tx in xs_32):
            fps.append(e["fingerprint"])
    for fp in fps:
        runner.call("catia_fillet", {"radius": 3.0, "edge_names": [fp]})


def _build_p03_ring(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "I4_P03_PistonRing"})
    runner.call("catia_create_sketch", {"plane": "zx"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 42.5})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 39.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 4.3, "direction": "normal"})


def _build_p04_rod_cap(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "I4_P04_RodCap"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [0.0, 0.0], "p1": [27.0, 0.0], "p2": [-27.0, 0.0], "direction": "cw"},
                {"type": "line", "p1": [-27.0, 0.0], "p2": [-47.0, 0.0]},
                {"type": "line", "p1": [-47.0, 0.0], "p2": [-47.0, -35.0]},
                {"type": "line", "p1": [-47.0, -35.0], "p2": [-27.0, -60.0]},
                {"type": "line", "p1": [-27.0, -60.0], "p2": [22.0, -60.0]},
                {"type": "line", "p1": [22.0, -60.0], "p2": [47.0, -40.0]},
                {"type": "line", "p1": [47.0, -40.0], "p2": [47.0, 0.0]},
                {"type": "line", "p1": [47.0, 0.0], "p2": [27.0, 0.0]},
            ]
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 38.0, "direction": "normal"})

    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False, "min_length": 37.5, "max_length": 38.5})["data"]["edges"]
    r10_fps = [
        e["fingerprint"]
        for e in edges
        if e.get("point_on_edge")
        and abs(e["point_on_edge"][1] - (-60.0)) < 0.5
        and (abs(e["point_on_edge"][0] - (-27.0)) < 0.5 or abs(e["point_on_edge"][0] - 22.0) < 0.5)
    ]
    if r10_fps:
        runner.call("catia_fillet", {"radius": 10.0, "edge_names": r10_fps})

    for sgn in (1.0, -1.0):
        runner.call("catia_create_sketch", {"plane": "zx"})
        x_in, x_out = 36.0 * sgn, 60.0 * sgn
        arc_dir = "ccw" if sgn > 0 else "cw"
        runner.call(
            "catia_sketch_profile",
            {
                "segments": [
                    {"type": "line", "p1": [0.0, x_in], "p2": [0.0, x_out]},
                    {"type": "line", "p1": [0.0, x_out], "p2": [38.0, x_out]},
                    {"type": "line", "p1": [38.0, x_out], "p2": [38.0, x_in]},
                    {"type": "line", "p1": [38.0, x_in], "p2": [28.0, x_in]},
                    {"type": "arc", "center": [19.0, x_in], "p1": [28.0, x_in], "p2": [10.0, x_in], "direction": arc_dir},
                    {"type": "line", "p1": [10.0, x_in], "p2": [0.0, x_in]},
                ]
            },
        )
        runner.call("catia_sketch_circle", {"cx": 19.0, "cy": x_in, "radius": 4.5})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 65.0, "direction": "reverse"})

    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False, "min_length": 20.0, "max_length": 60.0})["data"]["edges"]
    r3_fps = [
        e["fingerprint"]
        for e in edges
        if e.get("point_on_edge")
        and abs(abs(e["point_on_edge"][0]) - 36.0) < 0.5
        and (abs(e["point_on_edge"][2] - 10.0) < 0.5 or abs(e["point_on_edge"][2] - 28.0) < 0.5)
    ]
    if r3_fps:
        runner.call("catia_fillet", {"radius": 3.0, "edge_names": r3_fps})


def _build_p05_wrist_pin(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "I4_P05_WristPin"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 16.9})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 82.0, "direction": "normal"})
    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False})["data"]["edges"]
    end_fps = [e["fingerprint"] for e in edges if 100.0 < float(e.get("length_mm", 0.0)) < 112.0]
    runner.call("catia_chamfer", {"length": 2.0, "edge_names": end_fps})


def _build_p06_con_rod(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "I4_P06_ConRod"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    s06 = [
        {"type": "arc", "center": [0.0, 0.0], "p1": [27.0, 0.0], "p2": [-27.0, 0.0], "direction": "ccw"},
        {"type": "line", "p1": [-27.0, 0.0], "p2": [-36.0, 0.0]},
        {"type": "line", "p1": [-36.0, 0.0], "p2": [-36.0, 30.0]},
        {"type": "line", "p1": [-36.0, 30.0], "p2": [-19.9, 30.0]},
        {"type": "arc", "center": [-55.79, 47.66], "p1": [-19.9, 30.0], "p2": [-15.845, 45.567], "direction": "ccw"},
        {"type": "line", "p1": [-15.845, 45.567], "p2": [-9.415, 168.267]},
        {"type": "arc", "center": [-31.884, 169.444], "p1": [-9.415, 168.267], "p2": [-15.942, 185.322], "direction": "ccw"},
        {"type": "arc", "center": [0.0, 201.2], "p1": [-15.942, 185.322], "p2": [0.0, 223.7], "direction": "cw"},
        {"type": "arc", "center": [0.0, 201.2], "p1": [0.0, 223.7], "p2": [15.942, 185.322], "direction": "cw"},
        {"type": "arc", "center": [31.884, 169.444], "p1": [15.942, 185.322], "p2": [9.415, 168.267], "direction": "ccw"},
        {"type": "line", "p1": [9.415, 168.267], "p2": [15.845, 45.567]},
        {"type": "arc", "center": [55.79, 47.66], "p1": [15.845, 45.567], "p2": [19.9, 30.0], "direction": "ccw"},
        {"type": "line", "p1": [19.9, 30.0], "p2": [36.0, 30.0]},
        {"type": "line", "p1": [36.0, 30.0], "p2": [36.0, 0.0]},
        {"type": "line", "p1": [36.0, 0.0], "p2": [27.0, 0.0]},
    ]
    runner.call("catia_sketch_profile", {"segments": s06, "tolerance": 0.05})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 201.2, "radius": 16.9})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 38.0, "direction": "normal"})

    # S14 pockets (v1.7 R22.5 top arc through (0, 178.7))
    s14 = [
        {"type": "arc", "center": [-55.79, 47.66], "p1": [-19.9, 30.0], "p2": [-15.845, 45.567], "direction": "ccw"},
        {"type": "line", "p1": [-15.845, 45.567], "p2": [-9.415, 168.267]},
        {"type": "arc", "center": [-31.884, 169.444], "p1": [-9.415, 168.267], "p2": [-15.942, 185.322], "direction": "ccw"},
        {"type": "arc", "center": [0.0, 201.2], "p1": [-15.942, 185.322], "p2": [15.942, 185.322], "direction": "ccw"},
        {"type": "arc", "center": [31.884, 169.444], "p1": [15.942, 185.322], "p2": [9.415, 168.267], "direction": "ccw"},
        {"type": "line", "p1": [9.415, 168.267], "p2": [15.845, 45.567]},
        {"type": "arc", "center": [55.79, 47.66], "p1": [15.845, 45.567], "p2": [19.9, 30.0], "direction": "ccw"},
        {"type": "line", "p1": [19.9, 30.0], "p2": [-19.9, 30.0]},
    ]
    for z_off, d_dir in ((38.0, "reverse"), (0.0, "normal")):
        runner.call("catia_create_sketch", {"plane": "xy", "offset": z_off})
        runner.call("catia_sketch_profile", {"segments": s14, "tolerance": 0.05})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 10.0, "direction": d_dir})

    # S08 web slots
    s08 = [
        {"type": "arc", "center": [0.0, 149.0], "p1": [8.0, 149.0], "p2": [-8.0, 149.0], "direction": "ccw"},
        {"type": "line", "p1": [-8.0, 149.0], "p2": [-8.0, 59.0]},
        {"type": "arc", "center": [0.0, 59.0], "p1": [-8.0, 59.0], "p2": [8.0, 59.0], "direction": "ccw"},
        {"type": "line", "p1": [8.0, 59.0], "p2": [8.0, 149.0]},
    ]
    for z_off, d_dir in ((28.0, "reverse"), (10.0, "normal")):
        runner.call("catia_create_sketch", {"plane": "xy", "offset": z_off})
        runner.call("catia_sketch_profile", {"segments": s08})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 4.0, "direction": d_dir})

    # S09 outward-bulging D-bosses on zx plane (H=Z, V=X, normal=+Y)
    for sgn in (1.0, -1.0):
        runner.call("catia_create_sketch", {"plane": "zx"})
        x0, x1 = 27.0 * sgn, 36.0 * sgn
        arc_dir = "cw" if sgn > 0 else "ccw"
        runner.call(
            "catia_sketch_profile",
            {
                "segments": [
                    {"type": "arc", "center": [19.0, x1], "p1": [10.0, x1], "p2": [28.0, x1], "direction": arc_dir},
                    {"type": "line", "p1": [28.0, x1], "p2": [28.0, x0]},
                    {"type": "line", "p1": [28.0, x0], "p2": [10.0, x0]},
                    {"type": "line", "p1": [10.0, x0], "p2": [10.0, x1]},
                ]
            },
        )
        runner.call("catia_close_sketch", {})
        runner.call("catia_pad", {"height": 30.0, "direction": "normal"})

    # Ø9 bolt holes through both bosses along -Y
    for sgn in (1.0, -1.0):
        runner.call("catia_create_sketch", {"plane": "zx", "offset": 30.0})
        runner.call("catia_sketch_circle", {"cx": 19.0, "cy": 36.0 * sgn, "radius": 4.5})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 35.0, "direction": "reverse"})

    # 10x R3 fillets per D059 (exact lengths + point_on_edge anchors)
    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False})["data"]["edges"]
    target_fps: list[str] = []
    # 4 step edges (length 39.8 at y=30 or 35.4337 at y=178.7)
    for ax, ay, az in (
        (0.0, 30.0, 28.0), (0.0, 30.0, 10.0),
        (0.0, 178.7, 28.0), (0.0, 178.7, 10.0),
    ):
        best = min(edges, key=lambda e: math.dist(e["point_on_edge"], (ax, ay, az)) if e.get("point_on_edge") else 1e9)
        if best.get("point_on_edge") and math.dist(best["point_on_edge"], (ax, ay, az)) < 5.0:
            if best["fingerprint"] not in target_fps:
                target_fps.append(best["fingerprint"])
    # 4 boss endcap R9 semicircular edges (length ~28.2743)
    for e in edges:
        length = float(e.get("length_mm", 0.0))
        pt = e.get("point_on_edge")
        if not pt:
            continue
        if abs(length - 28.2743) < 0.5 and abs(abs(pt[0]) - 36.0) < 0.5 and (abs(pt[1]) < 0.5 or abs(pt[1] - 30.0) < 0.5):
            if e["fingerprint"] not in target_fps:
                target_fps.append(e["fingerprint"])
    # 2 stadium slot floor edges (z=24 and z=14, at x=-8, y=59)
    for az in (24.0, 14.0):
        cands = [
            e for e in edges
            if e.get("point_on_edge")
            and abs(e["point_on_edge"][0] - (-8.0)) < 0.5
            and abs(e["point_on_edge"][1] - 59.0) < 0.5
            and abs(e["point_on_edge"][2] - az) < 0.5
        ]
        if cands and cands[0]["fingerprint"] not in target_fps:
            target_fps.append(cands[0]["fingerprint"])
    for fp in target_fps:
        try:
            runner.call("catia_fillet", {"radius": 3.0, "edge_names": [fp]})
        except Exception:  # noqa: BLE001 - tangent propagation may absorb neighbor
            pass


def run_showcase(
    *,
    report_path: Path | None = None,
    bom_csv_path: Path | None = None,
    json_path: Path | None = None,
    save_dir: Path | None = None,
    keep_open: bool = False,
    colorize: bool = False,
    screenshot_path: Path | None = None,
    interference_tol_mm: float = 0.05,
) -> int:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    if str(REPO_ROOT / "benchmarks") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "benchmarks"))
    import run_benchmark as rb
    from catia_mcp.server import CATIAMCPServer

    srv = CATIAMCPServer(profile="full")
    runner = rb.CountingRunner(srv)
    docs_before = rb._doc_count(srv)
    work_dir = Path(save_dir).resolve() if save_dir else Path(tempfile.mkdtemp(prefix="catia_i4_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    own_tmp = save_dir is None
    t_start = time.perf_counter()

    builders = {
        "P01": _build_p01_piston,
        "P02": _build_p02_crankshaft,
        "P03": _build_p03_ring,
        "P04": _build_p04_rod_cap,
        "P05": _build_p05_wrist_pin,
        "P06": _build_p06_con_rod,
    }

    part_paths: dict[str, str] = {}
    part_metrics: dict[str, dict[str, Any]] = {}
    asm_doc = None
    try:
        for pid in ("P01", "P02", "P03", "P04", "P05", "P06"):
            builders[pid](runner)
            doc = srv.connection.active_document
            out_file = work_dir / f"I4_{pid}.CATPart"
            runner.call("catia_save_document", {"file_path": str(out_file), "overwrite": True})
            iner = runner.call("catia_get_inertia", {})["data"]
            gt = PART_GROUND_TRUTH[pid]
            dv = (float(iner["volume_mm3"]) - gt["volume_mm3"]) / gt["volume_mm3"] * 100.0
            da = (float(iner["area_mm2"]) - gt["area_mm2"]) / gt["area_mm2"] * 100.0
            part_metrics[pid] = {
                "volume_mm3": round(float(iner["volume_mm3"]), 2),
                "area_mm2": round(float(iner["area_mm2"]), 2),
                "volume_delta_pct": round(dv, 4),
                "area_delta_pct": round(da, 4),
            }
            print(f"[{pid}] V={iner['volume_mm3']:11.2f} (dV={dv:+.4f}%) | A={iner['area_mm2']:10.2f} (dA={da:+.4f}%)")
            assert abs(dv) <= 1.0, f"{pid} volume out of tolerance: {dv:+.4f}%"
            part_paths[pid] = str(out_file.resolve())
            _close_quiet(doc)

        runner.call("catia_new_product", {})
        asm_doc = srv.connection.active_document
        counts = {"P01": 4, "P02": 1, "P03": 12, "P04": 4, "P05": 4, "P06": 4}
        inserted: dict[str, list[str]] = {}
        for pid, cnt in counts.items():
            res = runner.call("catia_add_component", {"file_path": part_paths[pid], "count": cnt})["data"]
            if "instances" in res and isinstance(res["instances"], list):
                names = [str(x["name"] if isinstance(x, dict) else x) for x in res["instances"]]
            else:
                names = [str(res["component"])]
            inserted[pid] = names

        used_idx = {pid: 0 for pid in counts}
        placements = []
        for inst in INSTANCES:
            pid = inst["part"]
            comp_name = inserted[pid][used_idx[pid]]
            used_idx[pid] += 1
            placements.append({
                "component_name": comp_name,
                "transform_13": inst["transform_13"],
                "translation_unit": "m",
            })
        runner.call("catia_set_component_transform", {"placements": placements, "verify": True})

        asm_iner = runner.call("catia_get_inertia", {})["data"]
        tot = asm_iner.get("totals", asm_iner)
        tot_v = float(tot.get("volume_mm3", asm_iner.get("volume_mm3")))
        asm_dv = (tot_v - ASSEMBLY_GROUND_TRUTH["total_volume_mm3"]) / ASSEMBLY_GROUND_TRUTH["total_volume_mm3"] * 100.0

        # Run audit BEFORE colorizing so saved part docs remain clean for warm_audit_mesh_cache
        out_report = Path(report_path).resolve() if report_path else work_dir / "inline4_audit.md"
        audit_args: dict[str, Any] = {
            "verify_overlaps": True,
            "interference_tol_mm": interference_tol_mm,
            "max_pairs": 500,
            "report_path": str(out_report),
        }
        if bom_csv_path is not None:
            audit_args["bom_csv_path"] = str(Path(bom_csv_path).resolve())
        t_aud = time.perf_counter()
        audit = runner.call("catia_assembly_audit", audit_args)["data"]
        audit_s = time.perf_counter() - t_aud
        cs = audit["clearance_summary"]
        totals = audit["totals"]

        if colorize:
            runner.call("catia_colorize_assembly", {"per_instance": False})
        if screenshot_path is not None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            # Ensure main CATIA window is full-width before capturing
            try:
                app = srv.connection.app
                if float(getattr(app, "Width", 1600)) < 1200:
                    app.Left = 0
                    app.Top = 0
                    app.Width = 1600
                    app.Height = 960
            except Exception:  # noqa: BLE001
                pass
            runner.call("catia_set_view", {"direction": [-0.65, -0.55, 0.52], "up": [0, 1, 0], "projection": "parallel"})
            runner.call("catia_fit_all", {})
            runner.call(
                "catia_screenshot",
                {
                    "file_path": str(screenshot_path.resolve()),
                    "width": 1600,
                    "height": 1000,
                    "clean": "solid_only",
                    "hide_tree": True,
                },
            )

        summary = {
            "elapsed_s": round(time.perf_counter() - t_start, 2),
            "audit_elapsed_s": round(audit_s, 2),
            "parts": part_metrics,
            "assembly": {
                "instance_count": totals["instance_count"],
                "unique_parts": totals["unique_parts"],
                "total_volume_mm3": round(tot_v, 2),
                "volume_delta_pct_vs_sw": round(asm_dv, 4),
                "cog_mm": totals.get("center_of_gravity_mm"),
                "verdict": audit["verdict"],
                "clearance_summary": cs,
                "report_file": str(out_report),
            },
        }
        print(
            f"\n[ASM 29-inst] V={tot_v:.2f} (dV={asm_dv:+.4f}% vs SW) | "
            f"verdict={audit['verdict']} | audit={audit_s:.2f}s "
            f"(bvh={cs.get('narrowphase_elapsed_s')}s, cache={cs.get('mesh_cache')})"
        )
        print(f"Report saved: {out_report}")
        if json_path:
            Path(json_path).parent.mkdir(parents=True, exist_ok=True)
            Path(json_path).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        assert totals["instance_count"] == 29
        assert totals["unique_parts"] == 6
        assert abs(asm_dv) <= 1.0
        return 0
    finally:
        if not keep_open:
            _close_quiet(asm_doc)
            rb._close_by_prefix(srv, ("I4_", "P0", "Product"))
            if own_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
            print(f"docs: {docs_before} -> {rb._doc_count(srv)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Full 6-part, 29-instance Inline-4 Engine showcase")
    parser.add_argument("--info", action="store_true", help="Print example metadata (offline)")
    parser.add_argument("--report", type=Path, default=None, help="Output Markdown audit report path")
    parser.add_argument("--bom-csv", type=Path, default=None, help="Output BOM CSV path")
    parser.add_argument("--json", type=Path, default=None, help="Output JSON summary path")
    parser.add_argument("--save-dir", type=Path, default=None, help="Directory to retain built CATParts")
    parser.add_argument("--keep-open", action="store_true", help="Keep created documents open")
    parser.add_argument("--colorize", action="store_true", help="Colorize assembly parts before screenshot")
    parser.add_argument("--screenshot", type=Path, default=None, help="Save assembly isometric .jpg screenshot")
    parser.add_argument("--interference-tol", type=float, default=0.05, help="Penetration tolerance (mm) for NOMINAL_FIT")
    args = parser.parse_args(argv)
    if args.info:
        print(
            "07_inline4_engine_assembly.py: 6 parts (P01-P06), 29 instances (c1-c29), "
            "SW GT V=5176860.96 mm3 (CATIA v1.7 ref V=5166544.56 mm3)."
        )
        return 0
    return run_showcase(
        report_path=args.report,
        bom_csv_path=args.bom_csv,
        json_path=args.json,
        save_dir=args.save_dir,
        keep_open=args.keep_open,
        colorize=args.colorize,
        screenshot_path=args.screenshot,
        interference_tol_mm=args.interference_tol,
    )


if __name__ == "__main__":
    raise SystemExit(main())
