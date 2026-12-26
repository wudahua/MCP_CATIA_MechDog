"""Run or list the industrial ``catia_run_plan`` examples in ``examples/``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"


def list_examples(examples_dir: Path = EXAMPLES_DIR) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(examples_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        rows.append(
            {
                "file": path.name,
                "path": str(path),
                "name": str(data.get("name") or path.stem),
                "description": str(data.get("description") or ""),
                "steps": len(data.get("steps") or []),
            }
        )
    return rows


def _unwrap_envelope(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    sc = getattr(raw, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    content = getattr(raw, "content", None)
    if isinstance(content, list) and content:
        text = getattr(content[0], "text", None)
        if isinstance(text, str):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {"ok": not bool(getattr(raw, "isError", False)), "code": "OK", "message": text, "data": {}}
    return {
        "ok": not bool(getattr(raw, "isError", False)),
        "code": "ERROR" if getattr(raw, "isError", False) else "OK",
        "message": str(raw),
        "data": {},
    }


def run_example(
    plan_path: Path,
    *,
    save_path: Path | None = None,
    screenshot_path: Path | None = None,
    keep_open: bool = False,
) -> int:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from catia_mcp.server import CATIAMCPServer

    server = CATIAMCPServer()
    resolved = plan_path.resolve()
    if not resolved.is_file():
        print(f"ERROR: example file not found: {resolved}", file=sys.stderr)
        return 1

    created = _unwrap_envelope(server._execute_tool("catia_new_part", {"defer_save": True}))
    if not created.get("ok"):
        print(f"ERROR: catia_new_part failed: {created}", file=sys.stderr)
        return 1

    try:
        res = _unwrap_envelope(
            server._execute_tool(
                "catia_run_plan",
                {"plan_file": str(resolved), "auto_save": False},
            )
        )
        data = res.get("data") or {}
        measured = data.get("measurements") or data.get("measured") or {}
        print(f"Example : {resolved.name}")
        print(f"Code    : {res.get('code')} (ok={res.get('ok')})")
        if measured:
            print(f"Volume  : {measured.get('volume_mm3')} mm3")
            print(f"Area    : {measured.get('area_mm2')} mm2")
            print(f"COG     : {measured.get('cog')}")
            print(
                f"Topology: faces={measured.get('faces')} "
                f"edges={measured.get('edges')} vertices={measured.get('vertices')}"
            )
        if not res.get("ok") or res.get("code") != "PLAN_OK":
            print(f"Message : {res.get('message')}", file=sys.stderr)
            return 1

        if save_path is not None:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            saved = _unwrap_envelope(
                server._execute_tool(
                    "catia_save_document",
                    {"file_path": str(save_path.resolve()), "overwrite": True},
                )
            )
            if not saved.get("ok"):
                print(f"ERROR: save failed: {saved.get('message')}", file=sys.stderr)
                return 1
            print(f"Saved   : {save_path.resolve()}")

        if screenshot_path is not None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            server._execute_tool("catia_set_view", {"view": "iso"})
            shot = _unwrap_envelope(
                server._execute_tool(
                    "catia_screenshot",
                    {"file_path": str(screenshot_path.resolve()), "clean": True},
                )
            )
            if not shot.get("ok"):
                print(f"ERROR: screenshot failed: {shot.get('message')}", file=sys.stderr)
                return 1
            print(f"Shot    : {screenshot_path.resolve()}")
        return 0
    finally:
        if not keep_open:
            try:
                server._execute_tool("catia_close_document", {"save": False})
            except Exception as exc:  # noqa: BLE001 - best-effort cleanup
                print(f"WARN: failed closing temp document: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="List or run CATIA V5 MCP example plans.")
    parser.add_argument("example", nargs="?", help="Path to an example JSON plan file")
    parser.add_argument("--list", action="store_true", dest="list_all", help="List examples (offline)")
    parser.add_argument("--save", type=Path, default=None, help="Save resulting .CATPart")
    parser.add_argument("--screenshot", type=Path, default=None, help="Capture PNG screenshot")
    parser.add_argument("--keep-open", action="store_true", help="Leave created document open")
    args = parser.parse_args(argv)

    if args.list_all or not args.example:
        rows = list_examples()
        if not rows:
            print("No examples found.")
            return 1
        for row in rows:
            print(f"- {row['file']} ({row['steps']} steps): {row['name']}")
            if row["description"]:
                print(f"    {row['description']}")
        return 0

    return run_example(
        Path(args.example),
        save_path=args.save,
        screenshot_path=args.screenshot,
        keep_open=args.keep_open,
    )


if __name__ == "__main__":
    raise SystemExit(main())
