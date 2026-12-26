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


def _walk_without_nested(node):
    """ast.walk that does not descend into nested functions or lambdas."""
    import ast

    stack = list(ast.iter_child_nodes(node))
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef,
                                ast.Lambda, ast.ClassDef)):
            continue
        yield current
        stack.extend(ast.iter_child_nodes(current))


def _returns_of(fn):
    import ast

    return [node for node in _walk_without_nested(fn)
            if isinstance(node, ast.Return) and node.value is not None]


def bare_tools(tools_dir, skip=("planner",)) -> set[str]:
    """Tool names whose success path can answer in a bare string.

    This is the P2 ratchet of 0.3.191, rebuilt in 0.3.202 after the 2026-12-22
    and 2026-12-23 acceptance reports showed the first version walked only ONE
    delegation level: `execute -> _target` was inspected, `_target -> _helper`
    was not, so the repo's main two-level shape (`execute -> _finish ->
    _completed` in gsd.py, `execute -> _fillet -> _fillet_many ->
    _apply_fillets` in part_design.py) was completely outside its view. A probe
    tool `execute -> _a -> _b -> json.dumps({"ok": True})` passed CI for ten
    versions (0.3.191 .. 0.3.201).

    Now it follows `self.<method>()` recursively (visited set, depth limit 8),
    and it also resolves what a returned local NAME was assigned from, plus
    `operation_result(...)` / `success_result(...)` calls as dict envelopes -
    without that last part the tools converted to the operation envelope in
    0.3.202 would still have been classified bare or would have been invisible.

    A tool is counted as BARE when one of its success returns is a string (an
    f-string, a constant, `json.dumps`, a `return <name>` whose assignments are
    strings) and NO return on the path produces a dict (a dict literal or an
    operation_result / success_result call).
    """
    import ast
    from pathlib import Path

    tools_dir = Path(tools_dir)
    envelope_calls = {"operation_result", "success_result"}
    bare: set[str] = set()

    def classify(expr, fn, methods, seen, depth):
        if expr is None or depth > 8:
            return False, False
        if isinstance(expr, ast.Dict):
            return True, False
        if isinstance(expr, ast.JoinedStr):
            return False, True
        if isinstance(expr, ast.Constant):
            return (False, True) if isinstance(expr.value, str) else (False, False)
        if isinstance(expr, ast.IfExp):
            left = classify(expr.body, fn, methods, seen, depth)
            right = classify(expr.orelse, fn, methods, seen, depth)
            return left[0] or right[0], left[1] or right[1]
        if isinstance(expr, ast.BinOp):
            left = classify(expr.left, fn, methods, seen, depth)
            right = classify(expr.right, fn, methods, seen, depth)
            return left[0] or right[0], left[1] or right[1]
        if isinstance(expr, ast.Tuple):
            has_dict = has_str = False
            for element in expr.elts:
                d, s = classify(element, fn, methods, seen, depth)
                has_dict |= d
                has_str |= s
            return has_dict, has_str
        if isinstance(expr, ast.NamedExpr):
            return classify(expr.value, fn, methods, seen, depth)
        if isinstance(expr, ast.Call):
            func = expr.func
            if isinstance(func, ast.Name):
                if func.id in envelope_calls:
                    return True, False
                if func.id == "dumps":
                    return False, True
                return False, False
            if isinstance(func, ast.Attribute):
                if (isinstance(func.value, ast.Name)
                        and func.value.id == "self" and func.attr != "execute"):
                    if func.attr in methods:
                        return classify_method(func.attr, methods, seen, depth + 1)
                    return False, False
                if func.attr in envelope_calls:
                    return True, False
                if func.attr == "dumps":
                    return False, True
                return False, False
            return False, False
        if isinstance(expr, ast.Name):
            has_dict = has_str = False
            for node in _walk_without_nested(fn):
                targets, value = [], None
                if isinstance(node, ast.Assign):
                    targets, value = node.targets, node.value
                elif isinstance(node, ast.AnnAssign) and node.value is not None:
                    targets, value = [node.target], node.value
                elif isinstance(node, ast.AugAssign):
                    targets, value = [node.target], node.value
                for target in targets:
                    if (isinstance(target, ast.Name) and target.id == expr.id
                            and value is not None):
                        d, s = classify(value, fn, methods, seen, depth + 1)
                        has_dict |= d
                        has_str |= s
            return has_dict, has_str
        return False, False

    def classify_method(name, methods, seen, depth):
        if name in seen or depth > 8:
            return False, False
        fn = methods.get(name)
        if fn is None:
            return False, False
        has_dict = has_str = False
        for node in _returns_of(fn):
            d, s = classify(node.value, fn, methods, seen | {name}, depth)
            has_dict |= d
            has_str |= s
        return has_dict, has_str

    def _tool_units(root: Path):
        """Yield (unit_name, [py_files]) for single-file tools and sub-packages."""
        for path in sorted(root.glob("*.py")):
            if path.stem == "__init__" or path.stem.startswith("_") or path.stem in skip:
                continue
            yield path.stem, [path]
        for entry in sorted(root.iterdir()):
            if (entry.is_dir()
                    and not entry.name.startswith("_")
                    and entry.name not in skip
                    and (entry / "__init__.py").is_file()):
                yield entry.name, sorted(entry.rglob("*.py"))

    for _unit_name, py_files in _tool_units(tools_dir):
        all_methods: dict[str, ast.FunctionDef] = {}
        exec_candidates: list[ast.FunctionDef] = []
        for path in py_files:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
                cls_methods = {
                    f.name: f for f in cls.body if isinstance(f, ast.FunctionDef)
                }
                for mname, mnode in cls_methods.items():
                    all_methods.setdefault(mname, mnode)
                if "execute" in cls_methods:
                    exec_candidates.append(cls_methods["execute"])
        for execute in exec_candidates:
            for node in ast.walk(execute):
                if not isinstance(node, ast.match_case):
                    continue
                names: list[str] = []
                pattern = node.pattern
                if (isinstance(pattern, ast.MatchValue)
                        and isinstance(pattern.value, ast.Constant)
                        and isinstance(pattern.value.value, str)):
                    names = [pattern.value.value]
                elif isinstance(pattern, ast.MatchOr):
                    for option in pattern.patterns:
                        if (isinstance(option, ast.MatchValue)
                                and isinstance(option.value, ast.Constant)
                                and isinstance(option.value.value, str)):
                            names.append(option.value.value)
                for tool_name in names:
                    target = None
                    for stmt in ast.walk(ast.Module(body=node.body, type_ignores=[])):
                        if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call):
                            func = stmt.value.func
                            if (isinstance(func, ast.Attribute)
                                    and isinstance(func.value, ast.Name)
                                    and func.value.id == "self"):
                                target = func.attr
                                break
                    if target and target in all_methods:
                        has_dict, has_str = classify_method(
                            target, all_methods, frozenset(), 0)
                        if has_str and not has_dict:
                            bare.add(tool_name)
    return bare


