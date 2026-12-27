# -*- coding: utf-8 -*-
"""Flagship 21-part, 77-instance MechDog (小小机器狗) full assembly showcase.

Rebuilds all 21 unique parts (P01-P21) from Appendix R JSON
(``mechdog-txt-exact-ir/1.0``) of ``小小机器狗_跨软件三维建模自然语言说明_v1.5.txt``,
assembles nested sub-assembly ``A01`` (``HC-SR04``, 14 inst) and root assembly
``A02`` (``AssemX``, 63 part inst + 1 ``A01`` = 77 leaf inst), verifies total
volume & COG against authoritative OutSolid ground truth, runs fast unique-part
BVH ``catia_assembly_audit`` BEFORE colorizing (21/21 cache hits across 2,926
pairs), applies a cohesive robot-dog color palette, and captures a tree-free
isometric hero render.
"""

from __future__ import annotations

import argparse
import json
import math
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

import mechdog_ir_replayer as md  # noqa: E402

PART_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "P01": (217, 166, 33),   # Gold SMT pins
    "P02": (217, 166, 33),   # Gold 90-deg pins
    "P03": (90, 106, 128),   # Gunmetal alt servo holder
    "P04": (226, 232, 240),  # Pearl white lower legs
    "P05": (38, 42, 48),     # Matte rubber feet
    "P06": (30, 41, 59),     # Dark epoxy IC
    "P07": (203, 213, 225),  # Brushed silver ultrasonic transducers
    "P08": (71, 85, 105),    # Titanium slate body chassis
    "P09": (220, 226, 234),  # Chrome crystal
    "P10": (241, 245, 249),  # Ivory servo horns
    "P11": (232, 238, 245),  # Pearl white top cover
    "P12": (234, 88, 12),    # MechDog orange shoulder holders
    "P13": (234, 88, 12),    # MechDog orange shoulder links
    "P14": (100, 116, 139),  # Slate mid-leg servo holder 0
    "P15": (100, 116, 139),  # Slate mid-leg servo holder 1
    "P16": (234, 88, 12),    # MechDog orange mid-leg links
    "P17": (22, 163, 74),    # Emerald green HC-SR04 PCB
    "P18": (37, 99, 235),    # Cobalt blue SG90 servos
    "P19": (241, 245, 249),  # Ivory SG90 plastic horn
    "P20": (71, 85, 105),    # Slate sensor holder
    "P21": (90, 106, 128),   # Gunmetal servo holder
}


def _close_quiet(doc: Any) -> None:
    if doc is None:
        return
    try:
        doc.Close()
    except Exception:  # noqa: BLE001
        pass


def _colorize_by_part(srv: Any, product: Any, pid_by_comp_name: dict[str, str]) -> None:
    """Apply ``PART_COLORS_RGB`` cleanly to each instance without crashing on read-only."""
    doc = srv.connection.active_document
    sel = doc.Selection
    children = product.Products
    for idx in range(1, int(children.Count) + 1):
        child = children.Item(idx)
        name = str(getattr(child, "Name", "") or "")
        pid = pid_by_comp_name.get(name)
        if not pid:
            for k in PART_COLORS_RGB:
                if md.PART_SLUGS[k] in name:
                    pid = k
                    break
        if not pid or pid not in PART_COLORS_RGB:
            continue
        r, g, b = PART_COLORS_RGB[pid]
        try:
            sel.Clear()
            sel.Add(child)
            sel.VisProperties.SetRealColor(r, g, b, 1)
        except Exception:  # noqa: BLE001
            pass
    try:
        sel.Clear()
    except Exception:  # noqa: BLE001
        pass


