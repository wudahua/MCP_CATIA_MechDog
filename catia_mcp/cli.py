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

import os
import platform
import sys
import traceback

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


def doctor(version: str) -> int:
    """Print the environment, try every import, and say whether a start can work."""
    lines = environment_lines(version)
    problems: list[str] = []
    print("\n".join(lines))
    state = _venv_state()
    if "MISMATCH" in state or "no 'home' key" in state:
        problems.append("the virtual environment points at a base interpreter that "
                        "is not the one running")
    for module in ("mcp", "jsonschema", "win32com.client"):
        try:
            __import__(module)
            print(f"import {module:16s} ok")
        except Exception as exc:          # noqa: BLE001 - that is the point
            print(f"import {module:16s} FAILED: {exc}".rstrip())
            problems.append(f"{module} cannot be imported")
    try:
        import catia_mcp
        print(f"import catia_mcp         ok ({catia_mcp.__file__})")
    except Exception as exc:              # noqa: BLE001
        print(f"import catia_mcp         FAILED: {exc}")
        problems.append("the package itself cannot be imported")
    if problems:
        cfg = _pyvenv_cfg() or "<venv>\\pyvenv.cfg"
        print("\nNOT ABLE TO START: " + "; ".join(problems) + ". "
              + _REBUILD_HINT.format(cfg=cfg))
        return 1
    print("\nOK: this interpreter can start the server. If an MCP client still "
          "shows no tools, the client started a DIFFERENT interpreter - check the "
          "command in its server configuration.")
    return 0


def main(argv: list[str] | None = None) -> None:
    from catia_mcp import __version__

    args = list(sys.argv[1:] if argv is None else argv)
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
