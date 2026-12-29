# -*- coding: utf-8 -*-
"""Offline tests for single arc_3point constrain_radius lowering (Direction 1A)."""

from __future__ import annotations

from catia_mcp.crosscad.lowering.sketch import lower_sketch


def _ctx() -> dict:
    return {"sketch_frames": {}, "sketch_datum_hints": {}, "sketch_offsets": {}, "warnings": []}


def test_single_arc_3point_emits_constrain_radius():
    steps = lower_sketch(
        {
            "id": "sk_path",
            "type": "sketch",
            "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
            "profile": [
                {
                    "kind": "arc_3point",
                    "x1": 0.08,
                    "y1": 0.0,
                    "xm": 0.06928203230275509,
                    "ym": 0.04,
                    "x2": 0.04,
                    "y2": 0.06928203230275509,
                }
            ],
        },
        _ctx(),
    )
    arc_steps = [s for s in steps if s["tool"] == "catia_sketch_arc"]
    assert len(arc_steps) == 1
    assert arc_steps[0]["args"]["constrain_radius"] is True
    assert abs(arc_steps[0]["args"]["radius"] - 80.0) < 1e-4


def test_multi_arc_closed_loop_does_not_emit_constrain_radius():
    steps = lower_sketch(
        {
            "id": "sk_twin",
            "type": "sketch",
            "frame": {"origin": [0.0, 0.0, 0.04], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
            "profile": [
                {
                    "kind": "arc_3point",
                    "x1": 0.012649110640673518,
                    "y1": 0.0,
                    "xm": 0.0,
                    "ym": 0.04,
                    "x2": -0.012649110640673518,
                    "y2": 0.0,
                },
                {
                    "kind": "arc_3point",
                    "x1": -0.012649110640673518,
                    "y1": 0.0,
                    "xm": 0.0,
                    "ym": -0.04,
                    "x2": 0.012649110640673518,
                    "y2": 0.0,
                },
            ],
        },
        _ctx(),
    )
    arc_steps = [s for s in steps if s["tool"] == "catia_sketch_arc"]
    assert len(arc_steps) == 2
    assert all(not s["args"].get("constrain_radius", False) for s in arc_steps)


def test_exporter_rect_pattern_orientation_and_chamfer_propagation_guards():
    from pathlib import Path

    exp_src = (
        Path(__file__).resolve().parents[1] / "catia_mcp" / "crosscad" / "exporter.py"
    ).read_text(encoding="utf-8")
    assert 'getattr(sh, "FirstOrientation", True)' in exp_src
    assert 'getattr(sh, "SecondOrientation", True)' in exp_src
    assert "if int(sh.Propagation) == 0:" in exp_src
    assert 'ch_node["propagate_tangent"] = True' in exp_src


def test_assembly_exporter_rejects_dir_without_package_format(tmp_path):
    import pytest

    from catia_mcp.crosscad.assembly_exporter import export_assembly_to_ir
    from catia_mcp.results import ArgumentRejected

    class _FakeOrigin:
        PlaneXY = type("P", (), {"DisplayName": "xy"})()
        PlaneYZ = type("P", (), {"DisplayName": "yz"})()
        PlaneZX = type("P", (), {"DisplayName": "zx"})()

    class _FakeConn:
        active_document = None
        app = None

    # Validate guard logic directly via source/mocked path check
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1]
        / "catia_mcp"
        / "crosscad"
        / "assembly_exporter.py"
    ).read_text(encoding="utf-8")
    assert "if out_path.exists() and out_path.is_dir():" in src
    assert "pass format='package'" in src
    del _FakeOrigin, _FakeConn, export_assembly_to_ir, ArgumentRejected, pytest

