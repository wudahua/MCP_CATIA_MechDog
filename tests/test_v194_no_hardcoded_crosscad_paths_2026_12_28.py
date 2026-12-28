# -*- coding: utf-8 -*-
"""Regression guard against hardcoded machine-specific CrossCAD-IR paths (v1.9.4)."""

from __future__ import annotations

import re
from pathlib import Path

from _crosscad_paths import (
    REPO_ROOT,
    find_crosscad_ir_repo,
    load_bundled_evidence_schema,
)

# Built dynamically so this guard file does not match its own source text.
_DRIVE = "F"
_USER_DIR = "WorkBuddy" + " Space"
_CX_NAME = "CrossCAD" + "-IR"
_FORBIDDEN_RE = re.compile(
    rf"{_DRIVE}:[/\\]+{_USER_DIR}[/\\]+{_CX_NAME}",
    re.IGNORECASE,
)


def test_no_hardcoded_local_crosscad_paths() -> None:
    targets: list[Path] = []
    targets.extend(sorted((REPO_ROOT / "catia_mcp").rglob("*.py")))
    targets.extend(sorted((REPO_ROOT / "tests").glob("test_*.py")))
    targets.extend(sorted((REPO_ROOT / "tests").glob("_*.py")))
    targets.extend(sorted((REPO_ROOT / "scripts").glob("crosscad_*.py")))

    hits: list[str] = []
    for path in targets:
        text = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            if _FORBIDDEN_RE.search(line):
                hits.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")

    assert hits == [], "Hardcoded personal CrossCAD-IR path(s) found:\n" + "\n".join(hits)


def test_crosscad_path_resolver_env_override(monkeypatch, tmp_path: Path) -> None:
    # Empty CROSSCAD_IR_REPO explicitly disables checkout discovery.
    monkeypatch.setenv("CROSSCAD_IR_REPO", "")
    assert find_crosscad_ir_repo() is None

    # Bundled contract schema remains available even with no checkout.
    schema = load_bundled_evidence_schema()
    assert schema.get("properties", {}).get("evidence_schema") is not None

    # Incomplete directory is rejected.
    monkeypatch.setenv("CROSSCAD_IR_REPO", str(tmp_path))
    assert find_crosscad_ir_repo() is None

    # Complete directory with conformance/ and schema/ is accepted.
    (tmp_path / "conformance").mkdir()
    (tmp_path / "schema").mkdir()
    assert find_crosscad_ir_repo() == tmp_path.resolve()
