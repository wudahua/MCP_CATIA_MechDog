"""Full 5-part, 13-instance Five-Flower Mechanism (5花开合机构) end-to-end showcase.

Rebuilds all 5 native CATIA V5 parts (``P01``–``P05``, including 3-arc blade
sector profiles, 5× circular-pattern pins & chamfers, sector notch, 5× slotted
ring connector, and stadium drive links) from
``5花开合机构_跨软件三维建模自然语言说明 v1.2.txt``, assembles all **13 instances**
(``I001``–``I013``) with verbatim §8 row-major active matrices ``A/T``
(including the ``-0.1° - n×72°`` blade array and ``Rz(φ)·Rx(180°)`` flipped
drive links), verifies SolidWorks total volume ``1,520.573 mm³`` and assembly
COG ``(-0.0092, -0.1021, 0.4132) mm``, runs upgraded two-stage narrow-phase
audit (with ``NOMINAL_FIT`` penetration grading), and optionally captures a
colorized isometric screenshot.

Usage:
    python examples/06_five_flower_mechanism_assembly.py --info
    python examples/06_five_flower_mechanism_assembly.py --colorize \
        --screenshot docs/images/five_flower_13inst_iso.jpg \
        --report out/ff_audit.md --json out/ff_summary.json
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

# SolidWorks ground truth from 5花开合机构_跨软件三维建模自然语言说明 v1.2.txt §5 / 附录 D
PART_GROUND_TRUTH: dict[str, dict[str, float]] = {
    "P01": {"volume_mm3": 35.251798, "area_mm2": 101.238172},
    "P02": {"volume_mm3": 79.521564, "area_mm2": 253.290908},
    "P03": {"volume_mm3": 884.695991, "area_mm2": 1908.43895},
    "P04": {"volume_mm3": 310.360153, "area_mm2": 859.972827},
    "P05": {"volume_mm3": 13.947272, "area_mm2": 67.122472},
}

ASSEMBLY_GROUND_TRUTH = {
    "instance_count": 13,
    "unique_parts": 5,
    "total_volume_mm3": 1520.57306,
    "cog_mm": (-0.009226, -0.102136, 0.413156),
}

# Verbatim §8 active row-major transforms (P_root = A · P_local + T, mm)
INSTANCES: list[dict[str, Any]] = [
    {"id": "I001", "part": "P02", "A": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], "T": [0.0, 0.0, 0.0]},
    {"id": "I002", "part": "P01", "A": [[0.999998477, 0.001745328, 0.0], [-0.001745328, 0.999998477, 0.0], [0.0, 0.0, 1.0]], "T": [-0.00891, -0.003851, 1.0]},
    {"id": "I003", "part": "P01", "A": [[0.307356618, 0.951594404, 0.0], [-0.951594404, 0.307356618, 0.0], [0.0, 0.0, 1.0]], "T": [-0.006415, 0.007284, 1.0]},
    {"id": "I004", "part": "P01", "A": [[-0.81004164, 0.586372357, 0.0], [-0.586372357, -0.81004164, 0.0], [0.0, 0.0, 1.0]], "T": [0.004945, 0.008352, 1.0]},
    {"id": "I005", "part": "P01", "A": [[-0.807989884, -0.589196357, 0.0], [0.589196357, -0.807989884, 0.0], [0.0, 0.0, 1.0]], "T": [0.009471, -0.002122, 1.0]},
    {"id": "I006", "part": "P01", "A": [[0.31067643, -0.950515732, 0.0], [0.950515732, 0.31067643, 0.0], [0.0, 0.0, 1.0]], "T": [0.00090967, -0.009663, 1.0]},
    {"id": "I007", "part": "P03", "A": [[-1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, -1.0]], "T": [0.0, 0.0, 0.0]},
    {"id": "I008", "part": "P04", "A": [[0.930921252, 0.365219964, 0.0], [-0.365219964, 0.930921252, 0.0], [0.0, 0.0, 1.0]], "T": [0.0, 0.0, 0.0]},
    {"id": "I009", "part": "P05", "A": [[0.844308593, 0.535857257, 0.0], [0.535857257, -0.844308593, 0.0], [0.0, 0.0, -1.0]], "T": [-0.746883, -8.368671, 3.0]},
    {"id": "I010", "part": "P05", "A": [[-0.248724833, 0.968574188, 0.0], [0.968574188, 0.248724833, 0.0], [0.0, 0.0, -1.0]], "T": [7.72828, -3.29639, 3.0]},
    {"id": "I011", "part": "P05", "A": [[-0.998028993, 0.062754511, 0.0], [0.062754511, 0.998028993, 0.0], [0.0, 0.0, -1.0]], "T": [5.523223, 6.33139, 3.0]},
    {"id": "I012", "part": "P05", "A": [[-0.368091007, -0.929789767, 0.0], [-0.929789767, 0.368091007, 0.0], [0.0, 0.0, -1.0]], "T": [-4.31474, 7.209404, 3.0]},
    {"id": "I013", "part": "P05", "A": [[0.77053624, -0.63739619, 0.0], [-0.63739619, -0.77053624, 0.0], [0.0, 0.0, -1.0]], "T": [-8.189879, -1.875733, 3.0]},
]


def _close_quiet(doc: Any) -> None:
    if doc is None:
        return
    try:
        doc.Close()
    except Exception:  # noqa: BLE001
        pass


def _build_p01_blade(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "FF_P01_Blade"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [6.041887, 3.014889], "p1": [0.0, 0.0], "p2": [1.147772, 7.666965], "direction": "cw"},
                {"type": "arc", "center": [0.0, 0.0], "p1": [1.147772, 7.666965], "p2": [-6.936955, 3.461024], "direction": "ccw"},
                {"type": "arc", "center": [-1.0, 6.678], "p1": [-6.936955, 3.461024], "p2": [0.0, 0.0], "direction": "ccw"},
            ],
            "allow_reversed_arcs": True,
        },
    )
    runner.call("catia_sketch_circle", {"cx": -1.0, "cy": 6.678, "radius": 0.5})
    runner.call("catia_sketch_circle", {"cx": -5.784, "cy": 3.484, "radius": 0.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.0, "direction": "normal"})

    # Tip trim cut at Z=1
    runner.call("catia_create_sketch", {"plane": "xy", "offset": 1.0})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [-1.0, 6.678], "p1": [0.051736, 6.131137], "p2": [-0.469867, 7.738267], "direction": "ccw"},
                {"type": "arc", "center": [0.0, 0.0], "p1": [-0.469867, 7.738267], "p2": [1.147962, 7.667083], "direction": "cw"},
                {"type": "arc", "center": [6.041827, 3.01509], "p1": [1.147962, 7.667083], "p2": [0.051736, 6.131137], "direction": "ccw"},
            ],
            "allow_reversed_arcs": True,
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 1.0, "direction": "reverse"})

    # Exact R1 fillets on the two specified vertical edges
    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False, "min_length": 0.9, "max_length": 1.1})["data"]["edges"]
    targets = [(-6.936955, 3.461024), (-0.469867, 7.738267)]
    picked = [
        min(edges, key=lambda e: math.hypot(e["point_on_edge"][0] - tx, e["point_on_edge"][1] - ty))["name"]
        for tx, ty in targets
    ]
    runner.call("catia_fillet", {"radius": 1.0, "edge_names": picked})


def _build_p03_center_disc(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "FF_P03_CenterDisc"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 15.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.0, "direction": "normal"})

    # Ø30/Ø28 ring Z[-2, 0]
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 15.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 14.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 2.0, "direction": "reverse"})

    # 5x Ø1 pins Z[-2.5, 0] + 0.2x45° tip chamfers
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_circle", {"cx": -1.272, "cy": -12.938, "radius": 0.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 2.5, "direction": "reverse"})
    runner.call("catia_circ_pattern", {"axis": "z", "center": [0.0, 0.0, 0.0], "count": 5, "angular_spacing": 72.0})
    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False, "min_length": 3.0, "max_length": 3.3})["data"]["edges"]
    tip_edges = [e["name"] for e in edges if abs(e["point_on_edge"][2] + 2.5) < 0.2]
    runner.call("catia_chamfer", {"length": 0.2, "angle": 45.0, "edge_names": tip_edges})

    # Center bore Ø2.73
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 1.365})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 10.0, "symmetric": True})

    # Sector notch Z[0, 1]
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [0.0, 0.0], "p1": [0.912017, -13.970262], "p2": [8.236069, -11.321094], "direction": "ccw"},
                {"type": "line", "p1": [8.236069, -11.321094], "p2": [8.736914, -12.19288]},
                {"type": "arc", "center": [0.0, 0.0], "p1": [8.736914, -12.19288], "p2": [1.084979, -14.960709], "direction": "cw"},
                {"type": "line", "p1": [1.084979, -14.960709], "p2": [0.912017, -13.970262]},
            ],
            "allow_reversed_arcs": True,
            "tolerance": 0.05,
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 1.0, "direction": "normal"})


def _build_p04_connector(runner: Any) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": "FF_P04_Connector"})
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 14.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 12.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 2.0, "direction": "normal"})

    # 5x ring boss Ø3/Ø1 at (0, -11.292), Z[1, 2]
    runner.call("catia_create_sketch", {"plane": "xy", "offset": 1.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": -11.292, "radius": 1.5})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": -11.292, "radius": 0.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.0, "direction": "normal"})
    runner.call("catia_circ_pattern", {"axis": "z", "center": [0.0, 0.0, 0.0], "count": 5, "angular_spacing": 72.0})

    # 5x curved slot pattern Z[0, 2]
    runner.call("catia_create_sketch", {"plane": "xy", "offset": 2.0})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [-9.43, -8.949], "p1": [-9.067249, -8.604237], "p2": [-9.79325, -9.293237], "direction": "ccw"},
                {"type": "arc", "center": [0.0, 0.0], "p1": [-9.79325, -9.293237], "p2": [-5.812399, -12.18554], "direction": "ccw"},
                {"type": "arc", "center": [-5.596831, -11.733898], "p1": [-5.812399, -12.18554], "p2": [-5.381264, -11.282257], "direction": "ccw"},
                {"type": "arc", "center": [0.0, 0.0], "p1": [-5.381264, -11.282257], "p2": [-9.067249, -8.604237], "direction": "cw"},
            ],
            "allow_reversed_arcs": True,
            "tolerance": 0.02,
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 2.0, "direction": "reverse"})
    runner.call("catia_circ_pattern", {"axis": "z", "center": [0.0, 0.0, 0.0], "count": 5, "angular_spacing": 72.0})

    # Tongue with two holes Z[0, 1]
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [3.473, -19.696], "p1": [1.996086, -19.956985], "p2": [4.950086, -19.435985], "direction": "ccw"},
                {"type": "line", "p1": [4.950086, -19.435985], "p2": [3.894108, -13.44711]},
                {"type": "arc", "center": [0.0, 0.0], "p1": [3.894108, -13.44711], "p2": [0.940086, -13.967985], "direction": "cw"},
                {"type": "line", "p1": [0.940086, -13.967985], "p2": [1.996086, -19.956985]},
            ],
            "allow_reversed_arcs": True,
            "tolerance": 0.05,
        },
    )
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [3.473, -19.696], "p1": [2.797, -19.815], "p2": [4.149, -19.577001], "direction": "ccw"},
                {"type": "line", "p1": [4.149, -19.577001], "p2": [3.573, -16.309001]},
                {"type": "arc", "center": [2.89643, -16.428101], "p1": [3.573, -16.309001], "p2": [2.22, -16.548], "direction": "ccw"},
                {"type": "line", "p1": [2.22, -16.548], "p2": [2.797, -19.815]},
            ],
            "allow_reversed_arcs": True,
            "tolerance": 0.05,
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.0, "direction": "normal"})


def run_showcase(
    *,
    report_path: Path | None = None,
    json_path: Path | None = None,
    save_dir: Path | None = None,
    keep_open: bool = False,
    colorize: bool = False,
    screenshot_path: Path | None = None,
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
    work_dir = Path(save_dir).resolve() if save_dir else Path(tempfile.mkdtemp(prefix="catia_5f_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    own_tmp = save_dir is None
    t_start = time.perf_counter()

    builders = {
        "P01": _build_p01_blade,
        "P02": lambda r: (rb._build_5flower_p02(r), r.call("catia_set_part_number", {"part_number": "FF_P02_BaseDisc"})),
        "P03": _build_p03_center_disc,
        "P04": _build_p04_connector,
        "P05": lambda r: (rb._build_5flower_p05(r), r.call("catia_set_part_number", {"part_number": "FF_P05_DriveLink"})),
    }

    part_paths: dict[str, str] = {}
    part_metrics: dict[str, dict[str, Any]] = {}
    asm_doc = None
    try:
        for pid in ("P01", "P02", "P03", "P04", "P05"):
            builders[pid](runner)
            doc = srv.connection.active_document
            out_file = work_dir / f"FF_{pid}.CATPart"
            runner.call("catia_save_document", {"file_path": str(out_file), "overwrite": True})
            iner = runner.call("catia_get_inertia", {})["data"]
            gt = PART_GROUND_TRUTH[pid]
            dv = (float(iner["volume_mm3"]) - gt["volume_mm3"]) / gt["volume_mm3"] * 100.0
            da = (float(iner["area_mm2"]) - gt["area_mm2"]) / gt["area_mm2"] * 100.0
            part_metrics[pid] = {
                "volume_mm3": round(float(iner["volume_mm3"]), 4),
                "area_mm2": round(float(iner["area_mm2"]), 4),
                "volume_delta_pct": round(dv, 4),
                "area_delta_pct": round(da, 4),
            }
            print(f"[{pid}] V={iner['volume_mm3']:8.4f} (dV={dv:+.4f}%) | A={iner['area_mm2']:9.4f} (dA={da:+.4f}%)")
            assert abs(dv) <= 0.5 and abs(da) <= 0.5, f"{pid} out of tolerance: dV={dv}%, dA={da}%"
            part_paths[pid] = str(out_file.resolve())
            _close_quiet(doc)

        runner.call("catia_new_product", {})
        asm_doc = srv.connection.active_document
        counts = {"P02": 1, "P01": 5, "P03": 1, "P04": 1, "P05": 5}
        inserted: dict[str, list[str]] = {}
        for pid, cnt in counts.items():
            res = runner.call("catia_add_component", {"file_path": part_paths[pid], "count": cnt})["data"]
            if "instances" in res and isinstance(res["instances"], list):
                names = [str(x["name"] if isinstance(x, dict) else x) for x in res["instances"]]
            else:
                names = [str(res["component"])]
            inserted[pid] = names

        used_idx = {pid: 0 for pid in counts}
        placements = []
        for inst in INSTANCES:
            pid = inst["part"]
            comp_name = inserted[pid][used_idx[pid]]
            used_idx[pid] += 1
            placements.append({
                "component_name": comp_name,
                "rotation_rows": inst["A"],
                "translation": inst["T"],
            })
        runner.call("catia_set_component_transform", {"placements": placements, "verify": True})

        asm_iner = runner.call("catia_get_inertia", {})["data"]
        tot = asm_iner.get("totals", asm_iner)
        tot_v = float(tot.get("volume_mm3", asm_iner.get("volume_mm3")))
        cog_raw = tot.get("center_of_gravity_mm", asm_iner.get("center_of_gravity_mm"))
        cog = (
            (float(cog_raw["x"]), float(cog_raw["y"]), float(cog_raw["z"]))
            if isinstance(cog_raw, dict)
            else (float(cog_raw[0]), float(cog_raw[1]), float(cog_raw[2]))
        )
        exp_cog = ASSEMBLY_GROUND_TRUTH["cog_mm"]
        cog_dist = math.dist(cog, exp_cog)
        asm_dv = (tot_v - ASSEMBLY_GROUND_TRUTH["total_volume_mm3"]) / ASSEMBLY_GROUND_TRUTH["total_volume_mm3"] * 100.0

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

        out_report = Path(report_path).resolve() if report_path else work_dir / "five_flower_audit.md"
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
                "total_volume_mm3": round(tot_v, 4),
                "volume_delta_pct": round(asm_dv, 4),
                "cog_mm": [round(c, 5) for c in cog],
                "expected_cog_mm": list(exp_cog),
                "cog_distance_mm": round(cog_dist, 5),
                "verdict": audit["verdict"],
                "clearance_summary": cs,
                "report_file": str(out_report),
            },
        }
        print(
            f"\n[ASM 13-inst] V={tot_v:.4f} (dV={asm_dv:+.4f}%) | COG={cog} "
            f"(err={cog_dist:.5f} mm) | verdict={audit['verdict']} | audit={audit_s:.2f}s"
        )
        print(f"Report saved: {out_report}")
        if json_path:
            Path(json_path).parent.mkdir(parents=True, exist_ok=True)
            Path(json_path).write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        assert totals["instance_count"] == 13
        assert totals["unique_parts"] == 5
        assert abs(asm_dv) <= 0.5
        assert cog_dist <= 0.25
        return 0
    finally:
        if not keep_open:
            _close_quiet(asm_doc)
            rb._close_by_prefix(srv, ("FF_", "P0", "Product"))
            if own_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
            print(f"docs: {docs_before} -> {rb._doc_count(srv)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Full 5-part, 13-instance Five-Flower Mechanism showcase")
    parser.add_argument("--info", action="store_true", help="Print example metadata (offline)")
    parser.add_argument("--report", type=Path, default=None, help="Output Markdown audit report path")
    parser.add_argument("--json", type=Path, default=None, help="Output JSON summary path")
    parser.add_argument("--save-dir", type=Path, default=None, help="Directory to retain built CATParts")
    parser.add_argument("--keep-open", action="store_true", help="Keep created documents open")
    parser.add_argument("--colorize", action="store_true", help="Colorize assembly parts before screenshot")
    parser.add_argument("--screenshot", type=Path, default=None, help="Save assembly isometric .jpg screenshot")
    parser.add_argument("--interference-tol", type=float, default=0.05, help="Penetration tolerance (mm) for NOMINAL_FIT")
    parser.add_argument("--bom-csv", type=Path, default=None, help="Output BOM CSV path")
    args = parser.parse_args(argv)
    if args.info:
        print(
            "06_five_flower_mechanism_assembly.py: 5 parts (P01-P05), 13 instances (I001-I013), "
            "SW GT V=1520.573 mm3, COG=(-0.0092, -0.1021, 0.4132) mm."
        )
        return 0
    return run_showcase(
        report_path=args.report,
        json_path=args.json,
        save_dir=args.save_dir,
        keep_open=args.keep_open,
        colorize=args.colorize,
        screenshot_path=args.screenshot,
        interference_tol_mm=args.interference_tol,
        bom_csv_path=args.bom_csv,
    )


if __name__ == "__main__":
    raise SystemExit(main())
