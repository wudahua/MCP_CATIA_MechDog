"""Offline tests for the 6-part, 29-instance Inline-4 Engine showcase example."""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

from tests.test_argument_envelopes import scan_bare_raises
from tests.test_server_gate_offline_tools_2026_12_12 import bare_tools


def _load_example():
    path = Path(__file__).resolve().parent.parent / "examples" / "07_inline4_engine_assembly.py"
    spec = importlib.util.spec_from_file_location("inline4_example", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_inline4_metadata_and_info_cli(capsys) -> None:
    mod = _load_example()
    assert mod.main(["--info"]) == 0
    out = capsys.readouterr().out
    assert "6 parts" in out
    assert "29 instances" in out
    assert len(mod.PART_GROUND_TRUTH) == 6
    assert len(mod.INSTANCES) == 29


def test_inline4_transforms_are_proper_rotations_and_rings_coaxial() -> None:
    mod = _load_example()
    counts: dict[str, int] = {}
    parsed = []
    for inst in mod.INSTANCES:
        pid = inst["part"]
        counts[pid] = counts.get(pid, 0) + 1
        vals = inst["transform_13"]
        assert len(vals) == 13
        assert vals[12] == 1.0
        # Column-major rotation matrix
        rot = [
            [vals[0], vals[3], vals[6]],
            [vals[1], vals[4], vals[7]],
            [vals[2], vals[5], vals[8]],
        ]
        det = (
            rot[0][0] * (rot[1][1] * rot[2][2] - rot[1][2] * rot[2][1])
            - rot[0][1] * (rot[1][0] * rot[2][2] - rot[1][2] * rot[2][0])
            + rot[0][2] * (rot[1][0] * rot[2][1] - rot[1][1] * rot[2][0])
        )
        assert abs(det - 1.0) < 1e-6, (inst["id"], det)
        for i in range(3):
            for j in range(3):
                dot = sum(rot[k][i] * rot[k][j] for k in range(3))
                exp = 1.0 if i == j else 0.0
                assert abs(dot - exp) < 1e-5, (inst["id"], i, j, dot)
        parsed.append((inst["id"], pid, rot, [v * 1000.0 for v in vals[9:12]]))

    assert counts == {"P01": 4, "P02": 1, "P03": 12, "P04": 4, "P05": 4, "P06": 4}

    pistons = [(cid, R, T) for cid, pid, R, T in parsed if pid == "P01"]
    rings = [(cid, R, T) for cid, pid, R, T in parsed if pid == "P03"]
    for _rcid, rR, rT in rings:
        ry = (rR[0][1], rR[1][1], rR[2][1])
        best_dist = float("inf")
        best_ang = 999.0
        for _pcid, pR, pT in pistons:
            py = (pR[0][1], pR[1][1], pR[2][1])
            d = [rT[i] - pT[i] for i in range(3)]
            cross = (
                d[1] * py[2] - d[2] * py[1],
                d[2] * py[0] - d[0] * py[2],
                d[0] * py[1] - d[1] * py[0],
            )
            axis_dist = math.sqrt(sum(c * c for c in cross))
            dot = max(-1.0, min(1.0, sum(ry[i] * py[i] for i in range(3))))
            ang = math.degrees(math.acos(abs(dot)))
            if axis_dist < best_dist:
                best_dist = axis_dist
                best_ang = ang
        assert best_dist < 0.01
        assert best_ang < 0.01


def test_zero_baseline_ast_gates_intact() -> None:
    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    assert bare_tools(tools_dir) == set()
    assert scan_bare_raises() == []
