# -*- coding: utf-8 -*-
"""Offline tests for Phase 8.5 (crosscad-ir @v1.4.5 lock, CATIA-1..8, 180-deg G1 seam filter)."""

from __future__ import annotations

import json
import math
from typing import Any

import crosscad_ir

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.executor import _prepare_ascii_save_target, _resolve_node_refs, execute_ir
from catia_mcp.crosscad.lowering.dressup import _dedup_points_mm, lower_fillet
from catia_mcp.crosscad.lowering.pattern import lower_circular_pattern
from catia_mcp.crosscad.profile_gate import check_catia_profile
from catia_mcp.server import failure, structured_result
from catia_mcp.tools.part_design.dressup_anchors import is_smooth_tangent_seam_faces


class _NeverConnect:
    def ensure_connected(self) -> None:
        raise AssertionError("CATIA must not be contacted on offline Fail-Closed reject")


def test_crosscad_ir_v145_locked() -> None:
    ver = tuple(int(x) for x in crosscad_ir.__version__.split(".")[:3])
    assert ver >= (1, 4, 5), f"expected crosscad-ir >= 1.4.5, got {crosscad_ir.__version__}"


def test_catia4_rejects_vendor_fields_and_uncalibrated_extrude_submodes() -> None:
    # 1. Node-level undeclared vendor field -> rejected offline at L2
    vendor_graph = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.01}],
            },
            {
                "id": "ex1",
                "type": "extrude",
                "sketch": "sk1",
                "operation": "boss",
                "depth": 0.01,
                "custom_vendor_flag": True,
            },
        ],
    }
    res_v = execute_ir(_NeverConnect(), {}, {"ir": vendor_graph})
    assert res_v["ok"] is False
    assert res_v["data"]["native_called"] is False
    assert any(e["code"] == "UNDECLARED_VENDOR_FIELD" for e in res_v["data"]["errors"])

    # 2. extrude.draft_angle (even with explicit draft_outward) -> GAP_UNSUPPORTED_SUBMODE
    draft_graph = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.01}],
            },
            {
                "id": "ex1",
                "type": "extrude",
                "sketch": "sk1",
                "operation": "boss",
                "depth": 0.01,
                "draft_angle": math.radians(5.0),
                "draft_outward": True,
            },
        ],
    }
    res_d = execute_ir(_NeverConnect(), {}, {"ir": draft_graph})
    assert res_d["ok"] is False
    assert res_d["code"] == "CROSSCAD_GAP_REJECTED"
    assert res_d["data"]["native_called"] is False
    assert any(g["code"] == "GAP_UNSUPPORTED_SUBMODE" for g in res_d["data"]["gaps"])

    # 3. extrude.flip_side_to_cut=true -> rejected offline by @v1.4.5
    flip_graph = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.01}],
            },
            {
                "id": "ex1",
                "type": "extrude",
                "sketch": "sk1",
                "operation": "cut",
                "depth": 0.01,
                "flip_side_to_cut": True,
            },
        ],
    }
    res_f = execute_ir(_NeverConnect(), {}, {"ir": flip_graph})
    assert res_f["ok"] is False
    assert res_f["data"]["native_called"] is False

    # 4. extrude.thin=true -> GAP_UNSUPPORTED_SUBMODE
    thin_graph = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.01}],
            },
            {
                "id": "ex1",
                "type": "extrude",
                "sketch": "sk1",
                "operation": "boss",
                "depth": 0.01,
                "thin": True,
                "thin_thickness": 0.002,
            },
        ],
    }
    res_t = execute_ir(_NeverConnect(), {}, {"ir": thin_graph})
    assert res_t["ok"] is False
    assert res_t["data"]["native_called"] is False
    assert any(g["code"] == "GAP_UNSUPPORTED_SUBMODE" for g in res_t["data"]["gaps"])

    # 5. Dirty/3D-only region_anchors -> GAP_UNSUPPORTED_SUBMODE
    ra_bad = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.01}],
            },
            {
                "id": "ex1",
                "type": "extrude",
                "sketch": "sk1",
                "operation": "boss",
                "depth": 0.01,
                "region_anchors": [{"near": [0.0, 0.0, 0.0]}],
            },
        ],
    }
    gate_ra = check_catia_profile(ra_bad, check_compile_gaps=True)
    assert gate_ra["ok"] is False
    assert any(g["code"] == "GAP_UNSUPPORTED_SUBMODE" for g in gate_ra["gaps"])


def test_catia4_region_anchor_unmatched_fails_closed() -> None:
    graph = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_multi",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [
                    {"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.01, "height": 0.01},
                    {"kind": "rectangle", "cx": 0.05, "cy": 0.0, "width": 0.01, "height": 0.01},
                ],
            },
            {
                "id": "pad1",
                "type": "extrude",
                "sketch": "sk_multi",
                "operation": "boss",
                "depth": 0.01,
                "region_anchors": [{"point_2d": [0.99, 0.99]}],
            },
        ],
    }
    plan = compile_ir_to_plan(graph)
    assert plan.ok is False
    assert any(g["code"] == "REGION_ANCHOR_NOT_FOUND" for g in plan.gaps)


