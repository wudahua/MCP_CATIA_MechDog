# -*- coding: utf-8 -*-
"""Wave 1B envelope regression tests (2026-12-26).

Verifies that:
1. Migrated query, inspection, and measurement tools return the unified
   operation envelope through ``CATIAMCPServer._execute_tool`` (``ok=True``,
   ``code='OK'``, ``structuredContent`` populated, ``data`` structured).
2. ``catia_run_plan`` step output references (``$<step_id>.data.<path>``)
   consume Wave 1B structured dicts cleanly.
3. ``catia_run_plan._measure_part`` unwraps ``catia_get_inertia``'s
   ``success_result`` envelope.
4. Non-empty ``warnings`` returned inside a ``success_result`` dict are
   propagated to ``entry['warnings']`` and ``step_warnings``.
"""
from __future__ import annotations

from types import SimpleNamespace

from catia_mcp.results import success_result
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.planner import PlannerTools


class _StubConnection:
    def ensure_connected(self) -> None:
        return None


def _build_server_with_stub(tool_attr: str, handler_fn) -> CATIAMCPServer:
    srv = CATIAMCPServer()
    stub = _StubConnection()
    srv.connection = stub
    mod = getattr(srv, tool_attr)
    mod.conn = stub
    mod.execute = handler_fn
    return srv


def test_wave1b_server_structured_content_envelope() -> None:
    srv = CATIAMCPServer()
    stub = _StubConnection()
    srv.connection = stub

    # Real DocumentTools._list_documents with empty Documents collection
    srv.document_tools.conn = SimpleNamespace(
        ensure_connected=lambda: None,
        documents=SimpleNamespace(Count=0, Item=lambda i: None),
        component_usage=lambda: {},
    )
    res_docs = srv._execute_tool("catia_list_documents", {})
    assert res_docs.isError is not True
    sc = res_docs.structuredContent
    assert sc is not None and sc["ok"] is True and sc["code"] == "OK"
    assert sc["tool"] == "catia_list_documents"
    assert sc["data"] == {"documents": [], "count": 0}
    assert sc["effects"]["modified"] is False

    # Real AssemblyTools._list_constraints when Connections fails (unknown != 0)
    class _UnreadableProduct:
        def Connections(self, name: str):
            raise RuntimeError("E_FAIL")

    srv.assembly_tools.conn = SimpleNamespace(
        ensure_connected=lambda: None,
        get_active_product=lambda: _UnreadableProduct(),
    )
    res_cst = srv._execute_tool("catia_list_constraints", {})
    assert res_cst.isError is not True
    sc_cst = res_cst.structuredContent
    assert sc_cst is not None and sc_cst["ok"] is True and sc_cst["code"] == "OK"
    assert sc_cst["data"]["readable"] is False
    assert sc_cst["data"]["count"] is None


def test_success_result_carries_warnings() -> None:
    env = success_result(
        "catia_check_surface",
        "Check complete",
        data={"triangles": 10},
        modified=False,
        warnings=["Visible GSD set included."],
    )
    assert env["ok"] is True
    assert env["code"] == "OK"
    assert env["effects"]["modified"] is False
    assert env["warnings"] == ["Visible GSD set included."]


