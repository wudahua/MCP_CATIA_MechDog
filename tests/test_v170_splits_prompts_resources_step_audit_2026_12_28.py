# -*- coding: utf-8 -*-
"""Offline tests for v1.7.0: <3,000 line splits, MCP Prompts/Resources, and audit-step CLI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp import types
from mcp.server.lowlevel.helper_types import ReadResourceContents

from catia_mcp import __version__
from catia_mcp.cli import _parse_audit_step_args
from catia_mcp.prompts_and_resources import (
    list_prompts_spec,
    list_resources_spec,
    read_resource_content,
    render_prompt,
)
from catia_mcp.results import ArgumentRejected
from catia_mcp.server import CATIAMCPServer
from catia_mcp.step_audit import audit_step_file, format_step_audit_summary
from catia_mcp.tools.part_design.chamfer_and_var_fillet import (
    _canonicalize_edge_endpoints as _canon_new,
)
from catia_mcp.tools.part_design.dressup import (
    _canonicalize_edge_endpoints as _canon_reexport,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# 1. Line-count budget (< 3,000 lines for every module) & re-export compat
# ---------------------------------------------------------------------------


def test_every_source_file_under_3000_lines() -> None:
    oversized = []
    for p in sorted((REPO_ROOT / "catia_mcp").rglob("*.py")):
        n = sum(1 for _ in p.open("r", encoding="utf-8", errors="replace"))
        if n >= 3000:
            oversized.append((str(p.relative_to(REPO_ROOT)), n))
    assert oversized == [], f"Files >= 3,000 lines: {oversized}"


def test_canonicalize_edge_endpoints_reexported_from_dressup() -> None:
    assert _canon_reexport is _canon_new
    s, e, flipped = _canon_reexport([10.0, 0.0, 0.0], [0.0, 0.0, 0.0])
    assert flipped is True
    assert s == [0.0, 0.0, 0.0] and e == [10.0, 0.0, 0.0]


# ---------------------------------------------------------------------------
# 2. MCP Prompts & Resources (spec + server handler wiring)
# ---------------------------------------------------------------------------


def test_prompts_spec_render_and_unknown_rejection() -> None:
    prompts = list_prompts_spec()
    names = [p.name for p in prompts]
    assert len(names) == 6
    assert set(names) == {
        "part_from_spec",
        "assembly_build_and_audit",
        "crosscad_roundtrip",
        "audit_step_assembly",
        "involute_gear_pair",
        "debug_catia_failure",
    }
    for pname in names:
        res = render_prompt(pname, {"part_name": "Flange", "assembly_name": "Gearbox", "direction": "roundtrip", "step_path": "a.stp", "module_mm": "2", "teeth_pinion": "12", "teeth_gear": "24", "error_code": "FILLET_OVERCUT"})
        assert isinstance(res, types.GetPromptResult)
        assert res.messages and res.messages[0].content.text

    with pytest.raises(ArgumentRejected) as exc:
        render_prompt("does_not_exist", {})
    assert exc.value.code == "UNKNOWN_PROMPT"


def test_resources_spec_read_and_unknown_rejection() -> None:
    resources = list_resources_spec()
    uris = [str(r.uri) for r in resources]
    assert len(uris) == 6
    caps_text, caps_mime = read_resource_content(
        "catia://server/capabilities",
        version=__version__,
        profile="full",
        tool_count=176,
        profiles_summary={"full": {"tool_count": 176, "modules": []}},
    )
    assert caps_mime == "application/json"
    caps = json.loads(caps_text)
    assert caps["version"] == __version__
    assert caps["tool_count"] == 176
    assert caps["bidirectional_crosscad_ir"] == {"part": True, "assembly": True}

    for uri in uris:
        text, mime = read_resource_content(
            uri,
            version=__version__,
            profile="full",
            tool_count=176,
            profiles_summary={"full": {"tool_count": 176, "modules": []}},
        )
        assert text.strip()
        if mime == "application/json":
            json.loads(text)

    with pytest.raises(ArgumentRejected) as exc:
        read_resource_content("catia://unknown/item", version=__version__, profile="full", tool_count=176)
    assert exc.value.code == "UNKNOWN_RESOURCE"


def test_server_registers_prompts_and_resources_handlers() -> None:
    srv = CATIAMCPServer(profile="full")
    assert len(srv._tool_router) == 176
    handlers = srv.server.request_handlers
    assert types.ListPromptsRequest in handlers
    assert types.GetPromptRequest in handlers
    assert types.ListResourcesRequest in handlers
    assert types.ReadResourceRequest in handlers

    async def _exercise() -> None:
        lp = await handlers[types.ListPromptsRequest](types.ListPromptsRequest())
        assert len(lp.root.prompts) == 6
        gp = await handlers[types.GetPromptRequest](
            types.GetPromptRequest(params=types.GetPromptRequestParams(name="crosscad_roundtrip", arguments={"direction": "export"}))
        )
        assert gp.root.messages
        lr = await handlers[types.ListResourcesRequest](types.ListResourcesRequest())
        assert len(lr.root.resources) == 6
        rr = await handlers[types.ReadResourceRequest](
            types.ReadResourceRequest(params=types.ReadResourceRequestParams(uri="catia://profiles/summary"))
        )
        assert len(rr.root.contents) == 1
        prof = json.loads(rr.root.contents[0].text)
        assert prof["full"]["tool_count"] == 176
        assert prof["core"]["tool_count"] == 83
        assert isinstance(ReadResourceContents(content="ok", mime_type="text/plain"), ReadResourceContents)

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 3. External STEP audit CLI (catia-mcp audit-step) offline tests
# ---------------------------------------------------------------------------


def test_parse_audit_step_args() -> None:
    opts = _parse_audit_step_args([
        "model.stp",
        "--output-dir", "out",
        "--clearance-threshold", "2.5",
        "--no-fail-on-interference",
        "--json",
    ])
    assert opts.step_path == "model.stp"
    assert opts.output_dir == "out"
    assert opts.clearance_threshold_mm == 2.5
    assert opts.fail_on_interference is False
    assert opts.as_json is True


def test_audit_step_offline_validation_errors(tmp_path: Path) -> None:
    code1, rep1 = audit_step_file(tmp_path / "missing.stp")
    assert code1 == 1 and rep1["code"] == "FILE_NOT_FOUND"

    bad = tmp_path / "notes.txt"
    bad.write_text("hi", encoding="utf-8")
    code2, rep2 = audit_step_file(bad)
    assert code2 == 1 and rep2["code"] == "BAD_EXTENSION"


class _StubTool:
    def __init__(self, payload: dict[str, Any]):
        self._payload = payload

    def execute(self, _name: str, _args: dict[str, Any]) -> dict[str, Any]:
        return self._payload


def _make_fake_server(is_assembly: bool, audit_payload: dict[str, Any] | None = None) -> Any:
    closed: list[str] = []
    docs = [SimpleNamespace(Name="existing.CATPart", FullName="", Close=lambda: closed.append("existing"))]
    opened_doc = SimpleNamespace(
        Name="demo.CATProduct" if is_assembly else "demo.CATPart",
        FullName="",
        Activate=lambda: None,
        Close=lambda: closed.append("opened"),
    )

    class _Docs:
        @property
        def Count(self) -> int:
            return len(docs)

        def Item(self, idx: int) -> Any:
            return docs[idx - 1]

        def Open(self, _path: str) -> Any:
            docs.append(opened_doc)
            return opened_doc

    app = SimpleNamespace(Documents=_Docs())

    def _part_of(doc: Any) -> Any:
        if is_assembly:
            raise ArgumentRejected("not a part", code="PRECONDITION_FAILED", stage="validate")
        return object()

    def _product_of(doc: Any) -> Any:
        if not is_assembly:
            raise ArgumentRejected("not a product", code="PRECONDITION_FAILED", stage="validate")
        return object()

    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        app=app,
        active_document=opened_doc,
        part_of=_part_of,
        product_of=_product_of,
    )
    router: dict[str, Any] = {
        "catia_assembly_audit": _StubTool(audit_payload or {"ok": True, "data": {}}),
        "catia_get_inertia": _StubTool({"ok": True, "data": {"volume_mm3": 1234.5, "area_mm2": 600.0}}),
        "catia_get_bounding_box": _StubTool({"ok": True, "data": {"min": {"x": 0, "y": 0, "z": 0}, "max": {"x": 10, "y": 10, "z": 12}}}),
        "catia_measure_topology": _StubTool({"ok": True, "data": {"faces": 6, "edges": 12, "vertices": 8}}),
    }
    return SimpleNamespace(connection=conn, _tool_router=router, _closed=closed)


def test_audit_step_assembly_exit_codes_and_outputs(tmp_path: Path) -> None:
    stp = tmp_path / "gearbox.stp"
    stp.write_text("ISO-10303-21;", encoding="utf-8")

    int_payload = {
        "ok": True,
        "data": {
            "verdict": "INTERFERENCE",
            "totals": {"instance_count": 2, "unique_parts": 2, "total_volume_mm3": 5000.0},
            "clearance_summary": {"true_interferences": 1, "nominal_fits": 0, "aabb_false_positives_eliminated": 0, "narrowphase_engine": "bvh_triangle"},
        },
    }
    out_dir = tmp_path / "out_int"
    code, rep = audit_step_file(
        stp,
        output_dir=out_dir,
        fail_on_interference=True,
        server_factory=lambda: _make_fake_server(True, int_payload),
    )
    assert code == 2
    assert rep["document_type"] == "assembly"
    assert (out_dir / "gearbox_audit.json").is_file()
    assert "INTERFERENCE" in format_step_audit_summary(rep)

    # With fail_on_interference=False -> exit code 0
    code_ok, _ = audit_step_file(
        stp,
        fail_on_interference=False,
        server_factory=lambda: _make_fake_server(True, int_payload),
    )
    assert code_ok == 0


def test_audit_step_single_part_writes_md_and_json(tmp_path: Path) -> None:
    stp = tmp_path / "bracket.step"
    stp.write_text("ISO-10303-21;", encoding="utf-8")
    out_dir = tmp_path / "out_part"
    code, rep = audit_step_file(
        stp,
        output_dir=out_dir,
        server_factory=lambda: _make_fake_server(False),
    )
    assert code == 0
    assert rep["document_type"] == "part"
    assert rep["inertia"]["volume_mm3"] == 1234.5
    assert (out_dir / "bracket_audit.md").is_file()
    assert (out_dir / "bracket_audit.json").is_file()
    assert "STEP PART AUDIT" in format_step_audit_summary(rep)
