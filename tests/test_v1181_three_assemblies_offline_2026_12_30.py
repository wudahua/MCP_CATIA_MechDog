# -*- coding: utf-8 -*-
"""Offline contract tests for v1.18.1 modeling-only native example scripts (13/14/15)."""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = REPO_ROOT / "examples"


def _load_example(filename: str) -> ModuleType:
    path = EXAMPLES_DIR / filename
    assert path.is_file(), f"Missing example script: {path}"
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _det3(cols: tuple[list[float], list[float], list[float]]) -> float:
    u, v, w = cols
    return (
        u[0] * (v[1] * w[2] - v[2] * w[1])
        - v[0] * (u[1] * w[2] - u[2] * w[1])
        + w[0] * (u[1] * v[2] - u[2] * v[1])
    )


def test_examples_have_no_hardcoded_workspace_paths() -> None:
    for name in (
        "13_strandbeest_mechanism_assembly.py",
        "14_hydraulic_cylinder_assembly.py",
        "15_curved_sunglasses_assembly.py",
        "README.md",
    ):
        text = (EXAMPLES_DIR / name).read_text(encoding="utf-8")
        assert "workbuddy" not in text.lower(), f"Hardcoded workspace path found in examples/{name}"
        assert "f:\\" not in text.lower(), f"Hardcoded F: drive path found in examples/{name}"


def test_examples_cli_defaults_and_flags() -> None:
    for name, fn_name in (
        ("13_strandbeest_mechanism_assembly.py", "build_strandbeest_assembly"),
        ("14_hydraulic_cylinder_assembly.py", "build_hydraulic_cylinder"),
        ("15_curved_sunglasses_assembly.py", "build_sunglasses"),
    ):
        src = (EXAMPLES_DIR / name).read_text(encoding="utf-8")
        assert "--out-dir" in src
        assert "--keep-open" in src
        assert "tempfile.mkdtemp" in src
        mod = _load_example(name)
        assert callable(getattr(mod, fn_name))
        assert callable(mod.main)


def test_strandbeest_v12_invariants_offline() -> None:
    mod = _load_example("13_strandbeest_mechanism_assembly.py")
    assert len(mod.SPEC_TARGET_VOL_MM3) == 12
    assert len(mod.PART_FILE_MAP) == 12
    assert len(mod.INSTANCES) == 80
    assert abs(mod.N01_SCALE_V - 1.0239820) < 1e-7
    assert len(mod.N01_POINTS_UV) == 81
    for idx, inst_name, part_name, t_mm, lx, ly, lz in mod.INSTANCES:
        assert part_name in mod.PART_FILE_MAP
        assert len(t_mm) == 3
        u, v, w = mod._orthonormalize_cols(lx, ly, lz)
        assert abs(_det3((u, v, w)) - 1.0) < 1e-6, f"Non-RH frame at {idx}:{inst_name}"


