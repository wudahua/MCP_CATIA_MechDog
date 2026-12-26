"""Multi-part assembly E2E example: L-bracket + pin alignment & two-stage audit.

Demonstrates:
1. Building an L-bracket (60x60x10 mm, 20 mm legs) and cylindrical pin (Ø10x10 mm).
2. Assembling both inside a ``.CATProduct``.
3. Placing the pin inside the L-bracket's empty notch -> Stage 2 narrow-phase
   eliminates the AABB false positive (``CLEAR``, ``aabb_fp_eliminated=1``).
4. Moving the pin inside the solid wall -> Stage 2 reuses the session STL mesh
   cache (``mesh_cache.hits >= 2``), flags ``TRUE_INTERFERENCE``, and writes a
   Markdown audit report.

Usage:
    python examples/04_assembly_align_and_audit.py --info
    python examples/04_assembly_align_and_audit.py
    python examples/04_assembly_align_and_audit.py --report out/audit.md
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent


def _unwrap(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    sc = getattr(raw, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    content = getattr(raw, "content", None)
    if isinstance(content, list) and content:
        text = getattr(content[0], "text", None)
        if isinstance(text, str):
            return json.loads(text)
    raise RuntimeError(f"Unexpected tool response: {raw!r}")


def _close_quiet(doc: Any) -> None:
    if doc is None:
        return
    try:
        doc.Close()
    except Exception:  # noqa: BLE001
        pass


def run_demo(*, report_path: Path | None = None, keep_open: bool = False) -> int:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from catia_mcp.server import CATIAMCPServer

    srv = CATIAMCPServer()
    tmp_dir = tempfile.mkdtemp(prefix="catia_ex_asm_")
    d_l = d_pin = d_asm = None
    try:
        l_path = os.path.join(tmp_dir, "DemoLBracket.CATPart")
        pin_path = os.path.join(tmp_dir, "DemoPin.CATPart")
        out_report = (
            report_path.resolve()
            if report_path is not None
            else Path(tmp_dir) / "assembly_audit_report.md"
        )

        # 1. Build L-bracket
        d_l_res = _unwrap(srv._execute_tool("catia_new_part", {"defer_save": True}))
        assert d_l_res["ok"] is True, d_l_res
        d_l = srv.connection.active_document
        srv._execute_tool("catia_set_part_number", {"part_number": "DemoLBracket"})
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool(
            "catia_sketch_profile",
            {
                "segments": [
                    {"type": "line", "p1": [0, 0], "p2": [60, 0]},
                    {"type": "line", "p1": [60, 0], "p2": [60, 20]},
                    {"type": "line", "p1": [60, 20], "p2": [20, 20]},
                    {"type": "line", "p1": [20, 20], "p2": [20, 60]},
                    {"type": "line", "p1": [20, 60], "p2": [0, 60]},
                    {"type": "line", "p1": [0, 60], "p2": [0, 0]},
                ]
            },
        )
        srv._execute_tool("catia_close_sketch", {})
        assert _unwrap(srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"}))["ok"]
        assert _unwrap(
            srv._execute_tool("catia_save_document", {"file_path": l_path, "overwrite": True})
        )["ok"]
        _close_quiet(d_l)
        d_l = None

        # 2. Build cylindrical pin
        d_pin_res = _unwrap(srv._execute_tool("catia_new_part", {"defer_save": True}))
        assert d_pin_res["ok"] is True, d_pin_res
        d_pin = srv.connection.active_document
        srv._execute_tool("catia_set_part_number", {"part_number": "DemoPin"})
        srv._execute_tool("catia_create_sketch", {"plane": "xy"})
        srv._execute_tool("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 5})
        srv._execute_tool("catia_close_sketch", {})
        assert _unwrap(srv._execute_tool("catia_pad", {"height": 10, "direction": "normal"}))["ok"]
        assert _unwrap(
            srv._execute_tool("catia_save_document", {"file_path": pin_path, "overwrite": True})
        )["ok"]
        _close_quiet(d_pin)
        d_pin = None

        # 3. Assemble and place pin in empty notch (45, 45, 0)
        d_asm_res = _unwrap(srv._execute_tool("catia_new_product", {}))
        assert d_asm_res["ok"] is True, d_asm_res
        d_asm = srv.connection.active_document
        assert _unwrap(srv._execute_tool("catia_add_component", {"file_path": l_path}))["ok"]
        assert _unwrap(srv._execute_tool("catia_add_component", {"file_path": pin_path}))["ok"]
        comps = _unwrap(srv._execute_tool("catia_list_components", {}))["data"]["components"]
        pin_name = next(c["name"] for c in comps if "DemoPin" in c["name"])

        srv._execute_tool(
            "catia_set_component_transform",
            {
                "component_name": pin_name,
                "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                "translation": [45, 45, 0],
            },
        )
        t0 = time.perf_counter()
        first = _unwrap(srv._execute_tool("catia_assembly_audit", {"verify_overlaps": True}))
        dt1 = time.perf_counter() - t0
        fd = first["data"]
        f_cs = fd["clearance_summary"]
        print(
            f"Pass 1 (notch): verdict={fd['verdict']} "
            f"aabb_fp_eliminated={f_cs['aabb_false_positives_eliminated']} "
            f"mesh_cache={f_cs.get('mesh_cache')} elapsed={dt1:.2f}s"
        )
        assert fd["verdict"] == "CLEAR", fd
        assert f_cs["aabb_false_positives_eliminated"] == 1, fd

        # 4. Move pin into solid wall (10, 10, 0) -> cached mesh check catches interference
        srv._execute_tool(
            "catia_set_component_transform",
            {
                "component_name": pin_name,
                "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                "translation": [10, 10, 0],
            },
        )
        t1 = time.perf_counter()
        second = _unwrap(
            srv._execute_tool(
                "catia_assembly_audit",
                {"verify_overlaps": True, "report_path": str(out_report)},
            )
        )
        dt2 = time.perf_counter() - t1
        sd = second["data"]
        s_cs = sd["clearance_summary"]
        print(
            f"Pass 2 (wall) : verdict={sd['verdict']} "
            f"true_interferences={s_cs['true_interferences']} "
            f"mesh_cache={s_cs.get('mesh_cache')} elapsed={dt2:.2f}s"
        )
        assert sd["verdict"] == "TRUE_INTERFERENCE", sd
        assert s_cs["true_interferences"] == 1, sd
        assert s_cs["mesh_cache"]["hits"] >= 2, s_cs
        print(f"Report written: {out_report} ({out_report.stat().st_size} bytes)")
        return 0
    finally:
        if not keep_open:
            _close_quiet(d_asm)
            _close_quiet(d_pin)
            _close_quiet(d_l)
            try:
                for idx in range(int(srv.connection.documents.Count), 0, -1):
                    doc_i = srv.connection.documents.Item(idx)
                    nm = str(getattr(doc_i, "Name", ""))
                    if nm.startswith(("DemoLBracket", "DemoPin")):
                        _close_quiet(doc_i)
            except Exception:  # noqa: BLE001
                pass
            shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="L-bracket + pin assembly alignment & two-stage cached audit example."
    )
    parser.add_argument("--info", action="store_true", help="Print example metadata (offline)")
    parser.add_argument("--report", type=Path, default=None, help="Output Markdown report path")
    parser.add_argument("--keep-open", action="store_true", help="Keep created documents open")
    args = parser.parse_args(argv)
    if args.info:
        print(
            "04_assembly_align_and_audit.py: L-bracket (60x60x10) + Ø10x10 pin "
            "two-stage narrow-phase audit with session STL mesh caching."
        )
        return 0
    return run_demo(report_path=args.report, keep_open=args.keep_open)


if __name__ == "__main__":
    raise SystemExit(main())
