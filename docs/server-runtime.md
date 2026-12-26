# Serialized CATIA execution

MCP requests enqueue work on one persistent STA thread (`ThreadPoolExecutor(max_workers=1, thread_name_prefix="catia-sta")`). Connection initialization,
tool execution and connection cleanup use that same thread. As of **v0.6.0**, the server registers **168 tools across 14 modules** (the original 98 upstream tools plus 70 fork additions).

## Envelopes and static guards

Server-boundary failures return an `ok/code/operation_id/tool/message/data/effects/diagnostics/warnings/recovery` envelope as both structured content and indented JSON text, with MCP `isError=true`. Input validation failures (including `UNKNOWN_ARGUMENT` for undeclared keys) do not access COM and report `failure_stage="validate"` with `modified=false`.

- Pre-execution refusals use typed exceptions (`ArgumentRejected`, `ArgumentOutOfRange`, `PreconditionRejected`, `InternalError`) enforced by a zero-baseline AST guard (`tests/test_argument_envelopes.py`).
- All **168/168** public tools return the unified `operation_result` / `success_result` envelope, enforced by a permanent zero-baseline recursive AST guard (`tests/test_server_gate_offline_tools_2026_12_12.py`, `BASELINE = frozenset()`).
- `catia_mcp/connection.py` tracks an explicit session-health state machine (`disconnected` / `healthy` / `degraded` / `reconnecting`). On COM disconnect HRESULTs (`0x800706BA`, `0x80010108`, `0x80010105`, `0x800706BE`), `server.py` clears stale handles, returns `COM_DISCONNECTED` with `data.session_health` and `next_actions`, and skips `_session_state()` so it does not silently reconnect and mask `degraded`.

Missing Automation methods retain the guidance about release availability, pywin32 cache and workbench licences in `message`. Exceptions include their message and traceback in `catia_mcp.log`.

## Cancellation and modal-dialog protection

An ordinary error affects one call. Correct the input or inspect CATIA, then call again; it does not require restarting the server. A cancelled client request does not stop an already queued or executing COM operation. The worker completes it before starting another call. Cancellation does not establish model rollback; inspect the model before repeating a write.

Modal-dialog handling has two layers:

- `catia_mcp/dialogs.py`: a PID-scoped watchdog answers `#32770` message boxes during save/close calls without touching human-opened `CATDlgDialog` panels.
- `catia_mcp/guard.py`: high-risk operations known to trigger unrecoverable file prompts (currently `add_components` and `ping`) run in an isolated child process; on timeout the child is killed to free the server and release the STA worker.

There is no global unknown-session latch in this runtime change. It does not introduce CAA tools, binaries, dependencies or native delivery-state handling. If a non-allowlisted `CATDlgDialog` panel still blocks an in-process call, close the dialog (or terminate CNEXT and restart MCP).

## Verification

Install and run the offline regressions:

```sh
python -m pip install -e ".[dev]"
python -m pytest tests -q
```

Windows CI runs this command on Python 3.10 and 3.12. Local tests use COM doubles for thread ownership, serialization, errors, AST guards and cancellation; live B30 verification scripts live under `scripts/b30_*`.
