"""Offline unit tests for benchmarks/eval_agent.py (zero CATIA or API keys required)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
EVAL_SCRIPT = REPO_ROOT / "benchmarks" / "eval_agent.py"
BENCH_SCRIPT = REPO_ROOT / "benchmarks" / "run_benchmark.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_tool_schema_conversion_all_providers():
    ea = _load("catia_eval_agent", EVAL_SCRIPT)
    from catia_mcp.server import CATIAMCPServer

    srv = CATIAMCPServer(profile="core")
    specs = ea.collect_tool_specs(srv)
    assert len(specs) == 79

    oai = ea.to_openai_tools(specs)
    assert len(oai) == 79
    assert all(t["type"] == "function" and t["function"]["name"].startswith("catia_") for t in oai)

    anth = ea.to_anthropic_tools(specs)
    assert len(anth) == 79
    assert all("input_schema" in t and t["name"].startswith("catia_") for t in anth)

    gem = ea.to_gemini_tools(specs)
    decls = gem[0]["functionDeclarations"]
    assert len(decls) == 79
    dumped = json.dumps(decls)
    assert '"additionalProperties"' not in dumped


def test_openai_provider_and_self_recovery_loop():
    ea = _load("catia_eval_agent", EVAL_SCRIPT)
    rb = _load("catia_run_benchmark", BENCH_SCRIPT)
    t01 = next(t for t in rb.load_tasks() if t["id"] == "T01")

    calls_seen = []
    responses = [
        {
            "choices": [{
                "message": {
                    "content": "",
                    "tool_calls": [{"id": "c1", "function": {"name": "catia_new_part", "arguments": "{}"}}],
                }
            }],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        },
        {
            "choices": [{
                "message": {
                    "content": "Done.",
                    "tool_calls": [],
                }
            }],
            "usage": {"prompt_tokens": 110, "completion_tokens": 15},
        },
    ]

    def fake_post(url, headers, body):
        calls_seen.append((url, body))
        return responses[len(calls_seen) - 1]

    class _FakeDocs:
        Count = 0

    class _FakeSrv:
        _tool_router = {t: object() for t in t01["required_tools"]}
        connection = SimpleNamespace(documents=_FakeDocs())

        def _execute_tool(self, name, args):
            return {"ok": True, "tool": name, "code": "OK", "message": "ok", "data": {}}

    provider = ea.OpenAIProvider(model="test-model", base_url="https://example.test/v1", api_key="k", http_post=fake_post)
    graded, tx = ea.evaluate_task(
        _FakeSrv(),
        provider,
        t01,
        [{"name": "catia_new_part", "description": "new part", "inputSchema": {"type": "object", "properties": {}}}],
        max_turns=5,
        measure_fn=lambda _srv, _task: {
            "volume_mm3": 508.938,
            "area_mm2": 490.088,
            "cog_mm": [-7.6667, 0.0, 0.0],
            "faces": 5,
            "edges": 4,
        },
    )
    assert graded["passed"] is True
    assert graded["first_pass"] is True
    assert graded["turns"] == 2
    assert graded["tool_calls"] == 1
    assert graded["prompt_tokens"] == 210
    assert graded["completion_tokens"] == 35
    assert len(tx) >= 4

    # Report stays 100% compatible with run_benchmark.py --compare
    rep = {
        "label": "test-model-core",
        "model": "test-model",
        "profile": "core",
        "tool_count": 77,
        "schema_kb": 120.8,
        "summary": rb.summarize_run([graded]),
    }
    board = rb.compare_runs([rep])
    assert board["rows"][0]["first_pass_rate_pct"] == 100.0


def test_max_turns_and_tool_error_tracking():
    ea = _load("catia_eval_agent", EVAL_SCRIPT)
    rb = _load("catia_run_benchmark", BENCH_SCRIPT)
    t01 = next(t for t in rb.load_tasks() if t["id"] == "T01")

    class _LoopProvider:
        def start_task(self, _t, _p):
            pass

        def step(self, _m, _s):
            return {
                "text": "",
                "tool_calls": [{"id": "loop", "name": "catia_new_part", "arguments": {}}],
                "prompt_tokens": 10,
                "completion_tokens": 5,
            }

    class _FakeDocs:
        Count = 0

    class _FakeSrv:
        _tool_router = {t: object() for t in t01["required_tools"]}
        connection = SimpleNamespace(documents=_FakeDocs())

        def _execute_tool(self, name, args):
            return {"ok": False, "tool": name, "code": "ERR", "message": "boom", "data": {}}

    graded, _ = ea.evaluate_task(
        _FakeSrv(),
        _LoopProvider(),
        t01,
        [],
        max_turns=3,
        measure_fn=lambda _s, _t: {"volume_mm3": 0.0, "area_mm2": 0.0, "cog_mm": [0, 0, 0], "faces": 0},
    )
    assert graded["passed"] is False
    assert graded["first_pass"] is False
    assert graded["stop_reason"] == "max_turns"
    assert graded["tool_errors"] == 3
