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
    assert info["ok"] is True
    assert info["data"]["tool_count"] == 165
    assert "connection_attempted" in info["data"]["catia"]
    caps = diag.get("capabilities") or {}
    diffs = caps.get("known_release_differences") or []
    assert len(diffs) == 2
    return {
        "version": info["data"]["version"],
        "tool_count": info["data"]["tool_count"],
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
                {"tool": "catia_pad",
                 "args": {"sketch_name": "$sk.created.0", "height": 10,
                          "direction": "normal"}},
            ],
            "expect": {"volume_mm3": 8000, "faces": 6, "edges": 12, "vertices": 8},
            "auto_save": False,
        }))
        assert res["ok"] is True and res["code"] == "PLAN_OK", res
        resolved = res["data"]["steps"][3].get("resolved_args", {}).get("sketch_name")
        assert resolved and not str(resolved).startswith("$")
        return {"resolved_sketch": resolved, "code": res["code"]}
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

        res = _unwrap(srv._execute_tool("catia_get_extreme_point", {"axis": "all"}))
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

        b_main = _unwrap(srv._execute_tool("catia_get_bounding_box", {
            "body": main_name, "method": "mesh"
        }))
        b_two = _unwrap(srv._execute_tool("catia_get_bounding_box", {
            "body": "Body2", "method": "mesh"
        }))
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
        inertia = _unwrap(srv._execute_tool("catia_get_inertia", {}))
        edges = _unwrap(srv._execute_tool("catia_list_edges", {}))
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
        srv._execute_tool("catia_add_component", {"file_path": base_path})
        srv._execute_tool("catia_add_component", {"file_path": pin_path})

        comps = _unwrap(srv._execute_tool("catia_list_components", {}))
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
        rb = _unwrap(srv._execute_tool("catia_get_component_transform", {
            "component_name": pin_name
        }))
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
        assert "parallel projection" in msg, msg
        return {"ok": True, "took": "the camera took them" in msg}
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
