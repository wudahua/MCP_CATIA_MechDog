# -*- coding: utf-8 -*-
"""Meshing involute spur gear pair showcase powered by ``catia_sketch_gear``.

Builds a Gear-Pump P07-spec involute spur gear pair (m=2.5, z=14, alpha=20 deg,
backlash=0.08 mm, Ø12 mm bore + 4x1.8 mm keyway, width=18 mm), two Ø12x44 mm
steel shafts, and an 88x50x8 mm mounting baseplate with two Ø12 mm bores at the
exact theoretical center distance ``a = 35.000 mm``.

Runs two-stage BVH ``catia_assembly_audit`` BEFORE colorizing to confirm clean
meshing (zero ``true_interferences`` between the two gears), applies a crisp
industrial palette (steel-blue & brass gears, chrome shafts, dark-slate plate),
and captures a tree-free elevated isometric render.

Usage:
    python examples/09_involute_gear_pair_and_pump.py --info
    python examples/09_involute_gear_pair_and_pump.py --screenshot docs/images/involute_gear_pair_iso.jpg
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

from catia_mcp.gear_math import center_distance_mm, spur_gear_geometry  # noqa: E402

GEAR_SPEC = {
    "module_mm": 2.5,
    "teeth": 14,
    "pressure_angle_deg": 20.0,
    "backlash_mm": 0.08,
    "flank_samples": 5,
    "bore_diameter_mm": 12.0,
    "width_mm": 18.0,
    "keyway_width_mm": 4.0,
    "keyway_depth_mm": 1.8,
}

# Presentation colors applied ONLY AFTER audit runs.
INSTANCE_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "GP_Baseplate": (55, 65, 81),     # Dark titanium slate baseplate
    "GP_Shaft.1": (203, 213, 225),    # Brushed chrome shaft 1
    "GP_Shaft.2": (203, 213, 225),    # Brushed chrome shaft 2
    "GP_Gear.1": (46, 134, 171),      # Machined steel-blue driving gear
    "GP_Gear.2": (217, 166, 33),      # Machined brass driven gear
}


def _close_quiet(doc: Any) -> None:
    if doc is None:
        return
    try:
        doc.Close()
    except Exception:  # noqa: BLE001
        pass


def _colorize_instances(srv: Any, product: Any) -> None:
    from catia_mcp.colours import APPLY

    doc = srv.connection.active_document
    sel = doc.Selection
    children = product.Products
    for idx in range(1, int(children.Count) + 1):
        ch = children.Item(idx)
        name = str(getattr(ch, "Name", "") or "")
        rgb = None
        for key, val in INSTANCE_COLORS_RGB.items():
            if key in name:
                rgb = val
                break
        if rgb is None:
            continue
        try:
            sel.Clear()
            sel.Add(ch)
            sel.VisProperties.SetRealColor(rgb[0], rgb[1], rgb[2], APPLY)
        except Exception:  # noqa: BLE001
            pass
    try:
        sel.Clear()
    except Exception:  # noqa: BLE001
        pass


def _build_gear_part(runner: Any, save_path: Path) -> dict[str, Any]:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "GP_Gear"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    gear_res = runner.call(
        "catia_sketch_gear",
        {
            "module_mm": GEAR_SPEC["module_mm"],
            "teeth": GEAR_SPEC["teeth"],
            "pressure_angle_deg": GEAR_SPEC["pressure_angle_deg"],
            "backlash_mm": GEAR_SPEC["backlash_mm"],
            "flank_samples": GEAR_SPEC["flank_samples"],
            "bore_diameter_mm": GEAR_SPEC["bore_diameter_mm"],
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": GEAR_SPEC["width_mm"]})

    # DIN 6885-style 4x1.8 mm keyway cut cleanly through the Ø12 bore crown (+Y).
    bore_r = GEAR_SPEC["bore_diameter_mm"] * 0.5
    kw_hw = GEAR_SPEC["keyway_width_mm"] * 0.5
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_rectangle",
        {
            "x1": -kw_hw,
            "y1": bore_r - 0.8,
            "x2": kw_hw,
            "y2": bore_r + GEAR_SPEC["keyway_depth_mm"],
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": GEAR_SPEC["width_mm"] + 4.0, "symmetric": True})

    m = runner.call("catia_get_inertia", {})["data"]
    runner.call("catia_save_document", {"file_path": str(save_path), "overwrite": True})
    runner.call("catia_close_document", {"save": False})
    return {
        "sketch_area_mm2": gear_res["data"]["net_area_mm2"],
        "volume_mm3": float(m.get("volume_mm3", 0.0)),
        "area_mm2": float(m.get("area_mm2", 0.0)),
    }


def _build_shaft_part(runner: Any, save_path: Path) -> dict[str, Any]:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "GP_Shaft"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_circle",
        {"cx": 0.0, "cy": 0.0, "radius": GEAR_SPEC["bore_diameter_mm"] * 0.5},
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 44.0})
    m = runner.call("catia_get_inertia", {})["data"]
    runner.call("catia_save_document", {"file_path": str(save_path), "overwrite": True})
    runner.call("catia_close_document", {"save": False})
    return {
        "volume_mm3": float(m.get("volume_mm3", 0.0)),
        "area_mm2": float(m.get("area_mm2", 0.0)),
    }


def _build_baseplate_part(runner: Any, center_dist: float, save_path: Path) -> dict[str, Any]:
    bore_r = GEAR_SPEC["bore_diameter_mm"] * 0.5
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "GP_Baseplate"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_rectangle",
        {"x1": -26.5, "y1": -25.0, "x2": center_dist + 26.5, "y2": 25.0},
    )
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": bore_r})
    runner.call("catia_sketch_circle", {"cx": center_dist, "cy": 0.0, "radius": bore_r})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 8.0})
    m = runner.call("catia_get_inertia", {})["data"]
    runner.call("catia_save_document", {"file_path": str(save_path), "overwrite": True})
    runner.call("catia_close_document", {"save": False})
    return {
        "volume_mm3": float(m.get("volume_mm3", 0.0)),
        "area_mm2": float(m.get("area_mm2", 0.0)),
    }


def run_showcase(
    *,
    report_path: Path | None = None,
    bom_csv_path: Path | None = None,
    json_path: Path | None = None,
    save_dir: Path | None = None,
    keep_open: bool = False,
    colorize: bool = True,
    screenshot_path: Path | None = None,
    interference_tol_mm: float = 0.05,
) -> int:
    if str(REPO_ROOT / "benchmarks") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "benchmarks"))
    import run_benchmark as rb
    from catia_mcp.server import CATIAMCPServer

    t_start = time.perf_counter()
    geom = spur_gear_geometry(
        GEAR_SPEC["module_mm"],
        GEAR_SPEC["teeth"],
        pressure_angle_deg=GEAR_SPEC["pressure_angle_deg"],
        backlash_mm=GEAR_SPEC["backlash_mm"],
    )
    a_mm = center_distance_mm(GEAR_SPEC["module_mm"], GEAR_SPEC["teeth"], GEAR_SPEC["teeth"])

    own_tmp = save_dir is None
    work_dir = Path(save_dir).resolve() if save_dir else Path(tempfile.mkdtemp(prefix="catia_gearpair_"))
    work_dir.mkdir(parents=True, exist_ok=True)

    srv = CATIAMCPServer(profile="full")
    docs_before = rb._doc_count(srv)
    runner = rb.CountingRunner(srv)
    asm_doc = None
    try:
        gear_path = work_dir / "GP_Gear.CATPart"
        shaft_path = work_dir / "GP_Shaft.CATPart"
        plate_path = work_dir / "GP_Baseplate.CATPart"

        gear_m = _build_gear_part(runner, gear_path)
        shaft_m = _build_shaft_part(runner, shaft_path)
        plate_m = _build_baseplate_part(runner, a_mm, plate_path)

        print(
            f"[GEAR] m={geom['module_mm']}, z={geom['teeth']}, "
            f"D_p={geom['pitch_diameter_mm']:.3f}, D_a={geom['tip_diameter_mm']:.3f}, "
            f"D_f={geom['root_diameter_mm']:.3f} mm | "
            f"V={gear_m['volume_mm3']:.2f} mm3 | a={a_mm:.3f} mm"
        )

        # Create 5-instance meshing gear-pair assembly.
        runner.call("catia_new_product", {})
        asm_doc = srv.connection.active_document
        asm_doc.Product.PartNumber = "GP_GearPair"

        theta2 = math.radians(180.0 / GEAR_SPEC["teeth"])
        c2, s2 = math.cos(theta2), math.sin(theta2)
        eye = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        rot_g2 = [[c2, -s2, 0.0], [s2, c2, 0.0], [0.0, 0.0, 1.0]]

        inserted: dict[str, list[str]] = {}
        for key, path, cnt in (
            ("plate", plate_path, 1),
            ("shaft", shaft_path, 2),
            ("gear", gear_path, 2),
        ):
            res = runner.call("catia_add_component", {"file_path": str(path), "count": cnt})["data"]
            if "instances" in res and isinstance(res["instances"], list):
                names = [str(x["name"] if isinstance(x, dict) else x) for x in res["instances"]]
            else:
                names = [str(res["component"])]
            inserted[key] = names

        placements = [
            {"component_name": inserted["plate"][0], "rotation_rows": eye, "translation": [0.0, 0.0, -8.0]},
            {"component_name": inserted["shaft"][0], "rotation_rows": eye, "translation": [0.0, 0.0, -8.0]},
            {"component_name": inserted["shaft"][1], "rotation_rows": eye, "translation": [a_mm, 0.0, -8.0]},
            {"component_name": inserted["gear"][0], "rotation_rows": eye, "translation": [0.0, 0.0, 2.0]},
            {"component_name": inserted["gear"][1], "rotation_rows": rot_g2, "translation": [a_mm, 0.0, 2.0]},
        ]
        runner.call("catia_set_component_transform", {"placements": placements, "verify": True})

        # Audit BEFORE colorizing so pre-warmed STL cache hits cleanly (3/3 hits, 0 misses).
        out_report = Path(report_path).resolve() if report_path else work_dir / "gear_pair_audit.md"
        audit_args: dict[str, Any] = {
            "verify_overlaps": True,
            "interference_tol_mm": interference_tol_mm,
            "report_path": str(out_report),
        }
        if bom_csv_path is not None:
            audit_args["bom_csv_path"] = str(Path(bom_csv_path).resolve())
        t_aud = time.perf_counter()
        audit = runner.call("catia_assembly_audit", audit_args)["data"]
        audit_s = time.perf_counter() - t_aud
        cs = audit["clearance_summary"]
        totals = audit["totals"]

        gear_clashes = [
            it
            for it in (audit.get("issues") or [])
            if it.get("status") == "true_interference"
            and all("Gear" in str(p) for p in (it.get("pair") or []))
        ]

        if colorize:
            _colorize_instances(srv, asm_doc.Product)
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
            runner.call(
                "catia_set_view",
                {"direction": [-0.55, 0.55, -0.63], "up": [0, 0, 1], "projection": "parallel"},
            )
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
            "gear_spec": GEAR_SPEC,
            "gear_geometry": {
                k: geom[k]
                for k in ("pitch_diameter_mm", "base_diameter_mm", "tip_diameter_mm", "root_diameter_mm")
            },
            "center_distance_mm": round(a_mm, 6),
            "parts": {"GP_Gear": gear_m, "GP_Shaft": shaft_m, "GP_Baseplate": plate_m},
            "assembly": {
                "instance_count": totals["instance_count"],
                "unique_parts": totals["unique_parts"],
                "total_volume_mm3": totals["total_volume_mm3"],
                "verdict": audit["verdict"],
                "gear_pair_interferences": len(gear_clashes),
                "clearance_summary": cs,
                "report_file": str(out_report),
            },
        }
        print(
            f"[ASM 5-inst] V={totals['total_volume_mm3']} mm3 | verdict={audit['verdict']} | "
            f"gear_clashes={len(gear_clashes)} | true_int={cs['true_interferences']} | "
            f"nominal_fits={cs.get('nominal_fits', 0)} | audit={audit_s:.2f}s | "
            f"cache={cs.get('mesh_cache')}"
        )
        print(f"Report saved: {out_report}")
        if json_path:
            Path(json_path).parent.mkdir(parents=True, exist_ok=True)
            Path(json_path).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        assert totals["instance_count"] == 5
        assert totals["unique_parts"] == 3
        assert len(gear_clashes) == 0, f"Unexpected gear-to-gear interference: {gear_clashes}"
        return 0
    finally:
        if not keep_open:
            _close_quiet(asm_doc)
            rb._close_by_prefix(srv, ("GP_", "Part", "Product"))
            if own_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
            print(f"docs: {docs_before} -> {rb._doc_count(srv)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Meshing involute spur gear pair showcase (catia_sketch_gear)")
    parser.add_argument("--info", action="store_true", help="Print example metadata (offline)")
    parser.add_argument("--report", type=Path, default=None, help="Output Markdown audit report path")
    parser.add_argument("--bom-csv", type=Path, default=None, help="Output BOM CSV path")
    parser.add_argument("--json", type=Path, default=None, help="Output JSON summary path")
    parser.add_argument("--save-dir", type=Path, default=None, help="Directory to retain built CATParts")
    parser.add_argument("--keep-open", action="store_true", help="Keep created documents open")
    parser.add_argument("--no-colorize", action="store_true", help="Skip presentation colorizing")
    parser.add_argument("--screenshot", type=Path, default=None, help="Save assembly isometric .jpg screenshot")
    parser.add_argument("--interference-tol", type=float, default=0.05, help="Penetration tolerance (mm)")
    args = parser.parse_args(argv)
    if args.info:
        a = center_distance_mm(GEAR_SPEC["module_mm"], GEAR_SPEC["teeth"], GEAR_SPEC["teeth"])
        g = spur_gear_geometry(
            GEAR_SPEC["module_mm"],
            GEAR_SPEC["teeth"],
            pressure_angle_deg=GEAR_SPEC["pressure_angle_deg"],
            backlash_mm=GEAR_SPEC["backlash_mm"],
        )
        print(
            f"09_involute_gear_pair_and_pump.py: 3 unique parts, 5 instances, "
            f"m={g['module_mm']} z={g['teeth']} pitch={g['pitch_diameter_mm']} mm "
            f"tip={g['tip_diameter_mm']} mm root={g['root_diameter_mm']} mm a={a:.3f} mm."
        )
        return 0
    return run_showcase(
        report_path=args.report,
        bom_csv_path=args.bom_csv,
        json_path=args.json,
        save_dir=args.save_dir,
        keep_open=args.keep_open,
        colorize=not args.no_colorize,
        screenshot_path=args.screenshot,
        interference_tol_mm=args.interference_tol,
    )


if __name__ == "__main__":
    raise SystemExit(main())
