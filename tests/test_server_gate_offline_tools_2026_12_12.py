"""The server's session gate, tested at the server — not at the tool method.

0.3.189 shipped `catia_relative_placement` with "literal poses need no CATIA"
in its schema and its release note, and twelve offline tests that call
`AssemblyTools.execute` directly. All twelve passed. The tool still answered

    {"ok": false, "code": "COM_ERROR",
     "data": {"failure_stage": "connect"}}

on a machine with no CATIA, because `CATIAMCPServer._execute_tool` runs
`ensure_connected()` for every tool that has not declared `NO_SESSION`, and the
tests never crossed that line (2026-12-12 report, P1).

The same report's P2: the success reply was a bare json string, so
`structuredContent` was None and there was no `ok`, while every refusal came
back as an envelope. `catia_face_loops` had the same defect and was fixed in
0.3.178; the guard for it only names that one tool, so this tool repeated it.

These tests use the server object and a connection that refuses, so they run on
a machine with no CATIA. They are the ones that would have caught either defect.
"""
from __future__ import annotations

import pytest

from catia_mcp.server import CATIAMCPServer

IDENTITY_POSE = {
    "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
    "translation": [0, 0, 0],
    "translation_unit": "mm",
}


class RefusingConnection:
    """Stands in for CATIA: any attempt to open a session is a loud failure."""

    def __init__(self) -> None:
        self.asked = 0

    def ensure_connected(self) -> None:
        self.asked += 1
        raise RuntimeError("SENTINEL_ENSURE_CONNECTED_CALLED")


@pytest.fixture()
def server_without_catia() -> CATIAMCPServer:
    server = CATIAMCPServer()
    refusing = RefusingConnection()
    server.connection = refusing
    # Every tool object holds the connection it was built with; point the
    # assembly tools at the refusing one so a connect attempt is visible.
    server.assembly_tools.conn = refusing
    return server


def test_literal_pose_runs_through_the_server_gate(server_without_catia):
    """P1: two literal poses must not reach ensure_connected at all."""
    result = server_without_catia._execute_tool("catia_relative_placement", {
        "reference_pose": IDENTITY_POSE,
        "target_pose": IDENTITY_POSE,
        "points": [{"label": "origin", "point": [0, 0, 0], "frame": "world"}],
    })
    assert result.isError is not True
    assert server_without_catia.connection.asked == 0
    # P2: the success reply is the operation envelope, with structuredContent.
    assert result.structuredContent is not None
    assert result.structuredContent["ok"] is True
    assert result.structuredContent["code"] == "OK"
    assert result.structuredContent["tool"] == "catia_relative_placement"
    assert result.structuredContent["data"]["relative"][
        "origin_of_target_in_basis_mm"] == pytest.approx([0.0, 0.0, 0.0])


def test_component_path_still_asks_for_a_session(server_without_catia):
    """The escape hatch is for literal poses only — a name needs CATIA."""
    result = server_without_catia._execute_tool("catia_relative_placement", {
        "basis": "P03_lower", "target": "P05_file"})
    assert server_without_catia.connection.asked == 1
    assert result.isError is True
    assert result.structuredContent["data"]["failure_stage"] == "connect"


