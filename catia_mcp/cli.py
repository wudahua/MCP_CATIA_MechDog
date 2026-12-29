"""The console entry point: say who we are BEFORE importing anything heavy.

Why this file exists (2026-12-02 report, §1). The reporter's MCP client showed
**zero** tools and the server's log held no line at all - not an error, not a
warning, nothing - because the venv's `Scripts\\catia-mcp.exe` is a redirector
that looks for `<pyvenv.cfg home>\\python.exe` and exits when the base
interpreter has moved. A WorkBuddy upgrade had moved it. Every symptom pointed at
the client, and the one fact that identified the cause (the process never started)
looked identical to "the server is slow" and "the tools are not registered".

Two things follow, and both are cheap:

* the FIRST thing any start does is print one line - interpreter, prefix, version
  - to stderr AND to the log file those tools already write. A log with no line
  from today's start is then a diagnosis ("the process never got here") instead of
  silence, which is what the reporter had to reason out by hand;
* `catia-mcp --doctor` answers "is this environment able to start" without an
  MCP client in the way, and checks the one thing that actually failed:
  `pyvenv.cfg`'s `home` against the interpreter's own `sys.base_prefix`.

The interpreter failure itself cannot be caught from inside Python - the
redirector exits before any of this runs - so the README's troubleshooting entry
starts with the exact command that shows it (`Scripts\\catia-mcp.exe --doctor`
prints the redirector's own error when it cannot start).
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import shutil
import sys
import traceback
from typing import Any

#: Same file `catia_mcp.server` configures logging to write, so one start leaves
#: one trail. Resolved from this file, not from the working directory: an MCP
#: client starts the server from wherever it likes.
LOG_PATH = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "catia_mcp.log"))

_REBUILD_HINT = (
    "This is almost always a virtual environment whose BASE INTERPRETER MOVED "
    "(a WorkBuddy upgrade replaces resources/vendor/python or the versioned "
    "python it points at). Check the 'home' key in {cfg}: it must name a "
    "directory that exists and contains python.exe. The fix that was measured to "
    "work on 2026-12-02 is to write the current base interpreter into both 'home' "
    "and 'executable', or to rebuild the venv - see README, 'If the server does "
    "not start'."
)


def _pyvenv_cfg() -> str:
    """The venv's config file for the RUNNING interpreter, or '' when not a venv."""
    candidate = os.path.join(sys.prefix, "pyvenv.cfg")
    return candidate if os.path.exists(candidate) else ""


