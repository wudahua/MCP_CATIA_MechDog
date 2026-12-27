"""Full 6-part, 19-instance Cross Joint (十字接头万向节) end-to-end showcase.

Rebuilds all 6 native CATIA V5 parts (``P01``–``P06``) from the real
``十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt`` specification, assembles
all **19 instances** (``I001``–``I019``) with verbatim §8 rigid-body transforms
(preserving the 7.248° working angle and non-symmetric pin/shaft offsets),
verifies part-level and assembly-level SolidWorks ground truth (total volume
``279,162.0 mm³``, surface area ``78,682.7 mm²``, assembly COG
``(6.798, 53.155, 39.394) mm``), and runs a two-stage narrow-phase assembly
audit with Markdown report export.

Usage:
    python examples/05_universal_joint_full_assembly.py --info
    python examples/05_universal_joint_full_assembly.py --report out/uj_audit.md --json out/uj_summary.json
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

REPO_ROOT = Path(__file__).resolve().parent.parent

# SolidWorks ground truth from 十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt §2 / §8
PART_GROUND_TRUTH: dict[str, dict[str, float]] = {
    "P01": {"volume_mm3": 74373.8, "area_mm2": 17612.8},
    "P02": {"volume_mm3": 2155.12, "area_mm2": 2267.02},
    "P03": {"volume_mm3": 4801.99, "area_mm2": 1843.20},
    "P04": {"volume_mm3": 11741.10, "area_mm2": 5415.99},
    "P05": {"volume_mm3": 508.938, "area_mm2": 490.088},
    "P06": {"volume_mm3": 40748.70, "area_mm2": 9532.33},
}

ASSEMBLY_GROUND_TRUTH = {
    "instance_count": 19,
    "unique_parts": 6,
    "total_volume_mm3": 279162.0,
    "total_area_mm2": 78682.7,
    "cog_mm": (6.79806, 53.15450, 39.39440),
}

# Verbatim §8 instance table (I001–I019): p' = O + X*px + Y*py + Z*pz
INSTANCES: list[dict[str, Any]] = [
    {"id": "I001", "part": "P01", "O": (4.1936, 54.9683, 78.6938), "X": (0.846606, 0.532221, 0.0), "Y": (-0.532221, 0.846606, 0.0), "Z": (0.0, 0.0, 1.0)},
    {"id": "I002", "part": "P01", "O": (8.2664, 52.0960, 0.0095), "X": (-0.528592, 0.840833, -0.116576), "Y": (0.842591, 0.536388, 0.048260), "Z": (0.103109, -0.072716, -0.992009)},
    {"id": "I003", "part": "P02", "O": (4.1936, 54.9683, 39.1938), "X": (-0.062044, 0.098694, 0.993182), "Y": (0.846606, 0.532221, 0.0), "Z": (-0.528592, 0.840833, -0.116576)},
    {"id": "I004", "part": "P03", "O": (3.3470, 54.4361, 39.1938), "X": (0.846606, 0.532221, 0.0), "Y": (0.161521, -0.256933, 0.952836), "Z": (0.507119, -0.806676, -0.303486)},
    {"id": "I005", "part": "P03", "O": (3.6650, 55.8091, 39.0772), "X": (0.528592, -0.840833, 0.116576), "Y": (0.845196, 0.534087, 0.019853), "Z": (-0.078955, 0.088036, 0.992983)},
    {"id": "I006", "part": "P03", "O": (4.7222, 54.1275, 39.3104), "X": (-0.528592, 0.840833, -0.116576), "Y": (0.845196, 0.534087, 0.019853), "Z": (0.078955, -0.088036, -0.992983)},
    {"id": "I007", "part": "P03", "O": (5.0402, 55.5005, 39.1938), "X": (-0.846606, -0.532221, 0.0), "Y": (0.532221, -0.846606, 0.0), "Z": (0.0, 0.0, 1.0)},
    {"id": "I008", "part": "P04", "O": (4.1936, 54.9683, 123.6938), "X": (1.0, -0.000744, 0.0), "Y": (0.0, 0.0, 1.0), "Z": (-0.000744, -1.0, 0.0)},
    {"id": "I009", "part": "P04", "O": (12.9063, 48.8238, -44.6309), "X": (-0.895699, 0.426908, -0.124392), "Y": (-0.103109, 0.072716, 0.992009), "Z": (0.432542, 0.901366, -0.021114)},
    {"id": "I010", "part": "P05", "O": (0.4681, 60.8945, 88.6938), "X": (0.532221, -0.846606, 0.0), "Y": (-0.721114, -0.453330, 0.523916), "Z": (-0.443550, -0.278839, -0.851770)},
    {"id": "I011", "part": "P05", "O": (15.1957, 55.1235, -9.5728), "X": (-0.842591, -0.536388, -0.048260), "Y": (0.277191, -0.355103, -0.892786), "Z": (0.461742, -0.765630, 0.447889)},
    {"id": "I012", "part": "P05", "O": (12.9977, 45.4830, -9.0946), "X": (-0.528592, 0.840833, -0.116576), "Y": (0.046795, -0.108258, -0.993021), "Z": (-0.847585, -0.530358, 0.017877)},
    {"id": "I013", "part": "P05", "O": (3.3994, 47.6141, -10.2484), "X": (0.842591, 0.536388, 0.048260), "Y": (-0.216164, 0.254762, 0.942533), "Z": (0.493268, -0.804602, 0.330608)},
    {"id": "I014", "part": "P05", "O": (5.5974, 57.2547, -10.7267), "X": (0.528592, -0.840833, 0.116576), "Y": (0.796071, 0.538693, 0.275827), "Z": (-0.294723, -0.052997, 0.954112)},
    {"id": "I015", "part": "P05", "O": (10.1199, 58.6938, 88.6938), "X": (-0.846606, -0.532221, 0.0), "Y": (0.532221, -0.846606, 0.0), "Z": (0.0, 0.0, 1.0)},
    {"id": "I016", "part": "P05", "O": (7.9192, 49.0421, 88.6938), "X": (-0.532221, 0.846606, 0.0), "Y": (-0.537783, -0.338079, 0.772329), "Z": (0.653858, 0.411049, 0.635223)},
    {"id": "I017", "part": "P05", "O": (-1.7326, 51.2428, 88.6938), "X": (0.846606, 0.532221, 0.0), "Y": (-0.047301, 0.075241, -0.996043), "Z": (-0.530114, 0.843256, 0.088874)},
    {"id": "I018", "part": "P06", "O": (4.1936, 54.9683, 208.6938), "X": (0.0, 0.0, 1.0), "Y": (-0.934254, -0.356607, 0.0), "Z": (0.356607, -0.934254, 0.0)},
    {"id": "I019", "part": "P06", "O": (21.6706, 42.6429, -128.9516), "X": (0.103109, -0.072716, -0.992009), "Y": (-0.463852, -0.885755, 0.016715), "Z": (-0.879892, 0.458421, -0.125059)},
]


def _basis_rows(x: tuple[float, float, float], y: tuple[float, float, float], z: tuple[float, float, float]) -> list[list[float]]:
    return [[x[0], y[0], z[0]], [x[1], y[1], z[1]], [x[2], y[2], z[2]]]


def _transform_point(inst: dict[str, Any], p: tuple[float, float, float]) -> tuple[float, float, float]:
    o, x, y, z = inst["O"], inst["X"], inst["Y"], inst["Z"]
    return (
        o[0] + x[0] * p[0] + y[0] * p[1] + z[0] * p[2],
        o[1] + x[1] * p[0] + y[1] * p[1] + z[1] * p[2],
        o[2] + x[2] * p[0] + y[2] * p[1] + z[2] * p[2],
    )


def _close_quiet(doc: Any) -> None:
    if doc is None:
        return
    try:
        doc.Close()
    except Exception:  # noqa: BLE001
        pass


def _build_p01_yoke(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "UJ_P01_Yoke"})
    # OP01: U-shape on XZ (CATIA zx: u=Z, v=X), symmetric pad Y in [-17, 17]
    pts = [
        (0.0, -34.0), (0.0, 34.0), (-56.0, 34.0), (-56.0, 19.0),
        (-14.0, 19.0), (-14.0, -19.0), (-56.0, -19.0), (-56.0, -34.0),
    ]
    segs = [{"type": "line", "p1": list(pts[i]), "p2": list(pts[(i + 1) % len(pts)])} for i in range(len(pts))]
    runner.call("catia_create_sketch", {"plane": "zx"})
    runner.call("catia_sketch_profile", {"segments": segs})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 34.0, "symmetric": True})

    # OP02: R17 semicircular arm heads via exact analytical YZ-plane spandrel cuts
    for sgn, direction in [(1.0, "cw"), (-1.0, "ccw")]:
        runner.call("catia_create_sketch", {"plane": "yz"})
        sp = [
            {"type": "line", "p1": [0.0, -56.5], "p2": [sgn * 17.5, -56.5]},
            {"type": "line", "p1": [sgn * 17.5, -56.5], "p2": [sgn * 17.5, -39.0]},
            {"type": "line", "p1": [sgn * 17.5, -39.0], "p2": [sgn * 17.0, -39.0]},
            {"type": "arc", "center": [0.0, -39.0], "radius": 17.0, "p1": [sgn * 17.0, -39.0], "p2": [0.0, -56.0], "direction": direction},
            {"type": "line", "p1": [0.0, -56.0], "p2": [0.0, -56.5]},
        ]
        runner.call("catia_sketch_profile", {"segments": sp})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 100.0, "symmetric": True})

    # OP03: Hub Ø34, Z in [0, 20]
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 17.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 20.0, "direction": "normal"})

    # OP04: R3 fillet on hub top circle (Z=20, r=17)
    top_hub = [
        e["name"]
        for e in runner.call("catia_list_edges", {"coords": True, "include_nls": False, "min_length": 104.0, "max_length": 109.0})["data"]["edges"]
        if abs(e["point_on_edge"][2] - 20.0) < 0.5
    ]
    runner.call("catia_fillet", {"radius": 3.0, "edge_names": top_hub})

    # OP05: R15 fillet on 4 Y-parallel edges (2 convex at ±34,Z=0 + 2 concave at ±19,Z=-14)
    r15_edges = [
        e["name"]
        for e in runner.call("catia_list_edges", {"coords": True, "include_nls": False, "min_length": 33.5, "max_length": 34.5})["data"]["edges"]
        if (abs(abs(e["point_on_edge"][0]) - 34.0) < 0.5 and abs(e["point_on_edge"][2]) < 0.5)
        or (abs(abs(e["point_on_edge"][0]) - 19.0) < 0.5 and abs(e["point_on_edge"][2] + 14.0) < 0.5)
    ]
    runner.call("catia_fillet", {"radius": 15.0, "edge_names": r15_edges})

    # OP06: R3 fillet around both outer loops + slot loops via tangency propagation using locale/rebuild-safe fingerprints
    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False})["data"]["edges"]
    seed_specs = [
        (34.0, 17.0, -15.651),
        (-34.0, -17.0, -15.651),
        (-19.0, 17.0, -29.0),
        (19.0, -17.0, -29.0),
    ]
    seed_fps: list[str] = []
    for tx, ty, tz in seed_specs:
        hit = next(
            (e for e in edges if math.dist(e["point_on_edge"], (tx, ty, tz)) < 2.0 and abs(e["point_on_edge"][1] - ty) < 0.2),
            None,
        )
        if hit and hit.get("fingerprint") and hit["fingerprint"] not in seed_fps:
            seed_fps.append(hit["fingerprint"])
    for fp in seed_fps:
        runner.call(
            "catia_fillet",
            {"radius": 3.0, "edge_names": [fp], "propagation": "tangency", "allow_overcut": True},
            check=False,
        )

    # OP07: Ø19 center bore
    runner.call("catia_create_sketch", {"plane": "xy", "offset": 20.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 9.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 100.0, "symmetric": True})

    # OP08: Ø12 lateral bore along X at (Y=0, Z=-39.5)
    runner.call("catia_create_sketch", {"plane": "yz"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": -39.5, "radius": 6.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 100.0, "symmetric": True})

    # OP09/10: 4x Ø6 radial hub holes at Z=+10 along ±X and ±Y
    runner.call("catia_create_sketch", {"plane": "yz"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 10.0, "radius": 3.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 50.0, "symmetric": True})

    runner.call("catia_create_sketch", {"plane": "zx"})
    runner.call("catia_sketch_circle", {"cx": 10.0, "cy": 0.0, "radius": 3.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 50.0, "symmetric": True})


def run_showcase(
    *,
    report_path: Path | None = None,
    json_path: Path | None = None,
    save_dir: Path | None = None,
    keep_open: bool = False,
    colorize: bool = False,
    screenshot_path: Path | None = None,
    p01_screenshot_path: Path | None = None,
    interference_tol_mm: float = 0.05,
    bom_csv_path: Path | None = None,
) -> int:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    if str(REPO_ROOT / "benchmarks") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "benchmarks"))
    import run_benchmark as rb
    from catia_mcp.server import CATIAMCPServer

    srv = CATIAMCPServer(profile="full")
    runner = rb.CountingRunner(srv)
    docs_before = rb._doc_count(srv)
    work_dir = Path(save_dir).resolve() if save_dir else Path(tempfile.mkdtemp(prefix="catia_uj_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    own_tmp = save_dir is None
    t_start = time.perf_counter()

    builders = {
        "P01": _build_p01_yoke,
        "P02": lambda r: rb._build_p02_cross_block(r, part_number="UJ_P02_CrossBlock"),
        "P03": lambda r: rb._build_p03_shaft(r, part_number="UJ_P03_Shaft"),
        "P04": lambda r: (rb._build_p04_bushing(r), r.call("catia_set_part_number", {"part_number": "UJ_P04_Bushing"})),
        "P05": lambda r: rb._build_p05_pin(r, part_number="UJ_P05_Pin"),
        "P06": lambda r: rb._build_p06_main_shaft(r, part_number="UJ_P06_MainShaft"),
    }

    part_paths: dict[str, str] = {}
    part_metrics: dict[str, dict[str, Any]] = {}
    asm_doc = None
    try:
        # 1. Build & verify all 6 unique parts
        for pid in ("P01", "P02", "P03", "P04", "P05", "P06"):
            builders[pid](runner)
            doc = srv.connection.active_document
            out_file = work_dir / f"{pid}.CATPart"
            runner.call("catia_save_document", {"file_path": str(out_file), "overwrite": True})
            iner = runner.call("catia_get_inertia", {})["data"]
            gt = PART_GROUND_TRUTH[pid]
            dv = (float(iner["volume_mm3"]) - gt["volume_mm3"]) / gt["volume_mm3"] * 100.0
            da = (float(iner["area_mm2"]) - gt["area_mm2"]) / gt["area_mm2"] * 100.0
            part_metrics[pid] = {
                "volume_mm3": round(float(iner["volume_mm3"]), 3),
                "area_mm2": round(float(iner["area_mm2"]), 3),
                "volume_delta_pct": round(dv, 4),
                "area_delta_pct": round(da, 4),
            }
            print(f"[{pid}] V={iner['volume_mm3']:9.2f} (dV={dv:+.4f}%) | A={iner['area_mm2']:8.2f} (dA={da:+.4f}%)")
            assert abs(dv) <= 0.5 and abs(da) <= 0.5, f"{pid} out of tolerance: dV={dv}%, dA={da}%"
            if pid == "P01" and p01_screenshot_path is not None:
                p01_screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                runner.call("catia_set_view", {"view": "isometric"})
                runner.call("catia_fit_all", {})
                runner.call(
                    "catia_screenshot",
                    {
                        "file_path": str(p01_screenshot_path.resolve()),
                        "width": 1400,
                        "height": 900,
                        "clean": "solid_only",
                        "hide_tree": True,
                    },
                )
            part_paths[pid] = str(out_file.resolve())
            _close_quiet(doc)

        # 2. Create assembly & insert all 19 instances
        runner.call("catia_new_product", {})
        asm_doc = srv.connection.active_document
        counts = {"P01": 2, "P02": 1, "P03": 4, "P04": 2, "P05": 8, "P06": 2}
        inserted: dict[str, list[str]] = {}
        for pid, cnt in counts.items():
            res = runner.call("catia_add_component", {"file_path": part_paths[pid], "count": cnt})["data"]
            if "instances" in res and isinstance(res["instances"], list):
                names = [str(x["name"] if isinstance(x, dict) else x) for x in res["instances"]]
            else:
                names = [str(res["component"])]
            inserted[pid] = names

        # 3. Apply all 19 verbatim §8 transforms
        used_idx = {pid: 0 for pid in counts}
        placements: list[dict[str, Any]] = []
        for inst in INSTANCES:
            pid = inst["part"]
            comp_name = inserted[pid][used_idx[pid]]
            used_idx[pid] += 1
            placements.append({
                "component_name": comp_name,
                "rotation_rows": _basis_rows(inst["X"], inst["Y"], inst["Z"]),
                "translation": list(inst["O"]),
            })
        runner.call("catia_set_component_transform", {"placements": placements, "verify": True})

        # 4. Aggregate inertia & COG closure check
        asm_iner = runner.call("catia_get_inertia", {})["data"]
        tot = asm_iner.get("totals", asm_iner)
        tot_v = float(tot.get("volume_mm3", asm_iner.get("volume_mm3")))
        tot_a = float(tot.get("area_mm2", asm_iner.get("area_mm2")))
        cog_raw = tot.get("center_of_gravity_mm", asm_iner.get("center_of_gravity_mm"))
        if isinstance(cog_raw, dict):
            cog = (float(cog_raw["x"]), float(cog_raw["y"]), float(cog_raw["z"]))
        else:
            cog = (float(cog_raw[0]), float(cog_raw[1]), float(cog_raw[2]))
        exp_cog = ASSEMBLY_GROUND_TRUTH["cog_mm"]
        cog_dist = math.dist(cog, exp_cog)
        asm_dv = (tot_v - ASSEMBLY_GROUND_TRUTH["total_volume_mm3"]) / ASSEMBLY_GROUND_TRUTH["total_volume_mm3"] * 100.0
        asm_da = (tot_a - ASSEMBLY_GROUND_TRUTH["total_area_mm2"]) / ASSEMBLY_GROUND_TRUTH["total_area_mm2"] * 100.0

        if colorize:
            runner.call("catia_colorize_assembly", {"per_instance": False})
        if screenshot_path is not None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            runner.call("catia_set_view", {"view": "isometric"})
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

        # 5. Run two-stage narrow-phase audit & save report
        out_report = Path(report_path).resolve() if report_path else work_dir / "universal_joint_audit.md"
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

        summary = {
            "elapsed_s": round(time.perf_counter() - t_start, 2),
            "audit_elapsed_s": round(audit_s, 2),
            "parts": part_metrics,
            "assembly": {
                "instance_count": totals["instance_count"],
                "unique_parts": totals["unique_parts"],
                "total_volume_mm3": round(tot_v, 2),
                "volume_delta_pct": round(asm_dv, 4),
                "total_area_mm2": round(tot_a, 2),
                "area_delta_pct": round(asm_da, 4),
                "cog_mm": [round(c, 4) for c in cog],
                "expected_cog_mm": list(exp_cog),
                "cog_distance_mm": round(cog_dist, 4),
                "verdict": audit["verdict"],
                "clearance_summary": cs,
                "report_file": str(out_report),
            },
        }
        print(
            f"\n[ASM 19-inst] V={tot_v:.2f} (dV={asm_dv:+.4f}%) | A={tot_a:.2f} (dA={asm_da:+.4f}%) | "
            f"COG={cog} (err={cog_dist:.4f} mm) | verdict={audit['verdict']} | audit={audit_s:.2f}s"
        )
        print(f"Report saved: {out_report}")
        if json_path:
            Path(json_path).parent.mkdir(parents=True, exist_ok=True)
            Path(json_path).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        assert totals["instance_count"] == 19
        assert totals["unique_parts"] == 6
        assert abs(asm_dv) <= 0.5
        assert abs(asm_da) <= 0.5
        assert cog_dist <= 0.5
        return 0
    finally:
        if not keep_open:
            _close_quiet(asm_doc)
            rb._close_by_prefix(srv, ("P01", "P02", "P03", "P04", "P05", "P06", "UJ_", "Product"))
            if own_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
            docs_after = rb._doc_count(srv)
            print(f"docs: {docs_before} -> {docs_after}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Full 6-part, 19-instance Cross Joint (十字接头万向节) showcase")
    parser.add_argument("--info", action="store_true", help="Print example metadata (offline)")
    parser.add_argument("--report", type=Path, default=None, help="Output Markdown audit report path")
    parser.add_argument("--json", type=Path, default=None, help="Output JSON summary path")
    parser.add_argument("--save-dir", type=Path, default=None, help="Directory to retain built CATParts")
    parser.add_argument("--keep-open", action="store_true", help="Keep created documents open")
    parser.add_argument("--colorize", action="store_true", help="Colorize assembly parts before screenshot")
    parser.add_argument("--screenshot", type=Path, default=None, help="Save assembly isometric .jpg screenshot")
    parser.add_argument("--p01-screenshot", type=Path, default=None, help="Save P01 fork yoke isometric .jpg screenshot")
    parser.add_argument("--interference-tol", type=float, default=0.05, help="Penetration tolerance (mm) for NOMINAL_FIT")
    parser.add_argument("--bom-csv", type=Path, default=None, help="Output BOM CSV path")
    args = parser.parse_args(argv)
    if args.info:
        print(
            "05_universal_joint_full_assembly.py: 6 parts (P01-P06), 19 instances (I001-I019), "
            "7.248 deg working angle, SW GT V=279162.0 mm3, COG=(6.798, 53.155, 39.394) mm."
        )
        return 0
    return run_showcase(
        report_path=args.report,
        json_path=args.json,
        save_dir=args.save_dir,
        keep_open=args.keep_open,
        colorize=args.colorize,
        screenshot_path=args.screenshot,
        p01_screenshot_path=args.p01_screenshot,
        interference_tol_mm=args.interference_tol,
        bom_csv_path=args.bom_csv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
