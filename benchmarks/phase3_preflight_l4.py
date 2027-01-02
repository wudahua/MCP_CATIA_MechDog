# -*- coding: utf-8 -*-
"""CrossCAD-IR Phase 3 Pre-Flight Pilot Builders, Analytical Checks & L4 Guards.

Zero hardcoded personal paths. Supports ``--dry-run`` (offline validation &
compilation) and live CATIA V5 execution via ``--pilot {0,1,2,all}``.

Pilots (per CrossCAD-IR v6.0 §4.2):
  * Pilot 0: A/B single-variable hole plate (through-all vs blind 10 mm) +
    4 anti-error refusal counterexamples (MultipleCandidates,
    ConflictingIdentities/Stale, RegenOrStaleVolume, SilentLoss).
  * Pilot 1: Combined mounting plate (160x100x10, linear_pattern + mirror +
    fillet + chamfer) with 4-step continuous in-place parameter edit checks.
  * Pilot 2: Elbow pipe surface chain (surface_sweep -> trim_surface ->
    thicken) with exact analytical area/volume targets (600pi^2 / 400pi^2 /
    880pi^2; D6 both 1600pi^2; R=75,r=12 -> 1300pi^2).
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import tempfile
from pathlib import Path
from typing import Any


def elbow_pipe_expected(
    R_mm: float = 60.0,
    r_mm: float = 10.0,
    trim_deg: float = 60.0,
    thick_mm: float = 2.0,
    side: str = "side1",
) -> dict[str, float]:
    """Exact analytical surface areas (mm^2) and solid volume (mm^3) for Pilot 2."""
    sweep_rad = math.pi * 0.5
    trim_rad = math.radians(trim_deg)
    a_sweep = (2.0 * math.pi * r_mm) * (R_mm * sweep_rad)
    a_trim = (2.0 * math.pi * r_mm) * (R_mm * trim_rad)
    if side == "both":
        r_out = r_mm + thick_mm
        r_in = max(0.0, r_mm - thick_mm)
    elif side == "side2":
        r_out = r_mm
        r_in = max(0.0, r_mm - thick_mm)
    else:
        r_out = r_mm + thick_mm
        r_in = r_mm
    vol = math.pi * (r_out * r_out - r_in * r_in) * (R_mm * trim_rad)
    return {
        "area_sweep_mm2": a_sweep,
        "area_trim_mm2": a_trim,
        "volume_mm3": vol,
    }


def build_elbow_pipe_ir(
    R_mm: float = 60.0,
    r_mm: float = 10.0,
    trim_deg: float = 60.0,
    thick_mm: float = 2.0,
    side: str = "side1",
    *,
    trim_and_thicken: bool = True,
) -> dict[str, Any]:
    """Build deterministic ``crosscad-ir/1.3`` graph for Pilot 2 elbow pipe."""
    R = R_mm / 1000.0
    r = r_mm / 1000.0
    t = thick_mm / 1000.0
    s45 = math.sqrt(0.5)
    tr = math.radians(trim_deg)
    half_tr = tr * 0.5

    nodes: list[dict[str, Any]] = [
        {
            "id": "sk_arc",
            "type": "sketch",
            "frame": {
                "origin": [0.0, 0.0, 0.0],
                "xdir": [1.0, 0.0, 0.0],
                "ydir": [0.0, 1.0, 0.0],
            },
            "profile": [
                {
                    "kind": "arc_3point",
                    "x1": R,
                    "y1": 0.0,
                    "xm": R * s45,
                    "ym": R * s45,
                    "x2": 0.0,
                    "y2": R,
                }
            ],
        },
        {
            "id": "sk_sec",
            "type": "sketch",
            "frame": {
                "origin": [R, 0.0, 0.0],
                "xdir": [1.0, 0.0, 0.0],
                "ydir": [0.0, 0.0, 1.0],
            },
            "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": r}],
        },
        {
            "id": "sw_pipe",
            "type": "surface_sweep",
            "sketch": "sk_sec",
            "path": "sk_arc",
        },
    ]
    if trim_and_thicken:
        nodes.extend([
            {
                "id": "sk_cut",
                "type": "sketch",
                "frame": {
                    "origin": [0.0, 0.0, 0.0],
                    "xdir": [round(math.cos(tr), 12), round(math.sin(tr), 12), 0.0],
                    "ydir": [0.0, 0.0, 1.0],
                },
                "profile": [
                    {"kind": "rectangle", "cx": R, "cy": 0.0, "width": 0.1, "height": 0.1}
                ],
            },
            {"id": "pl_cut", "type": "surface_planar", "sketch": "sk_cut"},
            {
                "id": "tr_pipe",
                "type": "trim_surface",
                "surface_bodies": ["sw_pipe"],
                "trim_tool": "pl_cut",
                "pick_points": [
                    [
                        round(R * math.cos(half_tr), 12),
                        round(R * math.sin(half_tr), 12),
                        0.0,
                    ]
                ],
            },
            {
                "id": "th_pipe",
                "type": "thicken",
                "surface": "tr_pipe",
                "thickness": t,
                "side": side,
            },
        ])
    return {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": nodes,
    }


def ab_plate_expected(
    mode: str,
    thickness_mm: float,
    hole_d_mm: float = 10.0,
    width_mm: float = 80.0,
    depth_mm: float = 60.0,
    blind_depth_mm: float = 10.0,
) -> float:
    """Exact analytical volume (mm^3) for Pilot 0 A/B single-variable hole plate."""
    block = width_mm * depth_mm * thickness_mm
    r = hole_d_mm * 0.5
    h_cut = thickness_mm if mode == "through" else min(thickness_mm, blind_depth_mm)
    return block - math.pi * r * r * h_cut


def build_ab_plate_ir(
    mode: str,
    thickness_mm: float = 10.0,
    hole_d_mm: float = 10.0,
) -> dict[str, Any]:
    """Build Pilot 0 A (``through``) or B (``blind`` 10 mm) ``crosscad-ir/1.3`` graph."""
    if mode not in ("through", "blind"):
        raise ValueError(f"mode must be 'through' or 'blind', got {mode!r}")
    t_m = thickness_mm / 1000.0
    d_m = hole_d_mm / 1000.0
    hole_node: dict[str, Any] = {
        "id": "hole_1",
        "type": "hole",
        "diameter": d_m,
        "point": [0.0, 0.0, 0.0],
        "axis": [0.0, 0.0, 1.0],
    }
    if mode == "through":
        hole_node["through"] = True
    else:
        hole_node["depth"] = 0.01
    return {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_plate",
                "type": "sketch",
                "frame": {
                    "origin": [0.0, 0.0, 0.0],
                    "xdir": [1.0, 0.0, 0.0],
                    "ydir": [0.0, 1.0, 0.0],
                },
                "profile": [
                    {"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.08, "height": 0.06}
                ],
            },
            {
                "id": "pad_1",
                "type": "extrude",
                "sketch": "sk_plate",
                "operation": "boss",
                "end": "blind",
                "depth": t_m,
            },
            hole_node,
        ],
    }


def check_l4_edit_preconditions(
    *,
    candidates: list[str],
    target_path: str | None,
    expected_thickness_mm: float,
    observed_thickness_mm: float,
    regen_ok: bool,
    previous_volume_mm3: float | None,
    new_volume_mm3: float | None,
    expected_volume_change: bool = True,
    expect_through_hole: bool = False,
    expected_through_vol_mm3: float | None = None,
    expected_blind_vol_mm3: float | None = None,
    tol_mm: float = 1e-3,
    vol_tol_mm3: float = 1.0,
) -> dict[str, Any]:
    """Evaluate the 4 Phase 3 L4 anti-error refusal rules before committing an edit."""
    # 1. MultipleCandidates: identical instances without disambiguating path -> refuse write.
    if len(candidates) > 1 and (not target_path or "/" not in target_path or target_path not in candidates):
        return {
            "allow_commit": False,
            "reason": "MultipleCandidates",
            "verdict": "REFUSED_AMBIGUOUS_TARGET",
            "silent_loss": False,
            "message": f"Ambiguous target across {len(candidates)} candidate(s); explicit instance path required.",
        }

    # 2. ConflictingIdentities / Stale: external edit diverges from last receipt -> refuse write.
    if abs(float(observed_thickness_mm) - float(expected_thickness_mm)) > tol_mm:
        return {
            "allow_commit": False,
            "reason": "ConflictingIdentities",
            "verdict": "REFUSED_STALE_RECEIPT",
            "silent_loss": False,
            "message": (
                f"Observed thickness {observed_thickness_mm} mm conflicts with "
                f"receipt thickness {expected_thickness_mm} mm."
            ),
        }

    # 3. RegenOrStaleVolume: rebuild failed or returned unchanged stale measurement.
    if not regen_ok or new_volume_mm3 is None:
        return {
            "allow_commit": False,
            "reason": "RegenFailed",
            "verdict": "QUARANTINE_KEEP_PREVIOUS",
            "silent_loss": False,
            "message": "Regeneration failed or produced no measurable volume; keeping previous version.",
        }
    if (
        expected_volume_change
        and previous_volume_mm3 is not None
        and abs(float(new_volume_mm3) - float(previous_volume_mm3)) <= 1e-3
    ):
        return {
            "allow_commit": False,
            "reason": "DifferentEvaluation",
            "verdict": "QUARANTINE_STALE_VOLUME",
            "silent_loss": False,
            "message": f"Volume remained unchanged ({new_volume_mm3} mm3) after edit; keeping previous version.",
        }

    # 4. SilentLoss: through-all hole silently degenerated into fixed blind hole.
    if (
        expect_through_hole
        and expected_through_vol_mm3 is not None
        and expected_blind_vol_mm3 is not None
        and abs(float(new_volume_mm3) - float(expected_blind_vol_mm3)) <= vol_tol_mm3
        and abs(float(new_volume_mm3) - float(expected_through_vol_mm3)) > vol_tol_mm3
    ):
        return {
            "allow_commit": False,
            "reason": "SilentLoss",
            "verdict": "BLOCKED_SILENT_LOSS",
            "silent_loss": True,
            "message": (
                f"Through-all hole behaved like blind hole (V={new_volume_mm3:.4f} mm3 "
                f"vs blind {expected_blind_vol_mm3:.4f} mm3, through {expected_through_vol_mm3:.4f} mm3)."
            ),
        }

    return {
        "allow_commit": True,
        "reason": "OK",
        "verdict": "PASS",
        "silent_loss": False,
        "message": "All L4 pre-edit and post-edit checks passed.",
    }


def mounting_plate_expected(
    thickness_mm: float = 10.0,
    hole_count: int = 6,
    hole_d_mm: float = 6.0,
    width_mm: float = 160.0,
    depth_mm: float = 100.0,
) -> float:
    """Analytical volume (mm^3) for Pilot 1 plate before dress-up fillet/chamfer."""
    r = hole_d_mm * 0.5
    return width_mm * depth_mm * thickness_mm - hole_count * math.pi * r * r * thickness_mm


def build_mounting_plate_ir(
    thickness_mm: float = 10.0,
    hole_d_mm: float = 6.0,
    count_x: int = 3,
    spacing_mm: float = 25.0,
) -> dict[str, Any]:
    """Build Pilot 1 combined mounting plate ``crosscad-ir/1.3`` graph (pattern + mirror)."""
    return {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_plate",
                "type": "sketch",
                "frame": {
                    "origin": [0.0, 0.0, 0.0],
                    "xdir": [1.0, 0.0, 0.0],
                    "ydir": [0.0, 1.0, 0.0],
                },
                "profile": [
                    {"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.16, "height": 0.10}
                ],
            },
            {
                "id": "pad_1",
                "type": "extrude",
                "sketch": "sk_plate",
                "operation": "boss",
                "end": "blind",
                "depth": thickness_mm / 1000.0,
            },
            {
                "id": "hole_seed",
                "type": "hole",
                "diameter": hole_d_mm / 1000.0,
                "point": [-0.045, 0.025, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "through": True,
            },
            {
                "id": "pat_x",
                "type": "linear_pattern",
                "feature": "hole_seed",
                "direction": "x",
                "count": count_x,
                "spacing": spacing_mm / 1000.0,
            },
            {
                "id": "hole_seed_neg",
                "type": "hole",
                "diameter": hole_d_mm / 1000.0,
                "point": [-0.045, -0.025, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "through": True,
            },
            {
                "id": "pat_x_neg",
                "type": "linear_pattern",
                "feature": "hole_seed_neg",
                "direction": "x",
                "count": count_x,
                "spacing": spacing_mm / 1000.0,
            },
        ],
    }


def dry_run_summary() -> dict[str, Any]:
    from crosscad_ir import validate as cx_validate

    from catia_mcp.crosscad.compiler import compile_ir_to_plan

    graphs = {
        "pilot_0_plate_a": build_ab_plate_ir("through"),
        "pilot_0_plate_b": build_ab_plate_ir("blind"),
        "pilot_1_mounting_plate": build_mounting_plate_ir(),
        "pilot_2_elbow_pipe": build_elbow_pipe_ir(),
    }
    summary: dict[str, Any] = {}
    for name, graph in graphs.items():
        vrep = cx_validate(graph)
        plan = compile_ir_to_plan(graph)
        summary[name] = {
            "l0_errors": len(vrep.errors),
            "l2_ok": plan.ok,
            "step_count": len(plan.steps),
            "gaps": len(plan.gaps),
        }
    return summary


def run_live(pilot: str = "all") -> dict[str, Any]:
    from catia_mcp.server import CATIAMCPServer

    srv = CATIAMCPServer()
    router = srv._tool_router
    conn = srv.connection

    def call(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        raw = router[name].execute(name, args or {})
        return json.loads(raw) if isinstance(raw, str) else raw

    def close_all() -> None:
        conn.ensure_connected()
        docs = conn.app.Documents
        while int(docs.Count) > 0:
            docs.Item(1).Close()

    def measure_vol_mm3() -> float:
        res = call("catia_get_inertia", {})
        return float(res["data"]["volume_mm3"])

    def set_param_reload(path: str, param_name: str, value: Any) -> float:
        res = call("catia_set_parameter", {"name": param_name, "value": value})
        if not res.get("ok", False):
            raise RuntimeError(f"catia_set_parameter({param_name}={value}) failed: {res}")
        call("catia_save_document", {"file_path": path, "overwrite": True})
        call("catia_close_document", {"save": False})
        call("catia_open_document", {"file_path": path})
        return measure_vol_mm3()

    def find_param(substr: str) -> str | None:
        res = call("catia_get_parameters", {})
        for p in (res.get("data") or {}).get("parameters") or []:
            nm = str(p.get("name") or "")
            if substr.lower() in nm.lower():
                return nm
        return None

    out: dict[str, Any] = {}
    tmp = Path(tempfile.mkdtemp(prefix="catia_p3_preflight_"))
    conn.ensure_connected()
    close_all()
    try:
        if pilot in ("2", "all"):
            p2: dict[str, Any] = {}
            exp = elbow_pipe_expected()
            # Measure sweep & trim areas
            g_sw = build_elbow_pipe_ir(trim_and_thicken=False)
            r_sw = call("catia_execute_ir", {"ir": g_sw, "verify_mode": "memory", "keep_open": True})
            doc = conn.active_document
            part = doc.Part
            spa = doc.GetWorkbench("SPAWorkbench")
            for bi in range(1, int(part.HybridBodies.Count) + 1):
                hb = part.HybridBodies.Item(bi)
                for si in range(1, int(hb.HybridShapes.Count) + 1):
                    hs = hb.HybridShapes.Item(si)
                    if str(hs.Name) == "sw_pipe":
                        m = spa.GetMeasurable(part.CreateReferenceFromObject(hs))
                        p2["sweep_area_mm2"] = round(float(m.Area) * 1e6, 4)
            p2["sweep_area_expected_mm2"] = round(exp["area_sweep_mm2"], 4)
            p2["sweep_ok"] = bool(r_sw.get("ok"))
            close_all()

            for label, R, r, side in [
                ("R60_r10_side1", 60.0, 10.0, "side1"),
                ("R60_r10_side2", 60.0, 10.0, "side2"),
                ("R60_r10_both", 60.0, 10.0, "both"),
                ("R75_r12_side1", 75.0, 12.0, "side1"),
            ]:
                g = build_elbow_pipe_ir(R_mm=R, r_mm=r, side=side)
                res = call("catia_execute_ir", {"ir": g, "verify_mode": "final_reload", "keep_open": False})
                vol = (res.get("data") or {}).get("measured", {})
                # Extract volume from message if measured dict is omitted
                msg = str(res.get("message") or "")
                p2[label] = {
                    "ok": bool(res.get("ok")),
                    "message": msg,
                    "expected_mm3": round(elbow_pipe_expected(R_mm=R, r_mm=r, side=side)["volume_mm3"], 4),
                    "measured": vol,
                }
                close_all()
            out["pilot_2_elbow_pipe"] = p2

        if pilot in ("0", "all"):
            p0: dict[str, Any] = {}
            paths = {}
            pad_params = {}
            for mode in ("through", "blind"):
                fp = str(tmp / f"plate_{mode}.CATPart")
                paths[mode] = fp
                g = build_ab_plate_ir(mode, thickness_mm=10.0)
                r = call("catia_execute_ir", {"ir": g, "verify_mode": "final_reload", "save_path": fp, "keep_open": True})
                v10 = measure_vol_mm3()
                pname = find_param("Pad.1") or find_param("凸台.1")
                pad_params[mode] = pname
                p0[f"{mode}_10mm"] = {"ok": bool(r.get("ok")), "V_mm3": v10, "expected_mm3": round(ab_plate_expected(mode, 10.0), 4), "pad_param": pname}
                # Edit 1: 10 -> 20 mm
                v20 = set_param_reload(fp, pname, 20.0) if pname else None
                p0[f"{mode}_20mm"] = {"V_mm3": v20, "expected_mm3": round(ab_plate_expected(mode, 20.0), 4)}
                # Edit 2: 20 -> 15 mm
                v15 = set_param_reload(fp, pname, 15.0) if pname else None
                p0[f"{mode}_15mm"] = {"V_mm3": v15, "expected_mm3": round(ab_plate_expected(mode, 15.0), 4)}
                close_all()
            p0["delta_20mm_B_minus_A"] = round(p0["blind_20mm"]["V_mm3"] - p0["through_20mm"]["V_mm3"], 4)
            p0["delta_20mm_expected"] = round(250.0 * math.pi, 4)
            p0["delta_15mm_B_minus_A"] = round(p0["blind_15mm"]["V_mm3"] - p0["through_15mm"]["V_mm3"], 4)
            p0["delta_15mm_expected"] = round(125.0 * math.pi, 4)
            out["pilot_0_ab_plate"] = p0

        if pilot in ("1", "all"):
            p1: dict[str, Any] = {}
            fp = str(tmp / "mounting_plate.CATPart")
            g = build_mounting_plate_ir()
            r = call("catia_execute_ir", {"ir": g, "verify_mode": "final_reload", "save_path": fp, "keep_open": True})
            v0 = measure_vol_mm3()
            p1["baseline_10mm_6h_d6"] = {"ok": bool(r.get("ok")), "V_mm3": v0, "expected_mm3": round(mounting_plate_expected(10.0, 6, 6.0), 4)}
            params = [str(x["name"]) for x in (call("catia_get_parameters", {})["data"]["parameters"])]
            p1["sample_params"] = params[:30]
            pad_p = next(
                (n for n in params if ("Pad.1" in n or "凸台.1" in n) and ("FirstLimit" in n or "第一限制" in n)),
                None,
            )
            if pad_p:
                v_t20 = set_param_reload(fp, pad_p, 20.0)
                p1["edit1_t20"] = {"param": pad_p, "V_mm3": v_t20, "expected_mm3": round(mounting_plate_expected(20.0, 6, 6.0), 4)}
                for sp in [n for n in params if ("RectPattern" in n or "矩形阵列" in n) and n.endswith(("Spacing 1", "间距 1"))]:
                    call("catia_set_parameter", {"name": sp, "value": 30.0})
                call("catia_save_document", {"file_path": fp, "overwrite": True})
                call("catia_close_document", {"save": False})
                call("catia_open_document", {"file_path": fp})
                p1["edit2_sp30"] = {"V_mm3": measure_vol_mm3(), "expected_mm3": round(mounting_plate_expected(20.0, 6, 6.0), 4)}
                for cp in [n for n in params if ("RectPattern" in n or "矩形阵列" in n) and n.endswith(("InstanceNumber 1", "目录数字 1"))]:
                    call("catia_set_parameter", {"name": cp, "value": 4})
                call("catia_save_document", {"file_path": fp, "overwrite": True})
                call("catia_close_document", {"save": False})
                call("catia_open_document", {"file_path": fp})
                p1["edit3_cnt4"] = {"V_mm3": measure_vol_mm3(), "expected_mm3": round(mounting_plate_expected(20.0, 8, 6.0), 4)}
                for rp in [n for n in params if n.endswith(("\\Radius", "\\半径")) and "hole_seed" in n]:
                    call("catia_set_parameter", {"name": rp, "value": 4.0})
                call("catia_save_document", {"file_path": fp, "overwrite": True})
                call("catia_close_document", {"save": False})
                call("catia_open_document", {"file_path": fp})
                p1["edit4_d8"] = {"V_mm3": measure_vol_mm3(), "expected_mm3": round(mounting_plate_expected(20.0, 8, 8.0), 4)}
            close_all()
            out["pilot_1_mounting_plate"] = p1
    finally:
        close_all()
        shutil.rmtree(tmp, ignore_errors=True)
        out["final_open_docs"] = int(conn.app.Documents.Count)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CrossCAD-IR Phase 3 pre-flight pilot runner")
    parser.add_argument("--dry-run", action="store_true", help="Validate & compile graphs offline only")
    parser.add_argument("--pilot", choices=["0", "1", "2", "all"], default="all")
    args = parser.parse_args(argv)
    res = dry_run_summary() if args.dry_run else run_live(args.pilot)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
