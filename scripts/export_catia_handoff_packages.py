# -*- coding: utf-8 -*-
"""Export representative CATIA-native models as validated crosscad-package/1 bundles.

Creates 2 genuine CATIA V5 models on live B30 SP0, exports each with
``catia_export_ir(format='package', include_baseline=True)`` (including full
6-metric ``inertia_com_kg_m2`` and ``tight_bbox_m``), closes the authoring part,
and executes an independent ``catia_execute_ir(..., verify_mode='final_reload')``
self-roundtrip against each bundle to confirm ``PASS_CORE_STRICT`` across all 6 metrics.

Usage:
    python scripts/export_catia_handoff_packages.py
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import crosscad_ir
from crosscad_ir.baseline import compare as baseline_compare
from crosscad_ir.evidence import sha256_file

from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPORTS_DIR = REPO_ROOT / "benchmarks" / "crosscad_exports"


def _call(srv: CATIAMCPServer, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    module = srv._tool_router[tool]
    res = module.execute(tool, args)
    if isinstance(res, str):
        try:
            parsed = json.loads(res)
            if isinstance(parsed, dict):
                res = parsed
            else:
                res = {"ok": True, "message": res, "data": {}}
        except Exception:
            res = {"ok": True, "message": res, "data": {}}
    if isinstance(res, dict) and res.get("ok") is False:
        raise SystemExit(f"Tool {tool} failed: {res}")
    return res


def _build_plate_with_hole_fillet(srv: CATIAMCPServer) -> None:
    """80x60x20 mm plate + Ø10 mm through hole at (20,0) + R3 mm fillet at (40,30,10)."""
    _call(srv, "catia_new_part", {"name": "catia_plate_with_hole_fillet", "defer_save": True})
    _call(srv, "catia_create_sketch", {"plane": "xy", "name": "sk_base"})
    _call(srv, "catia_sketch_rectangle", {"x1": -40.0, "y1": -30.0, "x2": 40.0, "y2": 30.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pad", {"sketch_name": "sk_base", "height": 20.0, "direction": "normal", "auto_flip": False})

    _call(srv, "catia_create_sketch", {"plane": "xy", "name": "sk_hole"})
    _call(srv, "catia_sketch_circle", {"cx": 20.0, "cy": 0.0, "radius": 5.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pocket", {"sketch_name": "sk_hole", "through_all": True, "direction": "normal"})

    _call(srv, "catia_fillet", {"radius": 3.0, "edge_anchors": [[40.0, 30.0, 10.0]], "anchor_tol": 1.0})


def _build_stepped_flange_block(srv: CATIAMCPServer) -> None:
    """100x60x16 mm base pad + 50x40x12 mm upper boss + Ø16 mm through-all pocket + 2 mm chamfer."""
    _call(srv, "catia_new_part", {"name": "catia_stepped_flange_block", "defer_save": True})
    _call(srv, "catia_create_sketch", {"plane": "xy", "name": "sk_base"})
    _call(srv, "catia_sketch_rectangle", {"x1": -50.0, "y1": -30.0, "x2": 50.0, "y2": 30.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pad", {"sketch_name": "sk_base", "height": 16.0, "direction": "normal", "auto_flip": False})

    _call(
        srv,
        "catia_create_sketch",
        {
            "plane": {"type": "frame", "origin": [0.0, 0.0, 16.0], "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0]},
            "name": "sk_boss",
        },
    )
    _call(srv, "catia_sketch_rectangle", {"x1": -25.0, "y1": -20.0, "x2": 25.0, "y2": 20.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pad", {"sketch_name": "sk_boss", "height": 12.0, "direction": "normal", "auto_flip": False})

    _call(
        srv,
        "catia_create_sketch",
        {
            "plane": {"type": "frame", "origin": [0.0, 0.0, 28.0], "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0]},
            "name": "sk_bore",
        },
    )
    _call(srv, "catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 8.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pocket", {"sketch_name": "sk_bore", "through_all": True, "direction": "reverse"})

    _call(srv, "catia_chamfer", {"length": 2.0, "angle": 45.0, "edge_anchors": [[25.0, 20.0, 22.0]], "anchor_tol": 1.0})


def _build_block_with_var_fillet(srv: CATIAMCPServer) -> None:
    """80x60x20 mm block + R1->R3 mm variable-radius fillet at (40,30,10)."""
    _call(srv, "catia_new_part", {"name": "catia_block_with_var_fillet", "defer_save": True})
    _call(srv, "catia_create_sketch", {"plane": "xy", "name": "sk_base"})
    _call(srv, "catia_sketch_rectangle", {"x1": -40.0, "y1": -30.0, "x2": 40.0, "y2": 30.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pad", {"sketch_name": "sk_base", "height": 20.0, "direction": "normal", "auto_flip": False})
    _call(
        srv,
        "catia_var_fillet",
        {
            "edge_anchors": [[40.0, 30.0, 10.0]],
            "anchor_tol": 1.0,
            "control_points": [
                {"radius": 1.0, "ratio": 0.0},
                {"radius": 3.0, "ratio": 1.0},
            ],
        },
    )


def _build_bolt_circle_flange(srv: CATIAMCPServer) -> None:
    """Ø60x10 mm flange + Ø6 mm through-all bolt hole + 4x90 deg circular pattern."""
    _call(srv, "catia_new_part", {"name": "catia_bolt_circle_flange", "defer_save": True})
    _call(srv, "catia_create_sketch", {"plane": "xy", "name": "sk_disc"})
    _call(srv, "catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 30.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pad", {"sketch_name": "sk_disc", "height": 10.0, "direction": "normal", "auto_flip": False})
    _call(
        srv,
        "catia_create_sketch",
        {
            "plane": {"type": "frame", "origin": [0.0, 0.0, 10.0], "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0]},
            "name": "sk_bolt",
        },
    )
    _call(srv, "catia_sketch_circle", {"cx": 20.0, "cy": 0.0, "radius": 3.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_hole", {"sketch_name": "sk_bolt", "diameter": 6.0, "through_all": True})
    _call(srv, "catia_circ_pattern", {"axis": "z", "count": 4, "angular_spacing": 90.0})


def main() -> int:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    srv = CATIAMCPServer(profile="full")
    srv.connection.ensure_connected()
    app = srv.connection.app
    docs_before = int(app.Documents.Count)

    models = [
        ("catia_plate_with_hole_fillet", _build_plate_with_hole_fillet),
        ("catia_stepped_flange_block", _build_stepped_flange_block),
        ("catia_block_with_var_fillet", _build_block_with_var_fillet),
        ("catia_bolt_circle_flange", _build_bolt_circle_flange),
    ]
    summary_items: list[dict[str, Any]] = []

    try:
        for name, builder in models:
            pkg_dir = EXPORTS_DIR / name
            if pkg_dir.exists():
                for child in pkg_dir.iterdir():
                    child.unlink()
            try:
                builder(srv)
                exp_res = _call(
                    srv,
                    "catia_export_ir",
                    {
                        "format": "package",
                        "output_path": str(pkg_dir),
                        "include_baseline": True,
                    },
                )
                exp_data = exp_res.get("data") or {}
            finally:
                if int(app.Documents.Count) > docs_before:
                    app.ActiveDocument.Close()

            ir_file = pkg_dir / "model.ir.json"
            base_file = pkg_dir / "baseline.json"
            manifest_file = pkg_dir / "manifest.json"
            if not (ir_file.is_file() and base_file.is_file() and manifest_file.is_file()):
                raise SystemExit(f"Incomplete export bundle in {pkg_dir}")
            pkg_rep = crosscad_ir.verify_package(
                pkg_dir,
                strict_export=True,
                strict_intent=True,
                strict_fields=True,
            )
            if not pkg_rep.ok:
                raise SystemExit(f"Package verify failed for {name}: {pkg_rep.errors}")

            expected = json.loads(base_file.read_text(encoding="utf-8"))
            rt_res = _call(
                srv,
                "catia_execute_ir",
                {
                    "ir_file": str(ir_file),
                    "baseline": expected,
                    "verify_mode": "final_reload",
                    "model_name": f"rt_{name}",
                },
            )
            verify = (rt_res.get("data") or {}).get("verify") or {}
            actual = verify.get("actual_baseline") or {}
            cmp = baseline_compare(expected, actual, tier="core_strict")
            metrics = cmp["metrics"]
            all_six = all(metrics.get(k) is not None for k in (
                "volume_rel",
                "surface_area_rel",
                "bbox_abs_m",
                "cg_dist_m",
                "principal_inertia_rel",
                "principal_axis_deg",
            ))
            item = {
                "name": name,
                "package_dir": f"benchmarks/crosscad_exports/{name}",
                "ir_sha256": sha256_file(ir_file),
                "baseline_sha256": sha256_file(base_file),
                "node_count": len((exp_data.get("ir") or {}).get("nodes") or []),
                "export_gaps": exp_data.get("gaps") or [],
                "has_inertia_com_kg_m2": "inertia_com_kg_m2" in expected,
                "has_tight_bbox_m": "tight_bbox_m" in expected,
                "roundtrip_verdict": cmp["verdict"],
                "roundtrip_all_6_metrics": all_six,
                "roundtrip_metrics": metrics,
                "reloaded": bool(verify.get("saved_file_reloaded_and_verified")),
            }
            summary_items.append(item)
            print(
                f"[EXPORT] {name}: nodes={item['node_count']} gaps={len(item['export_gaps'])} "
                f"verdict={cmp['verdict']} 6/6={all_six} metrics={metrics}"
            )
            if cmp["verdict"] != "PASS_CORE_STRICT" or not all_six:
                raise SystemExit(f"Roundtrip failed strict 6-metric check for {name}: {cmp}")

        summary_path = EXPORTS_DIR / "manifest_summary.json"
        summary_path.write_text(
            json.dumps(
                {
                    "server": "MCP_CATIA_MechDog 1.3.0",
                    "cad_version": "CATIA V5-6R2020 (B30 SP0)",
                    "crosscad_ir_package": str(getattr(crosscad_ir, "__version__", "unknown")),
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "packages": summary_items,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"[SUMMARY_SAVED] {summary_path}")
    finally:
        docs_after = int(app.Documents.Count)
        print(f"DOCS: {docs_before} -> {docs_after}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
