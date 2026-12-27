"""Offline checks for the 5-part, 13-instance Five-Flower Mechanism showcase."""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EX_SCRIPT = REPO_ROOT / "examples" / "06_five_flower_mechanism_assembly.py"


def _load():
    spec = importlib.util.spec_from_file_location("ff_example", EX_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_info_flag(capsys) -> None:
    mod = _load()
    assert mod.main(["--info"]) == 0
    out = capsys.readouterr().out
    assert "13 instances" in out and "1520.573" in out


def test_13_active_matrices_orthonormal_and_proper() -> None:
    mod = _load()
    assert len(mod.INSTANCES) == 13
    counts: dict[str, int] = {}
    for inst in mod.INSTANCES:
        counts[inst["part"]] = counts.get(inst["part"], 0) + 1
        a = inst["A"]
        # Columns represent local X, Y, Z axes in root frame
        cols = [(a[0][j], a[1][j], a[2][j]) for j in range(3)]
        for c in cols:
            assert abs(math.sqrt(sum(v * v for v in c)) - 1.0) < 1e-5
        assert abs(sum(cols[0][i] * cols[1][i] for i in range(3))) < 1e-5
        assert abs(sum(cols[1][i] * cols[2][i] for i in range(3))) < 1e-5
        assert abs(sum(cols[2][i] * cols[0][i] for i in range(3))) < 1e-5
        cross = (
            cols[0][1] * cols[1][2] - cols[0][2] * cols[1][1],
            cols[0][2] * cols[1][0] - cols[0][0] * cols[1][2],
            cols[0][0] * cols[1][1] - cols[0][1] * cols[1][0],
        )
        det = sum(cross[i] * cols[2][i] for i in range(3))
        assert abs(det - 1.0) < 1e-5
        # Drive links P05 carry Rx(180°) flip -> det(2x2) == -1 while det(3x3) == +1
        if inst["part"] == "P05":
            det2 = a[0][0] * a[1][1] - a[0][1] * a[1][0]
            assert abs(det2 + 1.0) < 1e-5
    assert counts == {"P01": 5, "P02": 1, "P03": 1, "P04": 1, "P05": 5}
