# -*- coding: utf-8 -*-
"""Offline unit tests for v1.22.0 feedback fixes (8Bar_Elevator + v1.21.0 hygiene)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from catia_mcp.assembly_refs import match_face_anchor
from catia_mcp.crosscad.baseline import catia_inertia_to_baseline, compare_baselines
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.executor import _measure_tight_bbox_mm
from catia_mcp.crosscad.exporter import _hybrid_extrude_span_mm
from catia_mcp.crosscad.lowering.assembly import lower_component, lower_mate
from catia_mcp.crosscad.lowering.dressup import lower_fillet
from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.export import ExportTools


# ── P1-1: lower_fillet propagation ──────────────────────────────────────────


def test_lower_fillet_forwards_propagation_and_propagate_tangent() -> None:
    steps_default = lower_fillet(
        {"id": "f0", "radius": 0.002, "edges": [{"near": [0.01, 0.0, 0.0]}]},
        {},
    )
    assert "propagation" not in steps_default[0]["args"]

    steps_tan = lower_fillet(
        {
            "id": "f1",
            "radius": 0.002,
            "propagate_tangent": True,
            "edges": [{"near": [0.01, 0.0, 0.0]}],
        },
        {},
    )
    assert steps_tan[0]["args"]["propagation"] == "tangency"

    steps_explicit = lower_fillet(
        {
            "id": "f2",
            "radius": 0.002,
            "propagation": "Minimal",
            "propagate_tangent": True,
            "edges": [{"near": [0.01, 0.0, 0.0]}],
        },
        {},
    )
    assert steps_explicit[0]["args"]["propagation"] == "minimal"


# ── P1-3: component.fixed=true emits stage-0 fix after poses ────────────────


def test_lower_component_fixed_emits_stage0_fix_and_compiler_orders_after_poses() -> None:
    steps_free = lower_component({"id": "arm", "source": {"path": "arm.ir.json"}}, {})
    assert all(s["tool"] != "catia_add_assembly_constraint" for s in steps_free)

    steps_fixed = lower_component(
        {"id": "base", "source": {"path": "base.ir.json"}, "fixed": True},
        {},
    )
    assert [s["tool"] for s in steps_fixed] == [
        "catia_add_component",
        "catia_add_assembly_constraint",
    ]
    fix_step = steps_fixed[1]
    assert fix_step["mate_stage"] == 0
    assert fix_step["args"]["type"] == "fix"
    assert fix_step["args"]["element1"] == {
        "component": "$base_add.data.component",
        "kind": "component",
    }

    ir = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "base",
                "type": "component",
                "source": {"path": "base.ir.json"},
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.0, 0.0, 0.0, 1.0],
                "fixed": True,
            },
            {
                "id": "arm",
                "type": "component",
                "source": {"path": "arm.ir.json"},
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.02, 0.0, 0.0, 1.0],
            },
            {
                "id": "m_conc",
                "type": "mate",
                "mate_type": "coincident",
                "sides": [
                    {
                        "component": "base",
                        "anchor": {
                            "kind": "circle",
                            "near": [0.0, 0.0, 0.01],
                            "dir": [0.0, 0.0, 1.0],
                            "radius": 0.005,
                        },
                    },
                    {
                        "component": "arm",
                        "anchor": {
                            "kind": "circle",
                            "near": [0.0, 0.0, 0.03],
                            "dir": [0.0, 0.0, 1.0],
                            "radius": 0.005,
                        },
                    },
                ],
            },
        ],
    }
    plan = compile_ir_to_plan(ir)
    assert plan.ok is True, (plan.errors, plan.gaps)
    order = [(s["id"], s["tool"], s.get("mate_stage")) for s in plan.steps]
    assert order == [
        ("base_add", "catia_add_component", None),
        ("base_pose", "catia_set_component_transform", None),
        ("arm_add", "catia_add_component", None),
        ("arm_pose", "catia_set_component_transform", None),
        ("base_fix", "catia_add_assembly_constraint", 0),
        ("m_conc", "catia_add_assembly_constraint", 1),
    ]
    assert any(w["code"] == "CIRCLE_COINCIDENT_LOWERED_TO_CONCENTRIC" for w in plan.warnings)


# ── P1-2: circle anchor + unknown anchor kind warning ───────────────────────


def test_lower_mate_circle_coincident_and_unknown_anchor_kind() -> None:
    ctx: dict = {"component_ids": {"base", "arm"}, "warnings": []}
    steps = lower_mate(
        {
            "id": "m1",
            "mate_type": "coincident",
            "sides": [
                {
                    "component": "base",
                    "anchor": {"kind": "circle", "near": [0.0, 0.0, 0.01], "dir": [0.0, 0.0, 1.0], "radius": 0.004},
                },
                {
                    "component": "arm",
                    "anchor": {"kind": "circle", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "radius": 0.004},
                },
            ],
        },
        ctx,
    )
    assert steps[0]["mate_stage"] == 1
    assert steps[0]["args"]["type"] == "concentric"
    for key in ("element1", "element2"):
        el = steps[0]["args"][key]
        assert el["kind"] == "axis"
        assert el["anchor"]["geometry_name"] == 4
        assert el["anchor"]["radius_mm"] == pytest.approx(4.0)
        assert el["anchor"]["from_circle_edge"] is True
    assert any(w["code"] == "CIRCLE_COINCIDENT_LOWERED_TO_CONCENTRIC" for w in ctx["warnings"])

    ctx2: dict = {"component_ids": {"base", "arm"}, "warnings": []}
    steps_unk = lower_mate(
        {
            "id": "m_unk",
            "mate_type": "coincident",
            "sides": [
                {"component": "base", "anchor": {"kind": "torus_seam", "near": [0.0, 0.0, 0.0]}},
                {"component": "arm", "anchor": {"kind": "plane", "near": [0.0, 0.0, 0.0]}},
            ],
        },
        ctx2,
    )
    el1 = steps_unk[0]["args"]["element1"]
    assert el1["kind"] == "face"  # never silently degraded to component
    assert el1["anchor"]["unsupported_kind"] == "torus_seam"
    assert any(w["code"] == "UNKNOWN_MATE_ANCHOR_KIND" and w["kind"] == "torus_seam" for w in ctx2["warnings"])


# ── P1-2: match_face_anchor cylinder-axis radial fallback ───────────────────


def test_match_face_anchor_cylinder_axis_radial_fallback() -> None:
    faces = [
        {"nls": "Face_Cyl_A", "cog_mm": [0.0, 0.0, 0.0], "geometry_name": 4, "area_mm2": 100.0, "radius_mm": 5.0},
        {"nls": "Face_Cyl_B", "cog_mm": [20.0, 0.0, 0.0], "geometry_name": 4, "area_mm2": 100.0, "radius_mm": 5.0},
    ]
    # End-face circle center displaced 15 mm along +Z (> tol_mm=5 mm) still matches Face_Cyl_A.
    hit = match_face_anchor(
        faces,
        {"near": [0.0, 0.0, 15.0], "dir": [0.0, 0.0, 1.0], "geometry_name": 4, "radius_mm": 5.0, "tol_mm": 5.0},
        require_cylinder=True,
    )
    assert hit["nls"] == "Face_Cyl_A"

    # Radially offset point must fail closed.
    with pytest.raises(Exception, match="No unique face matched"):
        match_face_anchor(
            faces,
            {"near": [5.0, 0.0, 15.0], "dir": [0.0, 0.0, 1.0], "geometry_name": 4, "radius_mm": 5.0, "tol_mm": 5.0},
            require_cylinder=True,
        )

    # Mismatched radius must fail closed.
    with pytest.raises(Exception, match="No unique face matched"):
        match_face_anchor(
            faces,
            {"near": [0.0, 0.0, 15.0], "dir": [0.0, 0.0, 1.0], "geometry_name": 4, "radius_mm": 9.0, "tol_mm": 5.0},
            require_cylinder=True,
        )


# ── P2-5: honest bbox_is_conservative fallback ──────────────────────────────


class _StubTool:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def execute(self, name: str, args: dict) -> dict:
        return self._payload


def test_conservative_mesh_bbox_produces_honest_unknown_verdict() -> None:
    router = {
        "catia_get_extreme_point": _StubTool({"ok": True, "data": {"box": None}}),
        "catia_get_bounding_box": _StubTool(
            {"ok": True, "data": {"min": {"x": 0.0, "y": 0.0, "z": 0.0}, "max": {"x": 10.0, "y": 20.0, "z": 5.0}}}
        ),
    }
    tb = _measure_tight_bbox_mm(router)
    assert tb is not None and tb["conservative"] is True

    inertia = {
        "volume_mm3": 1000.0,
        "area_mm2": 700.0,
        "center_of_gravity_mm": [5.0, 10.0, 2.5],
    }
    actual = catia_inertia_to_baseline(inertia, tight_bbox_mm=tb)
    assert actual["bbox_is_conservative"] is True
    assert "tight_bbox_m" not in actual

    expected = {
        "source_cad": "sw",
        "units": "meters",
        "volume_m3": 1e-6,
        "surface_area_m2": 7e-4,
        "center_of_mass_m": [0.005, 0.01, 0.0025],
        "tight_bbox_m": {"min": [0.0, 0.0, 0.0], "max": [0.0102, 0.02, 0.005]},
    }
    cmp_res = compare_baselines(expected, actual, tier="core_strict")
    assert cmp_res["verdict"] == "UNKNOWN"


# ── P3-9: catia_set_view 'iso' alias + valid views in error ─────────────────


def _make_export_tools_with_mock_view():
    conn = MagicMock()
    vp = MagicMock()
    vp.ProjectionMode = 1
    conn.active_window.ActiveViewer.Viewpoint3D = vp
    conn.app.SystemService.Evaluate.return_value = [-1.0, -1.0, -1.0, -1.0, -1.0, 2.0]
    tools = ExportTools(conn)
    return tools, vp


def test_catia_set_view_accepts_iso_alias_and_lists_valid_views() -> None:
    tools, _ = _make_export_tools_with_mock_view()
    res = tools.execute("catia_set_view", {"view": "iso"})
    assert res["ok"] is True
    assert "isometric" in res["message"].lower()

    with pytest.raises(ArgumentRejected, match=r"Valid views:.*isometric.*alias: 'iso'"):
        tools.execute("catia_set_view", {"view": "diagonal"})


# ── P3-2: HybridShapeExtrude signed offset span (B30 SP0 verified) ──────────


@pytest.mark.parametrize(
    ("begin_mm", "end_mm", "expected_mm"),
    [
        (20.0, 0.0, 20.0),
        (10.0, 10.0, 20.0),
        (20.0, -5.0, 15.0),
        (-5.0, 20.0, 15.0),
        (5.0, -5.0, 0.0),
        (-10.0, 0.0, 0.0),
    ],
)
def test_hybrid_extrude_span_mm(begin_mm: float, end_mm: float, expected_mm: float) -> None:
    assert _hybrid_extrude_span_mm(begin_mm, end_mm) == pytest.approx(expected_mm)