def test_catia4_baseline_fail_and_degraded_never_return_ok() -> None:
    class _FakeDoc:
        Selection = None

        def Close(self) -> None:
            pass

    class _FakeConn:
        active_document = _FakeDoc()

        def ensure_connected(self) -> None:
            pass

        def get_active_part(self) -> Any:
            return None

    class _Mod:
        def __init__(self, fn):
            self._fn = fn

        def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
            return self._fn(name, args)

    graph = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "b1", "type": "box", "width": 0.02, "depth": 0.02, "height": 0.01},
            {"id": "f1", "type": "fillet", "radius": 0.001, "edges": [{"near": [0.01, 0.01, 0.005]}]},
        ],
    }

    router_degraded = {
        "catia_new_part": _Mod(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_create_sketch": _Mod(lambda _n, _a: {"ok": True, "data": {"sketch_name": "sk"}}),
        "catia_sketch_rectangle": _Mod(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_close_sketch": _Mod(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_pad": _Mod(lambda _n, _a: {"ok": True, "data": {"feature_name": "Pad.1", "delta_volume_mm3": 4000.0}}),
        "catia_fillet": _Mod(lambda _n, _a: {"ok": True, "data": {"degraded": True, "attempted_edges": 4, "succeeded_edges": 2, "skipped_edges": 2}}),
        "catia_get_inertia": _Mod(lambda _n, _a: {"ok": True, "data": {"volume_mm3": 4000.0, "area_mm2": 1600.0, "center_of_gravity_mm": {"x": 0.0, "y": 0.0, "z": 5.0}}}),
    }
    r_deg = execute_ir(_FakeConn(), router_degraded, {"ir": graph, "verify_mode": "memory"})
    assert r_deg["ok"] is False
    assert r_deg["code"] == "FEATURE_DEGRADED"
    assert r_deg["data"]["degraded"] is True

    router_bad_base = {
        **router_degraded,
        "catia_fillet": _Mod(lambda _n, _a: {"ok": True, "data": {"degraded": False}}),
    }
    wrong_baseline = {
        "volume_m3": 1.0e-5,
        "surface_area_m2": 0.0016,
        "center_of_mass_m": [0.0, 0.0, 0.005],
        "tight_bbox_m": {"min": [-0.01, -0.01, 0.0], "max": [0.01, 0.01, 0.01]},
    }
    r_bad = execute_ir(_FakeConn(), router_bad_base, {"ir": graph, "verify_mode": "memory", "baseline": wrong_baseline})
    assert r_bad["ok"] is False
    assert r_bad["code"] == "BASELINE_MISMATCH"


def test_catia1_dedup_and_smooth_g1_seam_math() -> None:
    pts = _dedup_points_mm([[1.0, 2.0, 3.0], [1.0 + 1e-7, 2.0, 3.0], [5.0, 2.0, 3.0]])
    assert len(pts) == 2

    steps = lower_fillet(
        {
            "id": "f1",
            "type": "fillet",
            "radius": 0.001,
            "propagate_tangent": True,
            "edges": [
                {"near": [0.03, 0.00325, 0.00075]},
                {"near": [0.03, 0.00325, 0.00075]},
                {"near": [0.0, 0.00325, 0.00075]},
            ],
        },
        {},
    )
    assert len(steps[0]["args"]["edge_anchors"]) == 2
    assert steps[0]["args"]["propagation"] == "tangency"

    # Plane (normal +Y) meeting cylinder centered at (30, 0, 0) axis Z at tangent point (30, 3.25, 0.75) -> G1 smooth seam
    plane_top = {"kind": "plane", "normal": (0.0, 1.0, 0.0)}
    cyl = {"kind": "cylinder", "point": (30.0, 0.0, 0.0), "direction": (0.0, 0.0, 1.0)}
    assert is_smooth_tangent_seam_faces(plane_top, cyl, (30.0, 3.25, 0.75)) is True
    # Top face (normal +Z) meeting same cylinder -> 90 deg sharp edge, NOT smooth
    plane_cap = {"kind": "plane", "normal": (0.0, 0.0, 1.0)}
    assert is_smooth_tangent_seam_faces(plane_cap, cyl, (30.0, 3.25, 1.5)) is False


def test_catia2_multi_feature_circular_pattern_and_list_refs() -> None:
    steps = lower_circular_pattern(
        {
            "id": "cp1",
            "type": "circular_pattern",
            "features": ["n6", "n8"],
            "count": 3,
            "axis": {"dir": [0.0, 0.0, -1.0], "point": [0.01, 0.02, 0.0]},
        },
        {},
    )
    args = steps[0]["args"]
    assert args["feature_names"] == ["$node.n6", "$node.n8"]
    assert args["axis"] == "z"
    assert args["reverse"] is False
    assert args["center"] == [10.0, 20.0, 0.0]

    resolved = _resolve_node_refs(args, {"n6": "凸台.2", "n8": "凹槽.1"})
    assert resolved["feature_names"] == ["凸台.2", "凹槽.1"]


def test_catia6_non_ascii_save_staging_and_catia8_json_errors(tmp_path) -> None:
    warnings: list[dict[str, Any]] = []
    target = tmp_path / "中文零件.CATPart"
    staged, dest = _prepare_ascii_save_target(target, fallback_stem="part_zh", warnings=warnings)
    assert staged.name.isascii()
    assert dest == target
    assert any(w["code"] == "NON_ASCII_SAVE_PATH_FALLBACK" for w in warnings)

    err_res = failure("SOME_ERR", "Something failed", "validate", False, "catia_execute_ir")
    parsed_err = json.loads(err_res.content[0].text)
    assert parsed_err["ok"] is False
    assert err_res.isError is True

    ok_res = structured_result({"ok": True, "code": "OK", "message": "done"})
    parsed_ok = json.loads(ok_res.content[0].text)
    assert parsed_ok["ok"] is True
    assert ok_res.isError is False
