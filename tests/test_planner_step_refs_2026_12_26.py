# -*- coding: utf-8 -*-
"""Offline tests for catia_run_plan step output references ($id.data/created/result)."""
from __future__ import annotations

import json

from catia_mcp.results import success_result
from catia_mcp.tools.planner import PlannerTools


class _StubHandler:
    def __init__(self, fn, schemas=None):
        self._fn = fn
        self._schemas = schemas or {}
        self.calls: list[tuple[str, dict]] = []

    def execute(self, tool, args):
        self.calls.append((tool, args))
        return self._fn(tool, args)

    def get_tool_definitions(self):
        return [
            {"name": name, "inputSchema": schema}
            for name, schema in self._schemas.items()
        ]


def _make_planner(handlers: dict, snapshots=None) -> PlannerTools:
    tools = PlannerTools(connection=None)
    tools.bind(handlers)
    snaps = list(snapshots or [{"document": "P.CATPart", "names": {}}])
    pos = {"i": 0}

    def snap():
        i = pos["i"]
        pos["i"] += 1
        return snaps[i] if i < len(snaps) else snaps[-1]

    tools._snapshot_names = snap
    tools._measure_part = lambda *a, **k: {}
    tools._save_touched = lambda touched, auto_save, failed, completed=False: {
        "status": "skipped_for_test"}
    return tools


def test_envelope_data_exact_type_and_interpolation():
    h_measure = _StubHandler(
        lambda _t, _a: success_result("catia_measure", "ok", data={"h": 12.5, "tag": "Box"}),
        {"catia_measure": {"type": "object", "properties": {}}},
    )
    h_pad = _StubHandler(
        lambda _t, _a: success_result("catia_pad_stub", "padded"),
        {"catia_pad_stub": {
            "type": "object",
            "properties": {
                "height": {"type": "number"},
                "label": {"type": "string"},
            },
            "required": ["height"],
        }},
    )
    tools = _make_planner({"catia_measure": h_measure, "catia_pad_stub": h_pad})
    res = tools._run_plan({
        "steps": [
            {"id": "m1", "tool": "catia_measure", "args": {}},
            {"id": "p1", "tool": "catia_pad_stub",
             "args": {"height": "$m1.data.h", "label": "Solid_$m1.data.tag"}},
        ],
        "measure": False,
    })
    assert res["ok"] is True
    assert h_pad.calls[0][1] == {"height": 12.5, "label": "Solid_Box"}
    assert res["data"]["steps"][1]["resolved_args"] == {
        "height": 12.5, "label": "Solid_Box"
    }


def test_legacy_json_string_output_parsed_into_data():
    h_edges = _StubHandler(
        lambda _t, _a: json.dumps([{"fingerprint": "L10.0000|Pad.1;1"}]),
        {"catia_list_edges_stub": {"type": "object", "properties": {}}},
    )
    h_fillet = _StubHandler(
        lambda _t, _a: "filleted",
        {"catia_fillet_stub": {"type": "object", "properties": {"edge": {"type": "string"}}}},
    )
    tools = _make_planner({"catia_list_edges_stub": h_edges, "catia_fillet_stub": h_fillet})
    res = tools._run_plan({
        "steps": [
            {"id": "e", "tool": "catia_list_edges_stub", "args": {}},
            {"tool": "catia_fillet_stub", "args": {"edge": "$e.data.0.fingerprint"}},
        ],
        "measure": False,
    })
    assert res["ok"] is True
    assert h_fillet.calls[0][1]["edge"] == "L10.0000|Pad.1;1"


def test_created_zero_resolves_from_per_step_snapshot():
    h_sk = _StubHandler(
        lambda _t, _a: "sketch created",
        {"catia_sk_stub": {"type": "object", "properties": {}}},
    )
    h_pad = _StubHandler(
        lambda _t, _a: "padded",
        {"catia_pad_stub": {"type": "object", "properties": {"sketch_name": {"type": "string"}}}},
    )
    snaps = [
        {"document": "P.CATPart", "names": {}},              # before plan
        {"document": "P.CATPart", "names": {"草图.1": 0}},   # after step 1
        {"document": "P.CATPart", "names": {"草图.1": 0, "凸台.1": 1}},
    ]
    tools = _make_planner({"catia_sk_stub": h_sk, "catia_pad_stub": h_pad}, snapshots=snaps)
    res = tools._run_plan({
        "steps": [
            {"id": "sk", "tool": "catia_sk_stub", "args": {}},
            {"tool": "catia_pad_stub", "args": {"sketch_name": "$sk.created.0"}},
        ],
        "measure": False,
    })
    assert res["ok"] is True
    assert h_pad.calls[0][1]["sketch_name"] == "草图.1"


def test_dry_run_accepts_deferred_typed_ref_and_rejects_bad_refs():
    h_m = _StubHandler(
        lambda _t, _a: "ok",
        {"catia_m": {"type": "object", "properties": {}}},
    )
    h_p = _StubHandler(
        lambda _t, _a: "ok",
        {"catia_p": {
            "type": "object",
            "properties": {"height": {"type": "number"}},
            "required": ["height"],
        }},
    )
    tools = _make_planner({"catia_m": h_m, "catia_p": h_p})

    # Valid deferred typed reference passes dry_run
    ok_res = tools._run_plan({
        "steps": [
            {"id": "m1", "tool": "catia_m", "args": {}},
            {"id": "p1", "tool": "catia_p", "args": {"height": "$m1.data.h"}},
        ],
        "dry_run": True,
    })
    assert ok_res["ok"] is True and ok_res["code"] == "PLAN_VALID"

    # Forward ref rejected
    fwd = tools._run_plan({
        "steps": [
            {"id": "p1", "tool": "catia_p", "args": {"height": "$m1.data.h"}},
            {"id": "m1", "tool": "catia_m", "args": {}},
        ],
        "dry_run": True,
    })
    assert fwd["ok"] is False and fwd["code"] == "INVALID_PLAN"

    # Duplicate id rejected
    dup = tools._run_plan({
        "steps": [
            {"id": "x", "tool": "catia_m", "args": {}},
            {"id": "x", "tool": "catia_p", "args": {"height": 5}},
        ],
        "dry_run": True,
    })
    assert dup["ok"] is False and dup["code"] == "INVALID_PLAN"

    # Invalid root segment rejected
    bad_root = tools._run_plan({
        "steps": [
            {"id": "m1", "tool": "catia_m", "args": {}},
            {"id": "p1", "tool": "catia_p", "args": {"height": "$m1.bogus.h"}},
        ],
        "dry_run": True,
    })
    assert bad_root["ok"] is False and bad_root["code"] == "INVALID_PLAN"


def test_runtime_missing_path_fails_without_calling_downstream():
    h_m = _StubHandler(
        lambda _t, _a: success_result("catia_m", "ok", data={"present": 1}),
        {"catia_m": {"type": "object", "properties": {}}},
    )
    h_p = _StubHandler(
        lambda _t, _a: "should never run",
        {"catia_p": {"type": "object", "properties": {"height": {"type": "number"}}}},
    )
    tools = _make_planner({"catia_m": h_m, "catia_p": h_p})
    res = tools._run_plan({
        "steps": [
            {"id": "m1", "tool": "catia_m", "args": {}},
            {"id": "p1", "tool": "catia_p", "args": {"height": "$m1.data.missing_key"}},
        ],
        "measure": False,
    })
    assert res["ok"] is False
    assert h_p.calls == []
    step2 = res["data"]["steps"][1]
    assert step2["code"] == "UNRESOLVED_STEP_REFERENCE"
    assert "missing_key" in step2["error"]
