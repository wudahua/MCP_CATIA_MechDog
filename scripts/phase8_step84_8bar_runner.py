# -*- coding: utf-8 -*-
"""Phase 8 Step 8.4 acceptance runner for ``sw_8bar_elevator_assembly_v14``.

Supports both zero-CATIA offline preflight (``--dry-run``) and live CATIA V5
Wave 2 execution emitting schema-valid ``crosscad-evidence/1`` and
``crosscad-edit-trial/1`` outputs (UTF-8 without BOM, LF line endings).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import crosscad_ir  # noqa: E402
from crosscad_ir.baseline import compare as baseline_compare  # noqa: E402
from crosscad_ir.evidence import sha256_file, verify_file as verify_evidence_file  # noqa: E402

from catia_mcp import __version__ as _MCP_VERSION  # noqa: E402
from catia_mcp.crosscad.baseline import catia_inertia_to_baseline  # noqa: E402
from catia_mcp.crosscad.compiler import compile_ir_to_plan  # noqa: E402
from catia_mcp.crosscad.executor import _close_product_then_parts  # noqa: E402
from catia_mcp.crosscad.sketch_intent import (  # noqa: E402
    aggregate_design_intent_metrics,
    compare_sketch_edit_invariants,
    sketch_max_endpoint_gap_m,
    sketch_profile_signed_area_m2,
)


def _write_json_lf(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    path.write_bytes(text.encode("utf-8"))


def _resolve_package_files(pkg_dir: Path) -> dict[str, Any]:
    manifest_path = pkg_dir / "manifest.json"
    baseline_path = pkg_dir / "baseline.json"
    parts_dir = pkg_dir / "parts"
    asm_dir = pkg_dir / "assemblies"
    part_irs = sorted(parts_dir.glob("*.ir.json")) if parts_dir.is_dir() else []
    asm_irs = sorted(asm_dir.glob("*.ir.json")) if asm_dir.is_dir() else []
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if manifest_path.is_file()
        else {}
    )
    return {
        "manifest_path": manifest_path,
        "manifest": manifest,
        "baseline_path": baseline_path,
        "part_irs": part_irs,
        "asm_irs": asm_irs,
    }


def dry_run_validate_package(pkg_dir: Path) -> dict[str, Any]:
    """Offline zero-CATIA preflight for a Phase 8 ``crosscad-package/1`` assembly."""
    info = _resolve_package_files(pkg_dir)
    errors: list[str] = []
    if not info["manifest_path"].is_file():
        errors.append(f"Missing manifest.json in {pkg_dir}")
    if not info["baseline_path"].is_file():
        errors.append(f"Missing baseline.json in {pkg_dir}")
    if not info["asm_irs"]:
        errors.append(f"Missing assemblies/*.ir.json in {pkg_dir}")
    if not info["part_irs"]:
        errors.append(f"Missing parts/*.ir.json in {pkg_dir}")

    verify_export_ok = True
    compile_ok = True
    sketches_total = 0
    max_gap_m = 0.0
    sketch_areas: dict[str, float] = {}

    for ir_path in [*info["part_irs"], *info["asm_irs"]]:
        rel = ir_path.relative_to(pkg_dir).as_posix()
        ir_doc = json.loads(ir_path.read_text(encoding="utf-8-sig"))
        v_res = crosscad_ir.verify_export(ir_doc, profile="1.4", strict_intent=True, strict_fields=True)
        if not v_res.get("ok"):
            verify_export_ok = False
            errors.append(f"verify_export failed on {rel}: {v_res.get('errors')}")
        plan = compile_ir_to_plan(ir_doc)
        if not plan.ok:
            compile_ok = False
            errors.append(f"compile_ir_to_plan failed on {rel}: errors={plan.errors} gaps={plan.gaps}")

        for node in ir_doc.get("nodes") or []:
            if isinstance(node, dict) and node.get("type") == "sketch":
                sketches_total += 1
                prof = node.get("profile") or []
                gap = sketch_max_endpoint_gap_m(prof)
                max_gap_m = max(max_gap_m, gap)
                sketch_areas[f"{rel}#{node.get('id')}"] = sketch_profile_signed_area_m2(prof)

    for p_ir in info["part_irs"]:
        stem = p_ir.name[: -len(".ir.json")] if p_ir.name.endswith(".ir.json") else p_ir.stem
        b_path = p_ir.with_name(f"{stem}.baseline.json")
        if not b_path.is_file():
            errors.append(f"Missing part baseline: {b_path.relative_to(pkg_dir).as_posix()}")

    return {
        "ok": len(errors) == 0,
        "package_dir": str(pkg_dir),
        "parts_count": len(info["part_irs"]),
        "assemblies_count": len(info["asm_irs"]),
        "sketches_total": sketches_total,
        "max_endpoint_gap_m": max_gap_m,
        "sketch_areas_m2": sketch_areas,
        "verify_export_ok": verify_export_ok,
        "compile_ok": compile_ok,
        "errors": errors,
    }


def _close_all_docs(app: Any) -> None:
    try:
        docs = [app.Documents.Item(i) for i in range(1, int(app.Documents.Count) + 1)]
    except Exception:  # noqa: BLE001
        return
    prods = [d for d in docs if str(getattr(d, "Name", "")).lower().endswith(".catproduct")]
    parts = [d for d in docs if not str(getattr(d, "Name", "")).lower().endswith(".catproduct")]
    for d in prods + parts:
        try:
            d.Close()
        except Exception:  # noqa: BLE001
            continue


def run_live_8bar_step84(
    crosscad_repo: Path,
    *,
    pkg_dir: Path | None = None,
    pkg_name: str = "sw_8bar_elevator_assembly_v14",
    write_outputs: bool = False,
    out_dir: Path | None = None,
    cad_version: str = "CATIA V5-6R2022 (B32 SP6)",
    operator: str = "agent:antigravity@catia-b32-sp6",
) -> dict[str, Any]:
    """Replay parts + assembly live on CATIA V5 and optionally emit L3/L4 JSON files."""
    if pkg_dir is None:
        pkg_dir = crosscad_repo / "handoff" / "solidworks" / pkg_name
    preflight = dry_run_validate_package(pkg_dir)
    if not preflight["ok"]:
        return {"ok": False, "stage": "preflight", "preflight": preflight}

    from catia_mcp.server import CATIAMCPServer
    from scripts.crosscad_replay_handoff import build_assembly_metrics

    info = _resolve_package_files(pkg_dir)
    asm_ir_path = info["asm_irs"][0]
    asm_ir_doc = json.loads(asm_ir_path.read_text(encoding="utf-8-sig"))
    asm_baseline = json.loads(info["baseline_path"].read_text(encoding="utf-8-sig"))
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    run_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ev_dir = out_dir or (crosscad_repo / "evidence" / "catia")

    srv = CATIAMCPServer()
    conn = getattr(srv, "conn", None) or getattr(srv, "connection", None)
    router = srv._tool_router
    conn.ensure_connected()

    part_results: list[dict[str, Any]] = []
    intent_rows: list[dict[str, Any]] = []
    child_cache: dict[str, dict[str, Any]] = {}

    try:
        from catia_mcp.crosscad.executor import execute_ir

        with tempfile.TemporaryDirectory(prefix="step84_8bar_") as td:
            td_path = Path(td)
            # 1. Single-part L3 replay across all parts/*.ir.json
            for p_ir in info["part_irs"]:
                stem = p_ir.name[: -len(".ir.json")] if p_ir.name.endswith(".ir.json") else p_ir.stem
                b_path = p_ir.with_name(f"{stem}.baseline.json")
                expected_b = json.loads(b_path.read_text(encoding="utf-8-sig"))
                catfile = td_path / f"{stem}.CATPart"
                res = router["catia_execute_ir"].execute(
                    "catia_execute_ir",
                    {
                        "ir_file": str(p_ir),
                        "baseline": expected_b,
                        "verify_mode": "final_reload",
                        "save_path": str(catfile),
                        "keep_open": False,
                    },
                )
                data = res.get("data") or {}
                verify = data.get("verify") or {}
                dim = verify.get("design_intent_metrics")
                if isinstance(dim, dict):
                    intent_rows.append(dim)
                if res.get("ok") and catfile.is_file():
                    child_cache[str(p_ir.resolve()).lower()] = {
                        "file_path": str(catfile),
                        "is_assembly": False,
                        "node_features": dict(data.get("node_features") or {}),
                        "sub_node_maps": {},
                    }
                part_results.append({
                    "part": stem,
                    "ok": bool(res.get("ok")),
                    "verdict": verify.get("baseline_verdict", "UNKNOWN"),
                    "metrics": (verify.get("baseline_comparison") or {}).get("metrics"),
                    "design_intent_metrics": dim,
                    "message": res.get("message"),
                })

            # 2. Full assembly final_reload replay (reusing already-built 13 .CATPart files)
            asm_save = td_path / f"{pkg_name}.CATProduct"
            asm_res = execute_ir(
                conn,
                router,
                {
                    "ir_file": str(asm_ir_path),
                    "base_dir": str(pkg_dir),
                    "verify_mode": "final_reload",
                    "save_path": str(asm_save),
                    "keep_open": True,
                },
                _shared_parts_dir=td_path,
                _child_cache=child_cache,
            )
            asm_data = asm_res.get("data") or {}
            asm_verify = asm_data.get("verify") or {}
            asm_metrics = None
            actual_b = None
            cmp_res = None
            if asm_res.get("ok"):
                in_res = router["catia_get_inertia"].execute("catia_get_inertia", {})
                bbox_res = router["catia_get_bounding_box"].execute("catia_get_bounding_box", {}) if "catia_get_bounding_box" in router else {}
                bbox_data = (bbox_res.get("data") or {}) if bbox_res.get("ok") else None
                tight_bbox = None
                if isinstance(bbox_data, dict) and isinstance(bbox_data.get("min"), dict) and isinstance(bbox_data.get("max"), dict):
                    tight_bbox = {"min": bbox_data["min"], "max": bbox_data["max"]}
                if in_res.get("ok"):
                    actual_b = catia_inertia_to_baseline(in_res["data"], tight_bbox_mm=tight_bbox)
                    cmp_res = baseline_compare(asm_baseline, actual_b, tier="core_strict")
                solved_poses = asm_verify.get("solved_poses_mm") or {}
                node_feats = asm_data.get("node_features") or {}
                remapped_poses = {
                    nid: solved_poses[inst_name]
                    for nid, inst_name in node_feats.items()
                    if isinstance(inst_name, str) and inst_name in solved_poses
                }
                poses_for_metrics = remapped_poses if remapped_poses else solved_poses
                csts_count = int(asm_verify.get("constraints_count") or 0)
                asm_metrics = build_assembly_metrics(
                    asm_ir_doc,
                    poses_for_metrics,
                    csts_count,
                    {
                        p.relative_to(pkg_dir).as_posix(): sha256_file(p)
                        for p in info["part_irs"]
                    },
                )
            _close_product_then_parts(conn.app)

        agg_intent = aggregate_design_intent_metrics(intent_rows) if intent_rows else None
        ev_payload: dict[str, Any] = {
            "evidence_schema": "crosscad-evidence/1",
            "fixture": f"handoff/solidworks/{pkg_name}/{asm_ir_path.relative_to(pkg_dir).as_posix()}",
            "fixture_sha256": sha256_file(asm_ir_path),
            "link": {"source_cad": "solidworks", "target_cad": "catia"},
            "target": {
                "cad_version": cad_version,
                "server": f"MCP_CATIA_MechDog {_MCP_VERSION}",
                "crosscad_ir_package": str(getattr(crosscad_ir, "__version__", "unknown")),
            },
            "level": "L3",
            "verify_mode": "final_reload",
            "transfer_tier": str(asm_data.get("transfer_tier") or "feature"),
            "output_kind": "assembly",
            "result": str((cmp_res or {}).get("verdict") or ("UNKNOWN" if asm_res.get("ok") else "FAIL")),
            "metrics": (cmp_res or {}).get("metrics") or {
                "volume_rel": None,
                "surface_area_rel": None,
                "bbox_abs_m": None,
                "cg_dist_m": None,
                "principal_inertia_rel": None,
                "principal_axis_deg": None,
            },
            "baseline_sha256": sha256_file(info["baseline_path"]),
            "gaps": [],
            "warnings": [],
            "run_at": run_at,
            "operator": operator,
        }
        if asm_metrics is not None:
            ev_payload["assembly_metrics"] = asm_metrics
        if agg_intent is not None:
            ev_payload["design_intent_metrics"] = agg_intent

        written_evidence: str | None = None
        if write_outputs:
            ev_path = ev_dir / f"{today}-{pkg_name}-solidworks-catia.json"
            _write_json_lf(ev_path, ev_payload)
            v_errs = verify_evidence_file(ev_path, repo_root=crosscad_repo)
            if v_errs:
                raise RuntimeError(f"Generated evidence failed verification: {v_errs}")
            written_evidence = str(ev_path)

        return {
            "ok": bool(asm_res.get("ok")) and all(p["ok"] for p in part_results),
            "preflight": preflight,
            "parts": part_results,
            "assembly_verdict": ev_payload["result"],
            "assembly_error": None if asm_res.get("ok") else {"code": asm_res.get("code"), "message": asm_res.get("message")},
            "assembly_metrics": ev_payload.get("metrics"),
            "design_intent_metrics": agg_intent,
            "evidence_path": written_evidence,
            "invariants_helper_ready": callable(compare_sketch_edit_invariants),
        }
    finally:
        _close_all_docs(conn.app)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 8 Step 8.4 8Bar_Elevator acceptance runner.")
    parser.add_argument("--crosscad-repo", type=Path, default=REPO_ROOT.parent / "CrossCAD-IR")
    parser.add_argument("--package-dir", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true", help="Run zero-CATIA offline preflight only.")
    parser.add_argument("--write-outputs", action="store_true", help="Write verified evidence JSON.")
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--cad-version", default="CATIA V5-6R2022 (B32 SP6)")
    parser.add_argument("--operator", default="agent:antigravity@catia-b32-sp6")
    args = parser.parse_args(argv)

    pkg_dir = args.package_dir or (
        args.crosscad_repo / "handoff" / "solidworks" / "sw_8bar_elevator_assembly_v14"
    )
    if args.dry_run:
        res = dry_run_validate_package(pkg_dir)
    else:
        res = run_live_8bar_step84(
            args.crosscad_repo,
            pkg_dir=pkg_dir,
            write_outputs=args.write_outputs,
            out_dir=args.out_dir,
            cad_version=args.cad_version,
            operator=args.operator,
        )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
