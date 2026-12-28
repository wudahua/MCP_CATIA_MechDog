# -*- coding: utf-8 -*-
"""Replay CrossCAD-IR ``handoff/<source_cad>/`` packages live on CATIA V5.

Runs ``catia_execute_ir(..., verify_mode='final_reload')`` for each requested
external hand-off package, compares measured SI mass/bbox/inertia properties
against the package's ``baseline.json`` via ``crosscad_ir.baseline.compare()``
(automatically converting ``solidworks_engineering`` vs ``physics`` inertia
product signs), writes ``crosscad-evidence/1`` records with strict
``fixture_sha256`` and ``baseline_sha256``, and verifies them with
``crosscad_ir.evidence.verify_file()``.

Usage:
    python scripts/crosscad_replay_handoff.py \\
        --crosscad-repo "F:/WorkBuddy Space/CrossCAD-IR" \\
        --source-cad solidworks \\
        --packages sw_plate_with_hole_fillet sw_stepped_block_with_var_fillet \\
        --server-version 1.4.1
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import crosscad_ir
from crosscad_ir.baseline import compare as baseline_compare
from crosscad_ir.evidence import sha256_file, verify_file

from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = REPO_ROOT / "benchmarks" / "crosscad_evidence" / "handoff_evidence"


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
) -> Path:
    pkg_dir = cx_repo / "handoff" / source_cad / pkg_name
    ir_path = pkg_dir / "model.ir.json"
    baseline_path = pkg_dir / "baseline.json"
    if not ir_path.is_file():
        raise SystemExit(f"Missing IR file: {ir_path}")
    if not baseline_path.is_file():
        raise SystemExit(f"Missing baseline file: {baseline_path}")

    expected = json.loads(baseline_path.read_text(encoding="utf-8-sig"))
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

    cmp: dict[str, Any] = baseline_compare(expected, actual, tier="core_strict")
    warn_codes: list[str] = []
    for w in data.get("warnings") or []:
        code = w.get("code") if isinstance(w, dict) else str(w)
        if code and code not in warn_codes:
            warn_codes.append(str(code))

    ir_doc = json.loads(ir_path.read_text(encoding="utf-8-sig"))
    node_types = {n.get("type") for n in (ir_doc.get("nodes") or []) if isinstance(n, dict)}
    note_parts = [
        f"final_reload replay against handoff/{source_cad}/{pkg_name}/baseline.json "
        "on CATIA V5-6R2020 (B30 SP0)",
        "inertia product sign auto-converted by crosscad_ir.baseline.compare()",
    ]
    if "var_fillet" in node_types:
        note_parts.append(
            "var_fillet ratio follows canonical (x,y,z) ascending endpoint ordering "
            "per spec/EXCHANGE_PROFILE.md §2.2.1"
        )
    rel_fixture = f"handoff/{source_cad}/{pkg_name}/model.ir.json"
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
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{date_tag}-{pkg_name}-{source_cad}-catia.json"
    out_path.write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    errs = verify_file(out_path, repo_root=cx_repo)
    print(f"[REPLAY] {out_path.name} -> {cmp['verdict']} warnings={warn_codes} metrics={cmp['metrics']}")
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
    parser.add_argument("--server-version", default="1.6.1")
    parser.add_argument("--cad-version", default="CATIA V5-6R2020 (B30 SP0)")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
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
            )
    finally:
        docs_after = int(app.Documents.Count)
        print(f"DOCS: {docs_before} -> {docs_after}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
