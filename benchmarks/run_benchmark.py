"""Unified CATIA AI Modeling Benchmark Suite runner, grader, and comparator.

Usage:
    python benchmarks/run_benchmark.py --list
    python benchmarks/run_benchmark.py --mode live --profile full --label v0.6.1-ref-full \
        --save-parts-dir "$env:TEMP/catia_bench_parts" \
        --json out/bench_full.json --md out/bench_full.md
    python benchmarks/run_benchmark.py --mode grade --submissions agent_run.json \
        --json out/agent_graded.json --md out/agent_graded.md
    python benchmarks/run_benchmark.py --compare out/a.json out/b.json --md out/leaderboard.md
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
TASKS_DIR = BENCH_DIR / "tasks"
REPO_ROOT = BENCH_DIR.parent
ALL_PROFILES = ("core", "solid", "surface", "assembly", "full")


def _ensure_repo_on_path() -> None:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))


def load_tasks(task_filter: set[str] | None = None) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for path in sorted(TASKS_DIR.glob("T*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if task_filter and data["id"] not in task_filter:
            continue
        tasks.append(data)
    tasks.sort(key=lambda item: item["id"])
    return tasks


def analyze_profiles(tasks: list[dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    _ensure_repo_on_path()
    from catia_mcp.server import CATIAMCPServer

    task_list = tasks if tasks is not None else load_tasks()
    info: dict[str, dict[str, Any]] = {}
    for profile in ALL_PROFILES:
        srv = CATIAMCPServer(profile=profile)
        registered = set(srv._tool_router.keys())
        schema_kb = len(json.dumps(srv._schemas, ensure_ascii=False).encode("utf-8")) / 1024.0
        task_support: dict[str, dict[str, Any]] = {}
        for task in task_list:
            req = list(task.get("required_tools", []))
            missing_e2e = [t for t in req if t not in registered]
            asm_only = list(task.get("assembly_only_tools", []))
            missing_asm = [t for t in asm_only if t not in registered] if asm_only else missing_e2e
            task_support[task["id"]] = {
                "supported_e2e": len(missing_e2e) == 0,
                "supported_with_prebuilt": bool(asm_only) and len(missing_asm) == 0,
                "missing_tools": missing_e2e,
                "missing_assembly_tools": missing_asm,
            }
        info[profile] = {
            "tool_count": len(registered),
            "schema_kb": round(schema_kb, 1),
            "tasks": task_support,
        }
    return info


def _unwrap(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    sc = getattr(raw, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    content = getattr(raw, "content", None)
    if isinstance(content, list) and content:
        text = getattr(content[0], "text", None)
        if isinstance(text, str):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {
                    "ok": not bool(getattr(raw, "isError", False)),
                    "message": text,
                    "data": {},
                }
    raise RuntimeError(f"Unexpected tool response: {raw!r}")


def _close_quiet(doc: Any) -> None:
    if doc is None:
        return
    try:
        doc.Close()
    except Exception:  # noqa: BLE001
        pass


def _close_by_prefix(srv: Any, prefixes: tuple[str, ...]) -> None:
    try:
        docs = srv.connection.documents
        for idx in range(int(docs.Count), 0, -1):
            doc_i = docs.Item(idx)
            nm = str(getattr(doc_i, "Name", ""))
            if any(nm.startswith(p) for p in prefixes):
                _close_quiet(doc_i)
    except Exception:  # noqa: BLE001
        pass


def _doc_count(srv: Any) -> int:
    return int(srv.connection.documents.Count)


def _norm_basis_rows(
    x_axis: tuple[float, float, float],
    y_axis: tuple[float, float, float],
    z_axis: tuple[float, float, float],
) -> list[list[float]]:
    """Convert local basis vectors (columns of R) into row-major rotation_rows."""
    return [
        [x_axis[0], y_axis[0], z_axis[0]],
        [x_axis[1], y_axis[1], z_axis[1]],
        [x_axis[2], y_axis[2], z_axis[2]],
    ]


class CountingRunner:
    """Thin wrapper over CATIAMCPServer._execute_tool counting every tool call."""

    def __init__(self, srv: Any) -> None:
        self.srv = srv
        self.total_calls = 0
        self.counts: dict[str, int] = {}

    def reset_counts(self) -> None:
        self.total_calls = 0
        self.counts = {}

    def call(self, tool_name: str, args: dict[str, Any] | None = None, *, check: bool = True) -> dict[str, Any]:
        self.total_calls += 1
        self.counts[tool_name] = self.counts.get(tool_name, 0) + 1
        res = _unwrap(self.srv._execute_tool(tool_name, args or {}))
        if check and res.get("ok") is not True:
            raise RuntimeError(
                f"Tool {tool_name} failed: code={res.get('code')} message={res.get('message')}"
            )
        return res


def _measure_single_part(runner: CountingRunner) -> dict[str, Any]:
    inertia = runner.call("catia_get_inertia", {})["data"]
    faces_res = runner.call("catia_list_faces", {"geometry": False})["data"]
    edges_res = runner.call("catia_list_edges", {"include_nls": False})["data"]
    bbox_res = runner.call("catia_get_bounding_box", {})["data"]
    vol = inertia.get("volume_mm3")
    if vol is None:
        vol = inertia.get("volume")
    area = inertia.get("area_mm2")
    if area is None:
        area = inertia.get("surface_area_mm2")
    cog = inertia.get("center_of_gravity_mm") or inertia.get("center_of_gravity") or inertia.get("cog_mm")
    if isinstance(cog, dict):
        cog = [cog.get("x", 0.0), cog.get("y", 0.0), cog.get("z", 0.0)]
    faces_count = faces_res.get("count")
    if faces_count is None:
        faces_count = len(faces_res.get("faces", []))
    edges_count = edges_res.get("count")
    if edges_count is None:
        edges_count = len(edges_res.get("edges", []))
    return {
        "volume_mm3": float(vol) if vol is not None else None,
        "area_mm2": float(area) if area is not None else None,
        "cog_mm": [float(c) for c in cog] if isinstance(cog, (list, tuple)) and len(cog) == 3 else None,
        "faces": int(faces_count),
        "edges": int(edges_count),
        "bbox": bbox_res,
    }


def _find_edge_names(
    runner: CountingRunner,
    *,
    min_length: float | None = None,
    max_length: float | None = None,
    predicate: Any = None,
) -> list[str]:
    args: dict[str, Any] = {"coords": True, "include_nls": False}
    if min_length is not None:
        args["min_length"] = min_length
    if max_length is not None:
        args["max_length"] = max_length
    data = runner.call("catia_list_edges", args)["data"]
    edges = data.get("edges", [])
    out: list[str] = []
    for e in edges:
        if predicate is None or predicate(e):
            out.append(e["name"])
    return out


# ---------------------------------------------------------------------------
# Reference part builders (reused across single-part tasks and L4 assemblies)
# ---------------------------------------------------------------------------

def _build_p05_pin(runner: CountingRunner, *, part_number: str = "BenchP05Pin") -> None:
    runner.call("catia_new_part", {"defer_save": True})
    if part_number and "catia_set_part_number" in runner.srv._tool_router:
        runner.call("catia_set_part_number", {"part_number": part_number})
    # Ø6 rod: X in [-10, 0] -> sketch on YZ plane, extrude along -X by 10
    runner.call("catia_create_sketch", {"plane": "yz"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 3.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 10.0, "direction": "reverse"})
    # Ø12 head: X in [-12, -10] -> sketch on YZ plane offset -10, extrude along -X by 2
    runner.call("catia_create_sketch", {"plane": "yz", "offset": -10.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 6.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 2.0, "direction": "reverse"})


def _build_p04_bushing(runner: CountingRunner) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    # ZX plane (normal is +Y or -Y); symmetric 15 -> Y in [-15, 15]
    runner.call("catia_create_sketch", {"plane": "zx"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 15.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 10.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 30.0, "symmetric": True})
    # Two outer circular edges: r=15 -> circumference = 94.248 mm
    edge_names = _find_edge_names(runner, min_length=90.0, max_length=98.0)
    if len(edge_names) != 2:
        raise RuntimeError(f"Expected 2 outer circular edges on P04, found {len(edge_names)}: {edge_names}")
    runner.call("catia_fillet", {"radius": 1.0, "edge_names": edge_names})


def _build_p03_shaft(runner: CountingRunner, *, part_number: str = "BenchP03Shaft") -> None:
    runner.call("catia_new_part", {"defer_save": True})
    if part_number and "catia_set_part_number" in runner.srv._tool_router:
        runner.call("catia_set_part_number", {"part_number": part_number})
    # Ø12: X in [-33, 0]
    runner.call("catia_create_sketch", {"plane": "yz"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 6.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 33.0, "direction": "reverse"})
    # Ø14: X in [-40, -33]
    runner.call("catia_create_sketch", {"plane": "yz", "offset": -33.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 7.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 7.0, "direction": "reverse"})
    # Fillet R1 ONLY on the X=0 end Ø12 edge (circumference 37.699 mm)
    edge_names = _find_edge_names(
        runner,
        min_length=35.0,
        max_length=40.0,
        predicate=lambda e: isinstance(e.get("point_on_edge"), list) and abs(e["point_on_edge"][0] - 0.0) < 0.5,
    )
    if len(edge_names) != 1:
        raise RuntimeError(f"Expected 1 edge at X=0 on P03, found {len(edge_names)}: {edge_names}")
    runner.call("catia_fillet", {"radius": 1.0, "edge_names": edge_names})


def _build_5flower_p02(runner: CountingRunner) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    # Disc Ø15.5, Z in [0, 1]
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 7.75})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.0, "direction": "normal"})
    # Single pin Ø1 at (-0.997, 6.676), Z in [1, 2]
    runner.call("catia_create_sketch", {"plane": "xy", "offset": 1.0})
    runner.call("catia_sketch_circle", {"cx": -0.997, "cy": 6.676, "radius": 0.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.0, "direction": "normal"})
    # Circular pattern 5 instances around Z axis
    runner.call("catia_circ_pattern", {"axis": "z", "center": [0.0, 0.0, 0.0], "count": 5, "angular_spacing": 72.0})
    # Center bore Ø12 through all
    runner.call("catia_create_sketch", {"plane": "xy", "offset": 1.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 6.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 2.0, "through_all": True, "direction": "reverse"})


def _build_5flower_p05(runner: CountingRunner) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    # Outer stadium 10x2 (centers at ±4, r=1), Z in [0, 1]
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [4.0, 0.0], "radius": 1.0, "p1": [4.0, -1.0], "p2": [4.0, 1.0], "direction": "ccw"},
                {"type": "line", "p1": [4.0, 1.0], "p2": [-4.0, 1.0]},
                {"type": "arc", "center": [-4.0, 0.0], "radius": 1.0, "p1": [-4.0, 1.0], "p2": [-4.0, -1.0], "direction": "ccw"},
                {"type": "line", "p1": [-4.0, -1.0], "p2": [4.0, -1.0]},
            ]
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.0, "direction": "normal"})
    # Two Ø1 pins at (±4, 0), Z in [1, 2]
    runner.call("catia_create_sketch", {"plane": "xy", "offset": 1.0})
    runner.call("catia_sketch_circle", {"cx": -4.0, "cy": 0.0, "radius": 0.5})
    runner.call("catia_sketch_circle", {"cx": 4.0, "cy": 0.0, "radius": 0.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.0, "direction": "normal"})
    # Inner stadium slot (centers at ±2.568, r=0.562), Z from 1 down through 0
    runner.call("catia_create_sketch", {"plane": "xy", "offset": 1.0})
    runner.call(
        "catia_sketch_profile",
        {
            "segments": [
                {"type": "arc", "center": [2.568, 0.0], "radius": 0.562, "p1": [2.568, -0.562], "p2": [2.568, 0.562], "direction": "ccw"},
                {"type": "line", "p1": [2.568, 0.562], "p2": [-2.568, 0.562]},
                {"type": "arc", "center": [-2.568, 0.0], "radius": 0.562, "p1": [-2.568, 0.562], "p2": [-2.568, -0.562], "direction": "ccw"},
                {"type": "line", "p1": [-2.568, -0.562], "p2": [2.568, -0.562]},
            ]
        },
    )
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 1.5, "through_all": True, "direction": "reverse"})


def _build_nail_file_p05(runner: CountingRunner) -> None:
    runner.call("catia_new_part", {"defer_save": True})
    # Non-coplanar stack avoids CATIA coplanar-union seam on R1.2 outer flange fillets:
    # Core Ø7, Y in [-1.3, 1.3] -> total height 2.6
    runner.call("catia_create_sketch", {"plane": "zx"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 3.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 2.6, "symmetric": True})
    # Upper flange Ø8, Y in [1.3, 2.5]
    runner.call("catia_create_sketch", {"plane": "zx", "offset": 1.3})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 4.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.2, "direction": "normal"})
    # Lower flange Ø8, Y in [-2.5, -1.3]
    runner.call("catia_create_sketch", {"plane": "zx", "offset": -1.3})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 4.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 1.2, "direction": "reverse"})
    # Outer end circular edges at Y=±2.5, r=4.0 (circumference 25.133 mm)
    edge_names = _find_edge_names(
        runner,
        min_length=24.0,
        max_length=26.5,
        predicate=lambda e: isinstance(e.get("point_on_edge"), list) and abs(abs(e["point_on_edge"][1]) - 2.5) < 0.2,
    )
    if len(edge_names) != 2:
        raise RuntimeError(f"Expected 2 outer flange edges at Y=±2.5, found {len(edge_names)}: {edge_names}")
    runner.call("catia_fillet", {"radius": 1.2, "edge_names": edge_names})
    # Cut Ø6.1 through bore last so flanges cannot seal the hole
    runner.call("catia_create_sketch", {"plane": "zx"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 3.05})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 8.0, "symmetric": True})


def _build_p02_cross_block(runner: CountingRunner, *, part_number: str = "BenchP02CrossBlock") -> None:
    runner.call("catia_new_part", {"defer_save": True})
    if part_number and "catia_set_part_number" in runner.srv._tool_router:
        runner.call("catia_set_part_number", {"part_number": part_number})
    # Block X[-12.7, 12.7] x Z[-9.341, 9.341] on ZX plane, symmetric Y[-7.5, 7.5]
    # Note: on CATIA ZX plane, sketch u = Z, v = X. Rectangle is symmetric around (0,0) either way!
    runner.call("catia_create_sketch", {"plane": "zx"})
    runner.call("catia_sketch_rectangle", {"x1": -9.341, "y1": -12.7, "x2": 9.341, "y2": 12.7})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 15.0, "symmetric": True})
    # 4 Y-parallel corner edges: length = 15.0 mm
    edge_names = _find_edge_names(runner, min_length=14.8, max_length=15.2)
    if len(edge_names) != 4:
        raise RuntimeError(f"Expected 4 corner edges on P02, found {len(edge_names)}: {edge_names}")
    runner.call("catia_chamfer", {"length": 5.0, "angle": 45.0, "edge_names": edge_names})
    # Three orthogonal Ø12 through bores (symmetric total depth 40 mm so no blind-hole trap!)
    for pl in ("zx", "xy", "yz"):
        runner.call("catia_create_sketch", {"plane": pl})
        runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 6.0})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pocket", {"depth": 40.0, "symmetric": True})


def _build_p06_main_shaft(runner: CountingRunner, *, part_number: str = "BenchP06MainShaft") -> None:
    runner.call("catia_new_part", {"defer_save": True})
    if part_number and "catia_set_part_number" in runner.srv._tool_router:
        runner.call("catia_set_part_number", {"part_number": part_number})
    # Ø20: X in [-100, 0]
    runner.call("catia_create_sketch", {"plane": "yz"})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 10.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 100.0, "direction": "reverse"})
    # Ø25: X in [-110, -100]
    runner.call("catia_create_sketch", {"plane": "yz", "offset": -100.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 12.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 10.0, "direction": "reverse"})
    # Ø19: X in [-130, -110]
    runner.call("catia_create_sketch", {"plane": "yz", "offset": -110.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 9.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 20.0, "direction": "reverse"})
    # Annular groove: X in [-123, -117], outer r=9.5, inner r=6.5 (via XY plane groove around X axis)
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_rectangle", {"x1": -123.0, "y1": 6.5, "x2": -117.0, "y2": 10.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_groove", {"angle": 360.0, "axis": "horizontal"})
    # Flat axial slot: X in [-20, 0], Y in [7, 13], Z in [-3, 3] (total depth 6.0 mm)
    runner.call("catia_create_sketch", {"plane": "xy"})
    runner.call("catia_sketch_rectangle", {"x1": -20.0, "y1": 7.0, "x2": 0.0, "y2": 13.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 6.0, "symmetric": True})


# ---------------------------------------------------------------------------
# Task runners
# ---------------------------------------------------------------------------

def _run_t01(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    _build_p05_pin(runner)
    if ctx.get("save_parts_dir"):
        runner.call(
            "catia_save_document",
            {"file_path": str(Path(ctx["save_parts_dir"]) / "P05_Pin.CATPart"), "overwrite": True},
        )
    return _measure_single_part(runner)


def _run_t02(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    _build_p04_bushing(runner)
    return _measure_single_part(runner)


def _run_t03(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    _build_p03_shaft(runner)
    if ctx.get("save_parts_dir"):
        runner.call(
            "catia_save_document",
            {"file_path": str(Path(ctx["save_parts_dir"]) / "P03_Shaft.CATPart"), "overwrite": True},
        )
    return _measure_single_part(runner)


def _run_t04(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    _build_5flower_p02(runner)
    return _measure_single_part(runner)


def _run_t05(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    _build_5flower_p05(runner)
    return _measure_single_part(runner)


def _run_t06(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    _build_nail_file_p05(runner)
    return _measure_single_part(runner)


def _run_t07(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    _build_p02_cross_block(runner)
    if ctx.get("save_parts_dir"):
        runner.call(
            "catia_save_document",
            {"file_path": str(Path(ctx["save_parts_dir"]) / "P02_CrossBlock.CATPart"), "overwrite": True},
        )
    return _measure_single_part(runner)


def _run_t08(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    _build_p06_main_shaft(runner)
    if ctx.get("save_parts_dir"):
        runner.call(
            "catia_save_document",
            {"file_path": str(Path(ctx["save_parts_dir"]) / "P06_MainShaft.CATPart"), "overwrite": True},
        )
    measured = _measure_single_part(runner)
    # Stage 2: Resolve X=-130 end face via semantic selector + @alias, thicken +2 mm, export STEP
    runner.call(
        "catia_resolve_face",
        {
            "selector": {"type": "plane", "normal": [-1.0, 0.0, 0.0], "axis": "x", "offset": -130.0},
            "alias": "boss_end",
        },
    )
    runner.call("catia_thickness", {"face_name": "@boss_end", "offset": 2.0})
    mod_inertia = runner.call("catia_get_inertia", {})["data"]
    mod_vol = mod_inertia.get("volume_mm3", mod_inertia.get("volume"))
    stp_path = Path(ctx["tmp_dir"]) / "T08_P06_modified.stp"
    runner.call("catia_export", {"file_path": str(stp_path), "format": "step"})
    stp_size = stp_path.stat().st_size if stp_path.exists() else 0
    measured["stage2_modified"] = {
        "volume_mm3": float(mod_vol) if mod_vol is not None else None,
        "export_exists": stp_path.exists(),
        "export_bytes": stp_size,
    }
    return measured


def _stage_part_file(runner: CountingRunner, ctx: dict[str, Any], filename: str, builder: Any) -> str:
    prebuilt = ctx.get("prebuilt_parts_dir")
    if prebuilt:
        candidate = Path(prebuilt) / filename
        if candidate.exists():
            return str(candidate.resolve())
    save_dir = Path(ctx["tmp_dir"])
    if ctx.get("save_parts_dir"):
        candidate = Path(ctx["save_parts_dir"]) / filename
        if candidate.exists():
            return str(candidate.resolve())
    out_path = save_dir / filename
    builder(runner)
    doc = runner.srv.connection.active_document
    runner.call("catia_save_document", {"file_path": str(out_path), "overwrite": True})
    _close_quiet(doc)
    return str(out_path.resolve())


def _run_t09(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    p06_path = _stage_part_file(runner, ctx, "P06_MainShaft.CATPart", _build_p06_main_shaft)
    p05_path = _stage_part_file(runner, ctx, "P05_Pin.CATPart", _build_p05_pin)

    runner.call("catia_new_product", {})
    asm_doc = runner.srv.connection.active_document
    try:
        runner.call("catia_add_component", {"file_path": p06_path})
        runner.call("catia_add_component", {"file_path": p05_path, "count": 4})
        comps = runner.call("catia_list_components", {})["data"]["components"]
        p06_name = next(c["name"] for c in comps if "P06" in c["name"] or "MainShaft" in c["name"])
        p05_names = [c["name"] for c in comps if "P05" in c["name"] or "Pin" in c["name"]]
        if len(p05_names) != 4:
            raise RuntimeError(f"Expected 4 P05 instances, got {p05_names}")

        # Verbatim §8 transforms from 十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt
        placements = [
            {
                "component_name": p06_name,
                "rotation_rows": _norm_basis_rows(
                    (0.0, 0.0, 1.0),
                    (-0.934254, -0.356607, 0.0),
                    (0.356607, -0.934254, 0.0),
                ),
                "translation": [4.1936, 54.9683, 208.6938],
            },
            {
                "component_name": p05_names[0],
                "rotation_rows": _norm_basis_rows(
                    (0.532221, -0.846606, 0.0),
                    (-0.721114, -0.453330, 0.523916),
                    (-0.443550, -0.278839, -0.851770),
                ),
                "translation": [0.4681, 60.8945, 88.6938],
            },
            {
                "component_name": p05_names[1],
                "rotation_rows": _norm_basis_rows(
                    (-0.846606, -0.532221, 0.0),
                    (0.532221, -0.846606, 0.0),
                    (0.0, 0.0, 1.0),
                ),
                "translation": [10.1199, 58.6938, 88.6938],
            },
            {
                "component_name": p05_names[2],
                "rotation_rows": _norm_basis_rows(
                    (-0.532221, 0.846606, 0.0),
                    (-0.537783, -0.338079, 0.772329),
                    (0.653858, 0.411049, 0.635223),
                ),
                "translation": [7.9192, 49.0421, 88.6938],
            },
            {
                "component_name": p05_names[3],
                "rotation_rows": _norm_basis_rows(
                    (0.846606, 0.532221, 0.0),
                    (-0.047301, 0.075241, -0.996043),
                    (-0.530114, 0.843256, 0.088874),
                ),
                "translation": [-1.7326, 51.2428, 88.6938],
            },
        ]
        runner.call("catia_set_component_transform", {"placements": placements, "verify": True})
        audit = runner.call("catia_assembly_audit", {"verify_overlaps": True})["data"]
        cs = audit.get("clearance_summary", {})
        totals = audit.get("totals", {})
        total_vol = totals.get("total_volume_mm3")
        return {
            "assembly": {
                "instance_count": totals.get("instance_count", len(comps)),
                "unique_parts": totals.get("unique_parts", 0),
                "total_volume_mm3": float(total_vol) if total_vol is not None else None,
                "verdict": audit.get("verdict"),
                "aabb_false_positives_eliminated": int(cs.get("aabb_false_positives_eliminated", 0)),
                "true_interferences": int(cs.get("true_interferences", 0)),
                "mesh_cache": cs.get("mesh_cache", {}),
            }
        }
    finally:
        _close_quiet(asm_doc)


def _run_t10(runner: CountingRunner, ctx: dict[str, Any]) -> dict[str, Any]:
    p02_path = _stage_part_file(runner, ctx, "P02_CrossBlock.CATPart", _build_p02_cross_block)
    p03_path = _stage_part_file(runner, ctx, "P03_Shaft.CATPart", _build_p03_shaft)

    runner.call("catia_new_product", {})
    asm_doc = runner.srv.connection.active_document
    try:
        runner.call("catia_add_component", {"file_path": p02_path})
        runner.call("catia_add_component", {"file_path": p03_path})
        comps = runner.call("catia_list_components", {})["data"]["components"]
        p03_name = next(c["name"] for c in comps if "P03" in c["name"] or "Shaft" in c["name"])

        # Pass 1: align P03 X-axis to P02 +Y bore, offset outward so P03 lies in Y >= 9.5 (CLEAR)
        runner.call(
            "catia_solve_alignment",
            {
                "source_origin": [0.0, 0.0, 0.0],
                "source_axis": [1.0, 0.0, 0.0],
                "target_origin": [0.0, 7.5, 0.0],
                "target_axis": [0.0, 1.0, 0.0],
                "mode": "coaxial",
                "offset_mm": 2.0,
                "flip": True,
                "apply_to_component": p03_name,
            },
        )
        pass1 = runner.call("catia_assembly_audit", {"verify_overlaps": True})["data"]
        p1_cs = pass1.get("clearance_summary", {})

        # Pass 2: move P03 directly into P02's solid wall (populates session STL mesh cache)
        runner.call(
            "catia_set_component_transform",
            {
                "component_name": p03_name,
                "rotation_rows": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
                "translation": [15.0, 0.0, 7.5],
                "verify": True,
            },
        )
        runner.call("catia_assembly_audit", {"verify_overlaps": True})

        # Pass 3: slight rigid reposition inside wall -> hits STL mesh cache & writes MD report
        report_path = Path(ctx["tmp_dir"]) / "T10_audit_report.md"
        runner.call(
            "catia_set_component_transform",
            {
                "component_name": p03_name,
                "rotation_rows": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
                "translation": [14.0, 0.0, 7.5],
                "verify": True,
            },
        )
        pass2 = runner.call(
            "catia_assembly_audit",
            {"verify_overlaps": True, "report_path": str(report_path)},
        )["data"]
        p2_cs = pass2.get("clearance_summary", {})
        report_ok = (
            report_path.exists()
            and report_path.stat().st_size > 100
            and "TRUE_INTERFERENCE" in report_path.read_text(encoding="utf-8")
        )
        return {
            "assembly_two_pass": {
                "pass1_verdict": pass1.get("verdict"),
                "pass1_cache": p1_cs.get("mesh_cache", {}),
                "pass2_verdict": pass2.get("verdict"),
                "pass2_true_interferences": int(p2_cs.get("true_interferences", 0)),
                "pass2_cache_hits": int(p2_cs.get("mesh_cache", {}).get("hits", 0)),
                "report_ok": report_ok,
                "report_bytes": report_path.stat().st_size if report_path.exists() else 0,
            }
        }
    finally:
        _close_quiet(asm_doc)


RUNNERS = {
    "t01_stepped_pin": _run_t01,
    "t02_bushing": _run_t02,
    "t03_stepped_shaft": _run_t03,
    "t04_base_disc_pattern": _run_t04,
    "t05_drive_link_slot": _run_t05,
    "t06_nail_file_ring": _run_t06,
    "t07_cross_block": _run_t07,
    "t08_main_shaft_modify_export": _run_t08,
    "t09_subassembly_poses_audit": _run_t09,
    "t10_assembly_clash_audit": _run_t10,
}


# ---------------------------------------------------------------------------
# Grading & leaderboard comparison
# ---------------------------------------------------------------------------

def _pct_delta(actual: float, expected: float) -> float:
    if expected == 0.0:
        return 0.0 if actual == 0.0 else 100.0
    return (actual - expected) / abs(expected) * 100.0


def grade_task_result(task: dict[str, Any], raw_entry: dict[str, Any]) -> dict[str, Any]:
    gt = task["ground_truth"]
    status = raw_entry.get("status", "OK")
    measured = raw_entry.get("measured") or {}
    checks: dict[str, bool] = {}
    metrics: dict[str, Any] = {}
    reasons: list[str] = []

    if status != "OK":
        return {
            "id": task["id"],
            "title": task["title"],
            "tier": task["tier"],
            "status": status,
            "passed": False,
            "first_pass": False,
            "tool_calls": int(raw_entry.get("tool_calls", 0)),
            "elapsed_s": round(float(raw_entry.get("elapsed_s", 0.0)), 3),
            "checks": checks,
            "metrics": metrics,
            "reasons": [raw_entry.get("error") or status],
            "missing_tools": raw_entry.get("missing_tools", []),
        }

    # Single-part volume / area / COG / face count checks
    if "volume_mm3" in gt:
        actual_v = measured.get("volume_mm3")
        if actual_v is None:
            checks["volume_ok"] = False
            reasons.append("missing volume_mm3")
        else:
            dv_pct = _pct_delta(float(actual_v), float(gt["volume_mm3"]))
            tol = float(gt.get("volume_tolerance_pct", 0.5))
            ok = abs(dv_pct) <= tol
            checks["volume_ok"] = ok
            metrics["volume_mm3"] = round(float(actual_v), 4)
            metrics["volume_delta_pct"] = round(dv_pct, 4)
            if not ok:
                reasons.append(f"volume delta {dv_pct:+.4f}% exceeds ±{tol}%")

    if "area_mm2" in gt:
        actual_a = measured.get("area_mm2")
        if actual_a is None:
            checks["area_ok"] = False
            reasons.append("missing area_mm2")
        else:
            da_pct = _pct_delta(float(actual_a), float(gt["area_mm2"]))
            tol = float(gt.get("area_tolerance_pct", 0.5))
            ok = abs(da_pct) <= tol
            checks["area_ok"] = ok
            metrics["area_mm2"] = round(float(actual_a), 4)
            metrics["area_delta_pct"] = round(da_pct, 4)
            if not ok:
                reasons.append(f"area delta {da_pct:+.4f}% exceeds ±{tol}%")

    if "cog_mm" in gt:
        actual_cog = measured.get("cog_mm")
        if not isinstance(actual_cog, (list, tuple)) or len(actual_cog) != 3:
            checks["cog_ok"] = False
            reasons.append("missing cog_mm")
        else:
            exp_cog = gt["cog_mm"]
            dist = math.sqrt(sum((float(actual_cog[i]) - float(exp_cog[i])) ** 2 for i in range(3)))
            tol = float(gt.get("cog_tolerance_mm", 0.15))
            ok = dist <= tol
            checks["cog_ok"] = ok
            metrics["cog_distance_mm"] = round(dist, 5)
            if not ok:
                reasons.append(f"COG distance {dist:.4f} mm exceeds {tol} mm")

    if "expected_faces" in gt:
        actual_f = measured.get("faces")
        if actual_f is None:
            checks["topology_ok"] = False
            reasons.append("missing faces count")
        else:
            ok = int(actual_f) == int(gt["expected_faces"])
            checks["topology_ok"] = ok
            metrics["faces"] = int(actual_f)
            metrics["expected_faces"] = int(gt["expected_faces"])
            if "edges" in measured and measured["edges"] is not None:
                metrics["edges"] = int(measured["edges"])
            if not ok:
                reasons.append(f"faces={actual_f} != expected={gt['expected_faces']}")

    # T08 stage 2 modification + STEP export check
    if "stage2_modified" in gt:
        s2_gt = gt["stage2_modified"]
        s2 = measured.get("stage2_modified") or {}
        s2_vol = s2.get("volume_mm3")
        if s2_vol is None:
            checks["stage2_ok"] = False
            reasons.append("missing stage2_modified.volume_mm3")
        else:
            dv_pct = _pct_delta(float(s2_vol), float(s2_gt["volume_mm3"]))
            tol = float(s2_gt.get("volume_tolerance_pct", 0.5))
            export_ok = bool(s2.get("export_exists")) and int(s2.get("export_bytes", 0)) >= int(s2_gt.get("export_min_bytes", 500))
            ok = abs(dv_pct) <= tol and export_ok
            checks["stage2_ok"] = ok
            metrics["stage2_volume_delta_pct"] = round(dv_pct, 4)
            metrics["stage2_export_bytes"] = int(s2.get("export_bytes", 0))
            if abs(dv_pct) > tol:
                reasons.append(f"stage2 volume delta {dv_pct:+.4f}% exceeds ±{tol}%")
            if not export_ok:
                reasons.append(f"stage2 STEP export invalid ({s2.get('export_bytes', 0)} bytes)")

    # T09 single-pass assembly audit
    if "assembly" in gt:
        a_gt = gt["assembly"]
        asm = measured.get("assembly") or {}
        inst_ok = int(asm.get("instance_count", -1)) == int(a_gt["instance_count"])
        uniq_ok = int(asm.get("unique_parts", -1)) == int(a_gt["unique_parts"])
        allowed = a_gt.get("allowed_verdicts", [a_gt.get("expected_verdict", "CLEAR")])
        verdict_ok = asm.get("verdict") in allowed
        fp_ok = int(asm.get("aabb_false_positives_eliminated", 0)) >= int(a_gt.get("min_aabb_fp_eliminated", 0))
        ti_ok = int(asm.get("true_interferences", 999)) <= int(a_gt.get("max_true_interferences", 0))
        vol_ok = True
        if asm.get("total_volume_mm3") is not None and "total_volume_mm3" in a_gt:
            dv_pct = _pct_delta(float(asm["total_volume_mm3"]), float(a_gt["total_volume_mm3"]))
            metrics["volume_delta_pct"] = round(dv_pct, 4)
            vol_ok = abs(dv_pct) <= float(a_gt.get("volume_tolerance_pct", 0.5))
        checks["assembly_ok"] = inst_ok and uniq_ok and verdict_ok and fp_ok and ti_ok and vol_ok
        metrics["instance_count"] = asm.get("instance_count")
        metrics["verdict"] = asm.get("verdict")
        metrics["aabb_fp_eliminated"] = asm.get("aabb_false_positives_eliminated")
        if not checks["assembly_ok"]:
            reasons.append(
                f"assembly mismatch: inst={asm.get('instance_count')}, uniq={asm.get('unique_parts')}, "
                f"verdict={asm.get('verdict')}, fp={asm.get('aabb_false_positives_eliminated')}, "
                f"ti={asm.get('true_interferences')}, dV={metrics.get('volume_delta_pct')}"
            )

    # T10 two-pass align + clash + cache audit
    if "assembly_two_pass" in gt:
        tp_gt = gt["assembly_two_pass"]
        tp = measured.get("assembly_two_pass") or {}
        p1_ok = tp.get("pass1_verdict") == tp_gt["pass1_verdict"]
        p2_ok = tp.get("pass2_verdict") == tp_gt["pass2_verdict"]
        ti_ok = int(tp.get("pass2_true_interferences", 0)) >= int(tp_gt["pass2_min_true_interferences"])
        cache_ok = int(tp.get("pass2_cache_hits", 0)) >= int(tp_gt["pass2_min_cache_hits"])
        rep_ok = (not tp_gt.get("report_required")) or bool(tp.get("report_ok"))
        checks["assembly_ok"] = p1_ok and p2_ok and ti_ok and cache_ok and rep_ok
        metrics["pass1_verdict"] = tp.get("pass1_verdict")
        metrics["pass2_verdict"] = tp.get("pass2_verdict")
        metrics["cache_hits"] = int(tp.get("pass2_cache_hits", 0))
        metrics["report_bytes"] = int(tp.get("report_bytes", 0))
        if not checks["assembly_ok"]:
            reasons.append(
                f"two-pass mismatch: p1={tp.get('pass1_verdict')}, p2={tp.get('pass2_verdict')}, "
                f"ti={tp.get('pass2_true_interferences')}, cache_hits={tp.get('pass2_cache_hits')}, "
                f"report_ok={tp.get('report_ok')}"
            )

    passed = bool(checks) and all(checks.values())
    first_pass = passed and bool(raw_entry.get("first_pass", True))
    return {
        "id": task["id"],
        "title": task["title"],
        "tier": task["tier"],
        "status": "PASS" if passed else "FAIL",
        "passed": passed,
        "first_pass": first_pass,
        "tool_calls": int(raw_entry.get("tool_calls", 0)),
        "elapsed_s": round(float(raw_entry.get("elapsed_s", 0.0)), 3),
        "checks": checks,
        "metrics": metrics,
        "reasons": reasons,
    }


def summarize_run(graded_tasks: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(graded_tasks)
    passed = sum(1 for t in graded_tasks if t["passed"])
    first_pass = sum(1 for t in graded_tasks if t["first_pass"])
    skipped = sum(1 for t in graded_tasks if t["status"] == "SKIPPED_PROFILE")
    attempted = total - skipped
    vol_errs = [abs(t["metrics"]["volume_delta_pct"]) for t in graded_tasks if "volume_delta_pct" in t["metrics"]]
    area_errs = [abs(t["metrics"]["area_delta_pct"]) for t in graded_tasks if "area_delta_pct" in t["metrics"]]
    topo_checked = [t for t in graded_tasks if "topology_ok" in t["checks"]]
    topo_exact = sum(1 for t in topo_checked if t["checks"]["topology_ok"])
    active = [t for t in graded_tasks if t["status"] != "SKIPPED_PROFILE"]
    avg_calls = sum(t["tool_calls"] for t in active) / len(active) if active else 0.0
    total_time = sum(t["elapsed_s"] for t in graded_tasks)
    return {
        "total": total,
        "attempted": attempted,
        "skipped_profile": skipped,
        "passed": passed,
        "first_pass_rate_pct": round(first_pass / total * 100.0, 1) if total else 0.0,
        "attempted_pass_rate_pct": round(passed / attempted * 100.0, 1) if attempted else 0.0,
        "mean_volume_error_pct": round(sum(vol_errs) / len(vol_errs), 4) if vol_errs else None,
        "mean_area_error_pct": round(sum(area_errs) / len(area_errs), 4) if area_errs else None,
        "topology_exact_pct": round(topo_exact / len(topo_checked) * 100.0, 1) if topo_checked else None,
        "avg_tool_calls": round(avg_calls, 1),
        "total_elapsed_s": round(total_time, 2),
    }


def render_run_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"# CATIA AI Benchmark 报告 — `{report['label']}`",
        "",
        f"- 时间：`{report['timestamp']}`",
        f"- 模型 / 来源：`{report.get('model', 'reference')}`",
        f"- Profile：`{report['profile']}`（`{report.get('tool_count', '?')}` tools / `{report.get('schema_kb', '?')}` KB schema）",
        f"- 文档数：`{report.get('docs_before', '?')} -> {report.get('docs_after', '?')}`",
        f"- 通过：**{s['passed']} / {s['total']}**（一次通过率 **{s['first_pass_rate_pct']:.1f}%**；可执行子集通过率 **{s['attempted_pass_rate_pct']:.1f}%**）",
        f"- 平均体积误差：`{s['mean_volume_error_pct']}%` ｜ 平均面积误差：`{s['mean_area_error_pct']}%` ｜ 拓扑精确率：`{s['topology_exact_pct']}%`",
        f"- 平均工具调用：`{s['avg_tool_calls']}` 次/题 ｜ 总耗时：`{s['total_elapsed_s']:.2f}s`",
        "",
        "| ID | Tier | 名称 | 状态 | ΔV% | ΔA% | COG 误差(mm) | 面数 | 工具调用 | 耗时(s) | 备注 |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for t in report["tasks"]:
        m = t["metrics"]
        dv = f"{m['volume_delta_pct']:+.4f}%" if "volume_delta_pct" in m else "—"
        da = f"{m['area_delta_pct']:+.4f}%" if "area_delta_pct" in m else "—"
        dc = f"{m['cog_distance_mm']:.4f}" if "cog_distance_mm" in m else "—"
        fc = f"{m['faces']}/{m['expected_faces']}" if "faces" in m else "—"
        note = "; ".join(t["reasons"]) if t["reasons"] else (
            f"p1={m['pass1_verdict']} p2={m['pass2_verdict']} hits={m['cache_hits']}"
            if "pass1_verdict" in m
            else (f"verdict={m['verdict']} fp={m['aabb_fp_eliminated']}" if "aabb_fp_eliminated" in m else "OK")
        )
        lines.append(
            f"| `{t['id']}` | {t['tier']} | {t['title']} | **{t['status']}** | {dv} | {da} | {dc} | {fc} | {t['tool_calls']} | {t['elapsed_s']:.2f} | {note} |"
        )
    return "\n".join(lines) + "\n"


def compare_runs(reports: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    for rep in reports:
        s = rep["summary"]
        rows.append(
            {
                "label": rep.get("label", "run"),
                "model": rep.get("model", "reference"),
                "profile": rep.get("profile", "unknown"),
                "tool_count": rep.get("tool_count"),
                "schema_kb": rep.get("schema_kb"),
                "passed": s["passed"],
                "total": s["total"],
                "attempted": s["attempted"],
                "first_pass_rate_pct": s["first_pass_rate_pct"],
                "attempted_pass_rate_pct": s["attempted_pass_rate_pct"],
                "mean_volume_error_pct": s["mean_volume_error_pct"],
                "mean_area_error_pct": s["mean_area_error_pct"],
                "topology_exact_pct": s["topology_exact_pct"],
                "avg_tool_calls": s["avg_tool_calls"],
                "total_elapsed_s": s["total_elapsed_s"],
            }
        )
    rows.sort(key=lambda r: (r["first_pass_rate_pct"], -(r["schema_kb"] or 0.0)), reverse=True)
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "rows": rows}


def render_leaderboard_markdown(board: dict[str, Any]) -> str:
    lines = [
        "# CATIA AI Benchmark 多模型 / 多 `--profile` 对比排行榜",
        "",
        f"> 生成时间：`{board['generated_at']}`",
        "",
        "| Label | Model | Profile | Tools / Schema | 通过/总计 | 一次通过率 | 可执行子集率 | 平均 ΔV% | 平均 ΔA% | 拓扑精确率 | 平均调用 | 总耗时(s) |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in board["rows"]:
        ts = f"{r['tool_count']} / {r['schema_kb']} KB" if r["tool_count"] is not None else "—"
        dv = f"{r['mean_volume_error_pct']:.4f}%" if r["mean_volume_error_pct"] is not None else "—"
        da = f"{r['mean_area_error_pct']:.4f}%" if r["mean_area_error_pct"] is not None else "—"
        tp = f"{r['topology_exact_pct']:.1f}%" if r["topology_exact_pct"] is not None else "—"
        lines.append(
            f"| `{r['label']}` | `{r['model']}` | `{r['profile']}` | {ts} | {r['passed']}/{r['total']} | "
            f"**{r['first_pass_rate_pct']:.1f}%** | {r['attempted_pass_rate_pct']:.1f}% | {dv} | {da} | {tp} | "
            f"{r['avg_tool_calls']:.1f} | {r['total_elapsed_s']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def _print_list(tasks: list[dict[str, Any]]) -> None:
    prof_info = analyze_profiles(tasks)
    print(f"Loaded {len(tasks)} benchmark tasks from {TASKS_DIR}\n")
    print(f"{'ID':4s} {'Tier':4s} {'Title':32s} {'core':6s} {'solid':6s} {'surf':6s} {'asm':6s} {'full':6s}")
    print("-" * 78)
    for t in tasks:
        marks = []
        for p in ALL_PROFILES:
            st = prof_info[p]["tasks"][t["id"]]
            if st["supported_e2e"]:
                marks.append("E2E")
            elif st["supported_with_prebuilt"]:
                marks.append("PRE")
            else:
                marks.append("-")
        print(f"{t['id']:4s} {t['tier']:4s} {t['title'][:30]:32s} {marks[0]:6s} {marks[1]:6s} {marks[2]:6s} {marks[3]:6s} {marks[4]:6s}")
    print("\nProfile Schema Footprint:")
    for p in ALL_PROFILES:
        info = prof_info[p]
        print(f"  {p:10s}: {info['tool_count']:3d} tools, {info['schema_kb']:6.1f} KB JSON schema")


def run_live(args: argparse.Namespace, tasks: list[dict[str, Any]]) -> dict[str, Any]:
    _ensure_repo_on_path()
    from catia_mcp.server import CATIAMCPServer

    profile = args.profile
    srv = CATIAMCPServer(profile=profile)
    registered = set(srv._tool_router.keys())
    schema_kb = round(len(json.dumps(srv._schemas, ensure_ascii=False).encode("utf-8")) / 1024.0, 1)
    runner = CountingRunner(srv)
    docs_before = _doc_count(srv)
    tmp_dir = tempfile.mkdtemp(prefix="catia_bench_")
    save_parts_dir = Path(args.save_parts_dir).resolve() if args.save_parts_dir else None
    if save_parts_dir:
        save_parts_dir.mkdir(parents=True, exist_ok=True)
    prebuilt_parts_dir = Path(args.prebuilt_parts_dir).resolve() if args.prebuilt_parts_dir else None

    graded: list[dict[str, Any]] = []
    try:
        for task in tasks:
            tid = task["id"]
            asm_only = task.get("assembly_only_tools")
            use_prebuilt = bool(prebuilt_parts_dir and asm_only)
            req_tools = asm_only if use_prebuilt else task.get("required_tools", [])
            missing = [t for t in req_tools if t not in registered]
            if missing:
                graded.append(
                    grade_task_result(
                        task,
                        {"status": "SKIPPED_PROFILE", "missing_tools": missing, "error": f"missing: {', '.join(missing)}"},
                    )
                )
                print(f"[{tid}] SKIPPED_PROFILE (missing {len(missing)} tools)")
                continue

            runner.reset_counts()
            t0 = time.perf_counter()
            raw_entry: dict[str, Any]
            task_tmp = Path(tmp_dir) / tid
            task_tmp.mkdir(parents=True, exist_ok=True)
            ctx = {
                "tmp_dir": str(task_tmp),
                "save_parts_dir": str(save_parts_dir) if save_parts_dir else None,
                "prebuilt_parts_dir": str(prebuilt_parts_dir) if prebuilt_parts_dir else None,
            }
            before_task_docs = _doc_count(srv)
            active_doc = None
            try:
                fn = RUNNERS[task["reference_solution"]["runner"]]
                measured = fn(runner, ctx)
                raw_entry = {
                    "status": "OK",
                    "first_pass": True,
                    "measured": measured,
                    "tool_calls": runner.total_calls,
                    "elapsed_s": time.perf_counter() - t0,
                }
            except Exception as exc:  # noqa: BLE001
                raw_entry = {
                    "status": "FAIL",
                    "first_pass": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "tool_calls": runner.total_calls,
                    "elapsed_s": time.perf_counter() - t0,
                }
            finally:
                # Close any document opened during this task so tasks remain isolated
                try:
                    while _doc_count(srv) > before_task_docs:
                        active_doc = srv.connection.documents.Item(_doc_count(srv))
                        _close_quiet(active_doc)
                except Exception:  # noqa: BLE001
                    _close_by_prefix(srv, ("Bench", "Part", "Product", "P0"))
            g = grade_task_result(task, raw_entry)
            graded.append(g)
            print(
                f"[{tid}] {g['status']:15s} calls={g['tool_calls']:2d} time={g['elapsed_s']:5.2f}s "
                f"{'; '.join(g['reasons']) if g['reasons'] else ''}"
            )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    docs_after = _doc_count(srv)
    report = {
        "label": args.label or f"ref-{profile}",
        "model": args.model or "reference",
        "profile": profile,
        "tool_count": len(registered),
        "schema_kb": schema_kb,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "docs_before": docs_before,
        "docs_after": docs_after,
        "summary": summarize_run(graded),
        "tasks": graded,
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CATIA AI Modeling Benchmark Suite")
    parser.add_argument("--list", action="store_true", help="List tasks and profile coverage matrix (offline)")
    parser.add_argument("--mode", choices=["live", "grade"], help="Run mode")
    parser.add_argument("--profile", choices=list(ALL_PROFILES), default="full", help="MCP server profile")
    parser.add_argument("--tasks", default="", help="Comma-separated task IDs (e.g. T01,T02)")
    parser.add_argument("--label", default="", help="Run label for reports/leaderboard")
    parser.add_argument("--model", default="reference", help="Model identifier for reports/leaderboard")
    parser.add_argument("--save-parts-dir", default="", help="Optional directory to save built CATParts")
    parser.add_argument("--prebuilt-parts-dir", default="", help="Prebuilt CATParts directory for assembly profile")
    parser.add_argument("--submissions", default="", help="Submission JSON file for --mode grade")
    parser.add_argument("--compare", nargs="+", default=[], help="Compare multiple graded JSON reports")
    parser.add_argument("--json", dest="json_out", default="", help="Output JSON report path")
    parser.add_argument("--md", dest="md_out", default="", help="Output Markdown report path")
    args = parser.parse_args(argv)

    task_filter = {t.strip().upper() for t in args.tasks.split(",") if t.strip()} or None
    tasks = load_tasks(task_filter)

    if args.list:
        _print_list(tasks)
        return 0

    if args.compare:
        reports = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.compare]
        board = compare_runs(reports)
        md = render_leaderboard_markdown(board)
        if args.json_out:
            Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json_out).write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.md_out:
            Path(args.md_out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.md_out).write_text(md, encoding="utf-8")
        print(md)
        return 0

    if args.mode == "grade":
        if not args.submissions:
            parser.error("--mode grade requires --submissions <path.json>")
        sub = json.loads(Path(args.submissions).read_text(encoding="utf-8"))
        sub_results = sub.get("results", {})
        graded = [grade_task_result(t, sub_results.get(t["id"], {"status": "MISSING"})) for t in tasks]
        report = {
            "label": args.label or sub.get("label", "submission"),
            "model": args.model if args.model != "reference" else sub.get("model", "unknown"),
            "profile": sub.get("profile", args.profile),
            "tool_count": sub.get("tool_count"),
            "schema_kb": sub.get("schema_kb"),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "summary": summarize_run(graded),
            "tasks": graded,
        }
    elif args.mode == "live":
        report = run_live(args, tasks)
    else:
        parser.print_help()
        return 1

    md = render_run_markdown(report)
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.md_out:
        Path(args.md_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.md_out).write_text(md, encoding="utf-8")
    print("\n" + md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