def _cog_xyz(cog: Any) -> tuple[float, float, float]:
    if isinstance(cog, dict):
        return (float(cog.get("x", 0.0)), float(cog.get("y", 0.0)), float(cog.get("z", 0.0)))
    if isinstance(cog, (list, tuple)) and len(cog) >= 3:
        return (float(cog[0]), float(cog[1]), float(cog[2]))
    return (0.0, 0.0, 0.0)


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
    interference_tol_mm: float = 0.05,
) -> int:
    if str(REPO_ROOT / "benchmarks") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "benchmarks"))
    import run_benchmark as rb
    from catia_mcp.server import CATIAMCPServer

    spec = md.parse_mechdog_spec(spec_path or md.DEFAULT_SPEC_PATH)
    leaves = md.flatten_assembly_leaves(spec)
    assert len(spec["parts"]) == 21
    assert len(leaves) == 77, f"Expected 77 flattened leaves, got {len(leaves)}"

    srv = CATIAMCPServer(profile="full")
    runner = rb.CountingRunner(srv)
    docs_before = rb._doc_count(srv)
    work_dir = Path(save_dir).resolve() if save_dir else Path(tempfile.mkdtemp(prefix="catia_md_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    own_tmp = save_dir is None
    t_start = time.perf_counter()

    part_paths: dict[str, str] = {}
    part_metrics: dict[str, dict[str, Any]] = {}
    asm_doc = None
    try:
        for pt in spec["parts"]:
            pid = str(pt["pid"])
            out_file = work_dir / f"{md.PART_SLUGS[pid]}.CATPart"
            if reuse_parts and out_file.is_file():
                part_paths[pid] = str(out_file.resolve())
                part_metrics[pid] = {"reused": True}
                print(f"[{pid}] reused {out_file.name}")
                continue
            t0 = time.perf_counter()
            rep = md.replay_part(runner, pt)
            doc = srv.connection.active_document
            runner.call("catia_save_document", {"file_path": str(out_file), "overwrite": True})
            iner = runner.call("catia_get_inertia", {})["data"]
            gt = md.PART_GROUND_TRUTH[pid]
            vol = float(iner["volume_mm3"])
            area = float(iner["area_mm2"])
            dv = (vol - gt["volume_mm3"]) / gt["volume_mm3"] * 100.0
            da = (area - gt["area_mm2"]) / gt["area_mm2"] * 100.0
            part_metrics[pid] = {
                "volume_mm3": round(vol, 3),
                "area_mm2": round(area, 3),
                "volume_delta_pct": round(dv, 4),
                "area_delta_pct": round(da, 4),
                "warnings": rep["warnings"],
                "elapsed_s": round(time.perf_counter() - t0, 2),
            }
            print(
                f"[{pid}] V={vol:10.3f} (dV={dv:+7.3f}%) | A={area:10.3f} "
                f"(dA={da:+7.3f}%) | {time.perf_counter() - t0:5.1f}s | warn={len(rep['warnings'])}"
            )
            part_paths[pid] = str(out_file.resolve())
            _close_quiet(doc)

        # Build flat 77-leaf root assembly preserving exact composed A02*A01 transforms.
        runner.call("catia_new_product", {})
        asm_doc = srv.connection.active_document
        try:
            asm_doc.Product.PartNumber = "MechDog_AssemX_77"
        except Exception:  # noqa: BLE001
            pass

        counts: dict[str, int] = {}
        for lf in leaves:
            counts[lf["part"]] = counts.get(lf["part"], 0) + 1

        inserted: dict[str, list[str]] = {}
        pid_by_comp_name: dict[str, str] = {}
        for pid in sorted(counts):
            cnt = counts[pid]
            res = runner.call("catia_add_component", {"file_path": part_paths[pid], "count": cnt})["data"]
            if "instances" in res and isinstance(res["instances"], list):
                names = [str(x["name"] if isinstance(x, dict) else x) for x in res["instances"]]
            else:
                names = [str(res["component"])]
            inserted[pid] = names
            for nm in names:
                pid_by_comp_name[nm] = pid

        used_idx = {pid: 0 for pid in counts}
        placements = []
        for lf in leaves:
            pid = lf["part"]
            comp_name = inserted[pid][used_idx[pid]]
            used_idx[pid] += 1
            t = lf["transform_13"]
            # Appendix R stores ROW-MAJOR 3x3 active rotation + translation in meters.
            placements.append({
                "component_name": comp_name,
                "rotation_rows": [
                    [t[0], t[1], t[2]],
                    [t[3], t[4], t[5]],
                    [t[6], t[7], t[8]],
                ],
                "translation": [t[9] * 1000.0, t[10] * 1000.0, t[11] * 1000.0],
            })
        runner.call("catia_set_component_transform", {"placements": placements, "verify": True})

        asm_iner = runner.call("catia_get_inertia", {})["data"]
        tot = asm_iner.get("totals", asm_iner)
        tot_v = float(tot.get("volume_mm3", asm_iner.get("volume_mm3")))
        tot_a = float(tot.get("area_mm2", asm_iner.get("area_mm2")))
        cog_raw = tot.get("center_of_gravity_mm") or asm_iner.get("center_of_gravity_mm")
        cog = _cog_xyz(cog_raw)
        gt_asm = md.ASSEMBLY_GROUND_TRUTH
        asm_dv = (tot_v - gt_asm["total_volume_mm3"]) / gt_asm["total_volume_mm3"] * 100.0
        asm_da = (tot_a - gt_asm["total_area_mm2"]) / gt_asm["total_area_mm2"] * 100.0
        gt_cog = gt_asm["cog_mm"]
        cog_err = math.sqrt(
            (cog[0] - gt_cog[0]) ** 2
            + (cog[1] - gt_cog[1]) ** 2
            + (cog[2] - gt_cog[2]) ** 2
        )

        # Run audit BEFORE colorizing so saved docs remain clean for 21/21 cache hits!
        out_report = Path(report_path).resolve() if report_path else work_dir / "mechdog_audit.md"
        audit_args: dict[str, Any] = {
            "verify_overlaps": True,
            "interference_tol_mm": interference_tol_mm,
            "max_pairs": 3000,
            "report_path": str(out_report),
        }
        if bom_csv_path is not None:
            audit_args["bom_csv_path"] = str(Path(bom_csv_path).resolve())
        t_aud = time.perf_counter()
        audit = runner.call("catia_assembly_audit", audit_args)["data"]
        audit_s = time.perf_counter() - t_aud
        cs = audit["clearance_summary"]
        totals = audit["totals"]

        if colorize:
            _colorize_by_part(srv, asm_doc.Product, pid_by_comp_name)
        if screenshot_path is not None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                app = srv.connection.app
                if float(getattr(app, "Width", 1600)) < 1200:
                    app.Left = 0
                    app.Top = 0
                    app.Width = 1600
                    app.Height = 960
            except Exception:  # noqa: BLE001
                pass
            # CATIA SightDirection points from camera toward target, so negative Y looks
            # DOWN from above (+Y) and positive X looks at the front (-X) HC-SR04 eyes!
            runner.call("catia_set_view", {"direction": [0.70, -0.42, -0.58], "up": [0, 1, 0], "projection": "parallel"})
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
            "assembly": {
                "instance_count": totals["instance_count"],
                "unique_parts": totals["unique_parts"],
                "total_volume_mm3": round(tot_v, 3),
                "volume_delta_pct": round(asm_dv, 4),
                "total_area_mm2": round(tot_a, 3),
                "area_delta_pct": round(asm_da, 4),
                "cog_mm": [round(float(x), 4) for x in cog],
                "cog_error_mm": round(cog_err, 4),
                "verdict": audit["verdict"],
                "clearance_summary": cs,
                "report_file": str(out_report),
            },
        }
        print(
            f"\n[MECHDOG 77-inst] V={tot_v:.3f} (dV={asm_dv:+.4f}%) | "
            f"A={tot_a:.3f} (dA={asm_da:+.4f}%) | COG=({cog[0]:.4f}, {cog[1]:.4f}, {cog[2]:.4f}) "
            f"(err={cog_err:.4f} mm) | verdict={audit['verdict']} | "
            f"audit={audit_s:.2f}s (bp={cs.get('broadphase_elapsed_s')}s, "
            f"bvh={cs.get('narrowphase_elapsed_s')}s, cache={cs.get('mesh_cache')})"
        )
        print(f"Report saved: {out_report}")
        if json_path:
            Path(json_path).parent.mkdir(parents=True, exist_ok=True)
            Path(json_path).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        assert totals["instance_count"] == 77
        assert totals["unique_parts"] == 21
        return 0
    finally:
        if not keep_open:
            _close_quiet(asm_doc)
            rb._close_by_prefix(srv, ("MD_", "MechDog", "Part", "Product"))
            if own_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
            print(f"docs: {docs_before} -> {rb._doc_count(srv)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Full 21-part, 77-instance MechDog flagship showcase")
    parser.add_argument("--info", action="store_true", help="Print example metadata (offline)")
    parser.add_argument("--spec", type=Path, default=None, help="Path to MechDog v1.5 spec TXT")
    parser.add_argument("--report", type=Path, default=None, help="Output Markdown audit report path")
    parser.add_argument("--bom-csv", type=Path, default=None, help="Output BOM CSV path")
    parser.add_argument("--json", type=Path, default=None, help="Output JSON summary path")
    parser.add_argument("--save-dir", type=Path, default=None, help="Directory to retain built CATParts")
    parser.add_argument("--reuse-parts", action="store_true", help="Reuse existing CATParts in --save-dir")
    parser.add_argument("--keep-open", action="store_true", help="Keep created documents open")
    parser.add_argument("--colorize", action="store_true", help="Colorize robot-dog parts before screenshot")
    parser.add_argument("--screenshot", type=Path, default=None, help="Save assembly isometric .jpg screenshot")
    parser.add_argument("--interference-tol", type=float, default=0.05, help="Penetration tolerance (mm)")
    args = parser.parse_args(argv)
    if args.info:
        print(
            "08_mechdog_assembly.py: 21 unique parts (P01-P21), 77 leaf instances "
            "(AssemX 63 + HC-SR04 14), OutSolid GT V=589637.217 mm3, "
            "COG=(-8.3702, -27.8193, 43.9873) mm."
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
        interference_tol_mm=args.interference_tol,
    )


if __name__ == "__main__":
    raise SystemExit(main())