def _read_home(cfg: str) -> str | None:
    try:
        with open(cfg, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                key, _, value = line.partition("=")
                if key.strip().lower() == "home":
                    return value.strip()
    except Exception:                     # noqa: BLE001 - a diagnostic, not a tool
        return None
    return None


def _same_path(left: str, right: str) -> bool:
    def norm(value: str) -> str:
        return os.path.normcase(os.path.normpath(value)).replace("\\", "/").rstrip("/")
    return norm(left) == norm(right)


def _venv_state() -> str:
    """One phrase about the venv's base interpreter: ok / MISMATCH / no venv."""
    cfg = _pyvenv_cfg()
    home = _read_home(cfg) if cfg else None
    if not cfg:
        return "no venv (a system interpreter)"
    if home is None:
        return f"pyvenv.cfg has no 'home' key ({cfg})"
    if _same_path(home, sys.base_prefix):
        return "ok"
    return (f"MISMATCH: pyvenv.cfg says {home!r}, this python's base is "
            f"{sys.base_prefix!r}")


def environment_lines(version: str) -> list[str]:
    """The five facts that say which Python this is, one per line."""
    return [
        f"catia-mcp {version}",
        f"python        {platform.python_version()} ({platform.python_implementation()})",
        f"executable    {sys.executable}",
        f"prefix        {sys.prefix}",
        f"base_prefix   {sys.base_prefix}",
        f"venv          {_venv_state()}",
        f"log           {LOG_PATH}",
    ]


#: A process announces once. Both entry points call this: `catia_mcp.cli` (the
#: console script since 0.3.166) does it before importing anything heavy, and
#: `catia_mcp.server.main` does it too so that an installation whose
#: `Scripts\catia-mcp.exe` still resolves to the OLD entry point behaves the same.
_ANNOUNCED = False


def announce(version: str) -> None:
    """One line to stderr and one to the log, before the heavy imports.

    Deliberately not `logging`: the logging configuration lives in
    `catia_mcp.server`, whose import is the thing that might fail.
    """
    global _ANNOUNCED
    if _ANNOUNCED:
        return
    _ANNOUNCED = True
    line = (f"catia-mcp {version} | python {platform.python_version()} | "
            f"executable {sys.executable} | prefix {sys.prefix} | "
            f"base {sys.base_prefix} | venv {_venv_state()}")
    try:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
    except Exception:                     # noqa: BLE001
        pass
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception:                     # noqa: BLE001
        pass


def probe_catia_com() -> dict[str, Any]:
    """Read-only probe for an already-running CATIA V5 COM instance.

    Never calls ``Dispatch`` and never launches CATIA.
    """
    result: dict[str, Any] = {
        "checked": True,
        "running": False,
        "caption": None,
        "documents_count": None,
        "error": None,
    }
    try:
        import pythoncom
        import win32com.client
    except Exception as exc:  # noqa: BLE001 - diagnostic report
        result["error"] = f"pywin32 unavailable: {exc}"
        return result
    initialized = False
    try:
        pythoncom.CoInitialize()
        initialized = True
        app = win32com.client.GetActiveObject("CATIA.Application")
        result["running"] = True
        try:
            result["caption"] = str(getattr(app, "Caption", "") or "")
        except Exception:  # noqa: BLE001
            result["caption"] = None
        try:
            result["documents_count"] = int(app.Documents.Count)
        except Exception:  # noqa: BLE001
            result["documents_count"] = None
    except Exception as exc:  # noqa: BLE001 - CATIA may simply not be running
        result["error"] = str(exc)
    finally:
        if initialized:
            try:
                pythoncom.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass
    return result


def build_client_config(client: str, *, profile: str = "full") -> dict[str, Any]:
    """Build a ready-to-paste MCP client JSON config snippet."""
    args = ["-m", "catia_mcp.cli"]
    norm_profile = (profile or "full").strip().lower()
    if norm_profile != "full":
        args.extend(["--profile", norm_profile])
    entry: dict[str, Any] = {
        "command": sys.executable,
        "args": args,
    }
    return {
        "client": (client or "generic").strip().lower(),
        "mcpServers": {
            "catia-v5": entry,
        },
    }


def default_client_config_path(client: str) -> str | None:
    """Return the default MCP config file path for a known desktop client."""
    norm = (client or "").strip().lower()
    home = os.path.expanduser("~")
    if norm == "claude":
        appdata = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        return os.path.join(appdata, "Claude", "claude_desktop_config.json")
    if norm == "cursor":
        return os.path.join(home, ".cursor", "mcp.json")
    if norm == "workbuddy":
        return os.path.join(home, ".workbuddy", "mcp.json")
    return None


def _backup_path(target: str) -> str:
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = f"{target}.bak.{stamp}"
    index = 1
    while os.path.exists(candidate):
        candidate = f"{target}.bak.{stamp}-{index}"
        index += 1
    return candidate


def write_client_config(
    client: str,
    *,
    profile: str = "full",
    config_path: str | None = None,
    server_name: str = "catia-v5",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Merge the ``catia-v5`` MCP entry into a client config JSON file.

    Creates a timestamped backup before overwriting an existing file and writes
    via a sibling temp file + ``os.replace``. Invalid existing JSON is never
    clobbered.
    """
    norm_client = (client or "").strip().lower()
    target = (config_path or "").strip() or default_client_config_path(norm_client)
    if not target:
        return {
            "ok": False,
            "written": False,
            "dry_run": dry_run,
            "path": None,
            "backup_path": None,
            "server_name": server_name,
            "error": f"client {norm_client!r} requires --config-path",
        }

    entry = build_client_config(norm_client, profile=profile)["mcpServers"]["catia-v5"]
    merged: dict[str, Any] = {}
    exists = os.path.exists(target)
    if exists:
        try:
            with open(target, encoding="utf-8") as handle:
                loaded = json.load(handle)
        except Exception as exc:  # noqa: BLE001 - report parse failure cleanly
            return {
                "ok": False,
                "written": False,
                "dry_run": dry_run,
                "path": target,
                "backup_path": None,
                "server_name": server_name,
                "error": f"existing config is not valid JSON: {exc}",
            }
        if not isinstance(loaded, dict):
            return {
                "ok": False,
                "written": False,
                "dry_run": dry_run,
                "path": target,
                "backup_path": None,
                "server_name": server_name,
                "error": "existing config root must be a JSON object",
            }
        merged = dict(loaded)

    existing_servers = merged.get("mcpServers")
    if existing_servers is None:
        servers_map: dict[str, Any] = {}
    elif isinstance(existing_servers, dict):
        servers_map = dict(existing_servers)
    else:
        return {
            "ok": False,
            "written": False,
            "dry_run": dry_run,
            "path": target,
            "backup_path": None,
            "server_name": server_name,
            "error": "existing config key 'mcpServers' must be a JSON object",
        }
    existing_catia_servers: list[str] = []
    for k, v in servers_map.items():
        if k == server_name or not isinstance(v, dict):
            continue
        raw_args = v.get("args")
        cmd_str = " ".join(str(x) for x in raw_args) if isinstance(raw_args, list) else str(v.get("command") or "")
        if "catia_mcp" in cmd_str:
            existing_catia_servers.append(str(k))
    warnings: list[str] = []
    if existing_catia_servers:
        warnings.append(
            f"Existing CATIA MCP entry found ({', '.join(existing_catia_servers)}); "
            f"pass --server-name {existing_catia_servers[0]!r} to update it in place "
            "instead of adding a duplicate entry that could contend for CATIA COM."
        )

    servers_map[server_name] = entry
    merged["mcpServers"] = servers_map

    if dry_run:
        return {
            "ok": True,
            "written": False,
            "dry_run": True,
            "path": target,
            "backup_path": None,
            "server_name": server_name,
            "existing_catia_servers": existing_catia_servers,
            "warnings": warnings,
            "config": merged,
        }

    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    backup: str | None = None
    if exists:
        backup = _backup_path(target)
        shutil.copy2(target, backup)
    tmp_path = f"{target}.tmp.{os.getpid()}"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(merged, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp_path, target)
    except Exception as exc:  # noqa: BLE001 - clean temp file and report
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        return {
            "ok": False,
            "written": False,
            "dry_run": False,
            "path": target,
            "backup_path": backup,
            "server_name": server_name,
            "error": f"failed writing config: {exc}",
        }
    return {
        "ok": True,
        "written": True,
        "dry_run": False,
        "path": target,
        "backup_path": backup,
        "server_name": server_name,
        "existing_catia_servers": existing_catia_servers,
        "warnings": warnings,
        "config": merged,
    }


def doctor_report(
    version: str,
    *,
    check_catia: bool = False,
    profile: str = "full",
    client: str | None = None,
    write_config: bool = False,
    config_path: str | None = None,
    server_name: str = "catia-v5",
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Run environment diagnostics and return ``(exit_code, structured_report)``."""
    problems: list[str] = []
    state = _venv_state()
    if "MISMATCH" in state or "no 'home' key" in state:
        problems.append(
            "the virtual environment points at a base interpreter that is not the one running"
        )
    imports: dict[str, dict[str, Any]] = {}
    for module in ("mcp", "jsonschema", "win32com.client"):
        try:
            __import__(module)
            imports[module] = {"ok": True}
        except Exception as exc:  # noqa: BLE001 - that is the point
            imports[module] = {"ok": False, "error": str(exc)}
            problems.append(f"{module} cannot be imported")
    pkg_file: str | None = None
    try:
        import catia_mcp

        pkg_file = str(catia_mcp.__file__)
        imports["catia_mcp"] = {"ok": True, "file": pkg_file}
    except Exception as exc:  # noqa: BLE001
        imports["catia_mcp"] = {"ok": False, "error": str(exc)}
        problems.append("the package itself cannot be imported")

    norm_profile = (profile or "full").strip().lower()
    profile_tool_count: int | None = None
    available_profiles: list[str] = []
    if imports.get("catia_mcp", {}).get("ok"):
        try:
            from catia_mcp.server import CATIAMCPServer, TOOL_PROFILES

            available_profiles = sorted(TOOL_PROFILES)
            if norm_profile not in TOOL_PROFILES:
                problems.append(
                    f"unknown profile {norm_profile!r} (choose from {', '.join(available_profiles)})"
                )
            else:
                profile_tool_count = len(CATIAMCPServer(profile=norm_profile)._tool_router)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"server profile check failed: {exc}")

    catia_probe = probe_catia_com() if check_catia else None
    client_config = (
        build_client_config(client, profile=norm_profile) if client else None
    )
    write_result: dict[str, Any] | None = None
    if write_config:
        if not client:
            problems.append("--write-config requires --client")
        else:
            write_result = write_client_config(
                client,
                profile=norm_profile,
                config_path=config_path,
                server_name=server_name,
                dry_run=dry_run,
            )
            if not write_result["ok"]:
                problems.append(str(write_result.get("error") or "config write failed"))
    report: dict[str, Any] = {
        "ok": not problems,
        "version": version,
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "executable": sys.executable,
        "prefix": sys.prefix,
        "base_prefix": sys.base_prefix,
        "venv": state,
        "log": LOG_PATH,
        "imports": imports,
        "profile": norm_profile,
        "profile_tool_count": profile_tool_count,
        "available_profiles": available_profiles,
        "problems": problems,
    }
    if catia_probe is not None:
        report["catia"] = catia_probe
    if client_config is not None:
        report["client_config"] = client_config
    if write_result is not None:
        report["write_result"] = write_result
    return (0 if not problems else 1), report


def doctor(
    version: str,
    *,
    as_json: bool = False,
    check_catia: bool = False,
    profile: str = "full",
    client: str | None = None,
    write_config: bool = False,
    config_path: str | None = None,
    server_name: str = "catia-v5",
    dry_run: bool = False,
) -> int:
    """Print the environment, try every import, and say whether a start can work."""
    code, report = doctor_report(
        version,
        check_catia=check_catia,
        profile=profile,
        client=client,
        write_config=write_config,
        config_path=config_path,
        server_name=server_name,
        dry_run=dry_run,
    )
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return code
    print("\n".join(environment_lines(version)))
    for module in ("mcp", "jsonschema", "win32com.client"):
        entry = report["imports"][module]
        if entry["ok"]:
            print(f"import {module:16s} ok")
        else:
            print(f"import {module:16s} FAILED: {entry.get('error', '')}".rstrip())
    pkg_entry = report["imports"]["catia_mcp"]
    if pkg_entry["ok"]:
        print(f"import catia_mcp         ok ({pkg_entry.get('file')})")
    else:
        print(f"import catia_mcp         FAILED: {pkg_entry.get('error', '')}")
    if report["profile_tool_count"] is not None:
        print(
            f"profile                  {report['profile']} "
            f"({report['profile_tool_count']} tool(s))"
        )
    if "catia" in report:
        c = report["catia"]
        if c["running"]:
            print(f"catia COM                running ({c.get('caption')}, docs={c.get('documents_count')})")
        else:
            print(f"catia COM                not running ({c.get('error')})")
    if "client_config" in report:
        print("\nSuggested MCP client config:")
        print(json.dumps(report["client_config"], ensure_ascii=False, indent=2))
    if "write_result" in report:
        wr = report["write_result"]
        if wr["ok"] and wr["dry_run"]:
            print(f"\nDRY RUN: would write {wr['server_name']!r} to {wr['path']}")
        elif wr["ok"] and wr["written"]:
            print(f"\nWROTE: {wr['server_name']!r} to {wr['path']}")
            if wr.get("backup_path"):
                print(f"BACKUP: {wr['backup_path']}")
        else:
            print(f"\nWRITE FAILED: {wr.get('error')}")
        for warn in wr.get("warnings") or []:
            print(f"WARNING: {warn}")
    if report["problems"]:
        cfg = _pyvenv_cfg() or "<venv>\\pyvenv.cfg"
        print("\nNOT ABLE TO START: " + "; ".join(report["problems"]) + ". "
              + _REBUILD_HINT.format(cfg=cfg))
        return 1
    print("\nOK: this interpreter can start the server. If an MCP client still "
          "shows no tools, the client started a DIFFERENT interpreter - check the "
          "command in its server configuration.")
    return 0


def _parse_doctor_args(args: list[str], *, is_init: bool = False) -> argparse.Namespace:
    prog = "catia-mcp init" if is_init else "catia-mcp doctor"
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--check-catia", action="store_true", dest="check_catia")
    parser.add_argument("--profile", default="full")
    parser.add_argument(
        "--client",
        choices=["claude", "cursor", "workbuddy", "generic"],
        default="workbuddy" if is_init else None,
    )
    parser.add_argument(
        "--write-config",
        action="store_true",
        dest="write_config",
        default=is_init,
    )
    parser.add_argument("--config-path", default=None, dest="config_path")
    parser.add_argument("--server-name", default="catia-v5", dest="server_name")
    parser.add_argument("--dry-run", action="store_true", dest="dry_run")
    return parser.parse_args(args)


def _parse_audit_step_args(args: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="catia-mcp audit-step")
    parser.add_argument("step_path", help="Path to external .stp / .step file")
    parser.add_argument("--output-dir", default=None, dest="output_dir")
    parser.add_argument("--report", default=None, dest="report_path")
    parser.add_argument("--bom-csv", default=None, dest="bom_csv_path")
    parser.add_argument("--closeup-dir", default=None, dest="closeup_dir")
    parser.add_argument("--closeup-top-k", type=int, default=3, dest="closeup_top_k")
    parser.add_argument("--clearance-threshold", type=float, default=1.0, dest="clearance_threshold_mm")
    parser.add_argument("--touch-tol", type=float, default=0.05, dest="touch_tol_mm")
    parser.add_argument("--interference-tol", type=float, default=0.05, dest="interference_tol_mm")
    parser.add_argument("--no-narrowphase", action="store_false", dest="verify_overlaps", default=True)
    parser.add_argument("--keep-open", action="store_true", dest="keep_open")
    parser.add_argument("--no-fail-on-interference", action="store_false", dest="fail_on_interference", default=True)
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser.parse_args(args)


def main(argv: list[str] | None = None) -> None:
    from catia_mcp import __version__

    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "audit-step":
        from catia_mcp.step_audit import audit_step_file, format_step_audit_summary

        opts = _parse_audit_step_args(args[1:])
        code, report = audit_step_file(
            opts.step_path,
            output_dir=opts.output_dir,
            report_path=opts.report_path,
            bom_csv_path=opts.bom_csv_path,
            closeup_dir=opts.closeup_dir,
            closeup_top_k=opts.closeup_top_k,
            clearance_threshold_mm=opts.clearance_threshold_mm,
            touch_tol_mm=opts.touch_tol_mm,
            interference_tol_mm=opts.interference_tol_mm,
            verify_overlaps=opts.verify_overlaps,
            keep_open=opts.keep_open,
            fail_on_interference=opts.fail_on_interference,
        )
        if opts.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_step_audit_summary(report))
        raise SystemExit(code)
    if args and args[0] in ("doctor", "init"):
        is_init = args[0] == "init"
        opts = _parse_doctor_args(args[1:], is_init=is_init)
        raise SystemExit(
            doctor(
                __version__,
                as_json=opts.as_json,
                check_catia=opts.check_catia,
                profile=opts.profile,
                client=opts.client,
                write_config=opts.write_config,
                config_path=opts.config_path,
                server_name=opts.server_name,
                dry_run=opts.dry_run,
            )
        )
    if "--doctor" in args or "--version" in args:
        # --version is the same command by another name: it is what an MCP client
        # configuration uses to prove the binary runs at all.
        code = doctor(__version__)
        raise SystemExit(code)
    announce(__version__)
    try:
        from catia_mcp.server import main as server_main
    except Exception:                     # noqa: BLE001 - re-raised after the hint
        cfg = _pyvenv_cfg() or "<venv>\\pyvenv.cfg"
        detail = traceback.format_exc()
        message = ("catia-mcp could not import its own server, so no tool was "
                   "registered and the client will show none. " + _REBUILD_HINT.format(cfg=cfg))
        try:
            sys.stderr.write(message + "\n" + detail)
            sys.stderr.flush()
            with open(LOG_PATH, "a", encoding="utf-8") as handle:
                handle.write(message + "\n" + detail)
        except Exception:                 # noqa: BLE001
            pass
        raise SystemExit(1) from None
    server_main(args)


if __name__ == "__main__":
    main()
