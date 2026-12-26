"""Regression tests for v0.5.1 onboarding CLI, examples, workflows, and doc cleanup."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from catia_mcp import cli
from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_write_client_config_creates_merges_backs_up_and_guards_errors(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "mcp.json"

    # Dry-run must leave disk untouched.
    dry = cli.write_client_config("cursor", profile="solid", config_path=str(target), dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["written"] is False
    assert not target.exists()

    # Fresh file creation.
    created = cli.write_client_config("cursor", profile="solid", config_path=str(target))
    assert created["ok"] is True
    assert created["written"] is True
    assert created["backup_path"] is None
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["mcpServers"]["catia-v5"]["args"] == ["-m", "catia_mcp.cli", "--profile", "solid"]

    # Merge preserves sibling servers and unrelated top-level keys, and creates a backup.
    data["theme"] = "dark"
    data["mcpServers"]["other-mcp"] = {"command": "node", "args": ["index.js"]}
    target.write_text(json.dumps(data, indent=2), encoding="utf-8")

    merged = cli.write_client_config(
        "cursor",
        profile="assembly",
        config_path=str(target),
        server_name="catia-mech",
    )
    assert merged["ok"] is True
    assert merged["backup_path"] is not None
    assert Path(merged["backup_path"]).is_file()
    updated = json.loads(target.read_text(encoding="utf-8"))
    assert updated["theme"] == "dark"
    assert updated["mcpServers"]["other-mcp"] == {"command": "node", "args": ["index.js"]}
    assert updated["mcpServers"]["catia-v5"]["args"] == ["-m", "catia_mcp.cli", "--profile", "solid"]
    assert updated["mcpServers"]["catia-mech"]["args"] == [
        "-m",
        "catia_mcp.cli",
        "--profile",
        "assembly",
    ]

    # Invalid existing JSON is never clobbered.
    broken = tmp_path / "broken.json"
    broken.write_text("{not-json", encoding="utf-8")
    bad = cli.write_client_config("claude", config_path=str(broken))
    assert bad["ok"] is False
    assert bad["written"] is False
    assert broken.read_text(encoding="utf-8") == "{not-json"

    # Generic client requires explicit --config-path.
    generic = cli.write_client_config("generic")
    assert generic["ok"] is False
    assert "--config-path" in generic["error"]


def test_cli_init_subcommand_writes_config_json(tmp_path: Path, capsys) -> None:
    target = tmp_path / "workbuddy.mcp.json"
    try:
        cli.main(
            [
                "init",
                "--client",
                "cursor",
                "--profile",
                "core",
                "--config-path",
                str(target),
                "--json",
            ]
        )
    except SystemExit as exc:
        assert exc.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["write_result"]["written"] is True
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written["mcpServers"]["catia-v5"]["args"] == ["-m", "catia_mcp.cli", "--profile", "core"]


def test_industrial_examples_are_valid_locale_independent_plans() -> None:
    examples_dir = REPO_ROOT / "examples"
    files = sorted(examples_dir.glob("*.json"))
    assert [p.name for p in files] == [
        "01_motor_flange.json",
        "02_l_bracket_with_mount_holes.json",
        "03_stepped_bearing_housing.json",
    ]

    readme_text = (examples_dir / "README.md").read_text(encoding="utf-8")
    server = CATIAMCPServer()
    planner = server._tool_router["catia_run_plan"]
    planner.bind(server._tool_router)

    for path in files:
        raw = path.read_text(encoding="utf-8")
        assert path.name in readme_text
        # No hardcoded localized feature/sketch names.
        for forbidden in ("草图.", "凸台.", "凹槽.", "Pad.1", "Pocket.1", "Sketch.1"):
            assert forbidden not in raw, f"{path.name} contains hardcoded name {forbidden!r}"

        plan = json.loads(raw)
        assert isinstance(plan.get("steps"), list) and plan["steps"]
        assert isinstance(plan.get("expect"), dict)
        issues = planner._validate_steps(plan["steps"])
        assert issues == [], f"{path.name} failed step validation: {issues}"

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "run_example.py"), "--list"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for path in files:
        assert path.name in proc.stdout


def test_ci_and_release_workflows_present_with_required_steps() -> None:
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "ruff check" in ci_text
    assert "pip wheel" in ci_text
    assert "pytest tests -q" in ci_text
    assert "catia-mcp doctor" in ci_text

    release_text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'tags:' in release_text
    assert '"v*"' in release_text
    assert "git archive" in release_text
    assert "gh release" in release_text
    assert "pip wheel" in release_text


def test_repository_contract_gaps_has_no_stale_165_or_session_health_remaining() -> None:
    gaps = (
        REPO_ROOT
        / ".claude"
        / "skills"
        / "catia-v5-mcp-maintainer"
        / "references"
        / "repository-contract-gaps.md"
    ).read_text(encoding="utf-8")
    assert "165/165" not in gaps
    assert "15-scenario" not in gaps
    assert "Remaining**: explicit session-health state machine" not in gaps
