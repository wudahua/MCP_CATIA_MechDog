# -*- coding: utf-8 -*-
"""Offline unit tests for MVP-10 L4 lowering upgrades (hole_z_binds, constrained slot, associative surface_planar)."""

from __future__ import annotations

import json
import pytest
from _crosscad_paths import require_crosscad_ir_repo

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.sketch import _slot_d2_steps


def test_hole_z_binds_attaches_for_unique_blind_boss_pad() -> None:
    cx_repo = require_crosscad_ir_repo("creo_plate_with_hole_fillet fixture")
    ir_path = cx_repo / "handoff" / "creo" / "creo_plate_with_hole_fillet" / "model.ir.json"
    if not ir_path.is_file():
        pytest.skip(f"Missing fixture: {ir_path}")
    graph = json.loads(ir_path.read_text(encoding="utf-8-sig"))
    plan = compile_ir_to_plan(graph)
    assert plan.ok is True, f"errors={plan.errors} gaps={plan.gaps}"
    hole_sk = next(s for s in plan.steps if s["id"] == "n3_sk")
    assert hole_sk["tool"] == "catia_create_sketch"
    assert hole_sk["expect"].get("bind_z_to_pad") == "n2"


def test_hole_z_binds_skips_ambiguous_or_zero_offset() -> None:
    doc = {
        "schema_version": "crosscad-ir/1.3",
        "profile_version": "1.3.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "ref": {"datum": "front", "offset": 0.0},
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "rectangle", "cx": 0, "cy": 0, "width": 0.04, "height": 0.04}],
            },
            {"id": "p1", "type": "extrude", "sketch": "sk1", "operation": "boss", "end": "blind", "depth": 0.01},
            {
                "id": "sk2",
                "type": "sketch",
                "ref": {"datum": "front", "offset": 0.0},
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "rectangle", "cx": 0.05, "cy": 0, "width": 0.02, "height": 0.02}],
            },
            {"id": "p2", "type": "extrude", "sketch": "sk2", "operation": "boss", "end": "blind", "depth": 0.01},
            {"id": "h_ambig", "type": "hole", "diameter": 0.006, "through": True, "on": {"datum": "front", "offset": 0.01}, "center": [0, 0]},
            {"id": "h_zero", "type": "hole", "diameter": 0.006, "through": True, "on": {"datum": "front", "offset": 0.0}, "center": [0.01, 0]},
        ],
    }
    plan = compile_ir_to_plan(doc)
    assert plan.ok is True
    sk_ambig = next(s for s in plan.steps if s["id"] == "h_ambig_sk")
    sk_zero = next(s for s in plan.steps if s["id"] == "h_zero_sk")
    assert "bind_z_to_pad" not in sk_ambig.get("expect", {})
    assert "bind_z_to_pad" not in sk_zero.get("expect", {})


def test_slot_d2_steps_emit_parametric_constraints() -> None:
    ent = {"kind": "slot", "x1": -0.02, "y1": 0.0, "x2": 0.02, "y2": 0.0, "width": 0.012}
    steps = _slot_d2_steps("sk_slot", "s0", ent, construction=False)
    csts = [s for s in steps if s["tool"] == "catia_sketch_constraint"]
    ctypes = [c["args"]["type"] for c in csts]
    assert ctypes.count("horizontal") == 2
    assert ctypes.count("tangent") == 4
    assert ctypes.count("distance") == 1
    dist = next(c for c in csts if c["args"]["type"] == "distance")
    assert dist["args"] == {"type": "distance", "geometry_index_1": 2, "geometry_index_2": 4, "value": pytest.approx(12.0)}

    # Vertical slot uses vertical constraints; diagonal slot uses parallel constraint
    v_csts = [s["args"]["type"] for s in _slot_d2_steps("sk", "sv", {"kind": "slot", "x1": 0.0, "y1": -0.01, "x2": 0.0, "y2": 0.01, "width": 0.008}, False) if s["tool"] == "catia_sketch_constraint"]
    assert v_csts.count("vertical") == 2
    d_csts = [s["args"]["type"] for s in _slot_d2_steps("sk", "sd", {"kind": "slot", "x1": 0.0, "y1": 0.0, "x2": 0.01, "y2": 0.01, "width": 0.006}, False) if s["tool"] == "catia_sketch_constraint"]
    assert d_csts.count("parallel") == 1

    # Construction slot skips dimensional constraints
    cons_csts = [s for s in _slot_d2_steps("sk", "sc", ent, construction=True) if s["tool"] == "catia_sketch_constraint"]
    assert cons_csts == []


def test_mvp07_and_mvp09_compile_associatively() -> None:
    cx_repo = require_crosscad_ir_repo("MVP-10 task fixtures")
    mvp07 = cx_repo / "trials" / "mvp_10_tasks" / "tasks" / "mvp07_slotted_mount_v13.ir.json"
    mvp09 = cx_repo / "trials" / "mvp_10_tasks" / "tasks" / "mvp09_surface_offset_assoc_v13.ir.json"
    if not (mvp07.is_file() and mvp09.is_file()):
        pytest.skip("Missing MVP-10 task fixtures in CrossCAD-IR repo")

    p7 = compile_ir_to_plan(json.loads(mvp07.read_text(encoding="utf-8-sig")))
    assert p7.ok is True, f"errors={p7.errors} gaps={p7.gaps}"
    slot_dist = [s for s in p7.steps if s["node_id"] == "sk_slot" and s["tool"] == "catia_sketch_constraint" and s["args"]["type"] == "distance"]
    assert len(slot_dist) == 1
    assert slot_dist[0]["args"]["value"] == pytest.approx(12.0)

    p9 = compile_ir_to_plan(json.loads(mvp09.read_text(encoding="utf-8-sig")))
    assert p9.ok is True, f"errors={p9.errors} gaps={p9.gaps}"
    sf_sk = [s for s in p9.steps if s["id"] == "sf_1_edge_sk_create"]
    sf_w = [s for s in p9.steps if s["id"] == "sf_1_edge_sk_w_cst"]
    sf_ext = [s for s in p9.steps if s["tool"] == "catia_gsd_extrude" and s["node_id"] == "sf_1"]
    assert len(sf_sk) == 1
    assert len(sf_w) == 1 and sf_w[0]["args"]["value"] == pytest.approx(40.0)
    assert len(sf_ext) == 1 and sf_ext[0]["args"]["profile"] == "sf_1_edge_sk"
