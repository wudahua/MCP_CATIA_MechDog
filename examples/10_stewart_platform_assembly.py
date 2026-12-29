# -*- coding: utf-8 -*-
"""Flagship 11-part, 170-leaf-instance H-845 Stewart Platform assembly showcase.

Rebuilds all 11 unique parts (``P01``-``P11``) from Appendix Z JSON
(``STEWART-TXT-REBUILD-LEDGER/1.0``) of ``斯图尔特机器人平台_跨软件三维建模自然语言说明_v1.2.txt``,
assembles nested sub-assembly ``SW_A01_PinAssembly.CATProduct`` (5 inst) and root
assembly ``SW_A02_StewartPlatform.CATProduct`` (50 direct + 24x ``PinAssembly`` =
**170 leaf instances**), verifies total volume & bbox span against OutSolid GT,
runs unique-part STL-cached BVH ``catia_assembly_audit`` (14,365 pairs) BEFORE
colorizing, applies an industrial palette recursively, and captures a tree-free
isometric hero render.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "examples") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "examples"))

import stewart_ir_replayer as sw  # noqa: E402

PART_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "P01": (217, 166, 33),   # Brass/gold main axis pin
    "P02": (203, 213, 225),  # Brushed steel 2nd axis pin
    "P03": (148, 163, 184),  # Machined steel 3rd axis pin
    "P04": (234, 88, 12),    # Industrial orange universal joint connector
    "P05": (226, 232, 240),  # Anodized pearl silver top platform
    "P06": (59, 130, 246),   # Precision cobalt actuator top arm
    "P07": (51, 65, 85),     # Heavy slate bottom platform base
    "P08": (30, 58, 138),    # Deep navy actuator bottom arm
    "P09": (100, 116, 139),  # Steel-grey actuator bracket
    "P10": (245, 158, 11),   # Amber actuator tip collar
    "P11": (71, 85, 105),    # Gunmetal bottom bracket
}


def _close_all_safe(app: Any, docs_before: int, root_doc: Any = None) -> None:
    """Close root ``.CATProduct`` first, then nested ``.CATProduct``, then ``.CATPart``."""
    if root_doc is not None:
        try:
            root_doc.Close()
        except Exception:  # noqa: BLE001
            pass
    for pass_ext in (".catproduct", ".catpart"):
        for _ in range(128):
            try:
                cnt = int(app.Documents.Count)
            except Exception:  # noqa: BLE001
                return
            if cnt <= docs_before:
                break
            closed = False
            for idx in range(cnt, 0, -1):
                try:
                    d = app.Documents.Item(idx)
                    nm = str(getattr(d, "Name", "") or "").lower()
                    if nm.endswith(pass_ext):
                        d.Close()
                        closed = True
                        break
                except Exception:  # noqa: BLE001
                    continue
            if not closed:
                break


def _colorize_recursive(sel: Any, product: Any) -> None:
    """Apply ``PART_COLORS_RGB`` recursively across root and nested sub-assemblies."""
    try:
        children = product.Products
        count = int(children.Count)
    except Exception:  # noqa: BLE001
        return
    for idx in range(1, count + 1):
        child = children.Item(idx)
        name = str(getattr(child, "Name", "") or "")
        part_num = ""
        try:
            part_num = str(getattr(child.ReferenceProduct, "PartNumber", "") or "")
        except Exception:  # noqa: BLE001
            pass
        pid = None
        for k, slug in sw.PART_SLUGS.items():
            if slug in name or slug in part_num:
                pid = k
                break
        if pid and pid in PART_COLORS_RGB:
            r, g, b = PART_COLORS_RGB[pid]
            try:
                sel.Clear()
                sel.Add(child)
                sel.VisProperties.SetRealColor(r, g, b, 1)
            except Exception:  # noqa: BLE001
                pass
        else:
            _colorize_recursive(sel, child)
    try:
        sel.Clear()
    except Exception:  # noqa: BLE001
        pass


def run_showcase(
    *,
    spec_path: Path | None = None,
    report_path: Path | None = None,
    bom_csv_path: Path | None = None,
    json_path: Path | None = None,
    save_dir: Path | None = None,
    reuse_parts: bool = False,
    keep_open: bool = False,
    colorize: bool = False,
    screenshot_path: Path | None = None,
    closeup_dir: Path | None = None,
    interference_tol_mm: float = 0.05,
    only_parts: set[str] | None = None,
) -> int:
    if str(REPO_ROOT / "benchmarks") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "benchmarks"))
    import run_benchmark as rb
    from catia_mcp.server import CATIAMCPServer

    resolved_spec = Path(spec_path).resolve() if spec_path else sw.find_default_spec_path()
    if resolved_spec is None or not resolved_spec.is_file():
        raise FileNotFoundError(
            f"Stewart Platform TXT spec not found ({sw.SPEC_FILENAME}); pass --spec or set STEWART_SPEC_PATH."
        )
    ledger = sw.parse_stewart_spec(resolved_spec)

    srv = CATIAMCPServer(profile="full")
    srv.connection.ensure_connected()
    app = srv.connection.app
    runner = rb.CountingRunner(srv)
    docs_before = int(app.Documents.Count)
    work_dir = Path(save_dir).resolve() if save_dir else Path(tempfile.mkdtemp(prefix="catia_sw_stewart_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    own_tmp = save_dir is None
    t_start = time.perf_counter()

    part_paths: dict[str, str] = {}
    part_metrics: dict[str, dict[str, Any]] = {}
    root_doc = None
    try:
        for pid, src_name, slug in sw.PART_ORDER:
            out_file = work_dir / f"{slug}.CATPart"
            should_reuse = (reuse_parts and out_file.is_file()) and (
                only_parts is None or pid not in only_parts
            )
            if should_reuse:
                part_paths[pid] = str(out_file.resolve())
                part_metrics[pid] = {"reused": True}
                print(f"[{pid}] reused {out_file.name}")
                continue
            t0 = time.perf_counter()
            rep = sw.replay_stewart_part(runner, pid, ledger["parts"][src_name])
            doc = srv.connection.active_document
            runner.call("catia_save_document", {"file_path": str(out_file), "overwrite": True})
            iner = runner.call("catia_get_inertia", {})["data"]
            gt = sw.PART_GROUND_TRUTH[pid]
            vol = float(iner["volume_mm3"])
            area = float(iner["area_mm2"])
            dv = (vol - gt["volume_mm3"]) / gt["volume_mm3"] * 100.0
            part_metrics[pid] = {
                "slug": slug,
                "volume_mm3": round(vol, 2),
                "gt_volume_mm3": gt["volume_mm3"],
                "volume_delta_pct": round(dv, 4),
                "area_mm2": round(area, 2),
                "warnings": rep["warnings"],
                "elapsed_s": round(time.perf_counter() - t0, 2),
            }
            print(
                f"[{pid} {slug}] V={vol:12.1f} (dV={dv:+7.3f}%) | "
                f"A={area:10.1f} | {time.perf_counter() - t0:5.1f}s | warn={len(rep['warnings'])}",
                flush=True,
            )
            part_paths[pid] = str(out_file.resolve())
            doc.Close()

        # Build nested Pin Assembly (5 inst)
        pin_path = work_dir / "SW_A01_PinAssembly.CATProduct"
        pin_info = sw.build_pin_assembly(runner, srv, ledger, part_paths, pin_path)
        pin_tot = pin_info["inertia"].get("totals", pin_info["inertia"])
        pin_v = float(pin_tot.get("volume_mm3", pin_info["inertia"].get("volume_mm3", 0.0)))
        pin_dv = (pin_v - sw.PIN_ASM_GROUND_TRUTH["volume_mm3"]) / sw.PIN_ASM_GROUND_TRUTH["volume_mm3"] * 100.0
        print(f"[A01 PinAssembly] V={pin_v:10.1f} (dV={pin_dv:+7.3f}%) | instances={pin_info['count']}")

        # Build root Stewart Platform assembly (74 top-level = 170 leaf inst)
        root_path = work_dir / "SW_A02_StewartPlatform.CATProduct"
        main_info = sw.build_main_assembly(runner, srv, ledger, part_paths, pin_info["path"], root_path)
        root_doc = main_info["doc"]

        asm_iner = runner.call("catia_get_inertia", {})["data"]
        tot = asm_iner.get("totals", asm_iner)
        tot_v = float(tot.get("volume_mm3", asm_iner.get("volume_mm3")))
        tot_a = float(tot.get("area_mm2", asm_iner.get("area_mm2")))
        cog_raw = tot.get("center_of_gravity_mm") or asm_iner.get("center_of_gravity_mm")
        gt_asm = sw.ASSEMBLY_GROUND_TRUTH
        asm_dv = (tot_v - gt_asm["volume_mm3"]) / gt_asm["volume_mm3"] * 100.0

        # Run BVH interference audit BEFORE colorizing so saved docs stay clean for STL cache hits!
        out_report = Path(report_path).resolve() if report_path else work_dir / "stewart_audit.md"
        audit_args: dict[str, Any] = {
            "verify_overlaps": True,
            "interference_tol_mm": interference_tol_mm,
            "max_pairs": 15000,
            "report_path": str(out_report),
        }
        if bom_csv_path is not None:
            audit_args["bom_csv_path"] = str(Path(bom_csv_path).resolve())
        if closeup_dir is not None:
            audit_args["interference_closeup_dir"] = str(Path(closeup_dir).resolve())
        t_aud = time.perf_counter()
        audit = runner.call("catia_assembly_audit", audit_args)["data"]
        audit_s = time.perf_counter() - t_aud
        cs = audit["clearance_summary"]
        totals = audit["totals"]

        if colorize:
            _colorize_recursive(root_doc.Selection, root_doc.Product)
        if screenshot_path is not None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if float(getattr(app, "Width", 1600)) < 1200:
                    app.Left = 0
                    app.Top = 0
                    app.Width = 1600
                    app.Height = 960
            except Exception:  # noqa: BLE001
                pass
            # Y is vertical up on the H-845 Stewart Platform.
            runner.call("catia_set_view", {"direction": [-0.62, -0.38, -0.68], "up": [0, 1, 0], "projection": "parallel"})
            runner.call("catia_fit_all", {})
            runner.call(
                "catia_screenshot",
                {
                    "file_path": str(screenshot_path.resolve()),
                    "width": 1600,
                    "height": 1000,
                    "clean": "solid_only",
                    "hide_tree": True,
                },
            )

        summary = {
            "elapsed_s": round(time.perf_counter() - t_start, 2),
            "audit_elapsed_s": round(audit_s, 2),
            "parts": part_metrics,
            "pin_assembly": {"volume_mm3": round(pin_v, 2), "volume_delta_pct": round(pin_dv, 4)},
            "assembly": {
                "instance_count": totals["instance_count"],
                "unique_parts": totals["unique_parts"],
                "total_volume_mm3": round(tot_v, 2),
                "gt_volume_mm3": gt_asm["volume_mm3"],
                "volume_delta_pct": round(asm_dv, 4),
                "total_area_mm2": round(tot_a, 2),
                "cog_mm": cog_raw,
                "verdict": audit["verdict"],
                "clearance_summary": cs,
                "report_file": str(out_report),
            },
        }
        print(
            f"\n[STEWART 170-inst] inst={totals['instance_count']} unique={totals['unique_parts']} | "
            f"V={tot_v:.1f} (dV={asm_dv:+.4f}%) | A={tot_a:.1f} | "
            f"verdict={audit['verdict']} | audit={audit_s:.2f}s "
            f"(bp={cs.get('broadphase_elapsed_s')}s, bvh={cs.get('narrowphase_elapsed_s')}s, "
            f"cache={cs.get('mesh_cache')})"
        )
        print(f"Report saved: {out_report}")
        if json_path:
            Path(json_path).parent.mkdir(parents=True, exist_ok=True)
            Path(json_path).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        return 0
    finally:
        if not keep_open:
            _close_all_safe(app, docs_before, root_doc)
            if own_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
        print(f"docs: {docs_before} -> {int(app.Documents.Count)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="H-845 Stewart Platform (11 parts / 170 leaf inst) showcase")
    parser.add_argument("--info", action="store_true", help="Print example metadata (offline)")
    parser.add_argument("--spec", type=Path, default=None, help="Path to Stewart Platform v1.2 TXT spec")
    parser.add_argument("--report", type=Path, default=None, help="Output Markdown audit report path")
    parser.add_argument("--bom-csv", type=Path, default=None, help="Output BOM CSV path")
    parser.add_argument("--json", type=Path, default=None, help="Output JSON summary path")
    parser.add_argument("--save-dir", type=Path, default=None, help="Directory to retain built CATParts/CATProducts")
    parser.add_argument("--reuse-parts", action="store_true", help="Reuse existing CATParts in --save-dir")
    parser.add_argument("--only-parts", nargs="*", default=None, help="Force rebuild of specific PIDs (e.g. P04 P07)")
    parser.add_argument("--keep-open", action="store_true", help="Keep created documents open")
    parser.add_argument("--colorize", action="store_true", help="Recursively colorize parts before screenshot")
    parser.add_argument("--screenshot", type=Path, default=None, help="Save assembly isometric .jpg screenshot")
    parser.add_argument("--closeup-dir", type=Path, default=None, help="Optional directory for red/blue closeups")
    parser.add_argument("--interference-tol", type=float, default=0.05, help="Penetration tolerance (mm)")
    args = parser.parse_args(argv)
    if args.info:
        print(
            "10_stewart_platform_assembly.py: H-845 6-DOF Stewart Platform — 11 unique parts "
            "(P01-P11), nested Pin Assembly (5 inst), 74 top-level / 170 leaf instances "
            "(14,365 pairs), OutSolid GT V=40,900,458.1 mm3."
        )
        return 0
    return run_showcase(
        spec_path=args.spec,
        report_path=args.report,
        bom_csv_path=args.bom_csv,
        json_path=args.json,
        save_dir=args.save_dir,
        reuse_parts=args.reuse_parts,
        keep_open=args.keep_open,
        colorize=args.colorize,
        screenshot_path=args.screenshot,
        closeup_dir=args.closeup_dir,
        interference_tol_mm=args.interference_tol,
        only_parts=set(args.only_parts) if args.only_parts else None,
    )


if __name__ == "__main__":
    raise SystemExit(main())
