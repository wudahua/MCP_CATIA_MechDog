# -*- coding: utf-8 -*-
"""The README's tool counts have to be the tool counts.

v0.3.2 shipped with three different numbers for the same thing: the header said
"87 tools", the group table summed to 86, and the server actually registered 94.
A user installing that release reported it - and it matters, because the whole
point of this project is "verification first", so a README that miscounts the
toolset is the one kind of wrong number a plan author will act on.

These tests read the README and compare it with the live tool definitions, so the
next tool that gets added fails the suite until the tables catch up.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

# README group label -> the Tools class that actually owns those tools.
MODULES: dict[str, tuple[str, str]] = {
    "Document": ("catia_mcp.tools.document", "DocumentTools"),
    "Sketcher": ("catia_mcp.tools.sketcher", "SketcherTools"),
    "Part Design": ("catia_mcp.tools.part_design", "PartDesignTools"),
    "Generative Shape Design": ("catia_mcp.tools.gsd", "GSDTools"),
    "Assembly": ("catia_mcp.tools.assembly", "AssemblyTools"),
    "Appearance": ("catia_mcp.tools.appearance", "AppearanceTools"),
    "Measurement": ("catia_mcp.tools.measurement", "MeasurementTools"),
    "Export": ("catia_mcp.tools.export", "ExportTools"),
    "Knowledge": ("catia_mcp.tools.knowledge", "KnowledgeTools"),
    "Drawing": ("catia_mcp.tools.drawing", "DraftingTools"),
    "Planner": ("catia_mcp.tools.planner", "PlannerTools"),
    "Diagnostics": ("catia_mcp.tools.diagnostics", "DiagnosticsTools"),
    "Blueprint": ("catia_mcp.tools.blueprint", "BlueprintTools"),
    "Sheet Metal": ("catia_mcp.tools.sheetmetal", "SheetMetalTools"),
}

ROW = re.compile(r"^\|\s*([A-Za-z][A-Za-z ]*?)\s*\|\s*\*{0,2}(\d+)\*{0,2}\s*\|")


ROOT = Path(__file__).resolve().parent.parent


def readme_text() -> str:
    """The FULL reference, which is the English file since 0.3.146.

    README.md became the Chinese entry page, and it deliberately does not carry
    the per-tool history this file checks (a translated copy of 2 600 lines would
    drift from the measurements it quotes). README.en.md is the same document it
    always was, so every assertion below keeps its evidence.
    """
    return (ROOT / "README.en.md").read_text(encoding="utf-8")


def chinese_readme_text() -> str:
    """The entry page, which is what a reader lands on."""
    return (ROOT / "README.md").read_text(encoding="utf-8")


def live_counts() -> dict[str, int]:
    out: dict[str, int] = {}
    for label, (module, cls) in MODULES.items():
        factory = getattr(importlib.import_module(module), cls)
        out[label] = len(factory(connection=None).get_tool_definitions())
    return out


def section(text: str, heading: str, stop: str = r"^#{2,4} ") -> str:
    """The body of a markdown section, up to the next heading.

    ``stop`` is the heading pattern that ends the section; the Added section
    contains a level-4 sub-heading, so it passes a level-2/3 pattern to keep it.
    """
    start = text.index(heading) + len(heading)
    rest = text[start:]
    match = re.search(stop, rest, re.M)
    return rest[: match.start()] if match else rest


def test_the_header_count_is_the_real_tool_count():
    live = live_counts()
    claimed = int(re.search(r"\*\*(\d+) tools\*\*", readme_text()).group(1))
    assert claimed == sum(live.values()), (
        f"README says {claimed} tools, the server registers {sum(live.values())}"
    )


def test_the_group_table_matches_module_by_module():
    table = section(readme_text(), "## Tool reference")
    documented = {}
    for line in table.splitlines():
        match = ROW.match(line)
        if match:
            documented[match.group(1).strip()] = int(match.group(2))

    live = live_counts()

    unknown = set(documented) - set(MODULES)
    assert not unknown, f"README lists groups with no module behind them: {unknown}"
    missing = set(MODULES) - set(documented)
    assert not missing, f"README is missing these groups: {missing}"

    wrong = {k: (documented[k], live[k]) for k in MODULES if documented[k] != live[k]}
    assert not wrong, "group counts (README, actual) disagree: " + repr(wrong)


def test_the_group_table_adds_up_to_the_header():
    """The version of this that shipped: header 87, table 86, actual 94."""
    table = section(readme_text(), "## Tool reference")
    documented = [int(m.group(2)) for line in table.splitlines()
                  if (m := ROW.match(line))]

    claimed = int(re.search(r"\*\*(\d+) tools\*\*", readme_text()).group(1))
    assert sum(documented) == claimed


def test_the_added_section_lists_as_many_tools_as_it_claims():
    """It said "Added (5 tools)" while the fork had added twelve."""
    body = section(readme_text(), "### Added", stop=r"^#{2,3} ")
    claimed = int(re.search(r"\((\d+) tools over upstream\)", body).group(1))
    listed = re.findall(r"^\| `(catia_[a-z0-9_]+)`", body, re.M)

    assert len(listed) == claimed, (
        f"heading claims {claimed} added tools, {len(listed)} are listed: {listed}"
    )
    assert len(set(listed)) == len(listed), "the same tool is listed twice"


def test_the_spec_subsection_heading_matches_its_rows():
    """It said "(8 tools)" while eleven rows were listed below it.

    The outer "### Added" heading is guarded above, but it stops at a level-3
    heading - which let the level-4 subsection drift unnoticed while 0.3.4 / 0.3.5
    / 0.3.8 added tools to it.
    """
    body = section(readme_text(), "#### Added while building parts from a spec")
    claimed = int(re.search(r"\((\d+) tools\)", body).group(1))
    listed = re.findall(r"^\| `(catia_[a-z0-9_]+)`", body, re.M)

    assert len(listed) == claimed, (
        f"subsection heading claims {claimed} tools, {len(listed)} are listed: {listed}"
    )


def test_the_readme_states_the_version_the_package_reports():
    """A visitor reads the intro line to know which release this page describes."""
    import catia_mcp

    head = readme_text().splitlines()[:5]
    stated = [m.group(1) for line in head if (m := re.match(r"\*\*(\d+\.\d+\.\d+)\*\*", line))]
    assert stated, "the intro no longer states a version under the title"
    assert stated[0] == catia_mcp.__version__, (
        f"README advertises {stated[0]}, the package reports {catia_mcp.__version__}"
    )


def test_the_server_reports_its_own_version_not_the_dependency_version():
    """serverInfo used to carry the mcp library's version (1.30.0) for a 0.3.2 server."""
    import catia_mcp
    from catia_mcp.server import CATIAMCPServer

    server = CATIAMCPServer().server
    assert server.version == catia_mcp.__version__


