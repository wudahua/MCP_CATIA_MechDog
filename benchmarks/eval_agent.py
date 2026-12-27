"""Real LLM auto-evaluation driver for the CATIA AI Modeling Benchmark Suite.

Connects an LLM (OpenAI-compatible, Anthropic, Gemini, or deterministic mock)
to a live ``CATIAMCPServer(profile=...)`` instance, runs benchmark tasks from
their natural-language ``prompt_zh``, automatically collects objective CATIA
measurements before cleanup, grades every task via ``run_benchmark.py``, and
writes JSON/Markdown reports directly compatible with ``run_benchmark.py --compare``.

Usage:
    # Deterministic smoke test (zero API keys needed)
    python benchmarks/eval_agent.py --provider mock --profile core --tasks T01,T04 \
        --json out/eval_mock.json --md out/eval_mock.md --transcripts-dir out/transcripts

    # OpenAI-compatible (OpenAI, DeepSeek, Qwen, vLLM, etc.)
    python benchmarks/eval_agent.py --provider openai --model gpt-4o \
        --base-url https://api.openai.com/v1 --api-key-env OPENAI_API_KEY \
        --profile solid --json out/eval_gpt4o_solid.json --md out/eval_gpt4o_solid.md

    # Anthropic
    python benchmarks/eval_agent.py --provider anthropic --model claude-sonnet-4-20250514 \
        --api-key-env ANTHROPIC_API_KEY --profile full --json out/eval_claude.json

    # Gemini
    python benchmarks/eval_agent.py --provider gemini --model gemini-2.5-pro \
        --api-key-env GEMINI_API_KEY --profile full --json out/eval_gemini.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import run_benchmark as rb  # noqa: E402

SYSTEM_PROMPT = (
    "You are a CATIA V5 CAD modeling engineer operating via MCP tools. "
    "Follow these conventions strictly:\n"
    "1. All units are millimetres (mm) and degrees.\n"
    "2. For catia_pad and catia_pocket with symmetric=true, height/depth is the TOTAL span "
    "(half on each side of the sketch plane).\n"
    "3. Never guess hardcoded raw Edge.N or Face.N indices; inspect with catia_list_edges "
    "(coords=true / min_length / max_length) or catia_resolve_face first.\n"
    "4. Before finishing, verify geometry with catia_get_inertia and catia_list_faces "
    "(or catia_assembly_audit for L4 assemblies), and fix any discrepancy if needed.\n"
    "5. When done and verified, respond with a short summary and NO further tool calls."
)

# Built-in deterministic mock scripts for zero-cost offline / live B30 smoke tests.
BUILTIN_MOCK_SCRIPTS: dict[str, list[dict[str, Any]]] = {
    "T01": [
        {"tool": "catia_new_part", "args": {"defer_save": True}},
        {"tool": "catia_create_sketch", "args": {"plane": "yz"}},
        {"tool": "catia_sketch_circle", "args": {"cx": 0.0, "cy": 0.0, "radius": 3.0}},
        {"tool": "catia_close_sketch", "args": {}},
        {"tool": "catia_pad", "args": {"height": 10.0, "direction": "reverse"}},
        {"tool": "catia_create_sketch", "args": {"plane": "yz", "offset": -10.0}},
        {"tool": "catia_sketch_circle", "args": {"cx": 0.0, "cy": 0.0, "radius": 6.0}},
        {"tool": "catia_close_sketch", "args": {}},
        {"tool": "catia_pad", "args": {"height": 2.0, "direction": "reverse"}},
    ],
    "T04": [
        {"tool": "catia_new_part", "args": {"defer_save": True}},
        {"tool": "catia_create_sketch", "args": {"plane": "xy"}},
        {"tool": "catia_sketch_circle", "args": {"cx": 0.0, "cy": 0.0, "radius": 7.75}},
        {"tool": "catia_close_sketch", "args": {}},
        {"tool": "catia_pad", "args": {"height": 1.0, "direction": "normal"}},
        {"tool": "catia_create_sketch", "args": {"plane": "xy", "offset": 1.0}},
        {"tool": "catia_sketch_circle", "args": {"cx": -0.997, "cy": 6.676, "radius": 0.5}},
        {"tool": "catia_close_sketch", "args": {}},
        {"tool": "catia_pad", "args": {"height": 1.0, "direction": "normal"}},
        {"tool": "catia_circ_pattern", "args": {"axis": "z", "center": [0.0, 0.0, 0.0], "count": 5, "angular_spacing": 72.0}},
        {"tool": "catia_create_sketch", "args": {"plane": "xy", "offset": 1.0}},
        {"tool": "catia_sketch_circle", "args": {"cx": 0.0, "cy": 0.0, "radius": 6.0}},
        {"tool": "catia_close_sketch", "args": {}},
        {"tool": "catia_pocket", "args": {"depth": 2.0, "through_all": True, "direction": "reverse"}},
    ],
}

_GEMINI_ALLOWED_SCHEMA_KEYS = frozenset({
    "type",
    "description",
    "properties",
    "required",
    "items",
    "enum",
    "nullable",
})


def sanitize_gemini_schema(node: Any) -> Any:
    """Recursively strip JSON Schema fields unsupported by Gemini functionDeclarations."""
    if isinstance(node, list):
        return [sanitize_gemini_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    if "anyOf" in node and isinstance(node["anyOf"], list):
        for opt in node["anyOf"]:
            if isinstance(opt, dict) and opt.get("type") in ("string", "number", "integer", "boolean", "object", "array"):
                merged = dict(opt)
                if "description" in node and "description" not in merged:
                    merged["description"] = node["description"]
                return sanitize_gemini_schema(merged)
        return {"type": "string", "description": str(node.get("description", ""))}
    out: dict[str, Any] = {}
    for k, v in node.items():
        if k not in _GEMINI_ALLOWED_SCHEMA_KEYS:
            continue
        if k == "type" and isinstance(v, list):
            non_null = [t for t in v if t != "null"]
            out["type"] = non_null[0] if non_null else "string"
            if "null" in v:
                out["nullable"] = True
        elif k == "properties" and isinstance(v, dict):
            out["properties"] = {pk: sanitize_gemini_schema(pv) for pk, pv in v.items()}
        elif k == "items":
            out["items"] = sanitize_gemini_schema(v)
        else:
            out[k] = v
    if "type" not in out:
        out["type"] = "object" if "properties" in out else "string"
    return out


def collect_tool_specs(srv: Any) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for mod in srv._tool_modules:
        for d in mod.get_tool_definitions():
            specs.append({
                "name": d["name"],
                "description": str(d.get("description", ""))[:1024],
                "inputSchema": d.get("inputSchema", {"type": "object", "properties": {}}),
            })
    return specs


def to_openai_tools(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": s["name"],
                "description": s["description"],
                "parameters": s["inputSchema"],
            },
        }
        for s in specs
    ]


def to_anthropic_tools(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": s["name"],
            "description": s["description"],
            "input_schema": s["inputSchema"],
        }
        for s in specs
    ]


def to_gemini_tools(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "functionDeclarations": [
                {
                    "name": s["name"],
                    "description": s["description"],
                    "parameters": sanitize_gemini_schema(s["inputSchema"]),
                }
                for s in specs
            ]
        }
    ]


def _truncate_result(payload: dict[str, Any], limit: int = 8000) -> str:
    text = json.dumps(payload, ensure_ascii=False)
    if len(text) <= limit:
        return text
    summary = {
        "ok": payload.get("ok"),
        "code": payload.get("code"),
        "message": str(payload.get("message", ""))[:1200],
        "truncated": True,
        "original_chars": len(text),
        "data_preview": text[: max(1000, limit - 1600)],
    }
    return json.dumps(summary, ensure_ascii=False)


def _http_post_json(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float = 120.0) -> dict[str, Any]:
    try:
        import httpx

        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            return resp.json()
    except ImportError:
        raw = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"HTTP {exc.code} from {url}: {detail}") from exc


class MockProvider:
    """Deterministic scripted provider for offline CI and zero-key live B30 smoke tests."""

    def __init__(self, scripts: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.scripts = scripts if scripts is not None else BUILTIN_MOCK_SCRIPTS
        self._task_id = ""
        self._cursor = 0

    def start_task(self, task: dict[str, Any], _prompt: str) -> None:
        self._task_id = task["id"]
        self._cursor = 0

    def step(self, _messages: list[dict[str, Any]], _specs: list[dict[str, Any]]) -> dict[str, Any]:
        steps = self.scripts.get(self._task_id, [])
        if self._cursor < len(steps):
            s = steps[self._cursor]
            self._cursor += 1
            return {
                "text": "",
                "tool_calls": [
                    {
                        "id": f"mock_{self._task_id}_{self._cursor}",
                        "name": s["tool"],
                        "arguments": s.get("args", {}),
                    }
                ],
                "prompt_tokens": 120,
                "completion_tokens": 30,
            }
        return {
            "text": f"Completed scripted build for {self._task_id}.",
            "tool_calls": [],
            "prompt_tokens": 80,
            "completion_tokens": 20,
        }


class OpenAIProvider:
    def __init__(self, model: str, base_url: str, api_key: str, temperature: float = 0.0, http_post: Any = None) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.temperature = temperature
        self.http_post = http_post or _http_post_json

    def start_task(self, _task: dict[str, Any], _prompt: str) -> None:
        return None

    def step(self, messages: list[dict[str, Any]], specs: list[dict[str, Any]]) -> dict[str, Any]:
        oai_msgs: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        for m in messages:
            if m["role"] == "user":
                oai_msgs.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["arguments"], ensure_ascii=False),
                            },
                        }
                        for tc in m["tool_calls"]
                    ]
                oai_msgs.append(msg)
            elif m["role"] == "tool":
                oai_msgs.append({
                    "role": "tool",
                    "tool_call_id": m["tool_call_id"],
                    "content": m["content"],
                })
        data = self.http_post(
            f"{self.base_url}/chat/completions",
            {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            {
                "model": self.model,
                "messages": oai_msgs,
                "tools": to_openai_tools(specs),
                "tool_choice": "auto",
                "temperature": self.temperature,
            },
        )
        choice = data["choices"][0]["message"]
        tcs = []
        for tc in choice.get("tool_calls") or []:
            raw_args = tc["function"].get("arguments") or "{}"
            try:
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                parsed = {}
            tcs.append({"id": tc["id"], "name": tc["function"]["name"], "arguments": parsed})
        usage = data.get("usage") or {}
        return {
            "text": choice.get("content") or "",
            "tool_calls": tcs,
            "prompt_tokens": int(usage.get("prompt_tokens", 0)),
            "completion_tokens": int(usage.get("completion_tokens", 0)),
        }


class AnthropicProvider:
    def __init__(self, model: str, base_url: str, api_key: str, max_tokens: int = 4096, http_post: Any = None) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.max_tokens = max_tokens
        self.http_post = http_post or _http_post_json

    def start_task(self, _task: dict[str, Any], _prompt: str) -> None:
        return None

    def step(self, messages: list[dict[str, Any]], specs: list[dict[str, Any]]) -> dict[str, Any]:
        anth_msgs: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "user":
                anth_msgs.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                blocks: list[dict[str, Any]] = []
                if m.get("text"):
                    blocks.append({"type": "text", "text": m["text"]})
                for tc in m.get("tool_calls") or []:
                    blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["arguments"]})
                anth_msgs.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if anth_msgs and anth_msgs[-1]["role"] == "user" and isinstance(anth_msgs[-1]["content"], list):
                    anth_msgs[-1]["content"].append(block)
                else:
                    anth_msgs.append({"role": "user", "content": [block]})
        data = self.http_post(
            f"{self.base_url}/v1/messages",
            {
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            {
                "model": self.model,
                "system": SYSTEM_PROMPT,
                "max_tokens": self.max_tokens,
                "messages": anth_msgs,
                "tools": to_anthropic_tools(specs),
            },
        )
        texts: list[str] = []
        tcs: list[dict[str, Any]] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                texts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                tcs.append({"id": block["id"], "name": block["name"], "arguments": block.get("input") or {}})
        usage = data.get("usage") or {}
        return {
            "text": "\n".join(texts),
            "tool_calls": tcs,
            "prompt_tokens": int(usage.get("input_tokens", 0)),
            "completion_tokens": int(usage.get("output_tokens", 0)),
        }


class GeminiProvider:
    def __init__(self, model: str, base_url: str, api_key: str, temperature: float = 0.0, http_post: Any = None) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.temperature = temperature
        self.http_post = http_post or _http_post_json

    def start_task(self, _task: dict[str, Any], _prompt: str) -> None:
        return None

    def step(self, messages: list[dict[str, Any]], specs: list[dict[str, Any]]) -> dict[str, Any]:
        contents: list[dict[str, Any]] = []
        for m in messages:
            if m["role"] == "user":
                contents.append({"role": "user", "parts": [{"text": m["content"]}]})
            elif m["role"] == "assistant":
                parts: list[dict[str, Any]] = []
                if m.get("text"):
                    parts.append({"text": m["text"]})
                for tc in m.get("tool_calls") or []:
                    parts.append({"functionCall": {"name": tc["name"], "args": tc["arguments"]}})
                contents.append({"role": "model", "parts": parts})
            elif m["role"] == "tool":
                part = {"functionResponse": {"name": m["name"], "response": {"result": m["content"]}}}
                if contents and contents[-1]["role"] == "user" and "functionResponse" in contents[-1]["parts"][0]:
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
        url = f"{self.base_url}/models/{self.model}:generateContent?key={self.api_key}"
        data = self.http_post(
            url,
            {"Content-Type": "application/json"},
            {
                "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": contents,
                "tools": to_gemini_tools(specs),
                "generationConfig": {"temperature": self.temperature},
            },
        )
        parts = data["candidates"][0]["content"].get("parts") or []
        texts: list[str] = []
        tcs: list[dict[str, Any]] = []
        for idx, part in enumerate(parts):
            if "text" in part:
                texts.append(part["text"])
            elif "functionCall" in part:
                fc = part["functionCall"]
                tcs.append({"id": f"gem_{idx}_{fc['name']}", "name": fc["name"], "arguments": fc.get("args") or {}})
        usage = data.get("usageMetadata") or {}
        return {
            "text": "\n".join(texts),
            "tool_calls": tcs,
            "prompt_tokens": int(usage.get("promptTokenCount", 0)),
            "completion_tokens": int(usage.get("candidatesTokenCount", 0)),
        }


def _collect_objective_measurement(srv: Any, task: dict[str, Any]) -> dict[str, Any]:
    """Collect ground-truth measurements directly from the active CATIA document."""
    runner = rb.CountingRunner(srv)
    gt = task["ground_truth"]
    if "assembly" in gt or "assembly_two_pass" in gt:
        audit = runner.call("catia_assembly_audit", {"verify_overlaps": True})["data"]
        cs = audit.get("clearance_summary", {})
        totals = audit.get("totals", {})
        return {
            "assembly": {
                "instance_count": totals.get("instance_count", 0),
                "unique_parts": totals.get("unique_parts", 0),
                "total_volume_mm3": totals.get("total_volume_mm3"),
                "verdict": audit.get("verdict"),
                "aabb_false_positives_eliminated": int(cs.get("aabb_false_positives_eliminated", 0)),
                "true_interferences": int(cs.get("true_interferences", 0)),
                "mesh_cache": cs.get("mesh_cache", {}),
            }
        }
    return rb._measure_single_part(runner)


def evaluate_task(
    srv: Any,
    provider: Any,
    task: dict[str, Any],
    specs: list[dict[str, Any]],
    *,
    max_turns: int = 25,
    measure_fn: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run one benchmark task end-to-end through the provider loop and grade it."""
    registered = set(srv._tool_router.keys())
    missing = [t for t in task.get("required_tools", []) if t not in registered]
    if missing:
        graded = rb.grade_task_result(
            task,
            {"status": "SKIPPED_PROFILE", "missing_tools": missing, "error": f"missing: {', '.join(missing)}"},
        )
        return graded, []

    messages: list[dict[str, Any]] = [{"role": "user", "content": task["prompt_zh"]}]
    provider.start_task(task, task["prompt_zh"])
    t0 = time.perf_counter()
    before_docs = rb._doc_count(srv)
    tool_calls = 0
    tool_errors = 0
    prompt_tokens = 0
    completion_tokens = 0
    turns = 0
    stop_reason = "completed"
    measured: dict[str, Any] = {}
    error_msg: str | None = None

    try:
        for turn in range(1, max_turns + 1):
            turns = turn
            reply = provider.step(messages, specs)
            prompt_tokens += int(reply.get("prompt_tokens", 0))
            completion_tokens += int(reply.get("completion_tokens", 0))
            calls = reply.get("tool_calls") or []
            messages.append({"role": "assistant", "text": reply.get("text", ""), "tool_calls": calls})
            if not calls:
                break
            for tc in calls:
                tool_calls += 1
                res = rb._unwrap(srv._execute_tool(tc["name"], tc.get("arguments") or {}))
                if res.get("ok") is not True:
                    tool_errors += 1
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "name": tc["name"],
                    "content": _truncate_result(res),
                })
        else:
            stop_reason = "max_turns"

        collector = measure_fn or _collect_objective_measurement
        measured = collector(srv, task)
    except Exception as exc:  # noqa: BLE001
        error_msg = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            while rb._doc_count(srv) > before_docs:
                rb._close_quiet(srv.connection.documents.Item(rb._doc_count(srv)))
        except Exception:  # noqa: BLE001
            rb._close_by_prefix(srv, ("Bench", "Part", "Product", "P0"))

    raw_entry: dict[str, Any]
    if error_msg:
        raw_entry = {
            "status": "FAIL",
            "first_pass": False,
            "error": error_msg,
            "tool_calls": tool_calls,
            "elapsed_s": time.perf_counter() - t0,
        }
    else:
        raw_entry = {
            "status": "OK",
            "first_pass": tool_errors == 0 and stop_reason == "completed",
            "measured": measured,
            "tool_calls": tool_calls,
            "elapsed_s": time.perf_counter() - t0,
        }
    graded = rb.grade_task_result(task, raw_entry)
    graded["turns"] = turns
    graded["tool_errors"] = tool_errors
    graded["stop_reason"] = stop_reason
    graded["prompt_tokens"] = prompt_tokens
    graded["completion_tokens"] = completion_tokens
    return graded, messages