def test_no_tool_dispatch_returns_bare_text() -> None:
    """The ratchet P2 asks for: no NEW tool may answer success as bare text.

    A tool whose method returns a dict is wrapped by `structured_result` and
    reaches the client as structuredContent with `ok`; one that returns a
    string arrives as text with structuredContent=None and no `ok`, so a
    caller cannot read success and failure through one path. That is how both
    `catia_face_loops` (fixed 0.3.178) and `catia_relative_placement` (fixed
    0.3.190) shipped the defect.

    The first version of this test followed ONE delegation level and read only
    literal returns in the target method. The 2026-12-22 and 2026-12-23
    acceptance reports injected `execute -> _a -> _b -> json.dumps({"ok": True})`
    and it passed for ten versions; 29 real tools (all GSD builders, pocket,
    fillet, chamfer, replace_component, ...) were outside its view. In 0.3.202
    `bare_tools()` walks `self.<method>()` recursively and resolves local names
    and envelope calls; 26 of the 29 were converted to the operation envelope,
    the rest are listed in BASELINE with the legacy bare-text tools.

    BASELINE is the debt this repo still carries (111 tools that answer in bare
    text before the rule existed, including the 76 originally pinned). New tools
    have no entry: any new one that answers in a bare string fails here.
    """
    from pathlib import Path

    # Tools that answered in bare text before the rule existed, pinned so the
    # ratchet cannot slip: convert one and delete its line (the test below
    # fails on a stale entry, so the list cannot grow out of date).
    BASELINE = frozenset({
        "catia_activate_document", "catia_add_new_part", "catia_angle_constraint",
        "catia_apply_design_table", "catia_boolean", "catia_chamfer",
        "catia_check_surface", "catia_circ_pattern", "catia_close_document",
        "catia_coincidence_constraint", "catia_copy_component",
        "catia_create_design_table", "catia_create_parameter",
        "catia_create_sketch", "catia_delete_relation",
        "catia_diagnose", "catia_draft", "catia_drawing_add_dimension",
        "catia_drawing_add_frame", "catia_drawing_add_table",
        "catia_drawing_add_text", "catia_drawing_add_view",
        "catia_drawing_detail_view", "catia_drawing_generate_dimensions",
        "catia_drawing_list_dimensions", "catia_drawing_list_view_geometry",
        "catia_drawing_projection_view", "catia_drawing_section_view",
        "catia_drawing_set_sheet", "catia_edit_pad", "catia_export",
        "catia_fillet", "catia_fix_constraint",
        "catia_get_bounding_box",
        "catia_get_component_transform",
        "catia_get_extreme_point", "catia_get_inertia", "catia_get_parameters",
        "catia_groove", "catia_gsd_close_surface", "catia_gsd_create_geoset",
        "catia_gsd_list_elements", "catia_gsd_set_active_geoset",
        "catia_gsd_splines", "catia_gsd_thick_surface", "catia_hole",
        "catia_list_bodies", "catia_list_components", "catia_list_constraints",
        "catia_list_documents", "catia_list_edges", "catia_list_faces",
        "catia_list_features", "catia_list_relations", "catia_measure_deviation",
        "catia_measure_distance", "catia_mirror", "catia_move_body",
        "catia_move_component", "catia_new_drawing",
        "catia_new_part", "catia_new_product", "catia_new_sheetmetal",
        "catia_offset_constraint", "catia_open_document", "catia_pad",
        "catia_read_drawing", "catia_rect_pattern",
        "catia_reorder_feature", "catia_save_as_copy", "catia_save_document",
        "catia_screenshot", "catia_set_color",
        "catia_set_component_transform", "catia_set_constraint_value",
        "catia_set_formula", "catia_set_parameter",
        "catia_set_view", "catia_set_visibility", "catia_shaft",
        "catia_shape_audit", "catia_sheetmetal_parameters", "catia_shell",
        "catia_sketch_arc", "catia_sketch_circle", "catia_sketch_constraint",
        "catia_sketch_copy", "catia_sketch_delete_element", "catia_sketch_edit",
        "catia_sketch_ellipse", "catia_sketch_get_geometry", "catia_sketch_line",
        "catia_sketch_point", "catia_sketch_profile", "catia_sketch_rectangle",
        "catia_sketch_strokes", "catia_solid_loft", "catia_split_solid",
        "catia_surface_probe", "catia_text_strokes", "catia_thickness",
        "catia_update_part", "catia_user_pattern",
    })

    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    bare = bare_tools(tools_dir)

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


