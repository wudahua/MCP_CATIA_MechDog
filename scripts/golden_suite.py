# -*- coding: utf-8 -*-
"""Golden Live Regression Suite for CATIA V5 (B30 / B32 compatibility matrix).

Creates brand-new temporary documents per scenario and closes them without
saving in ``finally`` blocks so pre-existing user documents are never touched.
Supports optional ``--json <path>`` and ``--md <path>`` report output.

Usage:
    .venv\\Scripts\\python.exe -u scripts\\golden_suite.py
    .venv\\Scripts\\python.exe -u scripts\\golden_suite.py --json out.json --md out.md
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import tempfile
import time
from typing import Any, Callable

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from catia_mcp import sidecar
from catia_mcp.connection import CATIAConnection
from catia_mcp.server import CATIAMCPServer


def _unwrap(result: Any) -> dict[str, Any]:
    """Return structuredContent if present, otherwise parse JSON or wrap text."""
    sc = getattr(result, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    content = getattr(result, "content", None) or []
    text = getattr(content[0], "text", "") if content else str(result)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {"ok": not bool(getattr(result, "isError", False)), "message": text}


def _data(res: dict[str, Any]) -> dict[str, Any]:
    """Unwrap operation-envelope ``data`` payload when present."""
    if isinstance(res, dict) and "ok" in res and isinstance(res.get("data"), dict):
        return res["data"]
    return res


def _close_quiet(doc: Any) -> None:
    if doc is None:
        return
    try:
        doc.Close()
    except Exception:
        pass


def _new_part(srv: CATIAMCPServer) -> Any:
    doc = srv.connection.documents.Add("Part")
    doc.Activate()
    srv.connection.active_body = None
    srv.connection.last_sketch = None
    return doc


def s01_server_info_and_diagnose(srv: CATIAMCPServer) -> dict[str, Any]:
    info = _unwrap(srv._execute_tool("catia_server_info", {}))
    diag = _unwrap(srv._execute_tool("catia_diagnose", {"brief": True}))
    assert info["ok"] is True and diag["ok"] is True
    assert info["data"]["tool_count"] >= 174
    assert "connection_attempted" in info["data"]["catia"]
    assert info["data"].get("session_health", {}).get("state") in {
        "healthy", "disconnected", "degraded", "reconnecting",
    }
    assert _data(diag).get("session_health", {}).get("state") == "healthy"
    caps = _data(diag).get("capabilities") or {}
    diffs = caps.get("known_release_differences") or []
    assert len(diffs) == 2
    return {
        "version": info["data"]["version"],
        "tool_count": info["data"]["tool_count"],
        "health": _data(diag)["session_health"]["state"],
        "release_diffs": len(diffs),
    }


def s02_save_chinese_folder_ascii_name(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_root = tempfile.mkdtemp(prefix="catia_golden_")
    zh_dir = os.path.join(tmp_root, "中文验证目录")
    os.makedirs(zh_dir, exist_ok=True)
    target = os.path.join(zh_dir, "golden_ascii.CATPart")
    doc = _new_part(srv)
    try:
        res = _unwrap(srv._execute_tool("catia_save_document", {
            "file_path": target, "overwrite": True
        }))
        assert res["ok"] is True, res
        assert os.path.isfile(target) and os.path.getsize(target) > 0
        return {"bytes": os.path.getsize(target)}
    finally:
        _close_quiet(doc)
        shutil.rmtree(tmp_root, ignore_errors=True)


def s03_planner_step_refs_and_assertions(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        res = _unwrap(srv._execute_tool("catia_run_plan", {
            "steps": [
                {"id": "sk", "tool": "catia_create_sketch", "args": {"plane": "xy"}},
                {"tool": "catia_sketch_rectangle",
                 "args": {"x1": -20, "y1": -10, "x2": 20, "y2": 10}},
                {"tool": "catia_close_sketch", "args": {}},
                {"id": "pad", "tool": "catia_pad",
                 "args": {"sketch_name": "$sk.data.sketch_name", "height": 10,
                          "direction": "normal"}},
            ],
            "expect": {"volume_mm3": 8000, "faces": 6, "edges": 12, "vertices": 8},
            "auto_save": False,
        }))
        assert res["ok"] is True and res["code"] == "PLAN_OK", res
        pad_step = res["data"]["steps"][3]
        resolved = pad_step.get("resolved_args", {}).get("sketch_name")
        assert resolved and not str(resolved).startswith("$")
        pad_data = pad_step.get("metrics") or {}
        assert pad_data.get("feature_name"), pad_step
        assert pad_data.get("volume_after_mm3") is not None and abs(pad_data["volume_after_mm3"] - 8000.0) < 0.5, pad_data
        assert pad_data.get("delta_volume_mm3") is not None and abs(pad_data["delta_volume_mm3"] - 8000.0) < 0.5, pad_data
        return {
            "resolved_sketch": resolved,
            "pad_feature": pad_data["feature_name"],
            "delta_volume_mm3": round(pad_data["delta_volume_mm3"], 3),
            "code": res["code"],
        }
    finally:
        _close_quiet(doc)


def s04_extreme_point_tip_feature(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -20, "y1": -10, "x2": 20, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})
        # Stray unconsumed sketch reaching y = -50
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_line", {"x1": 0, "y1": -50, "x2": 5, "y2": -50})
        srv._execute_tool("catia_close_sketch", {})
        srv.connection.get_active_part().Update()

        res = _data(_unwrap(srv._execute_tool("catia_get_extreme_point", {"axis": "all"})))
        assert res.get("reference_source") == "tip_feature", res
        assert res.get("proved") is True, res
        assert abs(res["box"]["min"]["y"] - (-10.0)) < 0.01
        assert abs(res["box"]["max"]["y"] - 10.0) < 0.01
        return {
            "reference_source": res["reference_source"],
            "reference_feature": res.get("reference_feature"),
            "min_y": res["box"]["min"]["y"],
            "max_y": res["box"]["max"]["y"],
        }
    finally:
        _close_quiet(doc)


def s05_multibody_mesh_bbox_isolation(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        part = srv.connection.get_active_part()
        main_name = str(part.MainBody.Name)
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 10, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})

        srv._execute_tool("catia_new_body", {"name": "Body2"})
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": 100, "y1": 0, "x2": 120, "y2": 20})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 20, "direction": "normal"})
        part.Update()
        if hasattr(srv.connection, "visibility_dirty"):
            srv.connection.visibility_dirty.clear()

        b_main = _data(_unwrap(srv._execute_tool("catia_get_bounding_box", {
            "body": main_name, "method": "mesh"
        })))
        b_two = _data(_unwrap(srv._execute_tool("catia_get_bounding_box", {
            "body": "Body2", "method": "mesh"
        })))
        assert abs(b_main["max"]["x"] - 10.0) < 0.2, b_main
        assert abs(b_two["min"]["x"] - 100.0) < 0.2, b_two
        assert b_main["sibling_bodies_isolated"]["hidden"] == 1
        assert b_two["sibling_bodies_isolated"]["hidden"] == 1
        assert not getattr(srv.connection, "visibility_dirty", set())
        return {
            "main_x": [b_main["min"]["x"], b_main["max"]["x"]],
            "body2_x": [b_two["min"]["x"], b_two["max"]["x"]],
        }
    finally:
        _close_quiet(doc)


def s06_hole_and_edge_fingerprints(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -20, "y1": -20, "x2": 20, "y2": 20})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_point", {"x": 0, "y": 0})
        srv._execute_tool("catia_close_sketch", {})
        hole_res = _unwrap(srv._execute_tool("catia_hole", {
            "diameter": 10, "through_all": True, "threaded": False,
        }))
        assert hole_res["ok"] is True, hole_res
        inertia = _data(_unwrap(srv._execute_tool("catia_get_inertia", {})))
        edges = _data(_unwrap(srv._execute_tool("catia_list_edges", {})))
        expected = 40 * 40 * 10 - math.pi * 25 * 10
        vol = inertia["volume_mm3"]
        assert abs(vol - expected) / expected < 0.005, (vol, expected)
        edge_list = edges.get("edges") or []
        assert edge_list and all(e.get("fingerprint") for e in edge_list[:5])
        return {"volume_mm3": round(vol, 3), "edges": len(edge_list)}
    finally:
        _close_quiet(doc)


def s07_gsd_split_convex_vs_nonconvex(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_gsd_create_geoset", {"name": "GS_Golden"})
        # Convex 8-point loop on xy
        convex_pts = [
            [15 * math.cos(2 * math.pi * i / 8), 15 * math.sin(2 * math.pi * i / 8), 0]
            for i in range(8)
        ]
        # Non-convex notched loop
        notch_pts = [
            [-30, -30, 0], [30, -30, 0], [30, 30, 0],
            [10, 30, 0], [0, 5, 0], [-10, 30, 0], [-30, 30, 0],
        ]
        sp_c = _unwrap(srv._execute_tool("catia_gsd_spline", {
            "points": convex_pts, "closed": True, "name": "SP_Convex"
        }))
        assert sp_c["ok"] is True, sp_c
        ext_c = _unwrap(srv._execute_tool("catia_gsd_extrude", {
            "profile": "SP_Convex", "direction": [0, 0, 1],
            "limit1": 20, "limit2": 20, "name": "EXT_Convex"
        }))
        assert ext_c["ok"] is True, ext_c
        fill_pts = [[-50, -50, 0], [50, -50, 0], [50, 50, 0], [-50, 50, 0]]
        srv._execute_tool("catia_gsd_spline", {
            "points": fill_pts, "closed": True, "name": "SP_Base"
        })
        fill_res = _unwrap(srv._execute_tool("catia_gsd_fill", {
            "boundaries": ["SP_Base"], "name": "Fill_Base"
        }))
        assert fill_res["ok"] is True, fill_res
        res_c = _unwrap(srv._execute_tool("catia_gsd_split", {
            "element": "Fill_Base", "cutter": "EXT_Convex",
            "reverse": True, "name": "Split_Convex"
        }))
        assert res_c["ok"] is True, res_c
        assert res_c["data"].get("nonconvex_cutter") is False
        assert not (res_c.get("warnings") or [])
        assert res_c["data"].get("area_mm2", 0) > 0

        sp_n = _unwrap(srv._execute_tool("catia_gsd_spline", {
            "points": notch_pts, "closed": True, "name": "SP_Notch"
        }))
        assert sp_n["ok"] is True, sp_n
        ext_n = _unwrap(srv._execute_tool("catia_gsd_extrude", {
            "profile": "SP_Notch", "direction": [0, 0, 1],
            "limit1": 20, "limit2": 20, "name": "EXT_Notch"
        }))
        assert ext_n["ok"] is True, ext_n
        res_n = _unwrap(srv._execute_tool("catia_gsd_split", {
            "element": "Fill_Base", "cutter": "EXT_Notch",
            "reverse": True, "name": "Split_Notch"
        }))
        assert res_n["ok"] is True, res_n
        assert res_n["data"].get("nonconvex_cutter") is True
        assert bool(res_n.get("warnings"))
        return {
            "convex_area": res_c["data"]["area_mm2"],
            "notch_area": res_n["data"]["area_mm2"],
            "notch_warned": True,
        }
    finally:
        _close_quiet(doc)


def s08_assembly_alignment_solver_live(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_asm_")
    base_path = os.path.join(tmp_dir, "GoldenBase.CATPart")
    pin_path = os.path.join(tmp_dir, "GoldenPin.CATPart")
    d_base = d_pin = d_asm = None
    try:
        d_base = _new_part(srv)
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -10, "y1": -10, "x2": 10, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})
        srv._execute_tool("catia_save_document", {"file_path": base_path, "overwrite": True})
        _close_quiet(d_base)
        d_base = None

        d_pin = _new_part(srv)
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 4})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 20, "direction": "normal"})
        srv._execute_tool("catia_save_document", {"file_path": pin_path, "overwrite": True})
        _close_quiet(d_pin)
        d_pin = None

        d_asm = srv.connection.documents.Add("Product")
        d_asm.Activate()
        add_base = _unwrap(srv._execute_tool("catia_add_component", {"file_path": base_path}))
        add_pin = _unwrap(srv._execute_tool("catia_add_component", {"file_path": pin_path}))
        assert (add_base.get("data") or {}).get("instances"), add_base
        assert (add_pin.get("data") or {}).get("instances"), add_pin

        comps = _data(_unwrap(srv._execute_tool("catia_list_components", {})))
        names = [c["name"] for c in comps["components"]]
        base_name, pin_name = names[0], names[1]

        solved = _unwrap(srv._execute_tool("catia_solve_alignment", {
            "source_origin": [0, 0, 0],
            "source_axis": [0, 0, 1],
            "target_origin": [0, 0, 10],
            "target_axis": [0, 0, 1],
            "mode": "mate",
            "offset_mm": 5.0,
            "target_component": base_name,
            "apply_to_component": pin_name,
        }))
        assert solved["ok"] is True, solved
        rb = _data(_unwrap(srv._execute_tool("catia_get_component_transform", {
            "component_name": pin_name
        })))
        det = rb["checks"]["det"]
        assert abs(det - 1.0) < 1e-6, rb
        assert rb["checks"]["orthogonal"] is True, rb
        assert abs(rb["translation"][2] - 15.0) < 1e-4, rb
        return {
            "pin": pin_name,
            "translation": rb["translation"],
            "det": det,
            "orthogonal": rb["checks"]["orthogonal"],
        }
    finally:
        _close_quiet(d_asm)
        _close_quiet(d_pin)
        _close_quiet(d_base)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s09_set_view_parallel_and_readback(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -10, "y1": -10, "x2": 10, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})
        res = _unwrap(srv._execute_tool("catia_set_view", {"view": "isometric"}))
        msg = res.get("message", "")
        vd = res.get("data") or {}
        assert "parallel projection" in msg, msg
        assert vd.get("matched") is True, vd
        assert vd.get("sight_angle_deg") is not None and vd["sight_angle_deg"] <= 0.5, vd
        return {
            "ok": True,
            "matched": vd["matched"],
            "sight_angle_deg": vd["sight_angle_deg"],
            "retried": vd.get("retried"),
        }
    finally:
        _close_quiet(doc)


def s10_sidecar_opt_in_roundtrip(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_sc_")
    target = os.path.join(tmp_dir, "GoldenSidecar.CATPart")
    prev = os.environ.get("CATIA_MCP_SIDECAR")
    os.environ["CATIA_MCP_SIDECAR"] = "1"
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 15, "y2": 8})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_save_document", {"file_path": target, "overwrite": True})
        sc_file = sidecar.sidecar_path(target)
        assert os.path.isfile(sc_file), f"missing sidecar {sc_file}"
        fresh = CATIAConnection()
        loaded = sidecar.load_sidecar(fresh, target, str(doc.Name))
        assert loaded["loaded"] is True and loaded["stale"] is False, loaded
        assert loaded["counts"]["sketch_outlines"] >= 1, loaded
        return {"counts": loaded["counts"]}
    finally:
        if prev is None:
            os.environ.pop("CATIA_MCP_SIDECAR", None)
        else:
            os.environ["CATIA_MCP_SIDECAR"] = prev
        _close_quiet(doc)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s11_fillet_overcut_rollback(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -10, "y1": -10, "x2": 10, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})
        vol_before = _data(_unwrap(srv._execute_tool("catia_get_inertia", {})))["volume_mm3"]
        edges = _data(_unwrap(srv._execute_tool("catia_list_edges", {})))["edges"]
        target_edge = edges[0]["name"]

        res = _unwrap(srv._execute_tool("catia_fillet", {
            "radius": 2.0,
            "edge_name": target_edge,
            "overcut_budget_mm3": 0.1,
        }))
        assert res["ok"] is False, res
        assert res["code"] == "FILLET_OVERCUT", res
        assert (res.get("effects") or {}).get("modified") is False, res
        vol_after = _data(_unwrap(srv._execute_tool("catia_get_inertia", {})))["volume_mm3"]
        assert abs(vol_after - vol_before) < 0.1, (vol_before, vol_after)
        return {
            "code": res["code"],
            "edge": target_edge,
            "volume_unchanged": round(vol_after, 3),
        }
    finally:
        _close_quiet(doc)


def s12_drawing_projection_dxf_and_pdf_guard(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_drw_")
    part_path = os.path.join(tmp_dir, "GoldenDrw.CATPart")
    dxf_path = os.path.join(tmp_dir, "GoldenDrw.dxf")
    pdf_path = os.path.join(tmp_dir, "GoldenDrw.pdf")
    d_part = d_drw = None
    try:
        d_part = _new_part(srv)
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -20, "y1": -10, "x2": 20, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})
        srv._execute_tool("catia_save_document", {"file_path": part_path, "overwrite": True})

        nd = _unwrap(srv._execute_tool("catia_new_drawing", {}))
        assert nd["ok"] is True, nd
        d_drw = srv.connection.active_document

        v1 = _unwrap(srv._execute_tool("catia_drawing_add_view", {
            "part_name": str(d_part.Name), "plane": "xy", "x": 120, "y": 150
        }))
        assert v1["ok"] is True, v1
        v2 = _unwrap(srv._execute_tool("catia_drawing_projection_view", {
            "direction": "right", "gap": 90
        }))
        assert v2["ok"] is True, v2
        txt = _unwrap(srv._execute_tool("catia_drawing_add_text", {
            "text": "黄金回归图纸", "x": 30, "y": 25
        }))
        assert txt["ok"] is True, txt

        # Positive control: DXF export writes a real non-empty drawing file.
        exp_dxf = _unwrap(srv._execute_tool("catia_export", {
            "file_path": dxf_path, "format": "dxf"
        }))
        assert exp_dxf["ok"] is True, exp_dxf
        assert os.path.isfile(dxf_path) and os.path.getsize(dxf_path) > 10000
        dxf_data = exp_dxf.get("data") or {}
        assert dxf_data.get("size_bytes", 0) > 10000, dxf_data
        assert dxf_data.get("bytes") == dxf_data.get("size_bytes"), dxf_data

        # PDF export must either produce a real PDF or refuse with EXPORT_FILE_MISSING
        # (B30 silently writes nothing on ExportData(..., 'pdf')).
        exp_pdf = _unwrap(srv._execute_tool("catia_export", {
            "file_path": pdf_path, "format": "pdf"
        }))
        if exp_pdf["ok"] is True:
            assert os.path.isfile(pdf_path) and os.path.getsize(pdf_path) > 500
            pdf_outcome = f"written:{os.path.getsize(pdf_path)}"
        else:
            assert exp_pdf["code"] == "EXPORT_FILE_MISSING", exp_pdf
            assert not os.path.exists(pdf_path)
            pdf_outcome = "refused:EXPORT_FILE_MISSING"
        return {"dxf_bytes": os.path.getsize(dxf_path), "pdf_outcome": pdf_outcome}
    finally:
        _close_quiet(d_drw)
        _close_quiet(d_part)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s13_assembly_replace_component_file_path_map(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_rep_")
    old_path = os.path.join(tmp_dir, "GoldenOld.CATPart")
    bak_path = os.path.join(tmp_dir, "GoldenOld.CATPart.bak")
    new_path = os.path.join(tmp_dir, "GoldenNew.CATPart")
    asm_path = os.path.join(tmp_dir, "GoldenRep.CATProduct")
    d_old = d_new = d_asm = None
    try:
        d_old = _new_part(srv)
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -10, "y1": -10, "x2": 10, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})
        srv._execute_tool("catia_save_document", {"file_path": old_path, "overwrite": True})
        _close_quiet(d_old)
        d_old = None

        d_new = _new_part(srv)
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -10, "y1": -10, "x2": 10, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 15, "direction": "normal"})
        srv._execute_tool("catia_save_document", {"file_path": new_path, "overwrite": True})
        _close_quiet(d_new)
        d_new = None

        d_asm = srv.connection.documents.Add("Product")
        d_asm.Activate()
        srv._execute_tool("catia_add_component", {"file_path": old_path})
        srv._execute_tool("catia_save_document", {"file_path": asm_path, "overwrite": True})
        _close_quiet(d_asm)
        d_asm = None
        # Close any silently loaded component doc so we can move the source file
        for idx in range(int(srv.connection.documents.Count), 0, -1):
            doc_i = srv.connection.documents.Item(idx)
            if "GoldenOld" in str(getattr(doc_i, "Name", "")):
                _close_quiet(doc_i)

        os.replace(old_path, bak_path)
        op = _unwrap(srv._execute_tool("catia_open_document", {"file_path": asm_path}))
        assert op["ok"] is True, op
        d_asm = srv.connection.active_document

        comps = _data(_unwrap(srv._execute_tool("catia_list_components", {})))
        assert comps.get("broken", 0) >= 1, comps
        broken_name = comps["components"][0]["name"]

        rep = _unwrap(srv._execute_tool("catia_replace_component", {
            "file_path_map": {broken_name: new_path}
        }))
        assert rep["ok"] is True, rep
        rdata = _data(rep)
        assert rdata.get("repaired") == 1, rdata
        assert "tree_order_changed" in rdata, rdata
        assert rdata.get("remaining_broken") == [], rdata
        return {
            "repaired": rdata["repaired"],
            "tree_order_changed": rdata["tree_order_changed"],
            "remaining_broken": rdata["remaining_broken"],
        }
    finally:
        _close_quiet(d_asm)
        _close_quiet(d_new)
        _close_quiet(d_old)
        # Close any component document opened by the assembly
        for idx in range(int(srv.connection.documents.Count), 0, -1):
            doc_i = srv.connection.documents.Item(idx)
            nm = str(getattr(doc_i, "Name", ""))
            if nm.startswith("Golden"):
                _close_quiet(doc_i)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s14_gsd_helix_and_sweep_cut(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 3.0})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 8, "direction": "normal"})
        vol_before = _data(_unwrap(srv._execute_tool("catia_get_inertia", {})))["volume_mm3"]

        hx = _unwrap(srv._execute_tool("catia_helix", {
            "radius": 3.0,
            "height": 4.5,
            "pitch": 1.5,
            "center": [0, 0, 1.0],
            "name": "Helix_Golden",
        }))
        assert hx["ok"] is True, hx
        cut = _unwrap(srv._execute_tool("catia_sweep_cut", {
            "guide": "Helix_Golden",
            "profile_points": [
                [2.5, 0.0, 1.0],
                [3.4, 0.0, 1.3],
                [3.4, 0.0, 0.7],
            ],
            "name": "SweepCut_Golden",
        }))
        assert cut["ok"] is True, cut
        vol_after = _data(_unwrap(srv._execute_tool("catia_get_inertia", {})))["volume_mm3"]
        assert 0 < vol_after < vol_before, (vol_before, vol_after)
        return {
            "vol_before": round(vol_before, 3),
            "vol_after": round(vol_after, 3),
            "removed": round(vol_before - vol_after, 3),
        }
    finally:
        _close_quiet(doc)


def s15_end_to_end_plan_align_sidecar_wave1b(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_e2e_")
    base_path = os.path.join(tmp_dir, "GoldenE2EBase.CATPart")
    pin_path = os.path.join(tmp_dir, "GoldenE2EPin.CATPart")
    prev = os.environ.get("CATIA_MCP_SIDECAR")
    os.environ["CATIA_MCP_SIDECAR"] = "1"
    d_base = d_pin = d_asm = None
    try:
        d_base = _new_part(srv)
        plan = _unwrap(srv._execute_tool("catia_run_plan", {
            "steps": [
                {"id": "sk", "tool": "catia_create_sketch", "args": {"plane": "xy"}},
                {"tool": "catia_sketch_rectangle",
                 "args": {"x1": -20, "y1": -10, "x2": 20, "y2": 10}},
                {"tool": "catia_close_sketch", "args": {}},
                {"id": "pad", "tool": "catia_pad",
                 "args": {"sketch_name": "$sk.data.sketch_name", "height": 10, "direction": "normal"}},
                {"id": "in", "tool": "catia_get_inertia", "args": {}},
                {"id": "ed", "tool": "catia_list_edges", "args": {}},
            ],
            "expect": {"volume_mm3": 8000, "faces": 6, "edges": 12, "vertices": 8},
            "auto_save": False,
        }))
        assert plan["ok"] is True and plan["code"] == "PLAN_OK", plan
        assert plan["data"]["steps"][4]["metrics"]["volume_mm3"] == 8000.0
        assert plan["data"]["steps"][5]["metrics"]["count"] == 12
        srv._execute_tool("catia_save_document", {"file_path": base_path, "overwrite": True})
        base_doc_name = str(d_base.Name)
        fresh = CATIAConnection()
        sc = sidecar.load_sidecar(fresh, base_path, base_doc_name)
        assert sc["loaded"] is True and sc["stale"] is False, sc
        assert sc["counts"]["sketch_outlines"] >= 1, sc
        _close_quiet(d_base)
        d_base = None

        d_pin = _new_part(srv)
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 3})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 15, "direction": "normal"})
        srv._execute_tool("catia_save_document", {"file_path": pin_path, "overwrite": True})
        _close_quiet(d_pin)
        d_pin = None

        d_asm = srv.connection.documents.Add("Product")
        d_asm.Activate()
        add_base = _unwrap(srv._execute_tool("catia_add_component", {"file_path": base_path}))
        add_pin = _unwrap(srv._execute_tool("catia_add_component", {"file_path": pin_path}))
        assert (add_base.get("data") or {}).get("instances"), add_base
        assert (add_pin.get("data") or {}).get("instances"), add_pin
        comps = _data(_unwrap(srv._execute_tool("catia_list_components", {})))["components"]
        base_name, pin_name = comps[0]["name"], comps[1]["name"]

        # 90-degree alignment: local +Z -> target +X at (20, 0, 5) with 3 mm offset
        solved = _unwrap(srv._execute_tool("catia_solve_alignment", {
            "source_origin": [0, 0, 0],
            "source_axis": [0, 0, 1],
            "target_origin": [20, 0, 5],
            "target_axis": [1, 0, 0],
            "mode": "align",
            "offset_mm": 3.0,
            "target_component": base_name,
            "apply_to_component": pin_name,
        }))
        assert solved["ok"] is True, solved
        rb = _data(_unwrap(srv._execute_tool("catia_get_component_transform", {
            "component_name": pin_name
        })))
        assert rb["checks"]["orthogonal"] is True, rb
        assert abs(rb["checks"]["det"] - 1.0) < 1e-6, rb
        assert abs(rb["translation"][0] - 23.0) < 1e-3, rb
        assert abs(rb["translation"][2] - 5.0) < 1e-3, rb
        return {
            "plan_vol": plan["data"]["steps"][4]["metrics"]["volume_mm3"],
            "sidecar_outlines": sc["counts"]["sketch_outlines"],
            "aligned_translation": rb["translation"],
            "det": rb["checks"]["det"],
        }
    finally:
        if prev is None:
            os.environ.pop("CATIA_MCP_SIDECAR", None)
        else:
            os.environ["CATIA_MCP_SIDECAR"] = prev
        _close_quiet(d_asm)
        _close_quiet(d_pin)
        _close_quiet(d_base)
        for idx in range(int(srv.connection.documents.Count), 0, -1):
            doc_i = srv.connection.documents.Item(idx)
            nm = str(getattr(doc_i, "Name", ""))
            if nm.startswith("GoldenE2E"):
                _close_quiet(doc_i)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s16_assembly_audit_bom_and_clearance(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_audit_")
    base_path = os.path.join(tmp_dir, "GoldenAuditBase.CATPart")
    pin_path = os.path.join(tmp_dir, "GoldenAuditPin.CATPart")
    d_base = d_pin = d_asm = None
    try:
        d_base = _new_part(srv)
        srv._execute_tool("catia_set_part_number", {"part_number": "GoldenAuditBase"})
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -20, "y1": -10, "x2": 20, "y2": 10})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"})
        srv._execute_tool("catia_save_document", {"file_path": base_path, "overwrite": True})
        _close_quiet(d_base)
        d_base = None

        d_pin = _new_part(srv)
        srv._execute_tool("catia_set_part_number", {"part_number": "GoldenAuditPin"})
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 3})
        srv._execute_tool("catia_close_sketch", {})
        srv._execute_tool("catia_pad", {"height": 15, "direction": "normal"})
        srv._execute_tool("catia_save_document", {"file_path": pin_path, "overwrite": True})
        _close_quiet(d_pin)
        d_pin = None

        d_asm = srv.connection.documents.Add("Product")
        d_asm.Activate()
        srv._execute_tool("catia_add_component", {"file_path": base_path})
        srv._execute_tool("catia_add_component", {"file_path": pin_path})
        comps = _data(_unwrap(srv._execute_tool("catia_list_components", {})))["components"]
        base_name, pin_name = comps[0]["name"], comps[1]["name"]

        # Place Pin cleanly above Base (z=15..30, gap 5 mm).
        srv._execute_tool("catia_solve_alignment", {
            "source_origin": [0, 0, 0],
            "source_axis": [0, 0, 1],
            "target_origin": [0, 0, 10],
            "target_axis": [0, 0, 1],
            "mode": "align",
            "offset_mm": 5.0,
            "target_component": base_name,
            "apply_to_component": pin_name,
        })
        clear_res = _unwrap(srv._execute_tool("catia_assembly_audit", {}))
        assert clear_res["ok"] is True, clear_res
        cd = clear_res["data"]
        assert cd["totals"]["instance_count"] == 2, cd
        assert cd["totals"]["unique_parts"] == 2, cd
        assert cd["totals"]["total_volume_mm3"] > 8000, cd
        assert cd["clearance_summary"]["overlaps"] == 0, cd
        assert cd["verdict"] == "CLEAR", cd

        # Move Pin into Base to verify interference detection.
        srv._execute_tool("catia_set_component_transform", {
            "component_name": pin_name,
            "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
            "translation": [5, 0, 2],
        })
        ov_res = _unwrap(srv._execute_tool("catia_assembly_audit", {"verify_overlaps": False}))
        assert ov_res["ok"] is True, ov_res
        od = ov_res["data"]
        assert od["clearance_summary"]["overlaps"] >= 1, od
        assert od["verdict"] == "INTERFERENCE_SUSPECTED", od

        return {
            "instances": cd["totals"]["instance_count"],
            "clear_verdict": cd["verdict"],
            "overlap_verdict": od["verdict"],
            "overlaps": od["clearance_summary"]["overlaps"],
            "total_volume_mm3": cd["totals"]["total_volume_mm3"],
        }
    finally:
        _close_quiet(d_asm)
        _close_quiet(d_pin)
        _close_quiet(d_base)
        for idx in range(int(srv.connection.documents.Count), 0, -1):
            doc_i = srv.connection.documents.Item(idx)
            nm = str(getattr(doc_i, "Name", ""))
            if nm.startswith("GoldenAudit"):
                _close_quiet(doc_i)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s17_face_fingerprint_cross_rebuild_and_sketch(srv: CATIAMCPServer) -> dict[str, Any]:
    doc = _new_part(srv)
    try:
        r_sk = _unwrap(srv._execute_tool("catia_create_sketch", {"plane": "xy"}))
        assert r_sk["ok"] is True, r_sk
        assert _unwrap(srv._execute_tool("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 40, "y2": 20}))["ok"]
        srv._execute_tool("catia_close_sketch", {})
        r_pad = _unwrap(srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"}))
        assert r_pad["ok"] is True, r_pad

        lf = _unwrap(srv._execute_tool("catia_list_faces", {}))
        assert lf["ok"] is True, lf
        top = next(
            f for f in lf["data"]["faces"]
            if f.get("kind") == "planar"
            and isinstance(f.get("centroid"), list)
            and abs(f["centroid"][2] - 10.0) < 0.05
        )
        top_fp = top["fingerprint"]
        assert top_fp.startswith("F:planar|"), top

        # Rebuild: add a side boss on yz at x=0 (changes face numbering, leaves top face geometry intact or shifted).
        # Use a small corner chamfer/hole? Better: add a separate pocket on bottom-center or thick? Wait: a through hole shrinks top face area slightly.
        # Add an offset sketch boss on zx plane at y=0, z=0..5 -> adds faces WITHOUT altering top face z=10 area/centroid!
        assert _unwrap(srv._execute_tool("catia_create_sketch", {"plane": "xy", "offset": 0}))["ok"]
        assert _unwrap(srv._execute_tool("catia_sketch_rectangle", {"x1": -10, "y1": 0, "x2": 0, "y2": 10}))["ok"]
        srv._execute_tool("catia_close_sketch", {})
        r_boss = _unwrap(srv._execute_tool("catia_pad", {"height": 5, "direction": "normal"}))
        assert r_boss["ok"] is True, r_boss

        res = _unwrap(srv._execute_tool("catia_resolve_face", {"selector": top_fp, "alias": "top_face"}))
        assert res["ok"] is True, res
        assert res["data"]["fingerprint"].startswith("F:planar|")

        # Verify @alias reuse directly inside catia_create_sketch and catia_thickness.
        r_alias_sk = _unwrap(srv._execute_tool("catia_create_sketch", {"plane": "@top_face"}))
        assert r_alias_sk["ok"] is True, r_alias_sk
        srv._execute_tool("catia_close_sketch", {})

        r_thk = _unwrap(srv._execute_tool("catia_thickness", {"face_name": "@top_face", "offset": 2.0}))
        assert r_thk["ok"] is True, r_thk
        vol = _unwrap(srv._execute_tool("catia_get_inertia", {}))["data"]["volume_mm3"]
        # Original 40*20*10 (8000) + side boss 10*10*5 (500) + thickness 40*20*2 (1600) = 10100 mm3
        assert abs(float(vol) - 10100.0) < 5.0, vol

        # Verify edge resolver works too.
        le = _unwrap(srv._execute_tool("catia_list_edges", {"limit": 1}))
        edge_fp = le["data"]["edges"][0]["fingerprint"]
        re_res = _unwrap(srv._execute_tool("catia_resolve_edge", {"selector": edge_fp}))
        assert re_res["ok"] is True, re_res
        return {
            "top_fp": top_fp,
            "resolved_face": res["data"]["resolved"],
            "volume_after_thickness_mm3": vol,
            "resolved_edge": re_res["data"]["resolved"],
        }
    finally:
        _close_quiet(doc)


def s18_assembly_audit_l_bracket_narrowphase(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_np_")
    d_l = d_pin = d_asm = None
    try:
        l_path = os.path.join(tmp_dir, "GoldenLBracket.CATPart")
        pin_path = os.path.join(tmp_dir, "GoldenNPPin.CATPart")
        report_md = os.path.join(tmp_dir, "audit_report.md")

        # Build L-bracket: (0,0)->(60,0)->(60,20)->(20,20)->(20,60)->(0,60), h=10
        d_l = _new_part(srv)
        srv._execute_tool("catia_set_part_number", {"part_number": "GoldenLBracket"})
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_profile", {"segments": [
            {"type": "line", "p1": [0, 0], "p2": [60, 0]},
            {"type": "line", "p1": [60, 0], "p2": [60, 20]},
            {"type": "line", "p1": [60, 20], "p2": [20, 20]},
            {"type": "line", "p1": [20, 20], "p2": [20, 60]},
            {"type": "line", "p1": [20, 60], "p2": [0, 60]},
            {"type": "line", "p1": [0, 60], "p2": [0, 0]},
        ]})
        srv._execute_tool("catia_close_sketch", {})
        assert _unwrap(srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"}))["ok"]
        assert _unwrap(srv._execute_tool("catia_save_document", {"file_path": l_path, "overwrite": True}))["ok"]
        _close_quiet(d_l)
        d_l = None

        # Build pin: r=5, h=10
        d_pin = _new_part(srv)
        srv._execute_tool("catia_set_part_number", {"part_number": "GoldenNPPin"})
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 5})
        srv._execute_tool("catia_close_sketch", {})
        assert _unwrap(srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"}))["ok"]
        assert _unwrap(srv._execute_tool("catia_save_document", {"file_path": pin_path, "overwrite": True}))["ok"]
        _close_quiet(d_pin)
        d_pin = None

        # Assemble in CATProduct
        d_asm = _unwrap(srv._execute_tool("catia_new_product", {}))
        assert d_asm["ok"] is True, d_asm
        d_asm = srv.connection.active_document
        assert _unwrap(srv._execute_tool("catia_add_component", {"file_path": l_path}))["ok"]
        assert _unwrap(srv._execute_tool("catia_add_component", {"file_path": pin_path}))["ok"]
        comps = _unwrap(srv._execute_tool("catia_list_components", {}))["data"]["components"]
        pin_name = next(c["name"] for c in comps if "GoldenNPPin" in c["name"])

        # Case 1: pin inside L-bracket's EMPTY notch (45, 45, 0) -> AABB overlaps, narrow-phase eliminates FP!
        srv._execute_tool("catia_set_component_transform", {
            "component_name": pin_name,
            "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
            "translation": [45, 45, 0],
        })
        fp_res = _unwrap(srv._execute_tool("catia_assembly_audit", {"verify_overlaps": True}))
        assert fp_res["ok"] is True, fp_res
        fd = fp_res["data"]
        assert fd["clearance_summary"]["aabb_false_positives_eliminated"] == 1, fd
        assert fd["verdict"] == "CLEAR", fd

        # Case 2: pin moved inside solid wall (10, 10, 0) -> TRUE_INTERFERENCE + write Markdown report
        srv._execute_tool("catia_set_component_transform", {
            "component_name": pin_name,
            "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
            "translation": [10, 10, 0],
        })
        ti_res = _unwrap(srv._execute_tool("catia_assembly_audit", {
            "verify_overlaps": True,
            "report_path": report_md,
        }))
        assert ti_res["ok"] is True, ti_res
        td = ti_res["data"]
        assert td["clearance_summary"]["true_interferences"] == 1, td
        assert td["clearance_summary"]["mesh_cache"]["hits"] >= 2, td
        assert td["verdict"] == "TRUE_INTERFERENCE", td
        assert os.path.isfile(report_md), report_md
        return {
            "notch_verdict": fd["verdict"],
            "aabb_fp_eliminated": fd["clearance_summary"]["aabb_false_positives_eliminated"],
            "wall_verdict": td["verdict"],
            "true_interferences": td["clearance_summary"]["true_interferences"],
            "mesh_cache_hits": td["clearance_summary"]["mesh_cache"]["hits"],
            "report_bytes": os.path.getsize(report_md),
        }
    finally:
        _close_quiet(d_asm)
        _close_quiet(d_pin)
        _close_quiet(d_l)
        for idx in range(int(srv.connection.documents.Count), 0, -1):
            doc_i = srv.connection.documents.Item(idx)
            nm = str(getattr(doc_i, "Name", ""))
            if nm.startswith(("GoldenLBracket", "GoldenNPPin")):
                _close_quiet(doc_i)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s19_nested_subassembly_and_datum_mates(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_nested_")
    try:
        parts_dir = os.path.join(tmp_dir, "parts")
        asm_dir = os.path.join(tmp_dir, "assemblies")
        os.makedirs(parts_dir, exist_ok=True)
        os.makedirs(asm_dir, exist_ok=True)

        block_ir = {
            "schema_version": "crosscad-ir/1.2",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_1",
                    "type": "sketch",
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [
                        {"kind": "line", "x1": -0.01, "y1": -0.01, "x2": 0.01, "y2": -0.01},
                        {"kind": "line", "x1": 0.01, "y1": -0.01, "x2": 0.01, "y2": 0.01},
                        {"kind": "line", "x1": 0.01, "y1": 0.01, "x2": -0.01, "y2": 0.01},
                        {"kind": "line", "x1": -0.01, "y1": 0.01, "x2": -0.01, "y2": -0.01},
                    ],
                },
                {"id": "pad_1", "type": "extrude", "sketch": "sk_1", "operation": "boss", "depth": 0.01},
            ],
        }
        id_tf = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
        off_tf = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.03, 0.0, 0.0, 1.0]
        sub_ir = {
            "schema_version": "crosscad-ir/1.2",
            "units": "meters",
            "document_type": "assembly",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {"id": "b1", "type": "component", "source": {"path": "parts/block.ir.json"}, "transform": id_tf, "rotation_order": "row_major"},
                {"id": "b2", "type": "component", "source": {"path": "parts/block.ir.json"}, "transform": off_tf, "rotation_order": "row_major"},
                {
                    "id": "m_sub_fix",
                    "type": "mate",
                    "mate_type": "lock",
                    "sides": [{"component": "b1", "kind": "component"}],
                },
                {
                    "id": "m_sub_yz",
                    "type": "mate",
                    "mate_type": "coincident",
                    "sides": [
                        {"component": "b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [1.0, 0.0, 0.0], "origin_anchor_verified": True}},
                        {"component": "b2", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [1.0, 0.0, 0.0], "origin_anchor_verified": True}},
                    ],
                },
                {
                    "id": "m_sub_xy",
                    "type": "mate",
                    "mate_type": "distance",
                    "value": 0.01,
                    "sides": [
                        {"component": "b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True}},
                        {"component": "b2", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True}},
                    ],
                },
            ],
        }
        top_ir = {
            "schema_version": "crosscad-ir/1.2",
            "units": "meters",
            "document_type": "assembly",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {"id": "base", "type": "component", "source": {"path": "parts/block.ir.json"}, "transform": id_tf, "rotation_order": "row_major"},
                {"id": "sub_1", "type": "component", "source": {"path": "assemblies/sub.ir.json"}, "transform": off_tf, "rotation_order": "row_major"},
                {"id": "m_fix", "type": "mate", "mate_type": "lock", "sides": [{"component": "base", "kind": "component"}]},
                {
                    "id": "m_datum_yz",
                    "type": "mate",
                    "mate_type": "coincident",
                    "sides": [
                        {"component": "base", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [1.0, 0.0, 0.0], "origin_anchor_verified": True}},
                        {"component": "sub_1/b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [1.0, 0.0, 0.0], "origin_anchor_verified": True}},
                    ],
                },
                {
                    "id": "m_datum_xy",
                    "type": "mate",
                    "mate_type": "distance",
                    "value": 0.01,
                    "sides": [
                        {"component": "base", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True}},
                        {"component": "sub_1/b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True}},
                    ],
                },
            ],
        }
        block_p = os.path.join(parts_dir, "block.ir.json")
        sub_p = os.path.join(asm_dir, "sub.ir.json")
        top_p = os.path.join(asm_dir, "top.ir.json")
        for path_i, obj_i in ((block_p, block_ir), (sub_p, sub_ir), (top_p, top_ir)):
            with open(path_i, "w", encoding="utf-8") as fh:
                json.dump(obj_i, fh, ensure_ascii=False, indent=2)

        res = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir_file": top_p,
            "verify_mode": "final_reload",
            "model_name": "GoldenNestedTop",
        }))
        assert res["ok"] is True, res
        data = res.get("data") or {}
        verify = data.get("verify") or {}
        assert verify.get("saved_file_reloaded_and_verified") is True, verify
        assert int(verify.get("constraints_count") or 0) >= 2, verify
        return {
            "built_parts": len(data.get("built_child_parts") or {}),
            "constraints_count": verify.get("constraints_count"),
            "solved_poses_count": len(verify.get("solved_poses_mm") or {}),
        }
    finally:
        _close_parent_before_child(srv.connection.app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s20_crosscad_region_anchors_2d_roundtrip(srv: CATIAMCPServer) -> dict[str, Any]:
    ir_graph = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_multi",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [
                    {"kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.02, "y2": 0.0},
                    {"kind": "line", "x1": 0.02, "y1": 0.0, "x2": 0.02, "y2": 0.01},
                    {"kind": "line", "x1": 0.02, "y1": 0.01, "x2": 0.0, "y2": 0.01},
                    {"kind": "line", "x1": 0.0, "y1": 0.01, "x2": 0.0, "y2": 0.0},
                    {"kind": "line", "x1": 0.03, "y1": 0.0, "x2": 0.05, "y2": 0.0},
                    {"kind": "line", "x1": 0.05, "y1": 0.0, "x2": 0.05, "y2": 0.01},
                    {"kind": "line", "x1": 0.05, "y1": 0.01, "x2": 0.03, "y2": 0.01},
                    {"kind": "line", "x1": 0.03, "y1": 0.01, "x2": 0.03, "y2": 0.0},
                ],
            },
            {
                "id": "pad_sel",
                "type": "extrude",
                "sketch": "sk_multi",
                "operation": "boss",
                "depth": 0.01,
                "region_anchors": [{"point_2d": [0.01, 0.005]}],
            },
        ],
    }
    res = _unwrap(srv._execute_tool("catia_execute_ir", {
        "ir": ir_graph,
        "verify_mode": "final_reload",
        "model_name": "GoldenRegionAnchor2D",
    }))
    assert res["ok"] is True, res
    data = res.get("data") or {}
    warn_codes = [w.get("code") for w in (data.get("warnings") or []) if isinstance(w, dict)]
    assert "REGION_ANCHORS_SKETCH_FILTERED" in warn_codes, warn_codes
    vol = float(((data.get("verify") or {}).get("metrics") or {}).get("volume_mm3") or 0.0)
    assert abs(vol - 2000.0) < 2.0, f"expected 2000 mm3 selected loop, got {vol}"
    return {"volume_mm3": round(vol, 3), "warnings": warn_codes}


def s21_step_audit_single_part(srv: CATIAMCPServer) -> dict[str, Any]:
    from catia_mcp.step_audit import audit_step_file

    tmp_dir = tempfile.mkdtemp(prefix="catia_golden_step_")
    step_path = os.path.join(tmp_dir, "golden_s21.stp")
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 30, "y2": 20})
        srv._execute_tool("catia_close_sketch", {})
        assert _unwrap(srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"}))["ok"]
        exp = _unwrap(srv._execute_tool("catia_export", {"file_path": step_path, "format": "step"}))
        assert exp["ok"] is True and os.path.isfile(step_path), exp
        _close_quiet(doc)
        doc = None

        rc, rep = audit_step_file(step_path, server_factory=lambda: srv, keep_open=False)
        assert rc == 0 and rep.get("ok") is True, (rc, rep)
        assert rep.get("document_type") == "part", rep
        vol = float((rep.get("inertia") or {}).get("volume_mm3") or 0.0)
        assert abs(vol - 6000.0) < 5.0, vol
        return {"document_type": rep["document_type"], "volume_mm3": round(vol, 3)}
    finally:
        _close_quiet(doc)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s22_rotated_cylinder_chord_sagitta_nominal_fit(_srv: CATIAMCPServer) -> dict[str, Any]:
    from catia_mcp.assembly_audit import mesh_pair_clearance

    def _cyl_tris(radius: float, height: float, sides: int, phase_rad: float) -> list[list[list[float]]]:
        tris: list[list[list[float]]] = []
        top_c = [0.0, 0.0, height]
        bot_c = [0.0, 0.0, 0.0]
        ring_b = [
            [radius * math.cos(phase_rad + 2.0 * math.pi * k / sides),
             radius * math.sin(phase_rad + 2.0 * math.pi * k / sides), 0.0]
            for k in range(sides)
        ]
        ring_t = [[p[0], p[1], height] for p in ring_b]
        for k in range(sides):
            kn = (k + 1) % sides
            tris.append([ring_b[k], ring_b[kn], ring_t[kn]])
            tris.append([ring_b[k], ring_t[kn], ring_t[k]])
            tris.append([top_c, ring_t[k], ring_t[kn]])
            tris.append([bot_c, ring_b[kn], ring_b[k]])
        return tris

    cyl_a = _cyl_tris(6.0, 12.0, 12, 0.0)
    cyl_b = _cyl_tris(6.0, 12.0, 12, math.pi / 12.0)
    res_on = mesh_pair_clearance(cyl_a, cyl_b, interference_tol_mm=0.05, chord_sagitta_compensation=True)
    res_off = mesh_pair_clearance(cyl_a, cyl_b, interference_tol_mm=0.05, chord_sagitta_compensation=False)
    assert res_on["status"] == "nominal_fit", res_on
    assert res_on.get("reason") == "nominal_fit_curved_chord_sagitta", res_on
    assert res_on["penetrating"] is False, res_on
    assert res_off["status"] == "true_interference", res_off
    return {
        "penetration_mm": res_on["penetration_depth_mm"],
        "estimated_sagitta_mm": res_on.get("estimated_chord_sagitta_mm"),
        "on_status": res_on["status"],
        "off_status": res_off["status"],
    }


def s23_l4_cold_start_atomic_batch_and_conflict_guard(srv: CATIAMCPServer) -> dict[str, Any]:
    import hashlib

    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s23_"))
    part_path = os.path.join(tmp_dir, "GoldenL4Batch.CATPart")
    doc = _new_part(srv)
    try:
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_rectangle", {"x1": -20.0, "y1": -15.0, "x2": 20.0, "y2": 15.0})
        srv._execute_tool("catia_close_sketch", {})
        assert _unwrap(srv._execute_tool("catia_pad", {"height": 10.0, "direction": "normal"}))["ok"]
        fil = _unwrap(srv._execute_tool("catia_fillet", {
            "radius": 2.0,
            "edge_anchors": [[20.0, 15.0, 5.0]],
            "anchor_tol": 1.0,
        }))
        assert fil["ok"] is True, fil
        assert _unwrap(srv._execute_tool("catia_save_document", {"file_path": part_path, "overwrite": True}))["ok"]
        _close_quiet(doc)
        doc = None

        sha_before = hashlib.sha256(open(part_path, "rb").read()).hexdigest()
        doc = srv.connection.documents.Open(part_path)
        insp = _unwrap(srv._execute_tool("catia_inspect_editable_parameters", {"editable_only": True}))
        assert insp["ok"] is True, insp
        plist = (insp.get("data") or {}).get("parameters") or []
        p_h = next(p["name"] for p in plist if ("凸台" in p["name"] or "Pad" in p["name"]) and ("长度" in p["name"] or "Length" in p["name"]) and abs(float(p.get("value") or 0.0) - 10.0) < 0.1)
        p_r = next(p["name"] for p in plist if ("倒圆角" in p["name"] or "Fillet" in p["name"]) and ("半径" in p["name"] or "Radius" in p["name"]) and abs(float(p.get("value") or 0.0) - 2.0) < 0.1)

        # Conflict guard must refuse before writing and keep file SHA-256 identical
        bad = _unwrap(srv._execute_tool("catia_l4_edit_parameter", {
            "target_kind": "part_parameter",
            "name": p_h,
            "value": 15.0,
            "expected_before": 99.0,
            "before_tol": 0.05,
        }))
        assert bad["ok"] is False and bad.get("code") == "L4_CONFLICTING_IDENTITIES", bad
        assert ((bad.get("data") or {}).get("write_called") is False), bad
        sha_after_guard = hashlib.sha256(open(part_path, "rb").read()).hexdigest()
        assert sha_after_guard == sha_before

        # Atomic 2-parameter batch edit with reload verification
        batch = _unwrap(srv._execute_tool("catia_l4_edit_parameter", {
            "target_kind": "part_parameter",
            "edits": [
                {"name": p_h, "value": 16.0, "expected_before": 10.0, "before_tol": 0.05},
                {"name": p_r, "value": 4.0, "expected_before": 2.0, "before_tol": 0.05},
            ],
            "verify_reload": True,
            "expect_volume_change": True,
        }))
        assert batch["ok"] is True, batch
        inert = _unwrap(srv._execute_tool("catia_get_inertia", {}))["data"]
        vol = float(inert["volume_mm3"])
        exp_vol = (40.0 * 30.0 - (1.0 - math.pi * 0.25) * 4.0 * 4.0) * 16.0
        assert abs(vol - exp_vol) < 0.5, f"expected {exp_vol:.4f}, got {vol:.4f}"
        _close_quiet(doc)
        doc = None
        return {"volume_mm3": round(vol, 4), "expected_mm3": round(exp_vol, 4), "guard_code": bad.get("code")}
    finally:
        _close_quiet(doc)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s24_nonrect_surface_planar_offset_and_export_roundtrip(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s24_"))
    part_path = os.path.join(tmp_dir, "GoldenNonRectSurf.CATPart")
    doc = None
    try:
        ir_c = {
            "schema_version": "crosscad-ir/1.3",
            "profile_version": "1.3.0",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_sf",
                    "type": "sketch",
                    "ref": {"datum": "front", "offset": 0.0},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.04}],
                },
                {"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"},
                {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "closed": False},
            ],
        }
        res = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir": ir_c,
            "verify_mode": "final_reload",
            "model_name": "GoldenNonRectSurf",
            "save_path": part_path,
            "keep_open": True,
        }))
        assert res["ok"] is True, res
        doc = srv.connection.active_document
        insp = _unwrap(srv._execute_tool("catia_inspect_editable_parameters", {"editable_only": True}))
        plist = (insp.get("data") or {}).get("parameters") or []
        p_off = next(p["name"] for p in plist if "sf_off" in p["name"] and abs(float(p.get("value") or 0.0) - 5.0) < 0.1)
        p_rad = next(p["name"] for p in plist if "sk_sf" in p["name"] and ("半径" in p["name"] or "Radius" in p["name"]) and abs(float(p.get("value") or 0.0) - 20.0) < 0.1)

        assert _unwrap(srv._execute_tool("catia_l4_edit_parameter", {
            "target_kind": "part_parameter",
            "name": p_off,
            "value": 12.0,
            "expected_before": 5.0,
            "before_tol": 0.05,
            "verify_reload": True,
            "expect_volume_change": False,
        }))["ok"] is True
        assert _unwrap(srv._execute_tool("catia_l4_edit_parameter", {
            "target_kind": "part_parameter",
            "name": p_rad,
            "value": 30.0,
            "expected_before": 20.0,
            "before_tol": 0.05,
            "verify_reload": True,
            "expect_volume_change": False,
        }))["ok"] is True

        # Measure associative sf_off area and signed Z
        active = srv.connection.active_document
        part = active.Part
        sf = next(hs for hb in part.HybridBodies for hs in hb.HybridShapes if hs.Name == "sf_off")
        spa = active.GetWorkbench("SPAWorkbench")
        m = spa.GetMeasurable(part.CreateReferenceFromObject(sf))
        area_mm2 = float(m.Area) * 1e6
        exp_area = math.pi * 30.0 * 30.0
        assert abs(area_mm2 - exp_area) < 0.1, f"expected {exp_area:.4f}, got {area_mm2:.4f}"

        hsf = part.HybridShapeFactory
        pt = hsf.AddNewPointCoord(0.0, 0.0, 200.0)
        part.HybridBodies.Item(1).AppendHybridShape(pt)
        part.Update()
        z_mm = 200.0 - float(m.GetMinimumDistance(part.CreateReferenceFromObject(pt)))
        sel = active.Selection
        sel.Clear()
        sel.Add(pt)
        sel.Delete()
        part.Update()
        assert abs(z_mm - 12.0) < 1e-3, f"expected +12.0 mm, got {z_mm}"

        # Round-trip export Profile 1.3 open surface IR
        exp_res = _unwrap(srv._execute_tool("catia_export_ir", {"schema_version": "crosscad-ir/1.3"}))
        assert exp_res["ok"] is True, exp_res
        exp_data = exp_res["data"]
        assert exp_data["validation"]["ok"] is True, exp_data["validation"]
        nodes = exp_data["ir"]["nodes"]
        off_nodes = [n for n in nodes if n["type"] == "surface_offset"]
        assert len(off_nodes) == 1
        assert off_nodes[0]["closed"] is False
        assert abs(off_nodes[0]["distance"] - 0.012) < 1e-6
        sk_nodes = [n for n in nodes if n["type"] == "sketch"]
        assert any(e.get("kind") == "circle" for sk in sk_nodes for e in sk.get("profile", []))
        _close_quiet(active)
        doc = None
        return {"area_mm2": round(area_mm2, 4), "z_mm": round(z_mm, 4), "exported_nodes": len(nodes)}
    finally:
        _close_quiet(doc)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s25_nested_subasm_6dof_probe_and_l4_edit(srv: CATIAMCPServer) -> dict[str, Any]:
    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s25_"))
    parts_dir = os.path.join(tmp_dir, "parts")
    asm_dir = os.path.join(tmp_dir, "assemblies")
    os.makedirs(parts_dir, exist_ok=True)
    os.makedirs(asm_dir, exist_ok=True)
    try:
        block_ir = {
            "schema_version": "crosscad-ir/1.2",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_1",
                    "type": "sketch",
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.02, "height": 0.02}],
                },
                {"id": "pad_1", "type": "extrude", "sketch": "sk_1", "operation": "boss", "depth": 0.01},
            ],
        }
        id_tf = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
        off_tf = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.02, 1.0]
        sub_ir = {
            "schema_version": "crosscad-ir/1.2",
            "units": "meters",
            "document_type": "assembly",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {"id": "b1", "type": "component", "source": {"path": "parts/block.ir.json"}, "transform": id_tf, "rotation_order": "row_major"},
                {"id": "b2", "type": "component", "source": {"path": "parts/block.ir.json"}, "transform": off_tf, "rotation_order": "row_major"},
                {"id": "m_sub_fix", "type": "mate", "mate_type": "lock", "sides": [{"component": "b1", "kind": "component"}]},
                {
                    "id": "m_sub_yz",
                    "type": "mate",
                    "mate_type": "coincident",
                    "sides": [
                        {"component": "b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [1.0, 0.0, 0.0], "origin_anchor_verified": True}},
                        {"component": "b2", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [1.0, 0.0, 0.0], "origin_anchor_verified": True}},
                    ],
                },
                {
                    "id": "m_sub_zx",
                    "type": "mate",
                    "mate_type": "coincident",
                    "sides": [
                        {"component": "b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 1.0, 0.0], "origin_anchor_verified": True}},
                        {"component": "b2", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 1.0, 0.0], "origin_anchor_verified": True}},
                    ],
                },
                {
                    "id": "m_sub_xy",
                    "type": "mate",
                    "mate_type": "distance",
                    "value": 0.015,
                    "sides": [
                        {"component": "b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True}},
                        {"component": "b2", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True}},
                    ],
                },
            ],
        }
        top_ir = {
            "schema_version": "crosscad-ir/1.2",
            "units": "meters",
            "document_type": "assembly",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {"id": "base", "type": "component", "source": {"path": "parts/block.ir.json"}, "transform": id_tf, "rotation_order": "row_major"},
                {"id": "sub_1", "type": "component", "source": {"path": "assemblies/sub.ir.json"}, "transform": off_tf, "rotation_order": "row_major"},
                {"id": "m_fix", "type": "mate", "mate_type": "lock", "sides": [{"component": "base", "kind": "component"}]},
                {
                    "id": "m_datum_yz",
                    "type": "mate",
                    "mate_type": "coincident",
                    "sides": [
                        {"component": "base", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [1.0, 0.0, 0.0], "origin_anchor_verified": True}},
                        {"component": "sub_1/b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [1.0, 0.0, 0.0], "origin_anchor_verified": True}},
                    ],
                },
                {
                    "id": "m_datum_xy",
                    "type": "mate",
                    "mate_type": "distance",
                    "value": 0.01,
                    "sides": [
                        {"component": "base", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True}},
                        {"component": "sub_1/b1", "kind": "datum_plane", "anchor": {"kind": "datum_plane", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True}},
                    ],
                },
            ],
        }
        block_p = os.path.join(parts_dir, "block.ir.json")
        sub_p = os.path.join(asm_dir, "sub.ir.json")
        top_p = os.path.join(asm_dir, "top.ir.json")
        for path_i, obj_i in ((block_p, block_ir), (sub_p, sub_ir), (top_p, top_ir)):
            with open(path_i, "w", encoding="utf-8") as fh:
                json.dump(obj_i, fh, ensure_ascii=False, indent=2)

        top_cat = os.path.join(tmp_dir, "GoldenS25Top.CATProduct")
        res = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir_file": top_p,
            "verify_mode": "final_reload",
            "model_name": "GoldenS25Top",
            "save_path": top_cat,
            "keep_open": True,
        }))
        assert res["ok"] is True, res

        insp = _unwrap(srv._execute_tool("catia_inspect_editable_parameters", {"editable_only": True}))
        assert insp["ok"] is True, insp
        idata = insp.get("data") or {}
        sub_csts = [c for c in (idata.get("constraints") or []) if c.get("scope_path") and c.get("value") is not None and abs(float(c["value"]) - 15.0) < 0.1]
        assert len(sub_csts) == 1, f"expected 1 nested 15mm constraint, got {idata.get('constraints')}"
        sc = sub_csts[0]
        sub_scope = sc["scope_path"]
        cst_name = sc["name"]

        edit_res = _unwrap(srv._execute_tool("catia_l4_edit_parameter", {
            "target_kind": "assembly_constraint",
            "subassembly": sub_scope,
            "name": cst_name,
            "value": 25.0,
            "expected_before": 15.0,
            "before_tol": 0.1,
            "verify_reload": True,
        }))
        assert edit_res["ok"] is True, edit_res

        # Probe nested slider component with the driving offset constraint suppressed
        sub_comps = [c["name"] for c in (idata.get("components") or []) if c.get("scope_path") == sub_scope]
        slider_inst = next(nm for nm in sub_comps if "2" in nm) if any("2" in nm for nm in sub_comps) else sub_comps[-1]
        probe = _unwrap(srv._execute_tool("catia_probe_assembly_dofs", {
            "component_name": slider_inst,
            "subassembly": sub_scope,
            "suppress_constraint": cst_name,
        }))
        assert probe["ok"] is True, probe
        pdata = probe.get("data") or {}
        free_dofs = list(pdata.get("free_dofs") or [])
        assert free_dofs == ["translation_z"], pdata
        reset_err = float((pdata.get("reset_state") or {}).get("max_error_mm") or 0.0)
        assert reset_err < 1e-4, pdata

        # Close parent before child (active_document first, then ascending .catproduct, then .catpart)
        app = srv.connection.app
        _close_parent_before_child(app)
        return {"sub_scope": sub_scope, "constraint": cst_name, "free_dofs": free_dofs, "reset_error_mm": reset_err}
    finally:
        _close_parent_before_child(srv.connection.app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s26_rect_pattern_neg_dir_and_tangent_chamfer_roundtrip(srv: CATIAMCPServer) -> dict[str, Any]:
    """Verify negative-axis 2D linear_pattern + tangent chamfer export & roundtrip."""
    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s26_"))
    try:
        ir_doc = {
            "schema_version": "crosscad-ir/1.3",
            "profile_version": "1.3.0",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_base",
                    "type": "sketch",
                    "ref": {"datum": "front", "offset": 0.0},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.1, "height": 0.06}],
                },
                {"id": "pad_base", "type": "extrude", "sketch": "sk_base", "operation": "boss", "end": "blind", "depth": 0.02},
                {
                    "id": "sk_pkt",
                    "type": "sketch",
                    "ref": {"datum": "front", "offset": 0.02},
                    "frame": {"origin": [0.0, 0.0, 0.02], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "rectangle", "cx": -0.02, "cy": 0.012, "width": 0.012, "height": 0.01}],
                },
                {"id": "pkt_1", "type": "extrude", "sketch": "sk_pkt", "operation": "cut", "end": "blind", "depth": 0.008, "reversed": True},
                {
                    "id": "lpat_1",
                    "type": "linear_pattern",
                    "feature": "pkt_1",
                    "direction": "x",
                    "count": 2,
                    "spacing": 0.04,
                    "count2": 2,
                    "spacing2": 0.02,
                    "direction2": "-y",
                },
                {
                    "id": "chamfer_1",
                    "type": "chamfer",
                    "distance": 0.002,
                    "edges": [{"near": [0.0, -0.03, 0.02], "length": 0.1}],
                    "propagate_tangent": True,
                },
            ],
        }
        orig_cat = os.path.join(tmp_dir, "GoldenS26.CATPart")
        exp_ir = os.path.join(tmp_dir, "s26_exported.ir.json")
        r1 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir": ir_doc, "verify_mode": "final_reload",
            "model_name": "GoldenS26", "save_path": orig_cat, "keep_open": True,
        }))
        assert r1["ok"] is True, r1
        orig_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        ov = float(orig_in["volume_mm3"])
        oa = float(orig_in["area_mm2"])

        er = _unwrap(srv._execute_tool("catia_export_ir", {
            "output_path": exp_ir, "schema_version": "crosscad-ir/1.3", "include_baseline": True,
        }))
        assert er["ok"] is True, er
        ed = er["data"]
        assert ed["gaps"] == [], ed["gaps"]
        assert ed["validation"]["ok"] is True, ed["validation"]
        nodes = ed["ir"]["nodes"]
        lpats = [n for n in nodes if n["type"] == "linear_pattern"]
        chams = [n for n in nodes if n["type"] == "chamfer"]
        assert lpats and lpats[0].get("direction2") == "-y", lpats
        assert chams and chams[0].get("propagate_tangent") is True, chams
        _close_parent_before_child(srv.connection.app)

        rt_cat = os.path.join(tmp_dir, "GoldenS26_RT.CATPart")
        r2 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir_file": exp_ir, "verify_mode": "final_reload",
            "model_name": "GoldenS26_RT", "save_path": rt_cat, "keep_open": True,
        }))
        assert r2["ok"] is True, r2
        rt_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        rv = float(rt_in["volume_mm3"])
        ra = float(rt_in["area_mm2"])
        vol_rel = abs(rv - ov) / ov
        area_rel = abs(ra - oa) / oa
        assert vol_rel < 1e-6, f"vol_rel={vol_rel} ov={ov} rv={rv}"
        assert area_rel < 1e-6, f"area_rel={area_rel} oa={oa} ra={ra}"
        return {"vol_mm3": round(rv, 4), "vol_rel_err": vol_rel, "area_rel_err": area_rel}
    finally:
        _close_parent_before_child(srv.connection.app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s27_surface_sweep_trim_thicken_mirror_body_roundtrip(srv: CATIAMCPServer) -> dict[str, Any]:
    """Verify Profile 1.3 surface_sweep+trim_surface+thicken+combine+mirror_body roundtrip."""
    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s27_"))
    try:
        ir_doc = {
            "schema_version": "crosscad-ir/1.3",
            "profile_version": "1.3.0",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_sweep_path",
                    "type": "sketch",
                    "ref": {"datum": "front", "offset": 0.0},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "arc_3point", "x1": 0.08, "y1": 0.0, "xm": 0.06928203230275509, "ym": 0.04, "x2": 0.04, "y2": 0.06928203230275509}],
                },
                {
                    "id": "sk_sweep_prof",
                    "type": "sketch",
                    "frame": {"origin": [0.08, 0.0, 0.0], "xdir": [0.0, 0.0, 1.0], "ydir": [1.0, 0.0, 0.0]},
                    "profile": [{"kind": "arc_3point", "x1": -0.015, "y1": 0.0, "xm": 0.0, "ym": 0.002, "x2": 0.015, "y2": 0.0}],
                },
                {"id": "surf_visor", "type": "surface_sweep", "sketch": "sk_sweep_prof", "path": "sk_sweep_path"},
                {
                    "id": "sk_trim_plane",
                    "type": "sketch",
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [0.7071067811865476, 0.7071067811865476, 0.0], "ydir": [0.0, 0.0, 1.0]},
                    "profile": [{"kind": "rectangle", "cx": 0.08, "cy": 0.0, "width": 0.05, "height": 0.05}],
                },
                {"id": "surf_trim_plane", "type": "surface_planar", "sketch": "sk_trim_plane"},
                {
                    "id": "surf_visor_trim",
                    "type": "trim_surface",
                    "surface_bodies": ["surf_visor"],
                    "trim_tool": "surf_trim_plane",
                    "keep": True,
                    "keep_or_remove": "keep",
                    "mutual": False,
                    "pick_points": [[0.07575812166592552, 0.031380041453937364, 0.0]],
                },
                {"id": "solid_visor_half", "type": "thicken", "surface": "surf_visor_trim", "thickness": 0.002, "side": "both"},
                {
                    "id": "sk_arm_boss",
                    "type": "sketch",
                    "frame": {"origin": [0.06010407640085655, 0.05656854249492381, 0.0], "xdir": [0.0, 1.0, 0.0], "ydir": [0.0, 0.0, 1.0]},
                    "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.004, "height": 0.008}],
                },
                {"id": "solid_arm_body", "type": "extrude", "sketch": "sk_arm_boss", "operation": "boss", "end": "blind", "depth": 0.044, "reversed": True, "merge_result": False},
                {"id": "solid_half_union", "type": "combine", "combine_type": "add", "main_body": "solid_visor_half", "tool_bodies": ["solid_arm_body"]},
                {"id": "solid_full_frame", "type": "mirror_body", "plane": {"datum": "top"}, "bodies": ["solid_half_union"], "merge_solids": True},
            ],
        }
        orig_cat = os.path.join(tmp_dir, "GoldenS27.CATPart")
        exp_ir = os.path.join(tmp_dir, "s27_exported.ir.json")
        r1 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir": ir_doc, "verify_mode": "final_reload",
            "model_name": "GoldenS27", "save_path": orig_cat, "keep_open": True,
        }))
        assert r1["ok"] is True, r1
        orig_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        ov = float(orig_in["volume_mm3"])
        oa = float(orig_in["area_mm2"])

        er = _unwrap(srv._execute_tool("catia_export_ir", {
            "output_path": exp_ir, "schema_version": "crosscad-ir/1.3", "include_baseline": True,
        }))
        assert er["ok"] is True, er
        ed = er["data"]
        assert ed["gaps"] == [], ed["gaps"]
        assert ed["validation"]["ok"] is True, ed["validation"]
        types = {n["type"] for n in ed["ir"]["nodes"]}
        for req in ("surface_sweep", "surface_planar", "trim_surface", "thicken", "combine", "mirror_body"):
            assert req in types, f"Missing {req} in exported types {types}"
        _close_parent_before_child(srv.connection.app)

        rt_cat = os.path.join(tmp_dir, "GoldenS27_RT.CATPart")
        r2 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir_file": exp_ir, "verify_mode": "final_reload",
            "model_name": "GoldenS27_RT", "save_path": rt_cat, "keep_open": True,
        }))
        assert r2["ok"] is True, r2
        rt_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        rv = float(rt_in["volume_mm3"])
        ra = float(rt_in["area_mm2"])
        vol_rel = abs(rv - ov) / ov
        area_rel = abs(ra - oa) / oa
        assert vol_rel < 1e-5, f"vol_rel={vol_rel} ov={ov} rv={rv}"
        assert area_rel < 1e-5, f"area_rel={area_rel} oa={oa} ra={ra}"
        return {"nodes": len(ed["ir"]["nodes"]), "vol_mm3": round(rv, 4), "vol_rel_err": vol_rel, "area_rel_err": area_rel}
    finally:
        _close_parent_before_child(srv.connection.app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s28_gsd_3d_associative_sweep_pappus_update(srv: CATIAMCPServer) -> dict[str, Any]:
    """Verify B30 3D GSD associative sweep tracks arc.Radius 80->90 mm to Pappus precision."""
    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s28_"))
    fpath = os.path.join(tmp_dir, "GoldenS28.CATPart")
    app = srv.connection.app
    try:
        _close_parent_before_child(app)
        doc = app.Documents.Add("Part")
        doc.Activate()
        part = doc.Part
        hsf = part.HybridShapeFactory
        hb = part.HybridBodies.Add()
        hb.Name = "A5_Exact"
        xy = part.OriginElements.PlaneXY
        c_pt = hsf.AddNewPointCoord(0.0, 0.0, 0.0)
        hb.AppendHybridShape(c_pt)
        arc = hsf.AddNewCircleCtrRadWithAngles(
            part.CreateReferenceFromObject(c_pt),
            part.CreateReferenceFromObject(xy),
            False, 80.0, 0.0, 60.0,
        )
        arc.Name = "PathArc"
        hb.AppendHybridShape(arc)
        pt0 = hsf.AddNewPointOnCurveFromPercent(part.CreateReferenceFromObject(arc), 0.0, False)
        pt45 = hsf.AddNewPointOnCurveFromPercent(part.CreateReferenceFromObject(arc), 0.75, False)
        hb.AppendHybridShape(pt0)
        hb.AppendHybridShape(pt45)
        pln0 = hsf.AddNewPlaneNormal(part.CreateReferenceFromObject(arc), part.CreateReferenceFromObject(pt0))
        pln45 = hsf.AddNewPlaneNormal(part.CreateReferenceFromObject(arc), part.CreateReferenceFromObject(pt45))
        hb.AppendHybridShape(pln0)
        hb.AppendHybridShape(pln45)
        part.Update()

        p1 = hsf.AddNewPointOnPlaneWithReference(part.CreateReferenceFromObject(pln0), part.CreateReferenceFromObject(pt0), 0.0, -15.0)
        pm = hsf.AddNewPointOnPlaneWithReference(part.CreateReferenceFromObject(pln0), part.CreateReferenceFromObject(pt0), -2.0, 0.0)
        p2 = hsf.AddNewPointOnPlaneWithReference(part.CreateReferenceFromObject(pln0), part.CreateReferenceFromObject(pt0), 0.0, 15.0)
        for p in (p1, pm, p2):
            hb.AppendHybridShape(p)
        prof3d = hsf.AddNewCircle3Points(
            part.CreateReferenceFromObject(p1),
            part.CreateReferenceFromObject(pm),
            part.CreateReferenceFromObject(p2),
        )
        prof3d.SetLimitation(0)
        hb.AppendHybridShape(prof3d)
        part.Update()

        sw = hsf.AddNewSweepExplicit(part.CreateReferenceFromObject(prof3d), part.CreateReferenceFromObject(arc))
        sw.Name = "AssocVisor60"
        hb.AppendHybridShape(sw)
        part.Update()
        sp = hsf.AddNewHybridSplit(part.CreateReferenceFromObject(sw), part.CreateReferenceFromObject(pln45), 1)
        sp.Name = "AssocVisor45"
        hb.AppendHybridShape(sp)
        part.Update()

        spa = doc.GetWorkbench("SPAWorkbench")
        a60_80 = float(spa.GetMeasurable(part.CreateReferenceFromObject(sw)).Area)
        a45_80 = float(spa.GetMeasurable(part.CreateReferenceFromObject(sp)).Area)
        if abs(a45_80 - 0.25 * a60_80) < 1e-5:
            sp.Orientation = -1
            part.Update()
            a45_80 = float(spa.GetMeasurable(part.CreateReferenceFromObject(sp)).Area)
        assert abs(a60_80 - 0.0025852887959513116) < 1e-9, a60_80
        assert abs(a45_80 - 0.001938966596963484) < 1e-9, a45_80

        arc.Radius.Value = 90.0
        part.Update()
        from catia_mcp.dialogs import save_as as _safe_save_as
        _safe_save_as(doc, fpath)
        _close_parent_before_child(app)

        doc2 = app.Documents.Open(fpath)
        doc2.Activate()
        p2_doc = doc2.Part
        spa2 = doc2.GetWorkbench("SPAWorkbench")
        sw2 = p2_doc.FindObjectByName("AssocVisor60")
        sp2 = p2_doc.FindObjectByName("AssocVisor45")
        a60_90 = float(spa2.GetMeasurable(p2_doc.CreateReferenceFromObject(sw2)).Area)
        a45_90 = float(spa2.GetMeasurable(p2_doc.CreateReferenceFromObject(sp2)).Area)
        assert abs(a60_90 - 0.002903158291616425) < 1e-9, a60_90
        assert abs(a45_90 - 0.0021773687187123187) < 1e-9, a45_90
        return {"a60_80_m2": a60_80, "a60_90_m2": a60_90, "a45_90_m2": a45_90}
    finally:
        _close_parent_before_child(app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s29_v14_multiaxis_threaded_hole_and_external_thread_roundtrip(srv: CATIAMCPServer) -> dict[str, Any]:
    """Verify v1.4 -Z/-X threaded holes, hole.points[], solid annular start_face & roundtrip."""
    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s29_"))
    try:
        ir_doc = {
            "schema_version": "crosscad-ir/1.4",
            "profile_version": "1.4.0",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_base",
                    "type": "sketch",
                    "ref": {"datum": "front"},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.03}],
                },
                {"id": "pad_1", "type": "extrude", "sketch": "sk_base", "operation": "boss", "end": "blind", "reversed": False, "depth": 0.012},
                {
                    "id": "sk_shaft",
                    "type": "sketch",
                    "ref": {"datum": "front", "offset": 0.012},
                    "frame": {"origin": [0.0, 0.0, 0.012], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.012}],
                },
                {"id": "pad_2", "type": "extrude", "sketch": "sk_shaft", "operation": "boss", "end": "blind", "reversed": False, "depth": 0.024},
                {
                    "id": "pkt_3",
                    "type": "hole",
                    "points": [
                        [0.022, 0.0, 0.012],
                        [0.0, 0.022, 0.012],
                        [-0.022, 0.0, 0.012],
                        [0.0, -0.022, 0.012],
                    ],
                    "axis": [0.0, 0.0, -1.0],
                    "diameter": 0.006,
                    "through": True,
                },
                {
                    "id": "hole_z",
                    "type": "hole",
                    "diameter": 0.0085,
                    "point": [0.0, 0.0, 0.036],
                    "axis": [0.0, 0.0, -1.0],
                    "depth": 0.018,
                    "thread": {
                        "standard": "ISO_METRIC",
                        "designation": "M10x1.5",
                        "major_diameter": 0.01,
                        "pitch": 0.0015,
                        "handedness": "right",
                        "depth": 0.014,
                    },
                },
                {
                    "id": "hole_x",
                    "type": "hole",
                    "diameter": 0.005,
                    "point": [0.03, 0.0, 0.006],
                    "axis": [-1.0, 0.0, 0.0],
                    "depth": 0.008,
                    "thread": {
                        "standard": "ISO_METRIC",
                        "designation": "M6x1",
                        "major_diameter": 0.006,
                        "pitch": 0.001,
                        "handedness": "right",
                        "depth": 0.006,
                    },
                },
                {
                    "id": "th_ext",
                    "type": "cosmetic_thread",
                    "placement": "external",
                    "face": {"kind": "cylinder", "near": [0.0, 0.012, 0.024], "radius": 0.012},
                    "start_face": {"kind": "plane", "near": [0.008, 0.0, 0.036], "dir": [0.0, 0.0, 1.0]},
                    "standard": "ISO_METRIC",
                    "designation": "M24x2",
                    "major_diameter": 0.024,
                    "pitch": 0.002,
                    "depth": 0.018,
                    "handedness": "right",
                },
            ],
        }
        orig_cat = os.path.join(tmp_dir, "GoldenS29.CATPart")
        exp_ir = os.path.join(tmp_dir, "s29_exported.ir.json")
        r1 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir": ir_doc, "verify_mode": "final_reload",
            "model_name": "GoldenS29", "save_path": orig_cat, "keep_open": True,
        }))
        assert r1["ok"] is True, r1
        orig_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        ov = float(orig_in["volume_mm3"])
        oa = float(orig_in["area_mm2"])

        er = _unwrap(srv._execute_tool("catia_export_ir", {
            "output_path": exp_ir, "schema_version": "crosscad-ir/1.4", "include_baseline": True,
        }))
        assert er["ok"] is True, er
        ed = er["data"]
        assert ed["gaps"] == [], ed["gaps"]
        assert ed["validation"]["ok"] is True, ed["validation"]
        cts = [n for n in ed["ir"]["nodes"] if n["type"] == "cosmetic_thread"]
        assert len(cts) == 1, cts
        sf_near = cts[0]["start_face"]["near"]
        r_pick = math.hypot(float(sf_near[0]), float(sf_near[1]))
        assert 0.0045 < r_pick < 0.0118, f"start_face.near fell outside solid annulus: {sf_near} (r={r_pick})"
        _close_parent_before_child(srv.connection.app)

        rt_cat = os.path.join(tmp_dir, "GoldenS29_RT.CATPart")
        r2 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir_file": exp_ir, "verify_mode": "final_reload",
            "model_name": "GoldenS29_RT", "save_path": rt_cat, "keep_open": True,
        }))
        assert r2["ok"] is True, r2
        rt_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        rv = float(rt_in["volume_mm3"])
        ra = float(rt_in["area_mm2"])
        vol_rel = abs(rv - ov) / ov
        area_rel = abs(ra - oa) / oa
        assert vol_rel < 1e-6, f"vol_rel={vol_rel} ov={ov} rv={rv}"
        assert area_rel < 1e-6, f"area_rel={area_rel} oa={oa} ra={ra}"
        return {"start_face_r_m": round(r_pick, 6), "vol_rel_err": vol_rel, "area_rel_err": area_rel}
    finally:
        _close_parent_before_child(srv.connection.app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s30_v14_through_cosmetic_thread_and_hole_user_pattern_export(srv: CATIAMCPServer) -> dict[str, Any]:
    """Verify through=true external cosmetic_thread (omitted start_face/depth) & native Hole UserPattern."""
    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s30_"))
    try:
        ir_doc = {
            "schema_version": "crosscad-ir/1.4",
            "profile_version": "1.4.0",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_flange",
                    "type": "sketch",
                    "ref": {"datum": "front"},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.05}],
                },
                {"id": "pad_flange", "type": "extrude", "sketch": "sk_flange", "operation": "boss", "end": "blind", "depth": 0.01},
                {
                    "id": "sk_stud",
                    "type": "sketch",
                    "ref": {"datum": "front", "offset": 0.01},
                    "frame": {"origin": [0.0, 0.0, 0.01], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.016}],
                },
                {"id": "pad_stud", "type": "extrude", "sketch": "sk_stud", "operation": "boss", "end": "blind", "depth": 0.02},
                {
                    "id": "th_full",
                    "type": "cosmetic_thread",
                    "placement": "external",
                    "face": {"kind": "cylinder", "near": [0.008, 0.0, 0.02], "radius": 0.008},
                    "standard": "ISO_METRIC",
                    "designation": "M16x2",
                    "major_diameter": 0.016,
                    "pitch": 0.002,
                    "through": True,
                    "handedness": "right",
                },
            ],
        }
        orig_cat = os.path.join(tmp_dir, "GoldenS30.CATPart")
        exp_ir = os.path.join(tmp_dir, "s30_exported.ir.json")
        r1 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir": ir_doc, "verify_mode": "final_reload",
            "model_name": "GoldenS30", "save_path": orig_cat, "keep_open": True,
        }))
        assert r1["ok"] is True, r1
        # Add native CATIA Hole (孔.1) via point sketch + UserPattern referencing it directly
        sk_seed = _unwrap(srv._execute_tool("catia_create_sketch", {"plane": "XY", "offset": 10.0, "name": "sk_hole_seed"}))
        assert sk_seed["ok"] is True, sk_seed
        assert _unwrap(srv._execute_tool("catia_sketch_point", {"x": 18.0, "y": 0.0}))["ok"] is True
        _unwrap(srv._execute_tool("catia_close_sketch", {}))
        h_r = _unwrap(srv._execute_tool("catia_hole", {
            "diameter": 5.0,
            "through_all": True,
            "reverse": True,
        }))
        assert h_r["ok"] is True, h_r
        hole_name = str((h_r.get("data") or {}).get("feature") or (h_r.get("data") or {}).get("name") or "孔.1")
        sk_pat = _unwrap(srv._execute_tool("catia_create_sketch", {"plane": "XY", "offset": 10.0, "name": "sk_pat_locs"}))
        assert sk_pat["ok"] is True, sk_pat
        for px, py in ((0.0, 18.0), (-18.0, 0.0), (0.0, -18.0)):
            pt_r = _unwrap(srv._execute_tool("catia_sketch_point", {"x": px, "y": py}))
            assert pt_r["ok"] is True, pt_r
        _unwrap(srv._execute_tool("catia_close_sketch", {}))
        pat_r = _unwrap(srv._execute_tool("catia_user_pattern", {
            "count": 3,
            "feature_name": hole_name,
            "sketch_name": sk_pat["data"]["sketch_name"],
        }))
        assert pat_r["ok"] is True, pat_r
        orig_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        ov = float(orig_in["volume_mm3"])

        er = _unwrap(srv._execute_tool("catia_export_ir", {
            "output_path": exp_ir, "schema_version": "crosscad-ir/1.4", "include_baseline": True,
        }))
        assert er["ok"] is True, er
        ed = er["data"]
        assert ed["gaps"] == [], ed["gaps"]
        assert ed["validation"]["ok"] is True, ed["validation"]
        nodes = ed["ir"]["nodes"]
        cts = [n for n in nodes if n["type"] == "cosmetic_thread"]
        assert len(cts) == 1 and cts[0].get("through") is True, cts
        mp_holes = [n for n in nodes if n["type"] == "hole" and isinstance(n.get("points"), list)]
        assert len(mp_holes) == 1 and len(mp_holes[0]["points"]) == 4, mp_holes
        _close_parent_before_child(srv.connection.app)

        rt_cat = os.path.join(tmp_dir, "GoldenS30_RT.CATPart")
        r2 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir_file": exp_ir, "verify_mode": "final_reload",
            "model_name": "GoldenS30_RT", "save_path": rt_cat, "keep_open": True,
        }))
        assert r2["ok"] is True, r2
        rt_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        rv = float(rt_in["volume_mm3"])
        vol_rel = abs(rv - ov) / ov
        assert vol_rel < 1e-6, f"vol_rel={vol_rel} ov={ov} rv={rv}"
        return {"through": True, "hole_points": len(mp_holes[0]["points"]), "vol_rel_err": vol_rel}
    finally:
        _close_parent_before_child(srv.connection.app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s31_v14_associative_visor_export_mirror_body_and_l4_radius_edit(srv: CATIAMCPServer) -> dict[str, Any]:
    """Verify v1.4 assoc visor solid-only bbox, mirror_body export, and cold L4 R=80->90 mm edit."""
    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s31_"))
    try:
        ir_doc = {
            "schema_version": "crosscad-ir/1.4",
            "profile_version": "1.4.0",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_sweep_path",
                    "type": "sketch",
                    "ref": {"datum": "front"},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{
                        "kind": "arc_3point",
                        "x1": 0.08, "y1": 0.0,
                        "xm": 0.069282032, "ym": 0.04,
                        "x2": 0.04, "y2": 0.069282032,
                        "driving_radius": True, "lock_center": True, "lock_angles": True,
                    }],
                },
                {
                    "id": "sk_sweep_prof",
                    "type": "sketch",
                    "ref": {"attach": {"kind": "curve_normal", "curve": "sk_sweep_path", "at": "start"}},
                    "frame": {"origin": [0.08, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 0.0, -1.0]},
                    "profile": [{"kind": "arc_3point", "x1": 0.0, "y1": 0.015, "xm": 0.002, "ym": 0.0, "x2": 0.0, "y2": -0.015}],
                },
                {"id": "surf_visor", "type": "surface_sweep", "sketch": "sk_sweep_prof", "path": "sk_sweep_path"},
                {
                    "id": "sk_surf_trim_plane",
                    "type": "sketch",
                    "ref": {"plane": {"origin": [0.0, 0.0, 0.0], "normal": [0.707106781, -0.707106781, 0.0]}},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [0.707106781, 0.707106781, 0.0], "ydir": [0.0, 0.0, 1.0]},
                    "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.2, "height": 0.2}],
                },
                {"id": "surf_trim_plane", "type": "surface_planar", "sketch": "sk_surf_trim_plane"},
                {
                    "id": "surf_visor_trim",
                    "type": "trim_surface",
                    "surface_bodies": ["surf_visor"],
                    "trim_tool": "surf_trim_plane",
                    "keep": True, "keep_or_remove": "keep", "mutual": False,
                    "pick_points": [[0.07322826, 0.030332138, 0.0]],
                },
                {"id": "thicken_1", "type": "thicken", "surface": "surf_visor_trim", "thickness": 0.002, "side": "both"},
                {
                    "id": "sk_window_cut",
                    "type": "sketch",
                    "ref": {"attach": {"kind": "point_on_curve", "curve": "sk_sweep_path", "at": 0.375, "normal_offset": 0.015}},
                    "frame": {"origin": [0.087768556, 0.036354926, 0.0], "xdir": [-0.382683432, 0.923879533, 0.0], "ydir": [0.0, 0.0, 1.0]},
                    "profile": [{"kind": "spline", "closed": True, "points": [0.008, 0.0, 0.005, 0.005, -0.005, 0.005, -0.008, 0.0, -0.005, -0.005, 0.005, -0.005]}],
                },
                {"id": "pkt_2", "type": "extrude", "sketch": "sk_window_cut", "operation": "cut", "end": "blind", "reversed": True, "depth": 0.03},
                {
                    "id": "sk_arm_boss",
                    "type": "sketch",
                    "ref": {"attach": {"kind": "point_on_curve", "curve": "sk_sweep_path", "at": 0.75, "normal_offset": 0.003535534}},
                    "frame": {"origin": [0.060104076, 0.056568542, 0.0], "xdir": [0.0, 1.0, 0.0], "ydir": [0.0, 0.0, 1.0]},
                    "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.004, "height": 0.008}],
                },
                {"id": "pad_1", "type": "extrude", "sketch": "sk_arm_boss", "operation": "boss", "end": "blind", "reversed": True, "depth": 0.044, "merge_result": False},
                {"id": "comb_3", "type": "combine", "main_body": "pkt_2", "tool_bodies": ["pad_1"], "combine_type": "add"},
                {"id": "mirror_4", "type": "mirror_body", "plane": {"datum": "top"}, "bodies": ["comb_3"], "merge_solids": True},
            ],
        }
        orig_cat = os.path.join(tmp_dir, "GoldenS31.CATPart")
        exp_ir = os.path.join(tmp_dir, "s31_exported.ir.json")
        r1 = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir": ir_doc, "verify_mode": "final_reload",
            "model_name": "GoldenS31", "save_path": orig_cat, "keep_open": True,
        }))
        assert r1["ok"] is True, r1
        bb = r1["data"]["verify"]["metrics"]["tight_bbox_mm"]
        dy_mm = float(bb["max"]["y"]) - float(bb["min"]["y"])
        assert abs(dy_mm - 118.79394) < 0.05, f"GSD leaked into solid tight_bbox: dy={dy_mm} bb={bb}"

        er = _unwrap(srv._execute_tool("catia_export_ir", {
            "output_path": exp_ir, "schema_version": "crosscad-ir/1.4", "include_baseline": True,
        }))
        assert er["ok"] is True, er
        ed = er["data"]
        assert ed["gaps"] == [], ed["gaps"]
        assert ed["validation"]["ok"] is True, ed["validation"]
        assert any(n["type"] == "mirror_body" for n in ed["ir"]["nodes"]), ed["ir"]["nodes"]
        _close_parent_before_child(srv.connection.app)

        # Cold-start L4 edit: sk_sweep_path driving radius 80 -> 90 mm
        doc_l4 = srv.connection.app.Documents.Open(orig_cat)
        doc_l4.Activate()
        insp = _unwrap(srv._execute_tool("catia_inspect_editable_parameters", {"editable_only": True}))
        assert insp["ok"] is True, insp
        cands = [
            p for p in (insp["data"].get("parameters") or [])
            if p.get("value") is not None and abs(float(p["value"]) - 80.0) < 1e-3
            and ("半径" in str(p.get("name") or "") or "radius" in str(p.get("name") or "").lower())
        ]
        assert len(cands) == 1, f"expected 1 driving radius param=80, got {cands}"
        ed_res = _unwrap(srv._execute_tool("catia_l4_edit_parameter", {
            "name": cands[0]["name"],
            "value": 90.0,
            "expected_before": 80.0,
            "before_tol": 1e-3,
            "verify_reload": True,
        }))
        assert ed_res["ok"] is True, ed_res

        doc_chk = srv.connection.app.Documents.Open(orig_cat)
        try:
            p2 = doc_chk.Part
            spa = doc_chk.GetWorkbench("SPAWorkbench")
            sp_obj = p2.FindObjectByName("surf_visor_trim")
            a45 = float(spa.GetMeasurable(p2.CreateReferenceFromObject(sp_obj)).Area)
            assert abs(a45 - 0.0021773687187123187) < 1e-9, f"Pappus mismatch after 80->90mm: {a45}"
        finally:
            doc_chk.Close()
        return {"solid_dy_mm": round(dy_mm, 5), "candidate_count": len(cands), "a45_90_m2": a45}
    finally:
        _close_parent_before_child(srv.connection.app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def s32_v14_assembly_with_threaded_part_export_and_roundtrip(srv: CATIAMCPServer) -> dict[str, Any]:
    """Verify .CATProduct containing Profile 1.4 threaded part auto-promotes & roundtrips."""
    from pathlib import Path

    tmp_dir = os.path.realpath(tempfile.mkdtemp(prefix="catia_golden_s32_"))
    try:
        hub_path = os.path.join(tmp_dir, "S32Hub.CATPart")
        col_path = os.path.join(tmp_dir, "S32Collar.CATPart")
        asm_path = os.path.join(tmp_dir, "S32Asm.CATProduct")
        pkg_dir = os.path.join(tmp_dir, "s32_pkg")

        hub_ir = {
            "schema_version": "crosscad-ir/1.4",
            "profile_version": "1.4.0",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_f",
                    "type": "sketch",
                    "ref": {"datum": "front"},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.025}],
                },
                {"id": "pad_f", "type": "extrude", "sketch": "sk_f", "operation": "boss", "end": "blind", "depth": 0.01},
                {
                    "id": "sk_s",
                    "type": "sketch",
                    "ref": {"datum": "front", "offset": 0.01},
                    "frame": {"origin": [0.0, 0.0, 0.01], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.01}],
                },
                {"id": "pad_s", "type": "extrude", "sketch": "sk_s", "operation": "boss", "end": "blind", "depth": 0.02},
                {
                    "id": "h_tap",
                    "type": "hole",
                    "diameter": 0.0085,
                    "point": [0.0, 0.0, 0.03],
                    "axis": [0.0, 0.0, -1.0],
                    "depth": 0.014,
                    "thread": {
                        "standard": "ISO_METRIC", "designation": "M10x1.5",
                        "major_diameter": 0.01, "pitch": 0.0015, "handedness": "right", "depth": 0.01,
                    },
                },
                {
                    "id": "th_ext",
                    "type": "cosmetic_thread",
                    "placement": "external",
                    "face": {"kind": "cylinder", "near": [0.01, 0.0, 0.02], "radius": 0.01},
                    "start_face": {"kind": "plane", "near": [0.007, 0.0, 0.03], "dir": [0.0, 0.0, 1.0]},
                    "standard": "ISO_METRIC", "designation": "M20x2",
                    "major_diameter": 0.02, "pitch": 0.002, "depth": 0.015, "handedness": "right",
                },
            ],
        }
        col_ir = {
            "schema_version": "crosscad-ir/1.2",
            "units": "meters",
            "extrude_direction_basis": "sketch_frame",
            "nodes": [
                {
                    "id": "sk_c",
                    "type": "sketch",
                    "ref": {"datum": "front"},
                    "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                    "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.018}],
                },
                {"id": "pad_c", "type": "extrude", "sketch": "sk_c", "operation": "boss", "end": "blind", "depth": 0.008},
                {
                    "id": "h_bore",
                    "type": "hole",
                    "diameter": 0.02,
                    "point": [0.0, 0.0, 0.008],
                    "axis": [0.0, 0.0, -1.0],
                    "through": True,
                },
            ],
        }
        r_h = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir": hub_ir, "verify_mode": "final_reload", "model_name": "S32Hub", "save_path": hub_path,
        }))
        assert r_h["ok"] is True, r_h
        r_c = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir": col_ir, "verify_mode": "final_reload", "model_name": "S32Collar", "save_path": col_path,
        }))
        assert r_c["ok"] is True, r_c

        _unwrap(srv._execute_tool("catia_new_product", {"name": "S32Asm"}))
        add_h = _unwrap(srv._execute_tool("catia_add_component", {"file_path": hub_path}))
        add_c = _unwrap(srv._execute_tool("catia_add_component", {"file_path": col_path}))
        assert add_h["ok"] is True and add_c["ok"] is True, (add_h, add_c)
        comps = _unwrap(srv._execute_tool("catia_list_components", {}))["data"]["components"]
        hub_inst, col_inst = comps[0]["name"], comps[1]["name"]
        mv = _unwrap(srv._execute_tool("catia_move_component", {"component_name": col_inst, "tz": 10.0}))
        assert mv["ok"] is True, mv
        c_fix = _unwrap(srv._execute_tool("catia_add_assembly_constraint", {
            "type": "fix",
            "element1": {"component": hub_inst, "kind": "component"},
        }))
        assert c_fix["ok"] is True, c_fix
        c_conc = _unwrap(srv._execute_tool("catia_add_assembly_constraint", {
            "type": "concentric",
            "element1": {"component": hub_inst, "kind": "axis", "anchor": {"near": [0.0, 0.0, 20.0], "geometry_name": 4, "area_mm2": 1256.64}},
            "element2": {"component": col_inst, "kind": "axis", "anchor": {"near": [0.0, 0.0, 4.0], "geometry_name": 4, "area_mm2": 502.65}},
        }))
        assert c_conc["ok"] is True, c_conc
        c_cnt = _unwrap(srv._execute_tool("catia_add_assembly_constraint", {
            "type": "contact",
            "element1": {"component": hub_inst, "kind": "face", "anchor": {"near": [0.0, 0.0, 10.0], "dir": [0.0, 0.0, 1.0], "geometry_name": 7}},
            "element2": {"component": col_inst, "kind": "face", "anchor": {"near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, -1.0], "geometry_name": 7}},
        }))
        assert c_cnt["ok"] is True, c_cnt
        r_save = _unwrap(srv._execute_tool("catia_save_document", {"file_path": asm_path, "overwrite": True}))
        assert r_save["ok"] is True, r_save
        orig_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        ov = float(orig_in["volume_mm3"])

        er = _unwrap(srv._execute_tool("catia_export_ir", {
            "output_path": pkg_dir, "format": "package", "schema_version": "crosscad-ir/1.4", "include_baseline": True,
        }))
        assert er["ok"] is True, er
        ed = er["data"]
        assert ed["gaps"] == [], ed["gaps"]
        manifest = json.loads((Path(pkg_dir) / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["schema_version"] == "crosscad-ir/1.4", manifest
        part_ir_texts = [p.read_text(encoding="utf-8") for p in sorted((Path(pkg_dir) / "parts").glob("*.ir.json"))]
        assert any('"cosmetic_thread"' in t and '"thread"' in t for t in part_ir_texts)
        _close_parent_before_child(srv.connection.app)

        rt_res = _unwrap(srv._execute_tool("catia_execute_ir", {
            "ir_file": str(Path(pkg_dir) / manifest["entry"]),
            "verify_mode": "final_reload",
            "model_name": "S32Asm_RT",
            "save_path": os.path.join(tmp_dir, "S32Asm_RT.CATProduct"),
            "keep_open": True,
        }))
        assert rt_res["ok"] is True, rt_res
        rt_in = _unwrap(srv._execute_tool("catia_get_inertia", {"position_unit": "mm"}))["data"]
        rv = float(rt_in["volume_mm3"])
        vol_rel = abs(rv - ov) / ov
        assert vol_rel < 1e-6, f"vol_rel={vol_rel} ov={ov} rv={rv}"
        return {"manifest_schema": manifest["schema_version"], "parts": len(part_ir_texts), "vol_rel_err": vol_rel}
    finally:
        _close_parent_before_child(srv.connection.app)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _close_parent_before_child(app: Any) -> None:
    """Close CATIA documents parent-first (active .CATProduct, then ascending .CATProduct, then .CATPart)."""
    for _ in range(64):
        if int(app.Documents.Count) <= 0:
            return
        closed = False
        try:
            act = app.ActiveDocument
            if str(getattr(act, "Name", "") or "").lower().endswith(".catproduct"):
                act.Close()
                closed = True
        except Exception:  # noqa: BLE001
            pass
        if not closed:
            cnt = int(app.Documents.Count)
            for idx in range(1, cnt + 1):
                try:
                    d = app.Documents.Item(idx)
                    if str(getattr(d, "Name", "") or "").lower().endswith(".catproduct"):
                        d.Close()
                        closed = True
                        break
                except Exception:  # noqa: BLE001
                    continue
        if not closed:
            cnt = int(app.Documents.Count)
            for idx in range(1, cnt + 1):
                try:
                    d = app.Documents.Item(idx)
                    if str(getattr(d, "Name", "") or "").lower().endswith(".catpart"):
                        d.Close()
                        closed = True
                        break
                except Exception:  # noqa: BLE001
                    continue
        if not closed:
            break


SCENARIOS: list[tuple[str, Callable[[CATIAMCPServer], dict[str, Any]]]] = [
    ("01_server_info_and_diagnose", s01_server_info_and_diagnose),
    ("02_save_chinese_folder_ascii_name", s02_save_chinese_folder_ascii_name),
    ("03_planner_step_refs_and_assertions", s03_planner_step_refs_and_assertions),
    ("04_extreme_point_tip_feature", s04_extreme_point_tip_feature),
    ("05_multibody_mesh_bbox_isolation", s05_multibody_mesh_bbox_isolation),
    ("06_hole_and_edge_fingerprints", s06_hole_and_edge_fingerprints),
    ("07_gsd_split_convex_vs_nonconvex", s07_gsd_split_convex_vs_nonconvex),
    ("08_assembly_alignment_solver_live", s08_assembly_alignment_solver_live),
    ("09_set_view_parallel_and_readback", s09_set_view_parallel_and_readback),
    ("10_sidecar_opt_in_roundtrip", s10_sidecar_opt_in_roundtrip),
    ("11_fillet_overcut_rollback", s11_fillet_overcut_rollback),
    ("12_drawing_projection_dxf_and_pdf_guard", s12_drawing_projection_dxf_and_pdf_guard),
    ("13_assembly_replace_component_file_path_map", s13_assembly_replace_component_file_path_map),
    ("14_gsd_helix_and_sweep_cut", s14_gsd_helix_and_sweep_cut),
    ("15_end_to_end_plan_align_sidecar_wave1b", s15_end_to_end_plan_align_sidecar_wave1b),
    ("16_assembly_audit_bom_and_clearance", s16_assembly_audit_bom_and_clearance),
    ("17_face_fingerprint_cross_rebuild_and_sketch", s17_face_fingerprint_cross_rebuild_and_sketch),
    ("18_assembly_audit_l_bracket_narrowphase", s18_assembly_audit_l_bracket_narrowphase),
    ("19_nested_subassembly_and_datum_mates", s19_nested_subassembly_and_datum_mates),
    ("20_crosscad_region_anchors_2d_roundtrip", s20_crosscad_region_anchors_2d_roundtrip),
    ("21_step_audit_single_part", s21_step_audit_single_part),
    ("22_rotated_cylinder_chord_sagitta_nominal_fit", s22_rotated_cylinder_chord_sagitta_nominal_fit),
    ("23_l4_cold_start_atomic_batch_and_conflict_guard", s23_l4_cold_start_atomic_batch_and_conflict_guard),
    ("24_nonrect_surface_planar_offset_and_export_roundtrip", s24_nonrect_surface_planar_offset_and_export_roundtrip),
    ("25_nested_subasm_6dof_probe_and_l4_edit", s25_nested_subasm_6dof_probe_and_l4_edit),
    ("26_rect_pattern_neg_dir_and_tangent_chamfer_roundtrip", s26_rect_pattern_neg_dir_and_tangent_chamfer_roundtrip),
    ("27_surface_sweep_trim_thicken_mirror_body_roundtrip", s27_surface_sweep_trim_thicken_mirror_body_roundtrip),
    ("28_gsd_3d_associative_sweep_pappus_update", s28_gsd_3d_associative_sweep_pappus_update),
    ("29_v14_multiaxis_threaded_hole_and_external_thread_roundtrip", s29_v14_multiaxis_threaded_hole_and_external_thread_roundtrip),
    ("30_v14_through_cosmetic_thread_and_hole_user_pattern_export", s30_v14_through_cosmetic_thread_and_hole_user_pattern_export),
    ("31_v14_associative_visor_export_mirror_body_and_l4_radius_edit", s31_v14_associative_visor_export_mirror_body_and_l4_radius_edit),
    ("32_v14_assembly_with_threaded_part_export_and_roundtrip", s32_v14_assembly_with_threaded_part_export_and_roundtrip),
]


def _render_md(report: dict[str, Any]) -> str:
    lines = [
        "# CATIA V5 Golden Live Suite Report",
        "",
        f"- CATIA: `{report['catia']}`",
        f"- Result: **{report['passed']}/{report['total']} passed** in {report['elapsed_s']:.1f}s",
        f"- Documents before/after: `{report['documents_before']}` / `{report['documents_after']}`",
        "",
        "| Scenario | Status | Elapsed (s) | Detail |",
        "| --- | :---: | ---: | --- |",
    ]
    for item in report["scenarios"]:
        status = "PASS" if item["ok"] else "FAIL"
        detail = json.dumps(item.get("detail") or item.get("error"), ensure_ascii=False)
        lines.append(f"| `{item['name']}` | {status} | {item['elapsed_s']:.2f} | `{detail}` |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Golden live CATIA V5 regression suite")
    parser.add_argument("--json", dest="json_path", help="Write JSON report here")
    parser.add_argument("--md", dest="md_path", help="Write Markdown report here")
    args = parser.parse_args(argv)

    srv = CATIAMCPServer()
    srv.connection.ensure_connected()
    version = srv.connection._get_version()
    before = int(srv.connection.documents.Count)
    print(f"Golden suite starting on {version} (pre-existing documents: {before})")

    t_all = time.perf_counter()
    results: list[dict[str, Any]] = []
    passed = 0
    for name, fn in SCENARIOS:
        t0 = time.perf_counter()
        try:
            detail = fn(srv)
            ok = True
            err = None
            passed += 1
        except Exception as exc:  # noqa: BLE001
            detail = None
            ok = False
            err = f"{type(exc).__name__}: {exc}"
        elapsed = round(time.perf_counter() - t0, 2)
        results.append({"name": name, "ok": ok, "elapsed_s": elapsed,
                        "detail": detail, "error": err})
        print(f"[{'PASS' if ok else 'FAIL'}] {name} ({elapsed:.2f}s) "
              f"{detail if ok else err}")

    after = int(srv.connection.documents.Count)
    total_s = round(time.perf_counter() - t_all, 2)
    report = {
        "catia": version,
        "passed": passed,
        "total": len(SCENARIOS),
        "elapsed_s": total_s,
        "documents_before": before,
        "documents_after": after,
        "scenarios": results,
    }
    print(f"\nSummary: {passed}/{len(SCENARIOS)} passed in {total_s:.2f}s "
          f"(docs {before} -> {after})")
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    if args.md_path:
        with open(args.md_path, "w", encoding="utf-8") as fh:
            fh.write(_render_md(report))
    return 0 if (passed == len(SCENARIOS) and before == after) else 1


if __name__ == "__main__":
    raise SystemExit(main())
