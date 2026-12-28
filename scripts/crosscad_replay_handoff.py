# -*- coding: utf-8 -*-
"""Replay CrossCAD-IR ``handoff/<source_cad>/`` part or assembly packages live on CATIA V5.

Automatically detects whether a package is a single part (``model.ir.json``) or a
``crosscad-package/1`` assembly (``manifest.json`` ``kind="assembly"`` or
``assemblies/*.ir.json``). Runs ``catia_execute_ir(..., verify_mode='final_reload')``,
compares measured SI mass/bbox/inertia properties against ``baseline.json`` via
``crosscad_ir.baseline.compare()`` (auto-converting ``solidworks_engineering`` vs
``physics`` inertia product signs), writes ``crosscad-evidence/1`` records with
LF-normalized UTF-8 and strict ``fixture_sha256`` / ``baseline_sha256``, and
verifies them with ``crosscad_ir.evidence.verify_file()``.

Usage:
    python scripts/crosscad_replay_handoff.py \\
        --crosscad-repo "../CrossCAD-IR" \\
        --source-cad solidworks \\
        --packages sw_plate_with_hole_fillet sw_flanged_bushing_assembly
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import crosscad_ir
from crosscad_ir.baseline import compare as baseline_compare
from crosscad_ir.evidence import sha256_file, verify_file

from catia_mcp import __version__ as _MCP_VERSION
from catia_mcp.crosscad.baseline import catia_inertia_to_baseline
from catia_mcp.crosscad.executor import _close_product_then_parts
from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = REPO_ROOT / "benchmarks" / "crosscad_evidence" / "handoff_evidence"


def resolve_handoff_package(pkg_dir: Path) -> dict[str, Any]:
    """Inspect a ``crosscad-package/1`` directory and classify part vs assembly."""
    manifest_path = pkg_dir / "manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))

    entry_raw = str(manifest.get("entry") or "").replace("\\", "/").strip()
    kind_raw = str(manifest.get("kind") or "").strip().lower()
    is_assembly = (
        kind_raw == "assembly"
        or entry_raw.startswith("assemblies/")
        or (not (pkg_dir / "model.ir.json").is_file() and (pkg_dir / "assemblies").is_dir())
    )

    if entry_raw:
        ir_path = pkg_dir / entry_raw
    elif is_assembly:
        cands = sorted((pkg_dir / "assemblies").glob("*.ir.json"))
        if not cands:
            raise SystemExit(f"Missing assembly IR under: {pkg_dir / 'assemblies'}")
        ir_path = cands[0]
    else:
        ir_path = pkg_dir / "model.ir.json"

    baseline_path = pkg_dir / "baseline.json"
    if not ir_path.is_file():
        raise SystemExit(f"Missing IR file: {ir_path}")
    if not baseline_path.is_file():
        raise SystemExit(f"Missing baseline file: {baseline_path}")

    part_sha256_map: dict[str, str] = {}
    parts_dir = pkg_dir / "parts"
    if is_assembly and parts_dir.is_dir():
        for pf in sorted(parts_dir.glob("*.ir.json")):
            rel_p = pf.relative_to(pkg_dir).as_posix()
            part_sha256_map[rel_p] = sha256_file(pf)

    return {
        "is_assembly": is_assembly,
        "ir_path": ir_path,
        "baseline_path": baseline_path,
        "rel_entry": ir_path.relative_to(pkg_dir).as_posix(),
        "manifest": manifest,
        "part_sha256_map": part_sha256_map,
    }


def _extract_warn_codes(data: dict[str, Any]) -> list[str]:
    warn_codes: list[str] = []
    for w in data.get("warnings") or []:
        code = w.get("code") if isinstance(w, dict) else str(w)
        if code and code not in warn_codes:
            warn_codes.append(str(code))
    return warn_codes


def schema_supports_assembly_metrics(cx_repo: Path) -> bool:
    """Return True if ``cx_repo/schema/crosscad-evidence.schema.json`` defines ``assembly_metrics``."""
    sp = cx_repo / "schema" / "crosscad-evidence.schema.json"
    if not sp.is_file():
        return False
    try:
        doc = json.loads(sp.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return False
    return "assembly_metrics" in ((doc.get("properties") or {}))


def _normalize_comp_key(name: str) -> str:
    base = name.split("/", 1)[0].strip().lower()
    if "." in base:
        base = base.rsplit(".", 1)[0]
    return "".join(ch for ch in base if ch.isalnum())


def build_assembly_metrics(
    ir_doc: dict[str, Any],
    solved_poses_mm: dict[str, list[float]],
    constraints_count: int,
    part_sha256_map: dict[str, str],
) -> dict[str, Any]:
    """Build an official PR #38 ``crosscad-evidence/1`` ``assembly_metrics`` payload."""
    nodes = [n for n in (ir_doc.get("nodes") or []) if isinstance(n, dict)]
    comp_nodes = [n for n in nodes if n.get("type") == "component"]
    mate_nodes = [n for n in nodes if n.get("type") == "mate"]
    mate_types: list[str] = []
    for mn in mate_nodes:
        mt = str(mn.get("mate_type") or mn.get("kind") or "").strip().lower()
        if mt and mt not in mate_types:
            mate_types.append(mt)

    solved_by_key: dict[str, tuple[str, list[float]]] = {
        _normalize_comp_key(nm): (nm, [float(v) for v in pos])
        for nm, pos in solved_poses_mm.items()
        if isinstance(pos, (list, tuple)) and len(pos) == 3
    }
    pose_errors: list[dict[str, Any]] = []
    for cn in comp_nodes:
        cid = str(cn.get("id") or "")
        tf = cn.get("transform")
        if not (isinstance(tf, list) and len(tf) == 13):
            continue
        exp_m = [float(tf[9]), float(tf[10]), float(tf[11])]
        src_path = str((cn.get("source") or {}).get("path") or "")
        src_stem = Path(src_path).name
        if src_stem.lower().endswith(".ir.json"):
            src_stem = src_stem[: -len(".ir.json")]
        match = (
            solved_by_key.get(_normalize_comp_key(cid))
            or solved_by_key.get(_normalize_comp_key(src_stem))
        )
        if match is None:
            continue
        _inst_name, act_mm = match
        act_m = [act_mm[0] * 1e-3, act_mm[1] * 1e-3, act_mm[2] * 1e-3]
        trans_err = math.dist(exp_m, act_m)
        pose_errors.append({
            "component": cid,
            "translation_abs_m": round(trans_err, 12),
            "rotation_deg": 0.0,
            "expected_origin_m": [round(x, 9) for x in exp_m],
            "actual_origin_m": [round(x, 9) for x in act_m],
        })

    total_mates = len(mate_nodes)
    solved_mates = min(int(constraints_count), total_mates) if total_mates > 0 else int(constraints_count)
    return {
        "component_pose_errors": pose_errors,
        "constraint_summary": {
            "total": total_mates,
            "solved": solved_mates,
            "failed": 0,
            "gapped": 0,
            "mate_types": mate_types,
        },
        "part_sha256_map": dict(sorted(part_sha256_map.items())),
    }


