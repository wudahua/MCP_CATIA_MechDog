# -*- coding: utf-8 -*-
"""Portable CrossCAD-IR checkout resolution and bundled contract schema loader.

Eliminates machine-specific hardcoded paths and silent ``if not is_dir(): return``
passes from the test suite. Resolution order for an optional external
``CrossCAD-IR`` checkout:

1. ``CROSSCAD_IR_REPO`` environment variable (empty string explicitly disables
   external checkout discovery, useful for simulating a clean user machine).
2. Sibling checkout ``<repo_parent>/CrossCAD-IR``.
3. ``crosscad_ir._paths.repo_root_or_cwd()`` (when ``crosscad-ir`` is installed
   editable from a checkout).

A candidate directory is accepted only when both ``conformance/`` and
``schema/`` exist beneath it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import crosscad_ir._paths as _cx_paths
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _is_crosscad_checkout(path: Path) -> bool:
    return (path / "conformance").is_dir() and (path / "schema").is_dir()


def find_crosscad_ir_repo() -> Path | None:
    """Return a valid external CrossCAD-IR checkout root, or ``None``."""
    if "CROSSCAD_IR_REPO" in os.environ:
        raw = os.environ["CROSSCAD_IR_REPO"].strip()
        if not raw:
            return None
        candidate = Path(raw).expanduser().resolve()
        return candidate if _is_crosscad_checkout(candidate) else None

    for candidate in (
        REPO_ROOT.parent / "CrossCAD-IR",
        _cx_paths.repo_root_or_cwd(),
    ):
        resolved = candidate.resolve()
        if _is_crosscad_checkout(resolved):
            return resolved
    return None


def require_crosscad_ir_repo(purpose: str) -> Path:
    """Return the external CrossCAD-IR checkout root or explicitly ``pytest.skip``."""
    repo = find_crosscad_ir_repo()
    if repo is None:
        pytest.skip(
            f"External CrossCAD-IR checkout unavailable ({purpose}); "
            "set CROSSCAD_IR_REPO or clone CrossCAD-IR beside this repo."
        )
    return repo


def load_bundled_evidence_schema() -> dict[str, Any]:
    """Load ``crosscad-evidence.schema.json`` shipped inside installed ``crosscad_ir``."""
    schema_path = _cx_paths.data_root() / "schema" / "crosscad-evidence.schema.json"
    return json.loads(schema_path.read_text(encoding="utf-8-sig"))
