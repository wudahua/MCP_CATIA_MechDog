# -*- coding: utf-8 -*-
"""Offline tests for Profile 1.3 surface/thicken/mirror_body export helpers."""

from __future__ import annotations

from pathlib import Path

from crosscad_ir import validate as cx_validate

from catia_mcp.crosscad.exporter import (
    _build_mirror_export_node,
    _classify_thick_surface_sides,
)


def test_classify_thick_surface_sides():
    assert _classify_thick_surface_sides(2.0, 2.0, 0) == ("both", 2.0, None)
    assert _classify_thick_surface_sides(2.0, 0.0, 0) == ("side1", 2.0, None)
    assert _classify_thick_surface_sides(2.0, 0.0, 1) == ("side2", 2.0, None)
    assert _classify_thick_surface_sides(0.0, 2.0, 0) == ("side2", 2.0, None)
    assert _classify_thick_surface_sides(0.0, 2.0, 1) == ("side1", 2.0, None)
    assert _classify_thick_surface_sides(2.0, 1.0, 0) == (
        None,
        0.0,
        "THICK_SURFACE_ASYMMETRIC_UNSUPPORTED",
    )
    assert _classify_thick_surface_sides(0.0, 0.0, 0) == (
        None,
        0.0,
        "THICK_SURFACE_ZERO_THICKNESS",
    )


def test_build_mirror_export_node_respects_schema_version():
    n13 = _build_mirror_export_node("mirror_1", "top", ["comb_1"], "crosscad-ir/1.3")
    assert n13 == {
        "id": "mirror_1",
        "type": "mirror_body",
        "plane": {"datum": "top"},
        "bodies": ["comb_1"],
        "merge_solids": True,
    }
    n11 = _build_mirror_export_node("mirror_1", "top", ["comb_1"], "crosscad-ir/1.1")
    assert n11 == {
        "id": "mirror_1",
        "type": "mirror",
        "plane": "top",
        "features": ["comb_1"],
    }


def test_synthetic_r2_04_export_graph_validates_in_profile_13():
    graph = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_prof",
                "type": "sketch",
                "ref": {"plane": {"origin": [0.08, 0.0, 0.0], "normal": [0.0, -1.0, 0.0]}},
                "frame": {"origin": [0.08, 0.0, 0.0], "xdir": [0.0, 0.0, 1.0], "ydir": [1.0, 0.0, 0.0]},
                "profile": [{"kind": "arc_3point", "x1": -0.015, "y1": 0.0, "xm": 0.0, "ym": 0.002, "x2": 0.015, "y2": 0.0}],
            },
            {
                "id": "sk_path",
                "type": "sketch",
                "ref": {"datum": "front"},
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "arc_3point", "x1": 0.08, "y1": 0.0, "xm": 0.069282032, "ym": 0.04, "x2": 0.04, "y2": 0.069282032}],
            },
            {"id": "surf_visor", "type": "surface_sweep", "sketch": "sk_prof", "path": "sk_path"},
            {
                "id": "sk_pln",
                "type": "sketch",
                "ref": {"plane": {"origin": [0.0, 0.0, 0.0], "normal": [0.707106781, -0.707106781, 0.0]}},
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [0.707106781, 0.707106781, 0.0], "ydir": [0.0, 0.0, 1.0]},
                "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.2, "height": 0.2}],
            },
            {"id": "sf_trim_pln", "type": "surface_planar", "sketch": "sk_pln"},
            {
                "id": "trim_visor",
                "type": "trim_surface",
                "surface_bodies": ["surf_visor"],
                "trim_tool": "sf_trim_pln",
                "keep": True,
                "keep_or_remove": "keep",
                "mutual": False,
                "pick_points": [[0.075758122, 0.031380041, 0.0]],
            },
            {"id": "thicken_1", "type": "thicken", "surface": "trim_visor", "thickness": 0.002, "side": "both"},
            {
                "id": "sk_arm",
                "type": "sketch",
                "ref": {"datum": "right", "offset": 0.060104076},
                "frame": {"origin": [0.060104076, 0.056568542, 0.0], "xdir": [0.0, 1.0, 0.0], "ydir": [0.0, 0.0, 1.0]},
                "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.004, "height": 0.008}],
            },
            {
                "id": "pad_arm",
                "type": "extrude",
                "sketch": "sk_arm",
                "operation": "boss",
                "end": "blind",
                "depth": 0.044,
                "reversed": True,
                "merge_result": False,
            },
            {"id": "comb_1", "type": "combine", "main_body": "thicken_1", "tool_bodies": ["pad_arm"], "combine_type": "add"},
            _build_mirror_export_node("mirror_1", "top", ["comb_1"], "crosscad-ir/1.3"),
        ],
    }
    rep = cx_validate(graph)
    assert rep.errors == [], rep.errors


def test_exporter_never_accesses_second_guide_crv():
    src = (
        Path(__file__).resolve().parents[1] / "catia_mcp" / "crosscad" / "exporter.py"
    ).read_text(encoding="utf-8")
    assert "SecondGuideCrv" not in src


def test_unwrap_extract_to_sketch_unwraps_extract_and_passes_through(monkeypatch):
    from catia_mcp.crosscad import exporter as exp

    class _FakeSketch:
        Name = "sk_sweep_prof"
        GeometricElements = object()

    class _FakeRef:
        DisplayName = "sk_sweep_prof"

    class _FakeExtract:
        Name = "提取.1"
        Elem = _FakeRef()

    class _FakePart:
        HybridBodies = type("HB", (), {"Count": 0})()

        def FindObjectByName(self, name):
            return sk if name == "sk_sweep_prof" else None

    sk = _FakeSketch()
    ext = _FakeExtract()
    part = _FakePart()

    def _fake_vb(app, fn, args):
        if fn == "cx_typename":
            return "HybridShapeExtract" if args[0] is ext else "Sketch"
        raise AssertionError(fn)

    monkeypatch.setattr(exp, "_vb_eval", _fake_vb)
    assert exp._unwrap_extract_to_sketch(None, part, ext) is sk
    assert exp._unwrap_extract_to_sketch(None, part, sk) is sk
    assert exp._unwrap_extract_to_sketch(None, part, None) is None