def test_planner_consumes_wave1b_data_refs_and_propagates_warnings() -> None:
    seen: dict[str, dict] = {}

    class _FakeHandler:
        def execute(self, name: str, args: dict):
            seen[name] = dict(args)
            if name == "catia_get_parameters":
                return success_result(
                    "catia_get_parameters",
                    "1 parameter(s) found.",
                    data={"parameters": [{"name": "Height", "value": 42.0}], "count": 1},
                    modified=False,
                    warnings=["Parameter units read in mm."],
                )
            if name == "catia_set_parameter":
                return success_result(
                    "catia_set_parameter",
                    f"Parameter '{args['name']}' changed.",
                    data={"name": args["name"], "value": args["value"]},
                    modified=True,
                )
            if name == "catia_get_inertia":
                return success_result(
                    "catia_get_inertia",
                    "Inertia measured.",
                    data={
                        "volume_mm3": 1000.0,
                        "area_mm2": 600.0,
                        "center_of_gravity_mm": {"x": 5.0, "y": 5.0, "z": 5.0},
                    },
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
        "catia_get_parameters": fake,
        "catia_set_parameter": fake,
        "catia_get_inertia": fake,
    })
    planner._snapshot_names = lambda: None
    planner._is_product_document = lambda doc: False
    planner._named_document = lambda name: None

    res = planner.execute(
        "catia_run_plan",
        {
            "steps": [
                {"id": "p", "tool": "catia_get_parameters", "args": {}},
                {
                    "id": "s",
                    "tool": "catia_set_parameter",
                    "args": {
                        "name": "$p.data.parameters.0.name",
                        "value": "$p.data.parameters.0.value",
                    },
                },
            ],
            "auto_save": False,
            "measure": True,
        },
    )
    assert res["ok"] is True, res
    assert seen["catia_set_parameter"] == {"name": "Height", "value": 42.0}
    step0 = res["data"]["steps"][0]
    assert step0["warnings"] == ["Parameter units read in mm."]
    assert res["data"]["measurements"]["volume_mm3"] == 1000.0
    assert res["data"]["measurements"]["cog"] == [5.0, 5.0, 5.0]

    res_sum = planner.execute(
        "catia_run_plan",
        {
            "steps": [
                {"id": "p", "tool": "catia_get_parameters", "args": {}},
            ],
            "auto_save": False,
            "measure": False,
            "summary": True,
        },
    )
    assert res_sum["ok"] is True, res_sum
    assert res_sum["data"]["step_warnings"] == [
        {
            "index": 1,
            "tool": "catia_get_parameters",
            "message": "Parameter units read in mm.",
        }
    ]


def test_export_schema_includes_dxf_and_pdf_format() -> None:
    from catia_mcp.tools.export import ExportTools

    defs = {t["name"]: t for t in ExportTools(connection=None).get_tool_definitions()}
    fmt_enum = defs["catia_export"]["inputSchema"]["properties"]["format"]["enum"]
    assert "dxf" in fmt_enum and "pdf" in fmt_enum


def test_export_refuses_when_catia_writes_no_file(tmp_path) -> None:
    import pytest
    from pathlib import Path
    from catia_mcp.results import CodedError
    from catia_mcp.tools.export import ExportTools

    class _SilentDoc:
        def ExportData(self, path: str, fmt: str) -> None:
            return None

    class _WritingDoc:
        def ExportData(self, path: str, fmt: str) -> None:
            Path(path).write_bytes(b"%PDF-1.4\n%fake\n")

    missing = tmp_path / "missing.pdf"
    tools_silent = ExportTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=_SilentDoc(),
        app=SimpleNamespace(DisplayFileAlerts=True),
    ))
    with pytest.raises(CodedError) as caught:
        tools_silent._export(str(missing), "pdf")
    assert caught.value.code == "EXPORT_FILE_MISSING"
    assert caught.value.modified is False
    assert "dxf" in str(caught.value).lower()

    written = tmp_path / "ok.pdf"
    tools_ok = ExportTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=_WritingDoc(),
        app=SimpleNamespace(DisplayFileAlerts=True),
    ))
    msg = tools_ok._export(str(written), "pdf")["message"]
    assert "Exported to" in msg and "bytes)" in msg


def test_fillet_single_edge_accepts_budget_override() -> None:
    import inspect
    from catia_mcp.tools.part_design import PartDesignTools

    sig = inspect.signature(PartDesignTools._fillet_one)
    assert "budget_override" in sig.parameters
    src = inspect.getsource(PartDesignTools._fillet_impl)
    assert "budget_override=float(" in src
    src_one = inspect.getsource(PartDesignTools._fillet_one)
    assert "if budget_override is not None" in src_one
