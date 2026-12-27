"""Offline regression tests for the CATIA AI Modeling Benchmark Suite."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BENCH_SCRIPT = REPO_ROOT / "benchmarks" / "run_benchmark.py"


def _load_bench():
    spec = importlib.util.spec_from_file_location("catia_bench_runner", BENCH_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_task_catalog_schema_and_tools():
    bench = _load_bench()
    tasks = bench.load_tasks()
    assert len(tasks) == 10
    ids = [t["id"] for t in tasks]
    assert ids == [f"T{i:02d}" for i in range(1, 11)]

    from catia_mcp.server import CATIAMCPServer

    full_tools = set(CATIAMCPServer(profile="full")._tool_router.keys())
    for t in tasks:
        assert t["tier"] in {"L1", "L2", "L3", "L4"}
        assert len(t["prompt_zh"].strip()) >= 30
        assert t["source"]["file"].endswith(".txt")
        assert t["reference_solution"]["runner"] in bench.RUNNERS
        for tool_name in t["required_tools"]:
            assert tool_name in full_tools, f"{t['id']} references unknown tool {tool_name}"
        for tool_name in t.get("assembly_only_tools", []):
            assert tool_name in full_tools, f"{t['id']} references unknown asm tool {tool_name}"


def test_profile_coverage_matrix():
    bench = _load_bench()
    tasks = bench.load_tasks()
    info = bench.analyze_profiles(tasks)

    core_e2e = [tid for tid, st in info["core"]["tasks"].items() if st["supported_e2e"]]
    solid_e2e = [tid for tid, st in info["solid"]["tasks"].items() if st["supported_e2e"]]
    surf_e2e = [tid for tid, st in info["surface"]["tasks"].items() if st["supported_e2e"]]
    asm_pre = [tid for tid, st in info["assembly"]["tasks"].items() if st["supported_with_prebuilt"]]
    full_e2e = [tid for tid, st in info["full"]["tasks"].items() if st["supported_e2e"]]

    assert core_e2e == [f"T{i:02d}" for i in range(1, 8)]
    assert solid_e2e == [f"T{i:02d}" for i in range(1, 9)]
    assert surf_e2e == [f"T{i:02d}" for i in range(1, 9)]
    assert asm_pre == ["T09", "T10"]
    assert full_e2e == [f"T{i:02d}" for i in range(1, 11)]


def test_grade_single_part_pass_and_failures():
    bench = _load_bench()
    t04 = next(t for t in bench.load_tasks() if t["id"] == "T04")

    ok = bench.grade_task_result(
        t04,
        {
            "status": "OK",
            "first_pass": True,
            "tool_calls": 10,
            "elapsed_s": 2.5,
            "measured": {
                "volume_mm3": 79.5216,
                "area_mm2": 253.2909,
                "cog_mm": [0.0, 0.0, 0.5494],
                "faces": 14,
                "edges": 14,
            },
        },
    )
    assert ok["passed"] is True
    assert ok["first_pass"] is True
    assert ok["status"] == "PASS"

    bad_vol = bench.grade_task_result(
        t04,
        {
            "status": "OK",
            "measured": {
                "volume_mm3": 85.0,
                "area_mm2": 253.2909,
                "cog_mm": [0.0, 0.0, 0.5494],
                "faces": 14,
            },
        },
    )
    assert bad_vol["passed"] is False
    assert bad_vol["checks"]["volume_ok"] is False

    bad_cog = bench.grade_task_result(
        t04,
        {
            "status": "OK",
            "measured": {
                "volume_mm3": 79.5216,
                "area_mm2": 253.2909,
                "cog_mm": [0.0, 0.0, 1.0],
                "faces": 14,
            },
        },
    )
    assert bad_cog["passed"] is False
    assert bad_cog["checks"]["cog_ok"] is False

    bad_topo = bench.grade_task_result(
        t04,
        {
            "status": "OK",
            "measured": {
                "volume_mm3": 79.5216,
                "area_mm2": 253.2909,
                "cog_mm": [0.0, 0.0, 0.5494],
                "faces": 12,
            },
        },
    )
    assert bad_topo["passed"] is False
    assert bad_topo["checks"]["topology_ok"] is False


def test_grade_stage2_and_assemblies():
    bench = _load_bench()
    tasks = {t["id"]: t for t in bench.load_tasks()}

    g08 = bench.grade_task_result(
        tasks["T08"],
        {
            "status": "OK",
            "tool_calls": 18,
            "elapsed_s": 5.0,
            "measured": {
                "volume_mm3": 40748.7,
                "area_mm2": 9532.33,
                "faces": tasks["T08"]["ground_truth"]["expected_faces"],
                "stage2_modified": {
                    "volume_mm3": 41315.76,
                    "export_exists": True,
                    "export_bytes": 12000,
                },
            },
        },
    )
    assert g08["passed"] is True
    assert g08["checks"]["stage2_ok"] is True

    g09 = bench.grade_task_result(
        tasks["T09"],
        {
            "status": "OK",
            "tool_calls": 12,
            "elapsed_s": 4.0,
            "measured": {
                "assembly": {
                    "instance_count": 5,
                    "unique_parts": 2,
                    "total_volume_mm3": 42784.45,
                    "verdict": "CLEAR",
                    "aabb_false_positives_eliminated": 4,
                    "true_interferences": 0,
                }
            },
        },
    )
    assert g09["passed"] is True

    g10_fail = bench.grade_task_result(
        tasks["T10"],
        {
            "status": "OK",
            "measured": {
                "assembly_two_pass": {
                    "pass1_verdict": "CLEAR",
                    "pass2_verdict": "TRUE_INTERFERENCE",
                    "pass2_true_interferences": 1,
                    "pass2_cache_hits": 0,
                    "report_ok": True,
                }
            },
        },
    )
    assert g10_fail["passed"] is False


def test_compare_runs_and_list_cli(capsys):
    bench = _load_bench()
    assert bench.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert "T01" in out and "T10" in out
    assert "Profile Schema Footprint" in out

    r_core = {
        "label": "model-core",
        "model": "m1",
        "profile": "core",
        "tool_count": 77,
        "schema_kb": 120.8,
        "summary": {
            "passed": 7,
            "total": 10,
            "attempted": 7,
            "first_pass_rate_pct": 70.0,
            "attempted_pass_rate_pct": 100.0,
            "mean_volume_error_pct": 0.01,
            "mean_area_error_pct": 0.02,
            "topology_exact_pct": 100.0,
            "avg_tool_calls": 11.2,
            "total_elapsed_s": 25.0,
        },
    }
    r_full = {
        "label": "model-full",
        "model": "m1",
        "profile": "full",
        "tool_count": 168,
        "schema_kb": 214.3,
        "summary": {
            "passed": 10,
            "total": 10,
            "attempted": 10,
            "first_pass_rate_pct": 100.0,
            "attempted_pass_rate_pct": 100.0,
            "mean_volume_error_pct": 0.005,
            "mean_area_error_pct": 0.01,
            "topology_exact_pct": 100.0,
            "avg_tool_calls": 14.0,
            "total_elapsed_s": 40.0,
        },
    }
    board = bench.compare_runs([r_core, r_full])
    assert board["rows"][0]["label"] == "model-full"
    md = bench.render_leaderboard_markdown(board)
    assert "model-full" in md and "model-core" in md
    assert "100.0%" in md and "70.0%" in md


@pytest.mark.parametrize("path", [BENCH_SCRIPT])
def test_benchmark_runner_ast_clean(path: Path):
    source = path.read_text(encoding="utf-8")
    ast.parse(source, filename=str(path))