def test_setup_sh_installs_this_fork_not_upstream():
    """The script cloned daiemon12/catia-v5-mcp-server - the 98-tool upstream."""
    root = Path(__file__).resolve().parent.parent
    script = (root / "setup.sh").read_text(encoding="utf-8")

    clone_lines = [ln for ln in script.splitlines() if "git clone" in ln]
    assert clone_lines, "setup.sh no longer clones anything - did it change shape?"
    for line in clone_lines:
        assert "wudahua/MCP_CATIA_MechDog" in line, line
        assert "daiemon12/catia-v5-mcp-server" not in line, line

    assert "MCP_CATIA_MechDog" in script.split("INSTALL_DIR=")[1].splitlines()[0]

def test_the_chinese_entry_page_states_the_real_tool_count():
    """Two READMEs, one number: a translated page that miscounts is the same
    defect the header had in v0.3.2, only in the file more people read."""
    text = chinese_readme_text()
    claimed = int(re.search(r"\*\*(\d+)\s*个工具\*\*", text).group(1))
    live = sum(live_counts().values())
    assert claimed == live, f"README.md says {claimed} tools, the server has {live}"
    rows = [int(match.group(2)) for line in text.splitlines()
            if (match := ROW.match(line))]
    assert rows, "the Chinese README has no group table with counts"
    assert sum(rows) == claimed, (
        f"the Chinese group table sums to {sum(rows)}, the header says {claimed}")


def test_the_chinese_readme_states_the_package_version():
    """Keep README.md title, badge, and intro version/tool count in lockstep with __version__."""
    import catia_mcp

    text = chinese_readme_text()
    ver = catia_mcp.__version__
    live = sum(live_counts().values())

    first_line = text.splitlines()[0].strip()
    assert first_line == f"# MCP_CATIA_MechDog {ver}", first_line
    assert f"version-{ver}-" in text, f"README.md badge missing version-{ver}-"
    intro = re.search(r"当前正式版 \*\*(\d+\.\d+\.\d+)\*\*", text)
    assert intro and intro.group(1) == ver, f"README.md intro version mismatch: {intro}"
    intro_tools = re.search(r"当前正式版 \*\*\d+\.\d+\.\d+\*\*[^\n]*?公开工具 \*\*(\d+)\*\*", text)
    assert intro_tools and int(intro_tools.group(1)) == live, (
        f"README.md intro tool count mismatch: {intro_tools} vs live {live}"
    )


