# -*- coding: utf-8 -*-
"""Black-box L1/L2 offline CrossCAD-IR conformance adapter (Appendix H.2).

Never imports ``win32com`` and never connects to CATIA (``native_called: false``).

Usage:
    python -m catia_mcp.crosscad.adapter --level L1|L2 --in fixture.json --out result.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from catia_mcp import __version__ as _SERVER_VERSION
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.profile_gate import check_catia_profile
from catia_mcp.results import ArgumentRejected


def _crosscad_pkg_version() -> str:
    try:
        import crosscad_ir

        return str(getattr(crosscad_ir, "__version__", "unknown"))
    except Exception:  # noqa: BLE001
        return "unavailable"


def evaluate_fixture(graph: dict[str, Any], *, level: str) -> dict[str, Any]:
    """Run offline L1 validation or L2 compilation without mutating ``graph``."""
    lv = level.upper()
    if lv not in ("L1", "L2"):
        raise ArgumentRejected(f"Unsupported conformance level {level!r}; expected 'L1' or 'L2'.")

    if lv == "L1":
        gate = check_catia_profile(graph, check_compile_gaps=False)
        codes = [str(e.get("code")) for e in gate["errors"]]
        return {
            "adapter": f"MCP_CATIA_MechDog {_SERVER_VERSION}",
            "crosscad_ir": _crosscad_pkg_version(),
            "level": "L1",
            "accepted": bool(gate["accepted"]),
            "compiled": False,
            "codes": codes,
            "gaps": gate["gaps"],
            "warnings": [str(w.get("code")) for w in gate["warnings"]],
            "native_called": False,
        }

    plan = compile_ir_to_plan(graph, allow_partial=False)
    codes = [str(e.get("code")) for e in plan.errors]
    return {
        "adapter": f"MCP_CATIA_MechDog {_SERVER_VERSION}",
        "crosscad_ir": _crosscad_pkg_version(),
        "level": "L2",
        "accepted": bool(plan.accepted),
        "compiled": bool(plan.ok),
        "codes": codes,
        "gaps": plan.gaps,
        "warnings": [str(w.get("code")) for w in plan.warnings],
        "native_called": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CrossCAD-IR offline L1/L2 adapter for CATIA MCP")
    parser.add_argument("--level", required=True, choices=["L1", "L2"])
    parser.add_argument("--in", dest="in_path", required=True, type=Path)
    parser.add_argument("--out", dest="out_path", required=True, type=Path)
    args = parser.parse_args(argv)

    graph = json.loads(args.in_path.read_text(encoding="utf-8-sig"))
    result = evaluate_fixture(graph, level=args.level)
    args.out_path.parent.mkdir(parents=True, exist_ok=True)
    args.out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