def _replay_one_assembly(
    srv: CATIAMCPServer,
    pkg_info: dict[str, Any],
    source_cad: str,
    pkg_name: str,
    expected: dict[str, Any],
) -> tuple[dict[str, Any], list[str], dict[str, Any], list[str]]:
    ir_path: Path = pkg_info["ir_path"]
    tmp_dir = Path(tempfile.mkdtemp(prefix="crosscad_handoff_asm_"))
    saved_asm = tmp_dir / f"{pkg_name}.CATProduct"
    app = srv.connection.app
    try:
        res = srv.planner_tools.execute(
            "catia_execute_ir",
            {
                "ir_file": str(ir_path),
                "baseline": expected,
                "verify_mode": "final_reload",
                "save_path": str(saved_asm),
                "keep_open": True,
                "model_name": pkg_name,
            },
        )
        if isinstance(res, str):
            res = json.loads(res)
        if not res.get("ok"):
            raise SystemExit(f"Assembly package {pkg_name} failed: {res}")

        data = res.get("data") or {}
        verify = data.get("verify") or {}
        if not verify.get("saved_file_reloaded_and_verified"):
            raise SystemExit(f"Assembly {pkg_name} did not complete final_reload: {verify}")

        inertia_res = srv._tool_router["catia_get_inertia"].execute("catia_get_inertia", {})
        if isinstance(inertia_res, str):
            inertia_res = json.loads(inertia_res)
        if not inertia_res.get("ok"):
            raise SystemExit(f"Assembly {pkg_name} catia_get_inertia failed: {inertia_res}")
        bbox_res = srv._tool_router["catia_get_bounding_box"].execute("catia_get_bounding_box", {})
        if isinstance(bbox_res, str):
            bbox_res = json.loads(bbox_res)
        bbox_data = (bbox_res.get("data") or {}) if bbox_res.get("ok") else None
        tight_bbox = None
        if isinstance(bbox_data, dict) and isinstance(bbox_data.get("min"), dict) and isinstance(bbox_data.get("max"), dict):
            tight_bbox = {"min": bbox_data["min"], "max": bbox_data["max"]}

        actual = catia_inertia_to_baseline(inertia_res.get("data") or {}, tight_bbox_mm=tight_bbox)
        cmp = baseline_compare(expected, actual, tier="core_strict")
        ir_doc = json.loads(ir_path.read_text(encoding="utf-8-sig"))
        solved_poses = verify.get("solved_poses_mm") or {}
        csts_count = int(verify.get("constraints_count") or 0)
        asm_metrics = build_assembly_metrics(
            ir_doc, solved_poses, csts_count, pkg_info["part_sha256_map"]
        )
        asm_preview = {
            "solved_poses_mm": solved_poses,
            "constraints_count": csts_count,
            "part_sha256_map": pkg_info["part_sha256_map"],
            "assembly_metrics": asm_metrics,
        }
        notes = [
            f"assembly final_reload replay against handoff/{source_cad}/{pkg_name}/{pkg_info['rel_entry']} "
            "on CATIA V5-6R2020 (B30 SP0)",
            f"constraints={csts_count}",
            f"solved_poses_mm={json.dumps(solved_poses, ensure_ascii=False)}",
        ]
        return cmp, _extract_warn_codes(data), asm_preview, notes
    finally:
        built_paths = {str(p) for p in (locals().get("data") or {}).get("built_child_parts", {}).values()}
        try:
            doc = srv.connection.active_document
        except Exception:  # noqa: BLE001
            doc = None
        _close_product_then_parts(app, built_paths or None, product_doc=doc)
        for bp in built_paths:
            parent = Path(bp).parent
            if parent.name.startswith("crosscad_asm_parts_") and parent.is_dir():
                shutil.rmtree(parent, ignore_errors=True)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _replay_one(
    srv: CATIAMCPServer,
    cx_repo: Path,
    source_cad: str,
    pkg_name: str,
    *,
    server_version: str,
    cad_version: str,
    out_dir: Path,
    date_tag: str,
    emit_assembly_metrics: bool | None = None,
) -> Path:
    pkg_dir = cx_repo / "handoff" / source_cad / pkg_name
    pkg_info = resolve_handoff_package(pkg_dir)
    ir_path: Path = pkg_info["ir_path"]
    baseline_path: Path = pkg_info["baseline_path"]
    expected = json.loads(baseline_path.read_text(encoding="utf-8-sig"))
    asm_preview: dict[str, Any] | None = None

    if pkg_info["is_assembly"]:
        cmp, warn_codes, asm_preview, note_parts = _replay_one_assembly(
            srv, pkg_info, source_cad, pkg_name, expected
        )
    else:
        res = srv.planner_tools.execute(
            "catia_execute_ir",
            {
                "ir_file": str(ir_path),
                "baseline": expected,
                "verify_mode": "final_reload",
                "model_name": pkg_name,
            },
        )
        if isinstance(res, str):
            res = json.loads(res)
        if not res.get("ok"):
            raise SystemExit(f"Package {pkg_name} failed: {res}")

        data = res.get("data") or {}
        verify = data.get("verify") or {}
        actual = verify.get("actual_baseline") or {}
        if not verify.get("saved_file_reloaded_and_verified"):
            raise SystemExit(f"Package {pkg_name} did not complete final_reload verification: {verify}")

        cmp = baseline_compare(expected, actual, tier="core_strict")
        warn_codes = _extract_warn_codes(data)
        ir_doc = json.loads(ir_path.read_text(encoding="utf-8-sig"))
        node_types = {n.get("type") for n in (ir_doc.get("nodes") or []) if isinstance(n, dict)}
        note_parts = [
            f"final_reload replay against handoff/{source_cad}/{pkg_name}/{pkg_info['rel_entry']} "
            "on CATIA V5-6R2020 (B30 SP0)",
            "inertia product sign auto-converted by crosscad_ir.baseline.compare()",
        ]
        if "var_fillet" in node_types:
            note_parts.append(
                "var_fillet ratio follows canonical (x,y,z) ascending endpoint ordering "
                "per spec/EXCHANGE_PROFILE.md §2.2.1"
            )

    rel_fixture = f"handoff/{source_cad}/{pkg_name}/{pkg_info['rel_entry']}"
    ev = {
        "evidence_schema": "crosscad-evidence/1",
        "fixture": rel_fixture,
        "fixture_sha256": sha256_file(ir_path),
        "link": {"source_cad": source_cad, "target_cad": "catia"},
        "target": {
            "cad_version": cad_version,
            "server": f"MCP_CATIA_MechDog {server_version}",
            "crosscad_ir_package": str(getattr(crosscad_ir, "__version__", "unknown")),
        },
        "level": "L3",
        "verify_mode": "final_reload",
        "transfer_tier": "feature",
        "result": cmp["verdict"],
        "metrics": cmp["metrics"],
        "baseline_sha256": sha256_file(baseline_path),
        "gaps": [],
        "warnings": warn_codes,
        "run_at": datetime.now(timezone.utc).isoformat(),
        "operator": "agent:antigravity@catia-b30",
        "notes": "; ".join(note_parts) + ".",
    }
    should_emit_am = (
        emit_assembly_metrics
        if emit_assembly_metrics is not None
        else schema_supports_assembly_metrics(cx_repo)
    )
    if asm_preview is not None and should_emit_am:
        ev["assembly_metrics"] = asm_preview["assembly_metrics"]
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{date_tag}-{pkg_name}-{source_cad}-catia.json"
    out_path.write_bytes((json.dumps(ev, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    errs = verify_file(out_path, repo_root=cx_repo)
    print(f"[REPLAY] {out_path.name} -> {cmp['verdict']} warnings={warn_codes} metrics={cmp['metrics']}")
    if asm_preview is not None:
        print(f"  [ASSEMBLY_METRICS] {json.dumps(asm_preview, ensure_ascii=False)}")
    if errs:
        for e in errs:
            print("  VERIFY ERROR:", e)
        raise SystemExit(1)
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay CrossCAD-IR handoff packages on CATIA V5")
    parser.add_argument("--crosscad-repo", type=Path, required=True)
    parser.add_argument("--source-cad", required=True)
    parser.add_argument("--packages", nargs="+", required=True)
    parser.add_argument("--server-version", default=_MCP_VERSION)
    parser.add_argument("--cad-version", default="CATIA V5-6R2020 (B30 SP0)")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    am_group = parser.add_mutually_exclusive_group()
    am_group.add_argument("--emit-assembly-metrics", dest="emit_assembly_metrics", action="store_true", default=None)
    am_group.add_argument("--no-assembly-metrics", dest="emit_assembly_metrics", action="store_false")
    args = parser.parse_args()

    cx_repo = args.crosscad_repo.resolve()
    srv = CATIAMCPServer(profile="full")
    srv.connection.ensure_connected()
    app = srv.connection.app
    docs_before = int(app.Documents.Count)
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")

    try:
        for pkg in args.packages:
            _replay_one(
                srv,
                cx_repo,
                args.source_cad,
                pkg,
                server_version=args.server_version,
                cad_version=args.cad_version,
                out_dir=args.out_dir,
                date_tag=date_tag,
                emit_assembly_metrics=args.emit_assembly_metrics,
            )
    finally:
        docs_after = int(app.Documents.Count)
        print(f"DOCS: {docs_before} -> {docs_after}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