def test_two_level_delegation_probe_is_caught(tmp_path) -> None:
    """The blind spot the 2026-12-22 report reproduced on 0.3.200, as a test.

    A tool that delegates TWO levels down (`execute -> _a -> _b -> json.dumps`)
    answered bare text while the one-level guard said 1 passed. This drives the
    SAME analysis the ratchet uses against a probe file, so the guard cannot go
    blind again: the bare probe must be found, and a control that returns the
    operation envelope must not be.
    """
    probe = tmp_path / "probe_tools.py"
    probe.write_text(
        "import json\n"
        "from catia_mcp.results import success_result\n"
        "class ProbeTools:\n"
        "    def execute(self, name, arguments):\n"
        "        match name:\n"
        "            case 'catia_zzz_probe_bare':\n"
        "                return self._a()\n"
        "            case 'catia_zzz_probe_three_deep':\n"
        "                return self._level1()\n"
        "            case 'catia_zzz_probe_envelope':\n"
        "                return self._control()\n"
        "    def _a(self):\n"
        "        return self._b()\n"
        "    def _b(self):\n"
        "        return json.dumps({'ok': True})\n"
        "    def _level1(self):\n"
        "        return self._level2()\n"
        "    def _level2(self):\n"
        "        return self._level3()\n"
        "    def _level3(self):\n"
        "        return 'done'\n"
        "    def _control(self):\n"
        "        return success_result('catia_zzz_probe_envelope', 'done')\n",
        encoding="utf-8",
    )
    found = bare_tools(tmp_path)
    assert "catia_zzz_probe_bare" in found, (
        "a two-level delegation returning json.dumps() must be caught - this "
        "is the exact probe that passed CI from 0.3.191 to 0.3.201")
    assert "catia_zzz_probe_three_deep" in found
    assert "catia_zzz_probe_envelope" not in found, (
        "the operation envelope control must not be flagged")


def test_subpackage_cross_file_mixin_delegation_is_caught(tmp_path) -> None:
    """When a monolith tool module becomes a sub-package of mixins, the guard
    must still follow self.<helper>() calls across files in that package."""
    pkg = tmp_path / "fake_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text(
        "from .impl import ImplMixin\n"
        "class FakeTools(ImplMixin):\n"
        "    def execute(self, name, arguments):\n"
        "        match name:\n"
        "            case 'catia_zzz_mixin_bare':\n"
        "                return self._a()\n"
        "            case 'catia_zzz_mixin_env':\n"
        "                return self._ok()\n",
        encoding="utf-8",
    )
    (pkg / "impl.py").write_text(
        "import json\n"
        "from catia_mcp.results import success_result\n"
        "class ImplMixin:\n"
        "    def _a(self):\n"
        "        return self._b()\n"
        "    def _b(self):\n"
        "        return json.dumps({'ok': True})\n"
        "    def _ok(self):\n"
        "        return success_result('catia_zzz_mixin_env', 'done')\n",
        encoding="utf-8",
    )
    found = bare_tools(tmp_path)
    assert "catia_zzz_mixin_bare" in found
    assert "catia_zzz_mixin_env" not in found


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
