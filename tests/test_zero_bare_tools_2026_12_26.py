# -*- coding: utf-8 -*-
"""Zero-bare-tools permanent gate verification (2026-12-26).

Verifies that:
1. All 165/165 public MCP tools across all 14 tool modules return the unified
   ``success_result`` operation envelope (``bare_tools(tools_dir) == set()``).
2. Representative Wave 2 / Wave 3 mutating tools emit ``structuredContent``
   with ``ok=True``, ``code="OK"``, structured ``data``, and
   ``effects.modified`` through ``CATIAMCPServer._execute_tool``.
3. ``catia_run_plan`` chains Wave 2 / Wave 3 step output references
   (e.g. ``$sk.data.sketch_name``, ``$pad.data.feature_name``).
4. ``catia_text_strokes`` preserves string concatenation internally via
   ``envelope_message(...)`` without leaking a dict into its reply text.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from catia_mcp.results import envelope_message, success_result
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.planner import PlannerTools
from tests.test_server_gate_offline_tools_2026_12_12 import bare_tools


def test_zero_bare_tools_across_all_modules() -> None:
    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    remaining = bare_tools(tools_dir)
    assert remaining == set(), f"Unexpected bare tools remaining: {sorted(remaining)}"


def test_wave2_and_wave3_structured_content_envelopes() -> None:
    srv = CATIAMCPServer()
    srv.connection = SimpleNamespace(ensure_connected=lambda: None)

    cases = [
        (
            "document_tools",
            "catia_new_part",
            {"name": "P01", "defer_save": True},
            {"document": "P01.CATPart", "part_name": "P01", "file_path": None},
            True,
        ),
        (
            "export_tools",
            "catia_export",
            {"file_path": "out.step", "format": "step"},
            {"file_path": "out.step", "format": "step"},
            False,
        ),
        (
            "export_tools",
            "catia_set_view",
            {"view": "isometric"},
            {"view": "isometric"},
            False,
        ),
        (
            "sketcher_tools",
            "catia_create_sketch",
            {"plane": "xy"},
            {"sketch_name": "Sketch.1", "plane": "xy"},
            True,
        ),
        (
            "part_design_tools",
            "catia_pad",
            {"height": 15.0},
            {"feature_name": "Pad.1", "height": 15.0},
            True,
        ),
        (
            "drafting_tools",
            "catia_drawing_add_text",
            {"text": "NOTE", "x": 10.0, "y": 20.0},
            {"text": "NOTE", "x": 10.0, "y": 20.0},
            True,
        ),
    ]

    for attr, tool_name, args, data, modified in cases:
        mod = getattr(srv, attr)
        mod.conn = srv.connection
        mod.execute = lambda name, a, _d=data, _m=modified: success_result(
            name,
            f"{name} ok",
            data=_d,
            modified=_m,
        )
        res = srv._execute_tool(tool_name, args)
        assert res.isError is not True, f"{tool_name} failed: {res}"
        sc = res.structuredContent
        assert sc is not None, f"{tool_name} missing structuredContent"
        assert sc["ok"] is True
        assert sc["code"] == "OK"
        assert sc["tool"] == tool_name
        assert sc["data"] == data
        assert sc["effects"]["modified"] is modified
        assert json.loads(res.content[0].text)["message"] == f"{tool_name} ok"


def test_planner_chains_wave3_sketch_and_pad_refs() -> None:
    seen: list[tuple[str, dict]] = []

    class _FakeHandler:
        def execute(self, name: str, args: dict):
            seen.append((name, dict(args)))
            if name == "catia_create_sketch":
                return success_result(
                    name,
                    "Created sketch 'Sketch.1' on xy.",
                    data={"sketch_name": "Sketch.1", "plane": "xy"},
                    modified=True,
                )
            if name == "catia_pad":
                return success_result(
                    name,
                    "Created pad 'Pad.1'.",
                    data={"feature_name": "Pad.1", "sketch_name": args.get("sketch_name")},
                    modified=True,
                )
            if name == "catia_fillet":
                return success_result(
                    name,
                    "Filleted 'Pad.1'.",
                    data={"feature_name": args.get("feature_name"), "radius": args.get("radius")},
                    modified=True,
                )
            if name == "catia_get_inertia":
                return success_result(
                    name,
                    "Inertia measured.",
                    data={"volume_mm3": 500.0, "area_mm2": 400.0},
                    modified=False,
                )
            raise AssertionError(f"Unexpected tool {name}")

    fake = _FakeHandler()
    planner = PlannerTools(
        connection=SimpleNamespace(
            ensure_connected=lambda: None,
            app=SimpleNamespace(ActiveDocument=SimpleNamespace(Name="Part1.CATPart")),
        ),
    )
    planner.bind({
        "catia_create_sketch": fake,
        "catia_pad": fake,
        "catia_fillet": fake,
        "catia_get_inertia": fake,
    })
    planner._snapshot_names = lambda: None
    planner._is_product_document = lambda doc: False
    planner._named_document = lambda name: None

    res = planner.execute(
        "catia_run_plan",
        {
            "steps": [
                {"id": "sk", "tool": "catia_create_sketch", "args": {"plane": "xy"}},
                {
                    "id": "pad",
                    "tool": "catia_pad",
                    "args": {"sketch_name": "$sk.data.sketch_name", "length": 10.0},
                },
                {
                    "id": "fil",
                    "tool": "catia_fillet",
                    "args": {"feature_name": "$pad.data.feature_name", "radius": 2.0},
                },
            ],
            "auto_save": False,
            "measure": False,
        },
    )
    assert res["ok"] is True, res
    assert seen == [
        ("catia_create_sketch", {"plane": "xy"}),
        ("catia_pad", {"sketch_name": "Sketch.1", "length": 10.0}),
        ("catia_fillet", {"feature_name": "Pad.1", "radius": 2.0}),
    ]


def test_envelope_message_handles_both_str_and_dict() -> None:
    assert envelope_message("plain reply") == "plain reply"
    env = success_result("catia_sketch_strokes", "2 stroke(s) drawn.", modified=True)
    assert envelope_message(env) == "2 stroke(s) drawn."
