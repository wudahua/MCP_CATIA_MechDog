# -*- coding: utf-8 -*-
"""Offline unit & black-box conformance tests for CrossCAD-IR Profile 1.3 (v1.10.0)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import crosscad_ir.profiles as cx_profiles
import pytest
from _crosscad_paths import require_crosscad_ir_repo

from catia_mcp.crosscad.adapter import evaluate_fixture
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.dressup import lower_draft
from catia_mcp.crosscad.lowering.extrude import lower_rib, orient_sketch_for_single_side_normal_rib
from catia_mcp.crosscad.lowering.surface import lower_surface_offset, lower_surface_planar
from catia_mcp.results import ArgumentRejected, PreconditionRejected
from catia_mcp.tools.part_design import PartDesignTools


def _supports_profile_13() -> bool:
    return "1.3" in getattr(cx_profiles, "PROFILES_SUPPORTED", ())


def test_lower_draft_datum_and_brep_neutral() -> None:
    node = {
        "id": "draft_1",
        "type": "draft",
        "neutral_plane": {"datum": "front", "offset": 0.015},
        "pull_direction": [0.0, 0.0, 1.0],
        "angle": math.radians(5.0),
        "faces": [
            {"kind": "plane", "near": [0.02, 0.0, 0.015], "dir": [1.0, 0.0, 0.0]},
            {"kind": "plane", "near": [-0.02, 0.0, 0.015], "dir": [-1.0, 0.0, 0.0]},
        ],
    }
    steps = lower_draft(node, {})
    assert len(steps) == 1
    assert steps[0]["tool"] == "catia_draft"
    args = steps[0]["args"]
    assert args["angle"] == pytest.approx(5.0)
    assert args["pull_direction"] == [0.0, 0.0, 1.0]
    assert args["neutral_plane"] == {"origin_mm": [0.0, 0.0, 15.0], "normal": [0.0, 0.0, 1.0]}
    assert len(args["faces"]) == 2
    assert args["faces"][0]["near"] == [20.0, 0.0, 15.0]
    assert args["faces"][0]["normal"] == [1.0, 0.0, 0.0]

    # BRep neutral face anchor maps to neutral_face selector
    node_brep = dict(node, neutral_plane={"kind": "plane", "near": [0.0, 0.0, 0.03], "dir": [0.0, 0.0, 1.0]})
    b_args = lower_draft(node_brep, {})[0]["args"]
    assert "neutral_plane" not in b_args
    assert b_args["neutral_face"] == {"near": [0.0, 0.0, 30.0], "near_tolerance": 2.0, "normal": [0.0, 0.0, 1.0]}


def test_lower_rib_v13_dual_modes_and_no_double_negation() -> None:
    # 1. parallel_to_sketch diagonal rib
    ctx_diag = {
        "sketch_frames": {
            "sk_rib": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 0.0, 1.0]},
        },
        "sketch_nodes": {
            "sk_rib": {"profile": [{"kind": "line", "x1": 0.005, "y1": 0.03, "x2": 0.035, "y2": 0.005}]},
        },
    }
    st_diag = lower_rib(
        {
            "id": "rib_diag",
            "type": "rib",
            "sketch": "sk_rib",
            "thickness": 0.004,
            "direction": "parallel_to_sketch",
            "thickness_side": "both",
            "material_direction": [-0.6401844, 0.0, -0.7682213],
        },
        ctx_diag,
    )[0]
    assert st_diag["args"]["mode"] == "from_side"
    assert st_diag["args"]["symmetric"] is True
    assert st_diag["args"]["thickness"] == pytest.approx(4.0)
    assert st_diag["args"]["sketch_midpoint_mm"] == pytest.approx([20.0, 0.0, 17.5])
    assert st_diag["args"]["material_direction"] == [-0.6401844, 0.0, -0.7682213]

    # 2. normal_to_sketch single-side: thickness_direction is NEVER re-negated even if thickness_side == "side2"
    ctx_norm = {
        "sketch_frames": {
            "sk_v": {"origin": [0.0, 0.0, 0.02], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        },
        "sketch_nodes": {
            "sk_v": {"profile": [{"kind": "line", "x1": 0.0, "y1": -0.015, "x2": 0.0, "y2": 0.015}]},
        },
    }
    for tside in ("side1", "side2"):
        st_v = lower_rib(
            {
                "id": "rib_v",
                "type": "rib",
                "sketch": "sk_v",
                "thickness": 0.004,
                "direction": "normal_to_sketch",
                "thickness_side": tside,
                "material_direction": [0.0, 0.0, -1.0],
                "thickness_direction": [1.0, 0.0, 0.0],
            },
            ctx_norm,
        )[0]
        assert st_v["args"]["mode"] == "from_top"
        assert st_v["args"]["symmetric"] is False
        assert st_v["args"]["thickness_direction"] == [1.0, 0.0, 0.0]
        assert st_v["args"]["sketch_midpoint_mm"] == pytest.approx([0.0, 0.0, 20.0])

    # 3. Single-sided normal_to_sketch sketch line orientation matches n_left = n_sk x t_line
    sk_v = {
        "id": "sk_v",
        "type": "sketch",
        "frame": {"origin": [0.0, 0.0, 0.02], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        "profile": [{"kind": "line", "x1": 0.0, "y1": -0.015, "x2": 0.0, "y2": 0.015}],
    }
    rib_pos_x = {
        "id": "rib_v",
        "type": "rib",
        "sketch": "sk_v",
        "thickness": 0.004,
        "direction": "normal_to_sketch",
        "thickness_side": "side1",
        "thickness_direction": [1.0, 0.0, 0.0],
    }
    oriented_pos = orient_sketch_for_single_side_normal_rib(sk_v, rib_pos_x)
    assert oriented_pos["profile"][0]["y1"] == pytest.approx(0.015)
    assert oriented_pos["profile"][0]["y2"] == pytest.approx(-0.015)
    rib_neg_x = dict(rib_pos_x, thickness_direction=[-1.0, 0.0, 0.0])
    oriented_neg = orient_sketch_for_single_side_normal_rib(sk_v, rib_neg_x)
    assert oriented_neg["profile"][0]["y1"] == pytest.approx(-0.015)
    assert oriented_neg["profile"][0]["y2"] == pytest.approx(0.015)

    # 4. Legacy 1.2 rib compatibility
    st_old = lower_rib({"id": "r_old", "type": "rib", "sketch": "sk_v", "thickness": 0.005}, ctx_norm)[0]
    assert st_old["args"]["mode"] == "from_top"
    assert st_old["args"]["symmetric"] is True
    assert "material_direction" not in st_old["args"]


def test_lower_surface_planar_bounded_vs_infinite_and_surface_offset() -> None:
    ctx_inf = {
        "sketch_frames": {
            "sk_sf": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        },
        "sketch_nodes": {
            "sk_sf": {"profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.04, "height": 0.04}]},
        },
        "bounded_planar_surfaces": set(),
    }
    st_inf = lower_surface_planar({"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"}, ctx_inf)
    assert [s["tool"] for s in st_inf] == ["catia_gsd_plane_offset"]

    ctx_bnd = dict(ctx_inf, bounded_planar_surfaces={"sf_1"})
    st_bnd = lower_surface_planar({"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"}, ctx_bnd)
    assert [s["tool"] for s in st_bnd] == [
        "catia_create_sketch",
        "catia_sketch_line",
        "catia_sketch_constraint",
        "catia_close_sketch",
        "catia_gsd_extrude",
    ]
    assert st_bnd[2]["args"]["value"] == pytest.approx(40.0)
    assert st_bnd[4]["args"]["profile"] == "sf_1_edge_sk"
    assert st_bnd[4]["args"]["limit1"] == pytest.approx(40.0)

    st_off = lower_surface_offset(
        {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "closed": False},
        ctx_bnd,
    )
    assert st_off[0]["tool"] == "catia_gsd_offset_surface"
    # Bounded planar sheet has -sketch_normal orientation on B30, so reverse flips to True (+Z offset).
    assert st_off[0]["args"] == {"surface": "sf_1", "offset": 5.0, "reverse": True, "name": "sf_off"}

    with pytest.raises(ArgumentRejected) as exc:
        lower_surface_offset(
            {"id": "sf_bad", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "closed": True},
            ctx_bnd,
        )
    assert exc.value.code == "CROSSCAD_PROFILE_INVALID"


def test_draft_coplanar_neutral_missing_raises_gap() -> None:
    class _FakeConn:
        def ensure_connected(self) -> None:
            pass

        def get_active_part(self) -> Any:
            return type("P", (), {"ShapeFactory": object()})()

        def get_origin_elements(self) -> dict[str, Any]:
            return {"xy": object()}

    tools = PartDesignTools(connection=_FakeConn())
    tools._prepare_body = lambda _part: object()  # type: ignore[method-assign]
    tools._topo_measure = lambda _part: object()  # type: ignore[method-assign]
    tools._topology_cells = lambda _kind, _body: ([], [])  # type: ignore[method-assign]
    tools._select_faces = lambda _spa, _cells, sels: ([f"Face.{i+1}" for i in range(len(sels))], [])  # type: ignore[method-assign]
    tools._topo_index = lambda name, _kind: int(name.split(".")[1])  # type: ignore[method-assign]
    tools._topo_reference = lambda _kind, idx: f"Ref.{idx}"  # type: ignore[method-assign]
    tools._list_faces = lambda: {  # type: ignore[method-assign]
        "ok": True,
        "data": {
            "faces": [
                {"name": "Face.1", "area_mm2": 1200.0, "normal": [1.0, 0.0, 0.0], "centroid": [20.0, 0.0, 15.0]},
                {"name": "Face.2", "area_mm2": 1600.0, "normal": [0.0, 0.0, 1.0], "centroid": [0.0, 0.0, 30.0]},
            ]
        },
    }

    with pytest.raises(PreconditionRejected) as exc:
        tools._draft({
            "angle": 5.0,
            "faces": [{"near": [20.0, 0.0, 15.0]}],
            "pull_direction": [0.0, 0.0, 1.0],
            "neutral_plane": {"origin_mm": [0.0, 0.0, 15.0], "normal": [0.0, 0.0, 1.0]},
        })
    assert exc.value.code == "GAP_EXT_PRECONDITION_FAILED"


def test_profile_13_adapter_all_10_fixtures() -> None:
    assert _supports_profile_13(), "pyproject.toml locks crosscad-ir@v1.3.0; Profile 1.3 must be available."
    cx_repo = require_crosscad_ir_repo("Profile 1.3 conformance fixtures")
    valid_expected_ok = {
        "draft_neutral_block.json",
        "rib_parallel_diagonal.json",
        "rib_normal_single_side.json",
        "surface_offset_open_v13.json",
    }
    for fname in sorted(valid_expected_ok):
        fp = cx_repo / "conformance" / "valid" / "core" / fname
        graph = json.loads(fp.read_text(encoding="utf-8-sig"))
        l1 = evaluate_fixture(graph, level="L1")
        l2 = evaluate_fixture(graph, level="L2")
        assert l1["accepted"] is True, f"L1 failed for {fname}: {l1}"
        assert l2["accepted"] is True and l2["compiled"] is True, f"L2 failed for {fname}: {l2}"

    sm_fp = cx_repo / "conformance" / "valid" / "core" / "sheet_metal_edge_flange_v13.json"
    sm_graph = json.loads(sm_fp.read_text(encoding="utf-8-sig"))
    assert evaluate_fixture(sm_graph, level="L1")["accepted"] is True
    sm_l2 = evaluate_fixture(sm_graph, level="L2")
    assert sm_l2["compiled"] is False
    assert any(g["code"] == "GAP_NO_SHEET_METAL_GEOMETRY" for g in sm_l2["gaps"])

    for fp in sorted((cx_repo / "conformance" / "invalid").glob("v13_*.json")):
        graph = json.loads(fp.read_text(encoding="utf-8-sig"))
        assert evaluate_fixture(graph, level="L1")["accepted"] is False, f"L1 should reject {fp.name}"
        assert evaluate_fixture(graph, level="L2")["accepted"] is False, f"L2 should reject {fp.name}"
        assert compile_ir_to_plan(graph).ok is False