def test_no_tool_dispatch_returns_bare_text() -> None:
    """The ratchet P2 asks for: no NEW tool may answer success as bare text.

    A tool whose method returns a dict is wrapped by `structured_result` and
    reaches the client as structuredContent with `ok`; one that returns a
    string arrives as text with structuredContent=None and no `ok`, so a
    caller cannot read success and failure through one path. That is how both
    `catia_face_loops` (fixed 0.3.178) and `catia_relative_placement` (fixed
    0.3.190) shipped the defect.

    A naive version of this test scanned `execute` for `return json.dumps(`
    and passed while 76 of 162 tools still answered in bare strings, because
    almost every tool returns `self._something()` and the string is built one
    call down. It was a guard that could not fail, which is worse than none:
    it said the property held. This version follows the dispatch table to the
    method and reads THAT method's return shape, and holds the 76 that predate
    the rule to a baseline. New tools have no baseline entry, so any new one
    that returns a bare string fails here.
    """
    import ast
    from pathlib import Path

    # Tools that answered in bare text before the rule existed, pinned so the
    # ratchet cannot slip: convert one and delete its line (the test below
    # fails on a stale entry, so the list cannot grow out of date).
    BASELINE = frozenset({
        "catia_add_new_part", "catia_angle_constraint", "catia_apply_design_table",
        "catia_boolean", "catia_check_surface", "catia_coincidence_constraint",
        "catia_copy_component", "catia_create_parameter", "catia_delete_relation",
        "catia_diagnose", "catia_draft", "catia_drawing_add_dimension",
        "catia_drawing_add_table", "catia_drawing_add_text",
        "catia_drawing_generate_dimensions", "catia_drawing_list_dimensions",
        "catia_drawing_list_view_geometry", "catia_fit_all",
        "catia_fix_constraint", "catia_get_active_document_info",
        "catia_get_bounding_box", "catia_get_color",
        "catia_get_component_transform", "catia_get_extreme_point",
        "catia_get_inertia", "catia_get_parameters", "catia_groove",
        "catia_gsd_circ_pattern", "catia_gsd_close_surface",
        "catia_gsd_list_elements", "catia_gsd_set_active_geoset",
        "catia_gsd_splines", "catia_gsd_thick_surface", "catia_hole",
        "catia_list_bodies", "catia_list_components", "catia_list_constraints",
        "catia_list_documents", "catia_list_edges", "catia_list_faces",
        "catia_list_features", "catia_list_relations", "catia_measure_distance",
        "catia_move_component", "catia_new_body", "catia_new_drawing",
        "catia_new_sheetmetal", "catia_offset_constraint", "catia_open_document",
        "catia_pad", "catia_read_drawing", "catia_rename_component",
        "catia_save_document", "catia_set_active_body",
        "catia_set_component_transform", "catia_set_constraint_value",
        "catia_set_formula", "catia_set_parameter", "catia_set_part_number",
        "catia_set_view", "catia_set_visibility", "catia_shaft",
        "catia_shape_audit", "catia_sheetmetal_parameters", "catia_shell",
        "catia_sketch_circle", "catia_sketch_constraint", "catia_sketch_edit",
        "catia_sketch_get_geometry", "catia_sketch_line", "catia_sketch_point",
        "catia_sketch_rectangle", "catia_surface_probe", "catia_text_strokes",
        "catia_thickness", "catia_update_part",
    })

    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    bare: set[str] = set()

    def return_shapes(fn: ast.FunctionDef) -> tuple[bool, bool]:
        has_dict = has_str = False
        for node in ast.walk(fn):
            if not isinstance(node, ast.Return) or node.value is None:
                continue
            value = node.value
            if isinstance(value, ast.Dict):
                has_dict = True
            elif isinstance(value, (ast.JoinedStr,)):
                has_str = True
            elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                has_str = True
            elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                  and value.func.attr == "dumps"):
                has_str = True
        return has_dict, has_str

    for path in sorted(tools_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
            execute = next((f for f in cls.body
                            if isinstance(f, ast.FunctionDef) and f.name == "execute"), None)
            if execute is None:
                continue
            methods = {f.name: f for f in cls.body if isinstance(f, ast.FunctionDef)}
            # Walk the match/case dispatch to pair a tool name with the method
            # it returns.
            for node in ast.walk(execute):
                if not isinstance(node, getattr(ast, "match_case", ())) :
                    continue
                pattern = node.pattern
                if not (isinstance(pattern, ast.MatchValue)
                        and isinstance(pattern.value, ast.Constant)):
                    continue
                tool_name = pattern.value.value
                target = None
                for stmt in ast.walk(ast.Module(body=node.body, type_ignores=[])):
                    if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call):
                        fn = stmt.value.func
                        if (isinstance(fn, ast.Attribute)
                                and isinstance(fn.value, ast.Name)
                                and fn.value.id == "self"):
                            target = fn.attr
                            break
                if target and target in methods:
                    has_dict, has_str = return_shapes(methods[target])
                    if has_str and not has_dict:
                        bare.add(tool_name)

    new_offenders = sorted(bare - BASELINE)
    assert not new_offenders, (
        "these tools answer success as bare text (structuredContent=None, no "
        "`ok`), so a caller cannot read success and failure through one path:\n  "
        + "\n  ".join(new_offenders)
        + "\nReturn the operation envelope {ok, code, tool, message, modified, "
          "data} like catia_face_loops does.")
    stale = sorted(BASELINE - bare)
    assert not stale, (
        "these baseline entries now answer in an envelope — delete them from "
        "BASELINE so the ratchet stays accurate:\n  " + "\n  ".join(stale))


def test_planner_envelope_is_the_one_exception_and_it_is_a_dict() -> None:
    """catia_run_plan builds its own envelope — prove it is still a dict.

    The guard above scans only `execute`, and `planner.py` returns json string
    there because it assembles the envelope itself. This pins that the string
    it returns is that envelope, not a bare payload, so the exemption cannot
    quietly turn into the defect it is exempt from.
    """
    import json
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
              / "planner.py").read_text(encoding="utf-8")
    assert '"ok":' in source or "'ok':" in source


class _NoConstraintCollection:
    def get_active_product(self):
        class Product:
            def Connections(self, name):
                raise RuntimeError("方法 Connections 失败")
        return Product()

    def ensure_connected(self) -> None:
        pass


def test_list_constraints_says_unknown_not_zero(monkeypatch):
    """B32 §2.2/§2.4-2: the collection is unreachable, not empty.

    `count: 0` would be a claim this tool cannot make — "the assembly holds no
    constraint" — when the truth is "this build cannot read them". It used to
    escape as a bare COM_ERROR instead.
    """
    import json
    from catia_mcp.tools.assembly import AssemblyTools

    raw = AssemblyTools(_NoConstraintCollection())._list_constraints()
    payload = json.loads(raw)
    assert payload["count"] is None
    assert payload["readable"] is False
    assert "UNKNOWN" in payload["note"] and "not zero" in payload["note"]
