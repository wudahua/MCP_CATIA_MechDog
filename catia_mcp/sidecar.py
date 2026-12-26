"""Optional session-metadata sidecar persistence for CATIA documents.

Several MCP capabilities depend on process-local tables recorded at authoring
time because CATIA V5 COM does not expose readable sketch coordinates or
reverse dependency queries (``sketch_outlines``, ``sketch_aliases``,
``owned_points``, ``gsd_shape_notes``). When ``CATIA_MCP_SIDECAR=1`` is set,
saving/opening a document persists/restores those tables beside the file as
``<doc_path>.catia_mcp.meta.json``, guarded by a file size + mtime fingerprint.

Disabled by default so no extra files are written into user directories unless
explicitly opted in.
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any

SCHEMA_VERSION = 1
SIDECAR_SUFFIX = ".catia_mcp.meta.json"
_TABLE_NAMES = (
    "sketch_outlines",
    "sketch_aliases",
    "owned_points",
    "gsd_shape_notes",
    "face_aliases",
)


def enabled() -> bool:
    """True only when explicitly enabled via ``CATIA_MCP_SIDECAR``."""
    return os.environ.get("CATIA_MCP_SIDECAR", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def sidecar_path(doc_path: str) -> str:
    """Path of the sidecar JSON file beside ``doc_path``."""
    return f"{doc_path}{SIDECAR_SUFFIX}"


def _file_fingerprint(doc_path: str) -> dict[str, int] | None:
    try:
        st = os.stat(doc_path)
    except OSError:
        return None
    return {"size_bytes": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}


def _extract_doc_entries(store: Any, prefix: str) -> dict[str, Any]:
    if not isinstance(store, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in store.items():
        if isinstance(key, str) and key.startswith(prefix):
            out[key[len(prefix):]] = value
    return out


def rename_document_entries(conn: Any, old_name: str, new_name: str) -> int:
    """Migrate session metadata keys from ``old_name::*`` to ``new_name::*``.

    When a newly created document (e.g. ``Part1.CATPart``) is saved via SaveAs
    to a new file name (e.g. ``Bracket.CATPart``), ``doc.Name`` changes while
    earlier authoring records still carry the pre-SaveAs prefix. Calling this
    keeps both in-memory lookups and sidecar saves aligned with the saved name.
    """
    if not old_name or not new_name or old_name == new_name:
        return 0
    old_prefix = f"{old_name}::"
    new_prefix = f"{new_name}::"
    moved = 0
    for table in _TABLE_NAMES:
        store = getattr(conn, table, None)
        if not isinstance(store, dict):
            continue
        keys = [k for k in list(store.keys()) if isinstance(k, str) and k.startswith(old_prefix)]
        for old_key in keys:
            new_key = new_prefix + old_key[len(old_prefix):]
            store[new_key] = store.pop(old_key)
            moved += 1
    return moved


def save_sidecar(conn: Any, doc_path: str, doc_name: str) -> dict[str, Any]:
    """Write session metadata for ``doc_name`` beside ``doc_path`` atomically."""
    if not doc_path or not doc_name:
        return {"written": False, "reason": "missing_path"}
    fingerprint = _file_fingerprint(doc_path)
    if fingerprint is None:
        return {"written": False, "reason": "missing_file"}

    prefix = f"{doc_name}::"
    sections: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    total = 0
    for table in _TABLE_NAMES:
        entries = _extract_doc_entries(getattr(conn, table, None), prefix)
        sections[table] = entries
        counts[table] = len(entries)
        total += len(entries)

    if total == 0:
        return {"written": False, "reason": "empty"}

    try:
        from catia_mcp import __version__ as mcp_version
    except Exception:  # noqa: BLE001
        mcp_version = "unknown"

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "mcp_version": mcp_version,
        "document_name": doc_name,
        "file_fingerprint": fingerprint,
        **sections,
    }
    target = sidecar_path(doc_path)
    target_dir = os.path.dirname(os.path.abspath(target)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".catia_mcp_meta_", suffix=".tmp", dir=target_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_path, target)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return {"written": True, "path": target, "counts": counts}


def load_sidecar(conn: Any, doc_path: str, doc_name: str) -> dict[str, Any]:
    """Load sidecar metadata for ``doc_name`` if present and not stale."""
    if not doc_path or not doc_name:
        return {"loaded": False, "stale": False, "reason": "missing_path"}
    target = sidecar_path(doc_path)
    if not os.path.isfile(target):
        return {"loaded": False, "stale": False, "reason": "not_found"}
    current = _file_fingerprint(doc_path)
    if current is None:
        return {"loaded": False, "stale": False, "reason": "missing_file"}
    try:
        with open(target, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception as exc:  # noqa: BLE001
        return {"loaded": False, "stale": False, "reason": f"corrupt_sidecar: {exc}"}

    if not isinstance(payload, dict):
        return {"loaded": False, "stale": False, "reason": "invalid_payload"}

    saved_fp = payload.get("file_fingerprint") or {}
    if (
        saved_fp.get("size_bytes") != current["size_bytes"]
        or saved_fp.get("mtime_ns") != current["mtime_ns"]
    ):
        return {
            "loaded": False,
            "stale": True,
            "path": target,
            "reason": "file modified outside MCP since sidecar was written",
        }

    prefix = f"{doc_name}::"
    counts: dict[str, int] = {}
    for table in _TABLE_NAMES:
        entries = payload.get(table)
        if not isinstance(entries, dict):
            counts[table] = 0
            continue
        store = getattr(conn, table, None)
        if not isinstance(store, dict):
            store = {}
            try:
                setattr(conn, table, store)
            except Exception:  # noqa: BLE001
                counts[table] = 0
                continue
        for local_key, value in entries.items():
            store[f"{prefix}{local_key}"] = value
        counts[table] = len(entries)

    return {"loaded": True, "stale": False, "path": target, "counts": counts}
