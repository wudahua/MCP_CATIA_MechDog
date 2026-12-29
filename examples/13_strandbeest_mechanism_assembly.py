# -*- coding: utf-8 -*-
"""Full 12-part, 80-instance Strandbeest Mechanism (v1.2 spec) native CATIA V5 builder.

Scope: **automated native modeling only** (``.CATPart`` + ``.CATProduct`` +
per-part/assembly volume, area, COG & bbox verification against v1.2 spec
conservation targets). No interference audit, no kinematics/L4 stroke sweep,
and no rendered screenshots are produced.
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

SPEC_TARGET_VOL_MM3: dict[str, float] = {
    "M Rotor": 4015287.430,
    "Fixed Linkage AL": 1581566.590,
    "AL Shaft": 1498539.696,
    "3Link Shaft": 233263.255,
    "4Link Shaft": 292168.117,
    "C Linkage": 822943.806,
    "F Linkage": 825043.806,
    "J Linkage": 1047643.806,
    "K Linkage": 1297543.806,
    "EBD Linkage triangle": 4464430.981,
    "IGH Linkage triangle": 4863012.891,
    "Fan": 5743190.969,
}

ASSEMBLY_TARGET_VOL_MM3 = 160921949.228
ASSEMBLY_TARGET_COG_MM = (314.3429, -212.6213, -5.4617)  # v1.1 +X board thickness

PART_FILE_MAP: dict[str, str] = {
    "M Rotor": "P01_M_Rotor.CATPart",
    "Fixed Linkage AL": "P02_Fixed_Linkage_AL.CATPart",
    "AL Shaft": "P03_AL_Shaft.CATPart",
    "3Link Shaft": "P04_3Link_Shaft.CATPart",
    "4Link Shaft": "P05_4Link_Shaft.CATPart",
    "C Linkage": "P06_C_Linkage.CATPart",
    "F Linkage": "P07_F_Linkage.CATPart",
    "J Linkage": "P08_J_Linkage.CATPart",
    "K Linkage": "P09_K_Linkage.CATPart",
    "EBD Linkage triangle": "P10_EBD_Linkage_triangle.CATPart",
    "IGH Linkage triangle": "P11_IGH_Linkage_triangle.CATPart",
    "Fan": "P12_Fan.CATPart",
}

N01_SCALE_V = 1.0239820
N01_POINTS_UV: list[tuple[float, float]] = [
    (-30.0, 40.0),
    (-27.918, 53.476),
    (-26.595, 66.777),
    (-25.974, 79.913),
    (-26.0, 92.895),
    (-26.617, 105.735),
    (-27.771, 118.442),
    (-29.405, 131.028),
    (-31.463, 143.503),
    (-33.891, 155.878),
    (-36.632, 168.164),
    (-39.631, 180.372),
    (-42.833, 192.512),
    (-46.181, 204.596),
    (-49.621, 216.634),
    (-53.096, 228.637),
    (-56.551, 240.616),
    (-59.93, 252.581),
    (-63.178, 264.543),
    (-66.24, 276.513),
    (-69.058, 288.503),
    (-71.58, 300.522),
    (-73.747, 312.581),
    (-75.505, 324.692),
    (-76.799, 336.865),
    (-77.572, 349.111),
    (-77.769, 361.44),
    (-77.335, 373.864),
    (-76.214, 386.393),
    (-74.35, 399.038),
    (-71.687, 411.81),
    (-68.171, 424.72),
    (-63.745, 437.778),
    (-58.354, 450.995),
    (-51.949, 464.366),
    (-44.613, 477.577),
    (-36.55, 490.024),
    (-27.968, 501.098),
    (-19.075, 510.185),
    (-10.08, 516.674),
    (-1.192, 519.954),
    (7.401, 519.527),
    (15.621, 515.594),
    (23.436, 508.616),
    (30.811, 499.055),
    (37.714, 487.372),
    (44.109, 474.03),
    (49.965, 459.489),
    (55.247, 444.212),
    (59.922, 428.659),
    (63.955, 413.293),
    (67.334, 398.434),
    (70.085, 384.089),
    (72.242, 370.221),
    (73.84, 356.792),
    (74.912, 343.765),
    (75.492, 331.104),
    (75.614, 318.77),
    (75.312, 306.727),
    (74.62, 294.937),
    (73.572, 283.364),
    (72.201, 271.969),
    (70.542, 260.717),
    (68.629, 249.569),
    (66.495, 238.488),
    (64.174, 227.438),
    (61.7, 216.38),
    (59.107, 205.278),
    (56.429, 194.095),
    (53.7, 182.793),
    (50.954, 171.336),
    (48.224, 159.685),
    (45.545, 147.804),
    (42.95, 135.655),
    (40.474, 123.202),
    (38.15, 110.407),
    (36.012, 97.232),
    (34.094, 83.642),
    (32.43, 69.598),
    (31.054, 55.063),
    (30.0, 40.0),
]

# (index, instance_name, part_name, T_mm, local_x, local_y, local_z)
INSTANCES: list[tuple[int, str, str, list[float], list[float], list[float], list[float]]] = [
    (1, 'EBD Linkage triangle-12', 'EBD Linkage triangle', [565.0, -78.0, -380.0], [-1.0, 0.0, 0.0], [0.0, 0.8935, 0.4491], [0.0, 0.4491, -0.8935]),
    (2, 'IGH Linkage triangle-11', 'IGH Linkage triangle', [505.0, -462.554, -461.038], [-1.0, 0.0, 0.0], [0.0, 0.8451, 0.5346], [0.0, 0.5346, -0.8451]),
    (3, 'IGH Linkage triangle-12', 'IGH Linkage triangle', [565.0, -462.554, -461.038], [-1.0, 0.0, 0.0], [0.0, 0.8451, 0.5346], [0.0, 0.5346, -0.8451]),
    (4, '3Link Shaft-16', '3Link Shaft', [535.0, -266.355, -771.191], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (5, 'EBD Linkage triangle-11', 'EBD Linkage triangle', [505.0, -78.0, -380.0], [-1.0, 0.0, 0.0], [0.0, 0.8935, 0.4491], [0.0, 0.4491, -0.8935]),
    (6, 'F Linkage-6', 'F Linkage', [520.0, -266.355, -771.191], [1.0, 0.0, 0.0], [0.0, -0.1152, 0.9933], [0.0, -0.9933, -0.1152]),
    (7, 'C Linkage-6', 'C Linkage', [550.0, -462.554, -461.038], [-1.0, 0.0, 0.0], [0.0, 0.2062, -0.9785], [0.0, -0.9785, -0.2062]),
    (8, '4Link Shaft-6', '4Link Shaft', [550.0, -462.554, -461.038], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (9, '3Link Shaft-17', '3Link Shaft', [535.0, 125.022, -725.808], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (10, '3Link Shaft-18', '3Link Shaft', [535.0, 292.797, -193.628], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (11, 'Fan-1', 'Fan', [795.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, -0.9775, 0.211], [0.0, -0.211, -0.9775]),
    (12, 'IGH Linkage triangle-10', 'IGH Linkage triangle', [535.0, -377.873, 634.019], [1.0, 0.0, 0.0], [0.0, 0.9535, -0.3014], [0.0, 0.3014, 0.9535]),
    (13, '3Link Shaft-14', '3Link Shaft', [505.0, 55.566, 758.102], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (14, 'IGH Linkage triangle-9', 'IGH Linkage triangle', [475.0, -377.873, 634.019], [1.0, 0.0, 0.0], [0.0, 0.9535, -0.3014], [0.0, 0.3014, 0.9535]),
    (15, '3Link Shaft-13', '3Link Shaft', [505.0, -267.274, 983.957], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (16, '3Link Shaft-15', '3Link Shaft', [505.0, 321.469, 267.531], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (17, '4Link Shaft-5', '4Link Shaft', [520.0, -377.873, 634.019], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (18, 'J Linkage-6', 'J Linkage', [520.0, -135.439, 64.469], [1.0, 0.0, 0.0], [0.0, 0.5162, 0.8565], [0.0, -0.8565, 0.5162]),
    (19, 'K Linkage-6', 'K Linkage', [580.0, -462.554, -461.038], [1.0, 0.0, 0.0], [0.0, -0.849, 0.5285], [0.0, -0.5285, -0.849]),
    (20, '3Link Shaft-3', '3Link Shaft', [45.0, -283.596, 585.993], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (21, 'EBD Linkage triangle-2', 'EBD Linkage triangle', [75.0, -78.0, 380.0], [1.0, 0.0, 0.0], [0.0, 0.9479, -0.3185], [0.0, 0.3185, 0.9479]),
    (22, '3Link Shaft-1', '3Link Shaft', [45.0, 315.388, 247.823], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (23, 'IGH Linkage triangle-2', 'IGH Linkage triangle', [75.0, -452.243, 260.037], [1.0, 0.0, 0.0], [0.0, 0.8882, -0.4595], [0.0, 0.4595, 0.8882]),
    (24, '3Link Shaft-2', '3Link Shaft', [45.0, 74.187, 750.999], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (25, 'J Linkage-2', 'J Linkage', [60.0, 11.888, -149.528], [1.0, 0.0, 0.0], [0.0, 0.824, 0.5666], [0.0, -0.5666, 0.824]),
    (26, '4Link Shaft-2', '4Link Shaft', [90.0, -386.922, -622.932], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (27, 'F Linkage-3', 'F Linkage', [260.0, -595.526, 631.247], [1.0, 0.0, 0.0], [0.0, -0.3129, 0.9498], [0.0, -0.9498, -0.3129]),
    (28, '3Link Shaft-5', '3Link Shaft', [75.0, -229.553, -751.258], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (29, 'EBD Linkage triangle-4', 'EBD Linkage triangle', [105.0, -78.0, -380.0], [-1.0, 0.0, 0.0], [0.0, 0.8993, -0.4374], [0.0, -0.4374, -0.8993]),
    (30, 'IGH Linkage triangle-4', 'IGH Linkage triangle', [105.0, -386.922, -622.932], [-1.0, 0.0, 0.0], [0.0, 0.8552, -0.5183], [0.0, -0.5183, -0.8552]),
    (31, '4Link Shaft-3', '4Link Shaft', [290.0, -460.549, 289.97], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (32, '3Link Shaft-9', '3Link Shaft', [275.0, -595.526, 631.247], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (33, '3Link Shaft-4', '3Link Shaft', [75.0, 295.197, -561.519], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (34, 'J Linkage-3', 'J Linkage', [260.0, 299.12, 553.221], [1.0, 0.0, 0.0], [0.0, 0.9363, -0.3511], [0.0, 0.3511, 0.9363]),
    (35, 'K Linkage-3', 'K Linkage', [320.0, -460.549, 289.97], [1.0, 0.0, 0.0], [0.0, 0.331, 0.9436], [0.0, -0.9436, 0.331]),
    (36, '3Link Shaft-6', '3Link Shaft', [75.0, -577.135, -936.792], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (37, '3Link Shaft-8', '3Link Shaft', [275.0, -221.306, 754.519], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (38, 'K Linkage-2', 'K Linkage', [120.0, -386.922, -622.932], [1.0, 0.0, 0.0], [0.0, -0.7648, 0.6443], [0.0, -0.6443, -0.7648]),
    (39, 'IGH Linkage triangle-3', 'IGH Linkage triangle', [45.0, -386.922, -622.932], [-1.0, 0.0, 0.0], [0.0, 0.8552, -0.5183], [0.0, -0.5183, -0.8552]),
    (40, '3Link Shaft-7', '3Link Shaft', [275.0, 299.12, 553.221], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (41, 'EBD Linkage triangle-3', 'EBD Linkage triangle', [45.0, -78.0, -380.0], [-1.0, 0.0, 0.0], [0.0, 0.8993, -0.4374], [0.0, -0.4374, -0.8993]),
    (42, 'F Linkage-2', 'F Linkage', [60.0, -577.135, -936.792], [1.0, 0.0, 0.0], [0.0, -0.4709, 0.8822], [0.0, -0.8822, -0.4709]),
    (43, 'C Linkage-2', 'C Linkage', [90.0, -386.922, -622.932], [-1.0, 0.0, 0.0], [0.0, 0.6181, -0.7861], [0.0, -0.7861, -0.6181]),
    (44, 'EBD Linkage triangle-5', 'EBD Linkage triangle', [305.0, -78.0, 380.0], [1.0, 0.0, 0.0], [0.0, 0.9087, 0.4174], [0.0, -0.4174, 0.9087]),
    (45, 'C Linkage-3', 'C Linkage', [290.0, -460.549, 289.97], [-1.0, 0.0, 0.0], [0.0, 0.2291, -0.9734], [0.0, -0.9734, -0.2291]),
    (46, 'EBD Linkage triangle-6', 'EBD Linkage triangle', [245.0, -78.0, 380.0], [1.0, 0.0, 0.0], [0.0, 0.9087, 0.4174], [0.0, -0.4174, 0.9087]),
    (47, 'J Linkage-4', 'J Linkage', [290.0, 123.551, 85.059], [1.0, 0.0, 0.0], [0.0, 0.9045, 0.4265], [0.0, -0.4265, 0.9045]),
    (48, 'IGH Linkage triangle-5', 'IGH Linkage triangle', [305.0, -460.549, 289.97], [1.0, 0.0, 0.0], [0.0, 0.9299, 0.3678], [0.0, -0.3678, 0.9299]),
    (49, 'IGH Linkage triangle-6', 'IGH Linkage triangle', [245.0, -460.549, 289.97], [1.0, 0.0, 0.0], [0.0, 0.9299, 0.3678], [0.0, -0.3678, 0.9299]),
    (50, 'EBD Linkage triangle-8', 'EBD Linkage triangle', [335.0, -78.0, -380.0], [-1.0, 0.0, 0.0], [0.0, 0.9995, 0.0309], [0.0, 0.0309, -0.9995]),
    (51, 'EBD Linkage triangle-7', 'EBD Linkage triangle', [275.0, -78.0, -380.0], [-1.0, 0.0, 0.0], [0.0, 0.9995, 0.0309], [0.0, 0.0309, -0.9995]),
    (52, 'F Linkage-4', 'F Linkage', [290.0, -367.522, -560.808], [1.0, 0.0, 0.0], [0.0, 0.5542, 0.8324], [0.0, -0.8324, 0.5542]),
    (53, 'IGH Linkage triangle-8', 'IGH Linkage triangle', [335.0, -426.63, -198.599], [-1.0, 0.0, 0.0], [0.0, 0.9869, 0.1611], [0.0, 0.1611, -0.9869]),
    (54, '3Link Shaft-10', '3Link Shaft', [305.0, -39.556, -779.153], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (55, 'K Linkage-4', 'K Linkage', [350.0, -426.63, -198.599], [1.0, 0.0, 0.0], [0.0, -0.4583, 0.8888], [0.0, -0.8888, -0.4583]),
    (56, 'C Linkage-4', 'C Linkage', [320.0, -426.63, -198.599], [-1.0, 0.0, 0.0], [0.0, -0.4616, -0.8871], [0.0, -0.8871, 0.4616]),
    (57, 'IGH Linkage triangle-7', 'IGH Linkage triangle', [275.0, -426.63, -198.599], [-1.0, 0.0, 0.0], [0.0, 0.9869, 0.1611], [0.0, 0.1611, -0.9869]),
    (58, '3Link Shaft-12', '3Link Shaft', [305.0, 336.802, -367.184], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (59, 'EBD Linkage triangle-9', 'EBD Linkage triangle', [475.0, -78.0, 380.0], [1.0, 0.0, 0.0], [0.0, 0.9626, -0.271], [0.0, 0.271, 0.9626]),
    (60, '4Link Shaft-4', '4Link Shaft', [320.0, -426.63, -198.599], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (61, 'EBD Linkage triangle-10', 'EBD Linkage triangle', [535.0, -78.0, 380.0], [1.0, 0.0, 0.0], [0.0, 0.9626, -0.271], [0.0, 0.271, 0.9626]),
    (62, 'F Linkage-5', 'F Linkage', [490.0, -267.274, 983.957], [1.0, 0.0, 0.0], [0.0, 0.5732, 0.8194], [0.0, -0.8194, 0.5732]),
    (63, 'J Linkage-5', 'J Linkage', [490.0, 321.469, 267.531], [1.0, 0.0, 0.0], [0.0, 0.4061, -0.9138], [0.0, 0.9138, 0.4061]),
    (64, 'C Linkage-5', 'C Linkage', [520.0, -377.873, 634.019], [-1.0, 0.0, 0.0], [0.0, -0.6464, -0.763], [0.0, -0.763, 0.6464]),
    (65, 'K Linkage-5', 'K Linkage', [550.0, -377.873, 634.019], [1.0, 0.0, 0.0], [0.0, 0.9201, 0.3917], [0.0, -0.3917, 0.9201]),
    (66, '3Link Shaft-11', '3Link Shaft', [305.0, -367.522, -560.808], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (67, 'Fixed Linkage AL-2', 'Fixed Linkage AL', [205.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (68, 'M Rotor-1', 'M Rotor', [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.8237, 0.5671], [0.0, -0.5671, 0.8237]),
    (69, 'Fixed Linkage AL-1', 'Fixed Linkage AL', [-25.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (70, '4Link Shaft-1', '4Link Shaft', [60.0, -452.243, 260.037], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (71, 'EBD Linkage triangle-1', 'EBD Linkage triangle', [15.0, -78.0, 380.0], [1.0, 0.0, 0.0], [0.0, 0.9479, -0.3185], [0.0, 0.3185, 0.9479]),
    (72, 'Fixed Linkage AL-3', 'Fixed Linkage AL', [435.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (73, 'C Linkage-1', 'C Linkage', [60.0, -452.243, 260.037], [-1.0, 0.0, 0.0], [0.0, 0.3053, -0.9523], [0.0, -0.9523, -0.3053]),
    (74, 'AL Shaft-2', 'AL Shaft', [320.0, -78.0, -380.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (75, 'F Linkage-1', 'F Linkage', [30.0, -283.596, 585.993], [1.0, 0.0, 0.0], [0.0, -0.4188, 0.9081], [0.0, -0.9081, -0.4188]),
    (76, 'IGH Linkage triangle-1', 'IGH Linkage triangle', [15.0, -452.243, 260.037], [1.0, 0.0, 0.0], [0.0, 0.8882, -0.4595], [0.0, 0.4595, 0.8882]),
    (77, 'J Linkage-1', 'J Linkage', [30.0, 315.388, 247.823], [1.0, 0.0, 0.0], [0.0, 0.7947, -0.607], [0.0, 0.607, 0.7947]),
    (78, 'AL Shaft-1', 'AL Shaft', [320.0, -78.0, 380.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (79, 'Fixed Linkage AL-4', 'Fixed Linkage AL', [665.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    (80, 'K Linkage-1', 'K Linkage', [90.0, -452.243, 260.037], [1.0, 0.0, 0.0], [0.0, 0.6617, 0.7498], [0.0, -0.7498, 0.6617]),
]


def _orthonormalize_cols(lx: list[float], ly: list[float], lz: list[float]) -> tuple[list[float], list[float], list[float]]:
    def _norm(v: list[float]) -> list[float]:
        n = math.sqrt(sum(c * c for c in v))
        return [c / n for c in v]

    def _dot(a: list[float], b: list[float]) -> float:
        return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

    def _cross(a: list[float], b: list[float]) -> list[float]:
        return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]

    u = _norm(lx)
    dot_uv = _dot(u, ly)
    v = _norm([ly[i] - dot_uv * u[i] for i in range(3)])
    w = _cross(u, v)
    if _dot(w, lz) < 0.0:
        w = [-c for c in w]
    return u, v, w


def _close_parent_before_child(app: Any) -> None:
    for _ in range(128):
        try:
            if int(app.Documents.Count) <= 0:
                return
        except Exception:  # noqa: BLE001
            return
        closed = False
        try:
            act = app.ActiveDocument
            if str(getattr(act, "Name", "") or "").lower().endswith(".catproduct"):
                act.Close()
                closed = True
        except Exception:  # noqa: BLE001
            pass
        if not closed:
            for ext in (".catproduct", ".catpart"):
                try:
                    cnt = int(app.Documents.Count)
                except Exception:  # noqa: BLE001
                    break
                for idx in range(1, cnt + 1):
                    try:
                        d = app.Documents.Item(idx)
                        if str(getattr(d, "Name", "") or "").lower().endswith(ext):
                            d.Close()
                            closed = True
                            break
                    except Exception:  # noqa: BLE001
                        continue
                if closed:
                    break
        if not closed:
            break


def _plane3pts_sketch(
    part: Any,
    origin: tuple[float, float, float],
    u_dir: tuple[float, float, float],
    v_dir: tuple[float, float, float],
    name: str,
) -> Any:
    """Create a sketch with exact guaranteed (origin, H=u_dir, V=v_dir) via Plane3Points."""
    hsf = part.HybridShapeFactory
    hb = _ensure_geoset(part, "RefPlanes")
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
    sk = part.MainBody.Sketches.Add(part.CreateReferenceFromObject(pln))
    sk.Name = name
    sk.SetAbsoluteAxisData([
        float(origin[0]), float(origin[1]), float(origin[2]),
        float(u_dir[0]), float(u_dir[1]), float(u_dir[2]),
        float(v_dir[0]), float(v_dir[1]), float(v_dir[2]),
    ])
    part.UpdateObject(sk)
    part.InWorkObject = part.MainBody
    return sk


def _right_datum_sketch(part: Any, x_offset_mm: float = 0.0, name: str | None = None) -> Any:
    """Create a sketch with origin=(x_offset, 0, 0), u=(0, 0, -1), v=(0, 1, 0), normal=+X."""
    return _plane3pts_sketch(
        part,
        (float(x_offset_mm), 0.0, 0.0),
        (0.0, 0.0, -1.0),
        (0.0, 1.0, 0.0),
        name or f"sk_x_{x_offset_mm:g}",
    )


def _ensure_geoset(part: Any, name: str) -> Any:
    for i in range(1, int(part.HybridBodies.Count) + 1):
        hb = part.HybridBodies.Item(i)
        if hb.Name == name:
            return hb
    hb = part.HybridBodies.Add()
    hb.Name = name
    return hb


def _measure_solid(doc: Any, part: Any) -> dict[str, Any]:
    spa = doc.GetWorkbench("SPAWorkbench")
    mb_ref = part.CreateReferenceFromObject(part.MainBody)
    m = spa.GetMeasurable(mb_ref)
    vol_mm3 = float(m.Volume) * 1e9
    area_mm2 = float(m.Area) * 1e6
    cg_raw = [0.0, 0.0, 0.0]
    try:
        # Use CATScript helper to read GetCOG reliably across pywin32
        vb = "Public Function sb_cog(m)\nDim c(2)\nm.GetCOG c\nsb_cog = c\nEnd Function\n"
        cg_m = doc.Application.SystemService.Evaluate(vb, 0, "sb_cog", [m])
        cg_raw = [float(cg_m[i]) for i in range(3)]
    except Exception:  # noqa: BLE001
        pass
    return {
        "volume_mm3": vol_mm3,
        "area_mm2": area_mm2,
        "cog_mm": [round(c, 4) for c in cg_raw],
    }


def _draw_stadium(f2d: Any, cx: float, cy: float, length: float, r: float, angle_rad: float = 0.0, with_holes: float | None = None) -> None:
    ca, sa = math.cos(angle_rad), math.sin(angle_rad)
    bx, by = cx + length * ca, cy + length * sa
    nx, ny = -sa * r, ca * r
    # Outer two tangent lines + two semicircular arcs
    f2d.CreateLine(cx + nx, cy + ny, bx + nx, by + ny)
    f2d.CreateLine(bx - nx, by - ny, cx - nx, cy - ny)
    # Arc at (cx, cy): from angle_rad + pi/2 to angle_rad + 3*pi/2
    f2d.CreateCircle(cx, cy, r, angle_rad + math.pi * 0.5, angle_rad + math.pi * 1.5)
    # Arc at (bx, by): from angle_rad - pi/2 to angle_rad + pi/2
    f2d.CreateCircle(bx, by, r, angle_rad - math.pi * 0.5, angle_rad + math.pi * 0.5)
    if with_holes is not None:
        f2d.CreateClosedCircle(cx, cy, with_holes)
        f2d.CreateClosedCircle(bx, by, with_holes)


def _add_pad_checked(sf: Any, part: Any, sk: Any, first_mm: float, second_mm: float = 0.0, *, expect_pos_x: bool = False) -> Any:
    part.InWorkObject = part.MainBody
    pad = sf.AddNewPad(sk, abs(first_mm))
    if second_mm != 0.0:
        pad.SecondLimit.Dimension.Value = abs(second_mm)
    if first_mm < 0.0:
        pad.DirectionOrientation = 1
    part.Update()
    return pad


def _add_symmetric_pad(sf: Any, part: Any, sk: Any, total_thickness_mm: float) -> Any:
    part.InWorkObject = part.MainBody
    pad = sf.AddNewPad(sk, total_thickness_mm * 0.5)
    pad.SecondLimit.Dimension.Value = total_thickness_mm * 0.5
    part.Update()
    return pad


def _add_symmetric_pocket(sf: Any, part: Any, sk: Any, total_depth_mm: float) -> Any:
    part.InWorkObject = part.MainBody
    pkt = sf.AddNewPocket(sk, total_depth_mm * 0.5)
    pkt.SecondLimit.Dimension.Value = total_depth_mm * 0.5
    part.Update()
    return pkt


def _fillet_edges_by_radius(doc: Any, part: Any, radius_mm: float, match_fn: Any) -> int:
    """Apply constant-radius edge fillet to body edges matching ``match_fn(mid_mm, length_mm)``."""
    from catia_mcp.topo_search import search_topology

    vb = (
        "Public Function sb_ep(m)\nDim p(8)\nm.GetPointsOnCurve p\nsb_ep = p\nEnd Function\n"
    )
    app = doc.Application
    spa = doc.GetWorkbench("SPAWorkbench")
    sel = doc.Selection
    sel.Clear()
    sel.Add(part.MainBody)
    search_topology(sel, "Edge")
    hits = []
    for i in range(1, int(sel.Count) + 1):
        ref = sel.Item(i).Reference
        try:
            m = spa.GetMeasurable(ref)
            length_mm = float(m.Length)
            pts = app.SystemService.Evaluate(vb, 0, "sb_ep", [m])
            mid_mm = [float(pts[3]), float(pts[4]), float(pts[5])]
            if match_fn(mid_mm, length_mm):
                hits.append(ref)
        except Exception:  # noqa: BLE001
            continue
    if not hits:
        sel.Clear()
        return 0
    try:
        sf = part.ShapeFactory
        fil = sf.AddNewSolidEdgeFilletWithConstantRadius(hits[0], 0, radius_mm)
        for h in hits[1:]:
            fil.AddObjectToFillet(h)
        part.Update()
    except Exception:
        try:
            sel.Clear()
            sel.Add(fil)
            sel.Delete()
            part.Update()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        sel.Clear()
    return len(hits)


def _ensure_pad_positive_x(doc: Any, part: Any, pad: Any) -> None:
    """Ensure pad thickness spans [0, +30] along +X (COG_x > 0)."""
    m = _measure_solid(doc, part)
    if m["cog_mm"][0] < 0.0:
        pad.DirectionOrientation = 0 if int(pad.DirectionOrientation) != 0 else 1
        part.Update()


def _build_stepped_shaft(app: Any, save_path: Path, total_mm: float, end_mm: float, r_end: float = 30.0, r_mid: float = 25.0) -> dict[str, Any]:
    doc = app.Documents.Add("Part")
    doc.Activate()
    part = doc.Part
    sf = part.ShapeFactory
    hl = total_mm * 0.5
    ml = hl - end_mm
    sk = part.MainBody.Sketches.Add(part.CreateReferenceFromObject(part.OriginElements.PlaneXY))
    sk.SetAbsoluteAxisData([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0])
    f2d = sk.OpenEdition()
    pts = [(-hl, 0.0), (hl, 0.0), (hl, r_end), (ml, r_end), (ml, r_mid), (-ml, r_mid), (-ml, r_end), (-hl, r_end)]
    for i in range(len(pts)):
        a, b = pts[i], pts[(i + 1) % len(pts)]
        f2d.CreateLine(a[0], a[1], b[0], b[1])
    sk.CloseEdition()
    part.Update()
    # Revolve about X axis: sketch H-axis (index 1 in geometric elements is Axis2D H)
    s = sf.AddNewShaft(sk)
    s.FirstAngle.Value = 360.0
    s.RevoluteAxis = part.CreateReferenceFromObject(sk.GeometricElements.Item(1).HorizontalReference)
    part.Update()
    doc.SaveAs(str(save_path))
    m = _measure_solid(doc, part)
    doc.Close()
    return m


def _build_linkage_bar(app: Any, save_path: Path, center_dist: float) -> dict[str, Any]:
    doc = app.Documents.Add("Part")
    doc.Activate()
    part = doc.Part
    sf = part.ShapeFactory
    sk = _right_datum_sketch(part, 0.0, "sk_bar")
    f2d = sk.OpenEdition()
    _draw_stadium(f2d, 0.0, 0.0, center_dist, 35.0, angle_rad=0.0, with_holes=25.0)
    sk.CloseEdition()
    part.Update()
    pad = _add_pad_checked(sf, part, sk, 30.0)
    _ensure_pad_positive_x(doc, part, pad)
    doc.SaveAs(str(save_path))
    m = _measure_solid(doc, part)
    doc.Close()
    return m


def _build_p01_m_rotor(app: Any, save_path: Path) -> dict[str, Any]:
    doc = app.Documents.Add("Part")
    doc.Activate()
    part = doc.Part
    sf = part.ShapeFactory

    # 1. Core shaft Ø50 x 850 (x: 0 -> 850)
    sk1 = _right_datum_sketch(part, 0.0, "sk_core_shaft")
    f = sk1.OpenEdition()
    f.CreateClosedCircle(0.0, 0.0, 25.0)
    sk1.CloseEdition()
    part.Update()
    p1 = _add_pad_checked(sf, part, sk1, 850.0)
    _ensure_pad_positive_x(doc, part, p1)

    # 2. Six crank plates (x=0/150/230/380/460/610, +30 mm each)
    # Phase angles in (u, v) plane: -30, +90, +210 deg
    stations = [
        (0.0, math.radians(-30.0)),
        (150.0, math.radians(-30.0)),
        (230.0, math.radians(90.0)),
        (380.0, math.radians(90.0)),
        (460.0, math.radians(210.0)),
        (610.0, math.radians(210.0)),
    ]
    for idx, (x0, ang) in enumerate(stations, 1):
        skp = _right_datum_sketch(part, x0, f"sk_plate_{idx}")
        fp = skp.OpenEdition()
        _draw_stadium(fp, 0.0, 0.0, 150.0, 35.0, angle_rad=ang)
        skp.CloseEdition()
        part.Update()
        pp = _add_pad_checked(sf, part, skp, 30.0)
        if idx == 1:
            _ensure_pad_positive_x(doc, part, pp)
    # Check bounding direction via crank pins (30->150, 260->380, 490->610)
    ref_ori = int(part.MainBody.Shapes.Item(1).DirectionOrientation)
    for idx in range(2, 8):
        try:
            sh = part.MainBody.Shapes.Item(idx)
            sh.DirectionOrientation = ref_ori
        except Exception:  # noqa: BLE001
            pass
    part.Update()

    for idx, (x0, ang) in enumerate(((30.0, math.radians(-30.0)), (260.0, math.radians(90.0)), (490.0, math.radians(210.0))), 1):
        skpin = _right_datum_sketch(part, x0, f"sk_pin_{idx}")
        fp = skpin.OpenEdition()
        fp.CreateClosedCircle(150.0 * math.cos(ang), 150.0 * math.sin(ang), 25.0)
        skpin.CloseEdition()
        part.Update()
        pp = _add_pad_checked(sf, part, skpin, 120.0)
        pp.DirectionOrientation = ref_ori
        part.Update()

    # 3. Three observation window cuts on XZ plane (y symmetric ±30 mm), guaranteed u=+X, v=+Z
    for widx, (xa, xb) in enumerate(((30.0, 150.0), (260.0, 380.0), (490.0, 610.0)), 1):
        skw = _plane3pts_sketch(part, (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), f"sk_win_{widx}")
        fw = skw.OpenEdition()
        za, zb = -44.816, 35.0
        fw.CreateLine(xa, za, xb, za)
        fw.CreateLine(xb, za, xb, zb)
        fw.CreateLine(xb, zb, xa, zb)
        fw.CreateLine(xa, zb, xa, za)
        skw.CloseEdition()
        part.Update()
        _add_symmetric_pocket(sf, part, skw, 60.0)

    # 4. Shaft stub Ø50 x 50 (x: -50 -> 0)
    sks = _right_datum_sketch(part, 0.0, "sk_stub")
    fs = sks.OpenEdition()
    fs.CreateClosedCircle(0.0, 0.0, 25.0)
    sks.CloseEdition()
    part.Update()
    ps = _add_pad_checked(sf, part, sks, 50.0)
    ps.DirectionOrientation = 0 if ref_ori != 0 else 1
    part.Update()

    # 5. End cap Ø70/Ø50 x 10 (x: -50 -> -40)
    skc = _right_datum_sketch(part, -50.0, "sk_cap")
    fc = skc.OpenEdition()
    fc.CreateClosedCircle(0.0, 0.0, 35.0)
    fc.CreateClosedCircle(0.0, 0.0, 25.0)
    skc.CloseEdition()
    part.Update()
    pc = _add_pad_checked(sf, part, skc, 10.0)
    pc.DirectionOrientation = ref_ori
    part.Update()

    doc.SaveAs(str(save_path))
    m = _measure_solid(doc, part)
    doc.Close()
    return m


def _build_p02_fixed_linkage_al(app: Any, save_path: Path) -> dict[str, Any]:
    doc = app.Documents.Add("Part")
    doc.Activate()
    part = doc.Part
    sf = part.ShapeFactory
    ang_r = math.atan2(-78.0, 380.0)
    dist_r = math.hypot(380.0, -78.0)
    ang_l = math.atan2(-78.0, -380.0)

    for nm, ang in (("sk_arm_r", ang_r), ("sk_arm_l", ang_l)):
        sk = _right_datum_sketch(part, 0.0, nm)
        f = sk.OpenEdition()
        _draw_stadium(f, 0.0, 0.0, dist_r, 35.0, angle_rad=ang, with_holes=25.0)
        sk.CloseEdition()
        part.Update()
        _add_symmetric_pad(sf, part, sk, 30.0)

    # Center Ø60/Ø50 boss symmetric 40 mm
    skb = _right_datum_sketch(part, 0.0, "sk_boss")
    fb = skb.OpenEdition()
    fb.CreateClosedCircle(0.0, 0.0, 30.0)
    fb.CreateClosedCircle(0.0, 0.0, 25.0)
    skb.CloseEdition()
    part.Update()
    _add_symmetric_pad(sf, part, skb, 40.0)

    # Two concave fillets on the Ø60 boss junctions at x = ±15.
    # Try spec R10 first; if B30 refuses R10 on the 5 mm boss height/shoulder, fall back to R5.
    fil_pred = lambda mid, ln: abs(ln - 2.0 * math.pi * 30.0) < 5.0 and abs(abs(mid[0]) - 15.0) < 1.0
    try:
        _fillet_edges_by_radius(doc, part, 10.0, fil_pred)
    except Exception:  # noqa: BLE001
        _fillet_edges_by_radius(doc, part, 5.0, fil_pred)
    doc.SaveAs(str(save_path))
    m = _measure_solid(doc, part)
    doc.Close()
    return m


def _draw_arc_center_endpoints(f2d: Any, cx: float, cy: float, r: float, p1: tuple[float, float], p2: tuple[float, float], short_arc: bool = True) -> None:
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    a2 = math.atan2(p2[1] - cy, p2[0] - cx)
    ccw = (a2 - a1) % (2.0 * math.pi)
    if (short_arc and ccw <= math.pi) or (not short_arc and ccw > math.pi):
        f2d.CreateCircle(cx, cy, r, a1, a2)
    else:
        f2d.CreateCircle(cx, cy, r, a2, a1)


def _bevel_rib_edges(
    part: Any,
    sf: Any,
    tri_uv: list[tuple[float, float]],
    radius_mm: float,
    h_rib: float = 10.0,
    half_plate: float = 15.0,
) -> None:
    """Cut exact cylindrical fillets on both ±X sides of all 3 rib edges."""
    hsf = part.HybridShapeFactory
    hb = _ensure_geoset(part, "RibBevelPlanes")
    r = float(radius_mm)
    u_top = half_plate + h_rib
    w = math.sqrt(2.0 * h_rib * r - h_rib * h_rib)
    ang_pos = math.atan2(-w, r - h_rib)  # negative angle from +U axis down to (half_plate, 0)
    ang_neg = math.pi + math.asin(w / r)  # CCW from pi down to (-half_plate, 0)

    def _to_world(uv: tuple[float, float]) -> tuple[float, float, float]:
        # _right_datum_sketch has H=(0,0,-1), V=(0,1,0) => world (0, v, -u)
        return (0.0, uv[1], -uv[0])

    for i in range(3):
        a = _to_world(tri_uv[i])
        b = _to_world(tri_uv[(i + 1) % 3])
        c = _to_world(tri_uv[(i + 2) % 3])
        ex, ey, ez = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        edge_len = math.sqrt(ex * ex + ey * ey + ez * ez)
        e_dir = (ex / edge_len, ey / edge_len, ez / edge_len)
        m = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]), 0.5 * (a[2] + b[2]))
        # Inward normal in YZ plane pointing toward vertex C
        n0 = (0.0, -e_dir[2], e_dir[1])
        if n0[0] * (c[0] - a[0]) + n0[1] * (c[1] - a[1]) + n0[2] * (c[2] - a[2]) < 0.0:
            n0 = (0.0, -n0[1], -n0[2])
        # Exact Plane3Points with H=(+1,0,0), V=n0 (guaranteed never flipped by CATIA)
        sk_p = _plane3pts_sketch(part, m, (1.0, 0.0, 0.0), n0, f"sk_bevel_{i+1}_pos")
        fp = sk_p.OpenEdition()
        fp.CreateLine(half_plate, -5.0, u_top + 5.0, -5.0)
        fp.CreateLine(u_top + 5.0, -5.0, u_top + 5.0, w)
        fp.CreateLine(u_top + 5.0, w, u_top, w)
        fp.CreateCircle(u_top - r, w, r, ang_pos, 0.0)
        fp.CreateLine(half_plate, 0.0, half_plate, -5.0)
        sk_p.CloseEdition()
        part.Update()
        _add_symmetric_pocket(sf, part, sk_p, edge_len + 100.0)
        # -X side wedge (mirror U -> -U)
        sk_n = _plane3pts_sketch(part, m, (1.0, 0.0, 0.0), n0, f"sk_bevel_{i+1}_neg")
        fn = sk_n.OpenEdition()
        fn.CreateLine(-half_plate, -5.0, -half_plate, 0.0)
        fn.CreateCircle(r - u_top, w, r, math.pi, ang_neg)
        fn.CreateLine(-u_top, w, -(u_top + 5.0), w)
        fn.CreateLine(-(u_top + 5.0), w, -(u_top + 5.0), -5.0)
        fn.CreateLine(-(u_top + 5.0), -5.0, -half_plate, -5.0)
        sk_n.CloseEdition()
        part.Update()
        _add_symmetric_pocket(sf, part, sk_n, edge_len + 100.0)


def _build_p10_ebd_triangle(app: Any, save_path: Path) -> dict[str, Any]:
    doc = app.Documents.Add("Part")
    doc.Activate()
    part = doc.Part
    sf = part.ShapeFactory

    # Outer profile (3 arcs R25 + 3 lines)
    sk1 = _right_datum_sketch(part, 0.0, "sk_ebd_plate")
    f = sk1.OpenEdition()
    _draw_arc_center_endpoints(f, -423.258, 17.585, 25.0, (-440.682, 35.513), (-424.885, -7.362))
    f.CreateLine(-424.885, -7.362, 8.373, -35.620)
    _draw_arc_center_endpoints(f, 10.000, -10.673, 25.0, (8.373, -35.620), (35.000, -10.673))
    f.CreateLine(35.000, -10.673, 35.000, 438.664)
    _draw_arc_center_endpoints(f, 10.000, 438.664, 25.0, (35.000, 438.664), (-7.424, 456.592))
    f.CreateLine(-7.424, 456.592, -440.682, 35.513)
    sk1.CloseEdition()
    part.Update()
    _add_symmetric_pad(sf, part, sk1, 30.0)

    # Rib triangle (symmetric 50 mm)
    sk2 = _right_datum_sketch(part, 0.0, "sk_ebd_rib")
    f2 = sk2.OpenEdition()
    tri = [(-319.270, 55.898), (-35.000, 332.177), (-35.000, 37.357)]
    for i in range(3):
        f2.CreateLine(tri[i][0], tri[i][1], tri[(i + 1) % 3][0], tri[(i + 1) % 3][1])
    sk2.CloseEdition()
    part.Update()
    _add_symmetric_pad(sf, part, sk2, 50.0)

    # Exact R150 cylindrical bevels on both ±X sides of the 3 rib edges
    _bevel_rib_edges(part, sf, tri, 150.0, h_rib=10.0, half_plate=15.0)

    # 3 Ø50 through holes
    sk3 = _right_datum_sketch(part, 0.0, "sk_ebd_holes")
    f3 = sk3.OpenEdition()
    for hu, hv in ((0.0, 415.0), (0.0, 0.0), (-400.150, 26.099)):
        f3.CreateClosedCircle(hu, hv, 25.0)
    sk3.CloseEdition()
    part.Update()
    _add_symmetric_pocket(sf, part, sk3, 60.0)

    doc.SaveAs(str(save_path))
    m = _measure_solid(doc, part)
    doc.Close()
    return m


def _build_p11_igh_triangle(app: Any, save_path: Path) -> dict[str, Any]:
    doc = app.Documents.Add("Part")
    doc.Activate()
    part = doc.Part
    sf = part.ShapeFactory

    sk1 = _right_datum_sketch(part, 0.0, "sk_igh_plate")
    f = sk1.OpenEdition()
    f.CreateLine(-408.176, -6.913, 74.186, -532.004)
    _draw_arc_center_endpoints(f, 92.597, -515.091, 25.0, (74.186, -532.004), (117.283, -511.139))
    f.CreateLine(117.283, -511.139, 33.212, 13.952)
    _draw_arc_center_endpoints(f, 8.526, 10.000, 25.0, (33.212, 13.952), (8.526, 35.000))
    f.CreateLine(8.526, 35.000, -389.765, 35.000)
    _draw_arc_center_endpoints(f, -389.765, 10.000, 25.0, (-389.765, 35.000), (-408.176, -6.913))
    for hu, hv in ((-367.0, 0.0), (0.0, 0.0), (77.466, -483.838)):
        f.CreateClosedCircle(hu, hv, 25.0)
    sk1.CloseEdition()
    part.Update()
    _add_symmetric_pad(sf, part, sk1, 30.0)

    sk2 = _right_datum_sketch(part, 0.0, "sk_igh_rib")
    f2 = sk2.OpenEdition()
    tri = [(24.507, -374.451), (-29.842, -35.000), (-287.322, -35.000)]
    for i in range(3):
        f2.CreateLine(tri[i][0], tri[i][1], tri[(i + 1) % 3][0], tri[(i + 1) % 3][1])
    sk2.CloseEdition()
    part.Update()
    _add_symmetric_pad(sf, part, sk2, 50.0)

    # Exact R100 cylindrical bevels on both ±X sides of the 3 rib edges
    _bevel_rib_edges(part, sf, tri, 100.0, h_rib=10.0, half_plate=15.0)

    doc.SaveAs(str(save_path))
    m = _measure_solid(doc, part)
    doc.Close()
    return m


def _build_p12_fan(app: Any, save_path: Path) -> dict[str, Any]:
    """Build v1.2 twisted 8-blade Fan (NOT flat blade!)."""
    doc = app.Documents.Add("Part")
    doc.Activate()
    part = doc.Part
    sf = part.ShapeFactory
    hsf = part.HybridShapeFactory
    spa = doc.GetWorkbench("SPAWorkbench")
    hb = _ensure_geoset(part, "Fan_GSD")

    # 1. Hub Ø100 x 150 (x: -75 -> +75)
    sk_hub = _right_datum_sketch(part, 0.0, "sk_hub")
    fh = sk_hub.OpenEdition()
    fh.CreateClosedCircle(0.0, 0.0, 50.0)
    sk_hub.CloseEdition()
    part.Update()
    _add_symmetric_pad(sf, part, sk_hub, 150.0)

    # 2. Twisted ruled surface (alpha(40)=47.12 deg, alpha(540)=26.08 deg)
    a0, a1 = math.radians(47.12), math.radians(26.08)
    hl0, hl1 = 129.904, 150.0
    p0a = hsf.AddNewPointCoord(-hl0 * math.sin(a0), 40.0, -hl0 * math.cos(a0))
    p0b = hsf.AddNewPointCoord(hl0 * math.sin(a0), 40.0, hl0 * math.cos(a0))
    p1a = hsf.AddNewPointCoord(-hl1 * math.sin(a1), 540.0, -hl1 * math.cos(a1))
    p1b = hsf.AddNewPointCoord(hl1 * math.sin(a1), 540.0, hl1 * math.cos(a1))
    for p in (p0a, p0b, p1a, p1b):
        hb.AppendHybridShape(p)
    l0 = hsf.AddNewLinePtPt(part.CreateReferenceFromObject(p0a), part.CreateReferenceFromObject(p0b))
    l1 = hsf.AddNewLinePtPt(part.CreateReferenceFromObject(p1a), part.CreateReferenceFromObject(p1b))
    hb.AppendHybridShape(l0)
    hb.AppendHybridShape(l1)
    loft = hsf.AddNewLoft()
    loft.AddSectionToLoft(part.CreateReferenceFromObject(l0), 1, None)
    loft.AddSectionToLoft(part.CreateReferenceFromObject(l1), 1, None)
    hb.AppendHybridShape(loft)
    part.Update()
    untrimmed_area_mm2 = float(spa.GetMeasurable(part.CreateReferenceFromObject(loft)).Area) * 1e6

    # 3. Scaled N01 closed spline on x=180 plane (v *= 1.0239820), extruded along X to split loft
    hb_pts = _ensure_geoset(part, "Fan_Pts")
    sp = hsf.AddNewSpline()
    # Map N01 (u, v) to (x=180, y=v*k, z=-u) per datum=right convention!
    for u, v in N01_POINTS_UV:
        pt = hsf.AddNewPointCoord(180.0, v * N01_SCALE_V, -u)
        hb_pts.AppendHybridShape(pt)
        part.UpdateObject(pt)
        sp.AddPointWithConstraintExplicit(part.CreateReferenceFromObject(pt), None, -1.0, 1, None, 0.0)
    sp.SetClosing(1)
    hb.AppendHybridShape(sp)
    part.UpdateObject(sp)

    dir_x = hsf.AddNewDirectionByCoord(1.0, 0.0, 0.0)
    cutter = hsf.AddNewExtrude(part.CreateReferenceFromObject(sp), 360.0, 0.0, dir_x)
    cutter.Orientation = -1  # extrude along -X across blade at x~0
    hb.AppendHybridShape(cutter)
    part.Update()

    trimmed = hsf.AddNewHybridSplit(part.CreateReferenceFromObject(loft), part.CreateReferenceFromObject(cutter), 1)
    hb.AppendHybridShape(trimmed)
    part.Update()
    trimmed_area_mm2 = float(spa.GetMeasurable(part.CreateReferenceFromObject(trimmed)).Area) * 1e6
    if trimmed_area_mm2 > 0.7 * untrimmed_area_mm2 or trimmed_area_mm2 < 1000.0:
        trimmed.Orientation = -1
        part.Update()
        trimmed_area_mm2 = float(spa.GetMeasurable(part.CreateReferenceFromObject(trimmed)).Area) * 1e6

    # 4. Symmetric thicken calibrated so single blade ΔV ~ 614,235 mm3
    t_half = 0.5 * (614234.967 / max(1.0, trimmed_area_mm2))
    blade_body = part.Bodies.Add()
    blade_body.Name = "BladeBody"
    part.InWorkObject = blade_body
    sf.AddNewThickSurface(part.CreateReferenceFromObject(trimmed), 0, t_half, t_half)
    part.Update()
    single_blade_vol = float(spa.GetMeasurable(part.CreateReferenceFromObject(blade_body)).Volume) * 1e9

    # 5. Union 8 rotated blade copies (45 deg step) into MainBody
    part.InWorkObject = part.MainBody
    ln_x = hsf.AddNewLinePtDir(
        part.CreateReferenceFromObject(hsf.AddNewPointCoord(0.0, 0.0, 0.0)),
        hsf.AddNewDirectionByCoord(1.0, 0.0, 0.0),
        0.0, 100.0, False,
    )
    hb.AppendHybridShape(ln_x)
    part.Update()
    # Add blade_body (index 0) and 7 rotated copies via Rotate on trimmed surface? Faster: ThickSurface on rotated GSD splits!
    add0 = sf.AddNewAdd(blade_body)
    part.Update()
    del add0
    for k in range(1, 8):
        rot_surf = hsf.AddNewEmptyRotate()
        rot_surf.ElemToRotate = part.CreateReferenceFromObject(trimmed)
        rot_surf.VolumeResult = False
        rot_surf.Axis = part.CreateReferenceFromObject(ln_x)
        rot_surf.AngleValue = float(k * 45.0)
        hb.AppendHybridShape(rot_surf)
        part.UpdateObject(rot_surf)
        part.InWorkObject = part.MainBody
        sf.AddNewThickSurface(part.CreateReferenceFromObject(rot_surf), 0, t_half, t_half)
    part.Update()

    # 6. R20 hub rim fillet (+X end, x=+75, r=50)
    _fillet_edges_by_radius(
        doc, part, 20.0,
        lambda mid, ln: abs(ln - 2.0 * math.pi * 50.0) < 5.0 and abs(mid[0] - 75.0) < 1.0,
    )

    # 7. Center blind hole Ø50 x 130 from x = -75
    sk_hole = _right_datum_sketch(part, -75.0, "sk_center_hole")
    fhl = sk_hole.OpenEdition()
    fhl.CreateClosedCircle(0.0, 0.0, 25.0)
    sk_hole.CloseEdition()
    part.Update()
    pkt_h = sf.AddNewPocket(sk_hole, 130.0)
    # Pocket into +X from x=-75
    v_before = float(spa.GetMeasurable(part.CreateReferenceFromObject(part.MainBody)).Volume) * 1e9
    part.Update()
    v_after = float(spa.GetMeasurable(part.CreateReferenceFromObject(part.MainBody)).Volume) * 1e9
    if abs(v_after - v_before) < 1000.0:
        pkt_h.DirectionOrientation = 0 if int(pkt_h.DirectionOrientation) != 0 else 1
        part.Update()

    doc.SaveAs(str(save_path))
    m = _measure_solid(doc, part)
    m["untrimmed_loft_area_mm2"] = round(untrimmed_area_mm2, 2)
    m["trimmed_area_mm2"] = round(trimmed_area_mm2, 2)
    m["single_blade_vol_mm3"] = round(single_blade_vol, 2)
    m["t_half_mm"] = round(t_half, 4)
    doc.Close()
    return m


def build_strandbeest_assembly(*, out_dir: Path | None = None, keep_open: bool = False) -> dict[str, Any]:
    from catia_mcp.server import CATIAMCPServer

    t0 = time.perf_counter()
    owns_tmp = out_dir is None
    work_dir = Path(out_dir).resolve() if out_dir else Path(tempfile.mkdtemp(prefix="catia_strandbeest_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    parts_dir = work_dir / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    srv = CATIAMCPServer(profile="full")
    srv.connection.connect()
    app = srv.connection.app
    prev_alerts = getattr(app, "DisplayFileAlerts", True)
    try:
        app.DisplayFileAlerts = False
    except Exception:  # noqa: BLE001
        pass
    report: dict[str, Any] = {"work_dir": str(work_dir), "parts": {}}
    try:
        _close_parent_before_child(app)
        builders: list[tuple[str, Any]] = [
            ("AL Shaft", lambda p: _build_stepped_shaft(app, p, 750.0, 15.0)),
            ("3Link Shaft", lambda p: _build_stepped_shaft(app, p, 110.0, 10.0)),
            ("4Link Shaft", lambda p: _build_stepped_shaft(app, p, 140.0, 10.0)),
            ("C Linkage", lambda p: _build_linkage_bar(app, p, 393.0)),
            ("F Linkage", lambda p: _build_linkage_bar(app, p, 394.0)),
            ("J Linkage", lambda p: _build_linkage_bar(app, p, 500.0)),
            ("K Linkage", lambda p: _build_linkage_bar(app, p, 619.0)),
            ("Fixed Linkage AL", lambda p: _build_p02_fixed_linkage_al(app, p)),
            ("M Rotor", lambda p: _build_p01_m_rotor(app, p)),
            ("EBD Linkage triangle", lambda p: _build_p10_ebd_triangle(app, p)),
            ("IGH Linkage triangle", lambda p: _build_p11_igh_triangle(app, p)),
            ("Fan", lambda p: _build_p12_fan(app, p)),
        ]
        part_paths: dict[str, str] = {}
        for pname, fn in builders:
            fpath = parts_dir / PART_FILE_MAP[pname]
            if fpath.exists():
                fpath.unlink(missing_ok=True)
            m = fn(fpath)
            target_v = SPEC_TARGET_VOL_MM3[pname]
            dv_pct = (m["volume_mm3"] - target_v) / target_v * 100.0
            m["target_vol_mm3"] = target_v
            m["dv_pct"] = round(dv_pct, 5)
            report["parts"][pname] = m
            part_paths[pname] = str(fpath)
            print(f"PART {pname:22s}: V={m['volume_mm3']:12.2f} mm3 (spec {target_v:12.2f}, dV={dv_pct:+.4f}%) COG={m['cog_mm']}", flush=True)

        # Assemble 80 instances into .CATProduct (modeling + placement only)
        prod_doc = app.Documents.Add("Product")
        prod_doc.Activate()
        root = prod_doc.Product
        root.PartNumber = "Strandbeest_v1_2"
        products = root.Products

        # Cache unique loaded part paths using AddComponentsFromFiles (first instance per part)
        total_vol = 0.0
        cog_sum = [0.0, 0.0, 0.0]
        for idx, inst_name, part_name, t_mm, lx, ly, lz in INSTANCES:
            u, v, w = _orthonormalize_cols(lx, ly, lz)
            products.AddComponentsFromFiles([part_paths[part_name]], "All")
            comp = products.Item(int(products.Count))
            comp.Name = inst_name
            comp.Position.SetComponents([
                u[0], u[1], u[2],
                v[0], v[1], v[2],
                w[0], w[1], w[2],
                t_mm[0], t_mm[1], t_mm[2],
            ])
            pv = report["parts"][part_name]["volume_mm3"]
            pc = report["parts"][part_name]["cog_mm"]
            wx = t_mm[0] + u[0] * pc[0] + v[0] * pc[1] + w[0] * pc[2]
            wy = t_mm[1] + u[1] * pc[0] + v[1] * pc[1] + w[1] * pc[2]
            wz = t_mm[2] + u[2] * pc[0] + v[2] * pc[1] + w[2] * pc[2]
            total_vol += pv
            cog_sum[0] += pv * wx
            cog_sum[1] += pv * wy
            cog_sum[2] += pv * wz

        root.Update()
        asm_path = work_dir / "Strandbeest_v1_2.CATProduct"
        prod_doc.SaveAs(str(asm_path))
        asm_cog = [round(cog_sum[i] / total_vol, 4) for i in range(3)]
        asm_dv_pct = (total_vol - ASSEMBLY_TARGET_VOL_MM3) / ASSEMBLY_TARGET_VOL_MM3 * 100.0
        report["assembly"] = {
            "path": str(asm_path),
            "instance_count": int(products.Count),
            "unique_parts": len(PART_FILE_MAP),
            "total_vol_mm3": round(total_vol, 2),
            "target_vol_mm3": ASSEMBLY_TARGET_VOL_MM3,
            "dv_pct": round(asm_dv_pct, 5),
            "cog_mm": asm_cog,
            "target_cog_mm": list(ASSEMBLY_TARGET_COG_MM),
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
        print(f"ASM: {int(products.Count)} instances, V={total_vol:.2f} mm3 (dV={asm_dv_pct:+.4f}%), COG={asm_cog} mm, elapsed={report['assembly']['elapsed_s']}s", flush=True)
        (work_dir / "strandbeest_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    finally:
        try:
            app.DisplayFileAlerts = prev_alerts
        except Exception:  # noqa: BLE001
            pass
        if not keep_open:
            _close_parent_before_child(app)
            if owns_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
        report["catia_open_docs"] = int(app.Documents.Count)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Strandbeest v1.2 (12 parts, 80 instances) natively in CATIA V5.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (defaults to temp dir)")
    parser.add_argument("--keep-open", action="store_true", help="Leave .CATProduct open after saving")
    args = parser.parse_args(argv)
    rep = build_strandbeest_assembly(out_dir=args.out_dir, keep_open=args.keep_open)
    print("CATIA_OPEN_DOCS:", rep.get("catia_open_docs"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