def test_docs_do_not_claim_unconditional_zero_skipped():
    """Keep README/CHANGELOG honest about clean-checkout skips for external fixtures."""
    zh = chinese_readme_text()
    en = readme_text()
    for name, text in (("README.md", zh), ("README.en.md", en)):
        assert "0 skipped" not in text.lower(), f"{name} must not claim unconditional '0 skipped'"
        assert "全绿" not in text or "离线测试" not in text.split("全绿")[0][-40:], (
            f"{name} must not call offline test suite unconditionally '全绿'"
        )

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    cutoff = changelog.index("## [1.15.0]")
    recent = changelog[:cutoff]
    for line in recent.splitlines():
        if "(0 failed, 0 skipped)" in line.lower():
            raise AssertionError(
                f"Recent CHANGELOG line claims unconditional '(0 failed, 0 skipped)': {line}"
            )


def test_no_personal_workbuddy_drive_paths_in_code_or_scripts():
    """Prevent reintroducing author-local personal drive/user paths in shipped code/scripts."""
    shipped_pat = re.compile(r"[A-Za-z]:[\\/]+WorkBuddy|[A-Za-z]:[\\/]+Users[\\/]+(?!\.\.\.)", re.I)
    tests_pat = re.compile(r"[A-Za-z]:[\\/]+WorkBuddy|[A-Za-z]:[\\/]+Users[\\/]+(?!me[\\/])", re.I)
    hits: list[str] = []
    for sub in ("catia_mcp", "tests", "scripts", "examples", "benchmarks"):
        base = ROOT / sub
        if not base.is_dir():
            continue
        pat = tests_pat if sub == "tests" else shipped_pat
        for p in sorted(base.rglob("*")):
            if "__pycache__" in p.parts or not p.is_file() or p.suffix not in (".py", ".md"):
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            for idx, ln in enumerate(text.splitlines(), 1):
                if pat.search(ln):
                    hits.append(f"{p.relative_to(ROOT)}:{idx}: {ln.strip()}")
    assert not hits, "Found personal local drive/user absolute paths:\n" + "\n".join(hits)


def test_crosscad_profile_versions_consistent_across_tools_and_readmes():
    """Keep CrossCAD-IR Profile version lists aligned with SUPPORTED_EXPORT_SCHEMA_VERSIONS."""
    from catia_mcp.crosscad.exporter import SUPPORTED_EXPORT_SCHEMA_VERSIONS
    from catia_mcp.server import CATIAMCPServer

    expected_full = set(SUPPORTED_EXPORT_SCHEMA_VERSIONS)
    expected_minor = {v.split("/", 1)[-1] for v in SUPPORTED_EXPORT_SCHEMA_VERSIONS}
    latest_minor = max(expected_minor, key=lambda s: tuple(int(p) for p in s.split(".")))

    srv = CATIAMCPServer()
    info = srv._tool_router["catia_server_info"].execute("catia_server_info", {})
    assert set(info["data"]["crosscad"]["profiles_supported"]) == expected_minor

    planner_defs = {
        d["name"]: d for d in srv._tool_router["catia_execute_ir"].get_tool_definitions()
    }
    export_enum = set(
        planner_defs["catia_export_ir"]["inputSchema"]["properties"]["schema_version"]["enum"]
    )
    assert export_enum == expected_full

    exec_desc = planner_defs["catia_execute_ir"]["description"]
    for ver in sorted(expected_minor):
        assert ver in exec_desc, f"catia_execute_ir description missing Profile {ver}: {exec_desc}"

    zh = chinese_readme_text()
    assert latest_minor in zh, f"README.md missing latest Profile {latest_minor}"

    en = readme_text()
    exec_rows = [ln for ln in en.splitlines() if ln.startswith("| `catia_execute_ir` |")]
    assert len(exec_rows) == 1, f"Expected 1 catia_execute_ir row in README.en.md, got {len(exec_rows)}"
    for ver in sorted(expected_minor):
        assert ver in exec_rows[0], f"README.en.md catia_execute_ir row missing {ver}: {exec_rows[0]}"


