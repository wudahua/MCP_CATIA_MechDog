# -*- coding: utf-8 -*-
"""Export the first cross-CAD assembly ``crosscad-package/1`` bundle from CATIA V5.

Builds ``BLOCK`` (80x60x20 mm plate with Ø20 mm through-all central bore) and
``PIN`` (Ø20 mm x 40 mm cylinder), exports each part via ``catia_export_ir``,
writes a validated Layer 1 ``assembly.ir.json`` with 5-stage mates (fix +
concentric + coincident), executes the assembly live on CATIA V5 B30 SP0 to
verify the solved pose (pin seated at ``[0, 0, 20.0] mm``), and archives the
portable bundle under ``benchmarks/crosscad_exports/catia_block_pin_assembly/``.

Usage:
    python scripts/export_catia_assembly_handoff.py
"""

from __future__ import annotations

import json
import math
import shutil
import tempfile
from pathlib import Path
from typing import Any

import crosscad_ir
from crosscad_ir.evidence import sha256_file

from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "benchmarks" / "crosscad_exports" / "catia_block_pin_assembly"


def _call(srv: CATIAMCPServer, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    res = srv._tool_router[tool].execute(tool, args)
    if isinstance(res, str):
        try:
            parsed = json.loads(res)
            res = parsed if isinstance(parsed, dict) else {"ok": True, "message": res, "data": {}}
        except Exception:
            res = {"ok": True, "message": res, "data": {}}
    if isinstance(res, dict) and res.get("ok") is False:
        raise SystemExit(f"Tool {tool} failed: {res}")
    return res


def _build_and_export_part(
    srv: CATIAMCPServer,
    part_path: Path,
    builder: Any,
    ir_out: Path,
    base_out: Path,
) -> dict[str, Any]:
    app = srv.connection.app
    docs_before = int(app.Documents.Count)
    try:
        builder(srv, part_path)
        exp = _call(srv, "catia_export_ir", {"format": "ir", "include_baseline": True})
        data = exp.get("data") or {}
        ir = data["ir"]
        baseline = data["baseline"]
        rep = crosscad_ir.validate(ir)
        if rep.errors:
            raise SystemExit(f"Exported part IR invalid: {rep.errors}")
        ir_out.parent.mkdir(parents=True, exist_ok=True)
        ir_out.write_text(json.dumps(ir, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        base_out.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ir": ir, "baseline": baseline, "gaps": data.get("gaps") or []}
    finally:
        while int(app.Documents.Count) > docs_before:
            app.ActiveDocument.Close()


def _build_block(srv: CATIAMCPServer, path: Path) -> None:
    _call(srv, "catia_new_part", {"name": "BLOCK", "file_path": str(path), "overwrite": True})
    _call(srv, "catia_create_sketch", {"plane": "xy", "name": "sk_block"})
    _call(srv, "catia_sketch_rectangle", {"x1": -40.0, "y1": -30.0, "x2": 40.0, "y2": 30.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pad", {"sketch_name": "sk_block", "height": 20.0, "direction": "normal", "auto_flip": False})
    _call(srv, "catia_create_sketch", {"plane": "xy", "name": "sk_bore"})
    _call(srv, "catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 10.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pocket", {"sketch_name": "sk_bore", "through_all": True, "direction": "normal"})
    _call(srv, "catia_save_document", {"file_path": str(path), "overwrite": True})


def _build_pin(srv: CATIAMCPServer, path: Path) -> None:
    _call(srv, "catia_new_part", {"name": "PIN", "file_path": str(path), "overwrite": True})
    _call(srv, "catia_create_sketch", {"plane": "xy", "name": "sk_pin"})
    _call(srv, "catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 10.0})
    _call(srv, "catia_close_sketch", {})
    _call(srv, "catia_pad", {"sketch_name": "sk_pin", "height": 40.0, "direction": "normal", "auto_flip": False})
    _call(srv, "catia_save_document", {"file_path": str(path), "overwrite": True})


def _make_assembly_ir(block_ref: str, pin_ref: str) -> dict[str, Any]:
    return {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "block_inst",
                "type": "component",
                "source": {"path": block_ref},
                "transform": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                "rotation_order": "row_major",
            },
            {
                "id": "pin_inst",
                "type": "component",
                "source": {"path": pin_ref},
                "transform": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.025, 1.0],
                "rotation_order": "row_major",
            },
            {
                "id": "mate_lock_block",
                "type": "mate",
                "mate_type": "lock",
                "sides": [{"component": "block_inst", "kind": "component"}],
            },
            {
                "id": "mate_concentric",
                "type": "mate",
                "mate_type": "concentric",
                "sides": [
                    {
                        "component": "block_inst",
                        "kind": "axis",
                        "anchor": {"near": [0.0, 0.0, 0.01], "kind": "cylinder"},
                    },
                    {
                        "component": "pin_inst",
                        "kind": "axis",
                        "anchor": {"near": [0.0, 0.0, 0.02], "kind": "cylinder"},
                    },
                ],
            },
            {
                "id": "mate_coincident",
                "type": "mate",
                "mate_type": "coincident",
                "alignment": "anti_aligned",
                "sides": [
                    {
                        "component": "block_inst",
                        "kind": "face",
                        "anchor": {"near": [0.0, 0.0, 0.02], "kind": "plane"},
                    },
                    {
                        "component": "pin_inst",
                        "kind": "face",
                        "anchor": {
                            "near": [0.0, 0.0, 0.0],
                            "kind": "plane",
                            "origin_anchor_verified": True,
                        },
                    },
                ],
            },
        ],
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    parts_dir = OUT_DIR / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="catia_asm_handoff_"))

    srv = CATIAMCPServer(profile="full")
    srv.connection.ensure_connected()
    app = srv.connection.app
    docs_before = int(app.Documents.Count)

    try:
        block_catpart = tmp_dir / "BLOCK.CATPart"
        pin_catpart = tmp_dir / "PIN.CATPart"
        block_info = _build_and_export_part(
            srv, block_catpart, _build_block, parts_dir / "block.ir.json", parts_dir / "block.baseline.json"
        )
        pin_info = _build_and_export_part(
            srv, pin_catpart, _build_pin, parts_dir / "pin.ir.json", parts_dir / "pin.baseline.json"
        )

        # Portable relative assembly IR for cross-CAD hand-off
        portable_ir = _make_assembly_ir("parts/block.ir.json", "parts/pin.ir.json")
        # Live execution IR referencing the temp CATParts
        live_ir = _make_assembly_ir(str(block_catpart), str(pin_catpart))
        asm_rep = crosscad_ir.validate(portable_ir)
        if asm_rep.errors:
            raise SystemExit(f"Portable assembly IR invalid: {asm_rep.errors}")

        # Execute live on B30 SP0 with keep_open=True so we can read solved poses,
        # then close .CATProduct BEFORE child .CATParts.
        exec_res = _call(
            srv,
            "catia_execute_ir",
            {
                "ir": live_ir,
                "verify_mode": "memory",
                "keep_open": True,
                "model_name": "BLOCK_PIN_ASM",
            },
        )
        exec_data = exec_res.get("data") or {}
        comps_res = _call(srv, "catia_list_components", {})
        comps = (comps_res.get("data") or {}).get("components") or []
        solved_poses: dict[str, list[float]] = {}
        for comp in comps:
            nm = str(comp.get("name") or "")
            pos = comp.get("position")
            if isinstance(pos, dict):
                solved_poses[nm] = [round(float(pos["x"]), 6), round(float(pos["y"]), 6), round(float(pos["z"]), 6)]
            else:
                tr = comp.get("translation") or comp.get("position_components", [0.0] * 12)[9:12]
                solved_poses[nm] = [round(float(x), 6) for x in tr[:3]]

        pin_tr = next((v for k, v in solved_poses.items() if "PIN" in k.upper()), None)
        if pin_tr is None:
            raise SystemExit(f"PIN component not found in solved poses: {solved_poses}")
        dist_err = math.sqrt((pin_tr[0] - 0.0) ** 2 + (pin_tr[1] - 0.0) ** 2 + (pin_tr[2] - 20.0) ** 2)
        if dist_err > 1e-3:
            raise SystemExit(f"PIN solved pose mismatch: {pin_tr} (expected [0, 0, 20.0], err={dist_err})")

        # Close .CATProduct FIRST, then child .CATParts.
        for kind in (".CATProduct", ".CATPart"):
            for idx in range(int(app.Documents.Count), 0, -1):
                d = app.Documents.Item(idx)
                if str(getattr(d, "Name", "")).endswith(kind):
                    d.Close()

        asm_ir_path = OUT_DIR / "assembly.ir.json"
        asm_ir_path.write_text(json.dumps(portable_ir, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        b_block = block_info["baseline"]
        b_pin = pin_info["baseline"]
        v_total = float(b_block["volume_m3"]) + float(b_pin["volume_m3"])
        a_total = float(b_block["surface_area_m2"]) + float(b_pin["surface_area_m2"])
        baseline = {
            "source_cad": "catia",
            "kind": "assembly",
            "units": "meters",
            "expected_solved_poses_mm": solved_poses,
            "pin_expected_translation_mm": [0.0, 0.0, 20.0],
            "pin_pose_error_mm": round(dist_err, 9),
            "total_volume_m3": v_total,
            "total_surface_area_m2": a_total,
            "mate_stages": exec_data.get("mate_stages") or [],
        }
        base_path = OUT_DIR / "baseline.json"
        base_path.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        asm_sha = sha256_file(asm_ir_path)
        manifest = {
            "package_schema": "crosscad-package/1",
            "package_version": "crosscad-package/1",
            "kind": "assembly",
            "schema_version": "crosscad-ir/1.2",
            "source_cad": "catia",
            "entry": "assembly.ir.json",
            "entry_sha256": asm_sha,
            "assemblies": [{"path": "assembly.ir.json", "sha256": asm_sha}],
            "parts": [
                {
                    "path": "parts/block.ir.json",
                    "sha256": sha256_file(parts_dir / "block.ir.json"),
                    "baseline_path": "parts/block.baseline.json",
                    "baseline_sha256": sha256_file(parts_dir / "block.baseline.json"),
                },
                {
                    "path": "parts/pin.ir.json",
                    "sha256": sha256_file(parts_dir / "pin.ir.json"),
                    "baseline_path": "parts/pin.baseline.json",
                    "baseline_sha256": sha256_file(parts_dir / "pin.baseline.json"),
                },
            ],
            "baseline_file": "baseline.json",
            "baseline_sha256": sha256_file(base_path),
        }
        (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pkg_rep = crosscad_ir.verify_package(
            OUT_DIR,
            strict_export=True,
            strict_intent=True,
            strict_fields=True,
            check_dof=True,
        )
        if not pkg_rep.ok:
            raise SystemExit(f"Assembly package verify failed: {pkg_rep.errors}")
        dof_rep = crosscad_ir.audit_assembly_dof(OUT_DIR)
        if not dof_rep.ok:
            raise SystemExit(f"Assembly dof-audit failed: {dof_rep.to_dict()}")
        print(f"[ASM_EXPORT_OK] poses={solved_poses} err={dist_err:.6e} mm dof={dof_rep.system_dof}")
    finally:
        for kind in (".CATProduct", ".CATPart"):
            for idx in range(int(app.Documents.Count), 0, -1):
                try:
                    d = app.Documents.Item(idx)
                    if str(getattr(d, "Name", "")).endswith(kind):
                        d.Close()
                except Exception:
                    pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
        print(f"DOCS: {docs_before} -> {int(app.Documents.Count)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
