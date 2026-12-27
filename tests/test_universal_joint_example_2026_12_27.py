"""Offline checks for the 6-part, 19-instance Cross Joint showcase."""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EX_SCRIPT = REPO_ROOT / "examples" / "05_universal_joint_full_assembly.py"


def _load_example():
    spec = importlib.util.spec_from_file_location("uj_example", EX_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_info_flag(capsys):
    mod = _load_example()
    assert mod.main(["--info"]) == 0
    out = capsys.readouterr().out
    assert "19 instances" in out and "279162.0" in out


def test_19_transforms_orthonormal_and_proper():
    mod = _load_example()
    assert len(mod.INSTANCES) == 19
    counts = {}
    for inst in mod.INSTANCES:
        counts[inst["part"]] = counts.get(inst["part"], 0) + 1
        x, y, z = inst["X"], inst["Y"], inst["Z"]
        for v in (x, y, z):
            assert abs(math.sqrt(sum(c * c for c in v)) - 1.0) < 1e-4
        assert abs(sum(x[i] * y[i] for i in range(3))) < 1e-4
        assert abs(sum(y[i] * z[i] for i in range(3))) < 1e-4
        assert abs(sum(z[i] * x[i] for i in range(3))) < 1e-4
        # Right-handed determinant == +1
        cx = (x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0])
        det = sum(cx[i] * z[i] for i in range(3))
        assert abs(det - 1.0) < 1e-4
    assert counts == {"P01": 2, "P02": 1, "P03": 4, "P04": 2, "P05": 8, "P06": 2}


def test_txt_section8_anchor_closure():
    mod = _load_example()
    by_id = {i["id"]: i for i in mod.INSTANCES}
    # Anchor a: P01 local (0, 0, -39.5) on I001 & I002 meet at (4.1936, 54.9683, 39.1938)
    a1 = mod._transform_point(by_id["I001"], (0.0, 0.0, -39.5))
    a2 = mod._transform_point(by_id["I002"], (0.0, 0.0, -39.5))
    assert math.dist(a1, (4.1936, 54.9683, 39.1938)) < 0.002
    assert math.dist(a2, (4.1936, 54.9683, 39.1938)) < 0.002
    # Anchor d: P06 local (-130, 0, 0) on I018 -> (4.1936, 54.9683, 78.6938)
    d = mod._transform_point(by_id["I018"], (-130.0, 0.0, 0.0))
    assert math.dist(d, (4.1936, 54.9683, 78.6938)) < 0.002
    # Working angle between P01-1 Z and P01-2 (-Z) is ~7.248 deg
    z1 = by_id["I001"]["Z"]
    z2 = by_id["I002"]["Z"]
    dot = -(z1[0] * z2[0] + z1[1] * z2[1] + z1[2] * z2[2])
    angle_deg = math.degrees(math.acos(max(-1.0, min(1.0, dot))))
    assert abs(angle_deg - 7.248) < 0.05
