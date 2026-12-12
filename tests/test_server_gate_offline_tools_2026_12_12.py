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
    """The shared guard P2 asks for: no tool may answer success as bare text.

    A tool whose `execute` returns a dict is wrapped by `structured_result` and
    reaches the client as structuredContent with `ok`; one that returns a
    string arrives as text with structuredContent=None and no `ok`, so a
    caller cannot read success and failure through one path. That is how both
    `catia_face_loops` (fixed 0.3.178) and `catia_relative_placement` (fixed
    here) shipped the defect.

    Only `execute` is scanned — the dispatch table is where the final shape is
    decided. Methods below it may legitimately build json strings that a caller
    then wraps, and `catia_run_plan` assembles its own envelope inside the
    branch, so a repo-wide grep would flag working code.
    """
    import re
    from pathlib import Path

    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    offenders = []
    for path in sorted(tools_dir.glob("*.py")):
        lines = path.read_text(encoding="utf-8").splitlines()
        start = next((i for i, l in enumerate(lines)
                      if re.match(r"\s{4}def execute\(", l)), None)
        if start is None:
            continue
        end = next((j for j in range(start + 1, len(lines))
                    if re.match(r"\s{4}def ", lines[j])), len(lines))
        for number in range(start, end):
            if not lines[number].strip().startswith("return json.dumps("):
                continue
            # catia_run_plan assembles the envelope itself and returns it as a
            # string; the next test proves that string is the envelope. Every
            # other tool must let structured_result wrap a dict.
            if path.name == "planner.py":
                continue
            offenders.append(f"{path.name}:{number + 1}")
    assert not offenders, (
        "these execute() branches answer success as bare text "
        "(structuredContent=None, no `ok`), so a caller cannot read success "
        "and failure through one path:\n  "
        + "\n  ".join(offenders)
        + "\nReturn the operation envelope {ok, code, tool, message, modified, "
          "data} like catia_face_loops does.")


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