def _make_provider(args: argparse.Namespace) -> Any:
    if args.provider == "mock":
        scripts = None
        if args.mock_script:
            scripts = json.loads(Path(args.mock_script).read_text(encoding="utf-8"))
        return MockProvider(scripts=scripts)
    api_key = os.environ.get(args.api_key_env, "")
    if not api_key:
        raise SystemExit(f"Missing API key env var: {args.api_key_env}")
    if args.provider == "openai":
        return OpenAIProvider(
            model=args.model,
            base_url=args.base_url or "https://api.openai.com/v1",
            api_key=api_key,
            temperature=args.temperature,
        )
    if args.provider == "anthropic":
        return AnthropicProvider(
            model=args.model,
            base_url=args.base_url or "https://api.anthropic.com",
            api_key=api_key,
        )
    if args.provider == "gemini":
        return GeminiProvider(
            model=args.model,
            base_url=args.base_url or "https://generativelanguage.googleapis.com/v1beta",
            api_key=api_key,
            temperature=args.temperature,
        )
    raise SystemExit(f"Unsupported provider: {args.provider}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Real LLM auto-evaluation driver for CATIA AI Benchmark")
    parser.add_argument("--provider", choices=["mock", "openai", "anthropic", "gemini"], default="mock")
    parser.add_argument("--model", default="mock-scripted")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--api-key-env", default="OPENAI_API_KEY")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--profile", choices=list(rb.ALL_PROFILES), default="core")
    parser.add_argument("--tasks", default="", help="Comma-separated task IDs (e.g. T01,T04)")
    parser.add_argument("--max-turns", type=int, default=25)
    parser.add_argument("--mock-script", default="", help="Optional JSON file mapping task ID -> tool call list")
    parser.add_argument("--label", default="")
    parser.add_argument("--json", dest="json_out", default="")
    parser.add_argument("--md", dest="md_out", default="")
    parser.add_argument("--transcripts-dir", default="")
    args = parser.parse_args(argv)

    from catia_mcp.server import CATIAMCPServer

    task_filter = {t.strip().upper() for t in args.tasks.split(",") if t.strip()} or None
    tasks = rb.load_tasks(task_filter)
    srv = CATIAMCPServer(profile=args.profile)
    specs = collect_tool_specs(srv)
    schema_kb = round(len(json.dumps(srv._schemas, ensure_ascii=False).encode("utf-8")) / 1024.0, 1)
    provider = _make_provider(args)
    docs_before = rb._doc_count(srv)
    tx_dir = Path(args.transcripts_dir).resolve() if args.transcripts_dir else None
    if tx_dir:
        tx_dir.mkdir(parents=True, exist_ok=True)

    graded: list[dict[str, Any]] = []
    for task in tasks:
        g, messages = evaluate_task(srv, provider, task, specs, max_turns=args.max_turns)
        graded.append(g)
        if tx_dir:
            (tx_dir / f"{task['id']}.json").write_text(
                json.dumps(messages, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        print(
            f"[{task['id']}] {g['status']:15s} turns={g['turns']:2d} calls={g['tool_calls']:2d} "
            f"errs={g['tool_errors']} time={g['elapsed_s']:5.2f}s"
        )

    docs_after = rb._doc_count(srv)
    report = {
        "label": args.label or f"{args.model}-{args.profile}",
        "model": args.model,
        "provider": args.provider,
        "profile": args.profile,
        "tool_count": len(srv._tool_router),
        "schema_kb": schema_kb,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "docs_before": docs_before,
        "docs_after": docs_after,
        "summary": rb.summarize_run(graded),
        "tasks": graded,
    }
    md = rb.render_run_markdown(report)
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