def test_hydraulic_cylinder_v25_poses_and_bolt_coaxiality() -> None:
    mod = _load_example("14_hydraulic_cylinder_assembly.py")
    assert len(mod.SPEC_TARGETS) == 9
    assert len(mod.ASSEMBLY_POSES) == 9

    # Hard assertion 1: Cylinder Body is identity at origin
    p01_name, p01_r, p01_t, _ = mod.ASSEMBLY_POSES[0]
    assert p01_name == "P01_Cylinder_Body"
    assert p01_r == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    assert p01_t == [0.0, 0.0, 0.0]

    # All 9 poses right-handed orthonormal + world COG check matches spec (-0.379, 0.032, 324.467)
    total_v = 0.0
    cg_sum = [0.0, 0.0, 0.0]
    for pname, r_mat, t_mm, (z0, z1) in mod.ASSEMBLY_POSES:
        u, v, w = mod._orthonormalize_cols(r_mat)
        assert abs(_det3((u, v, w)) - 1.0) < 1e-6, f"det != +1 for {pname}"
        tgt = mod.SPEC_TARGETS[pname]
        pv = tgt["vol"]
        pc = tgt["cog"]
        wx = t_mm[0] + u[0] * pc[0] + v[0] * pc[1] + w[0] * pc[2]
        wy = t_mm[1] + u[1] * pc[0] + v[1] * pc[1] + w[1] * pc[2]
        wz = t_mm[2] + u[2] * pc[0] + v[2] * pc[1] + w[2] * pc[2]
        assert z0 - 0.1 <= wz <= z1 + 0.1, f"{pname} world z={wz} outside [{z0}, {z1}]"
        total_v += pv
        cg_sum[0] += pv * wx
        cg_sum[1] += pv * wy
        cg_sum[2] += pv * wz

    asm_cog = [cg_sum[i] / total_v for i in range(3)]
    assert abs(total_v - mod.ASSEMBLY_TARGET_VOL_MM3) < 1.0
    for i in range(3):
        assert abs(asm_cog[i] - mod.ASSEMBLY_TARGET_COG_MM[i]) < 0.05

    # Verify R23/R30 12-bolt-hole coaxiality between P05 and P06 (< 0.02 deg)
    u5, v5, w5 = mod._orthonormalize_cols(mod.ASSEMBLY_POSES[6][1])
    u6, v6, w6 = mod._orthonormalize_cols(mod.ASSEMBLY_POSES[7][1])
    ang5 = sorted(
        math.degrees(math.atan2(
            v5[1] * math.cos(math.radians(-1.575 + k * 30.0)) + w5[1] * math.sin(math.radians(-1.575 + k * 30.0)),
            v5[0] * math.cos(math.radians(-1.575 + k * 30.0)) + w5[0] * math.sin(math.radians(-1.575 + k * 30.0)),
        )) % 360.0
        for k in range(12)
    )
    ang6 = sorted(
        math.degrees(math.atan2(
            u6[1] * math.cos(math.radians(91.4156 + k * 30.0)) + v6[1] * math.sin(math.radians(91.4156 + k * 30.0)),
            u6[0] * math.cos(math.radians(91.4156 + k * 30.0)) + v6[0] * math.sin(math.radians(91.4156 + k * 30.0)),
        )) % 360.0
        for k in range(12)
    )
    max_err = max(min(abs(a - b), 360.0 - abs(a - b)) for a, b in zip(ang5, ang6))
    assert max_err < 0.02, f"P05/P06 bolt hole mismatch: {max_err:.4f} deg"


def test_sunglasses_v14_bspline_definitions_offline() -> None:
    mod = _load_example("15_curved_sunglasses_assembly.py")
    assert len(mod.N01_CTRL) + 4 == len(mod.N01_KNOTS)
    assert len(mod.N02_CTRL) + 4 == len(mod.N02_KNOTS)
    assert len(mod.N04_CTRL) + 4 == len(mod.N04_KNOTS)
    assert len(mod.N05_CTRL) + 4 == len(mod.N05_KNOTS)
    assert len(mod.N03_CTRL) + 1 == len(mod.N03_BREAK_KNOTS)

    n01 = mod._eval_bspline_open(mod.N01_CTRL, mod.N01_KNOTS, 24)
    n02 = mod._eval_bspline_open(mod.N02_CTRL, mod.N02_KNOTS, 16)
    n03 = mod._eval_bspline_periodic(mod.N03_CTRL, mod.N03_BREAK_KNOTS, 36)
    n04 = mod._eval_bspline_open(mod.N04_CTRL, mod.N04_KNOTS, 24)
    n05 = mod._eval_bspline_open(mod.N05_CTRL, mod.N05_KNOTS, 40)
    assert n01[0] == (0.0, -24.0) and n01[-1] == (72.5, -19.0)
    assert n02[0] == (72.5, -5.0) and n02[-1] == (0.0, -5.0)
    assert len(n03) == 36
    assert n04[0] == (69.0, 8.0) and n04[-1] == (38.0, 140.0)
    assert n05[0] == (14.0, -19.0) and n05[-1] == (14.0, -5.0)
    assert abs(sum(b["vol"] for b in mod.SPEC_TARGETS["bodies"].values()) - mod.SPEC_TARGETS["total_vol_mm3"]) < 0.01
