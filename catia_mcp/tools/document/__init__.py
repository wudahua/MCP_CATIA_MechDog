"""Document management tools for CATIA V5.

Create, open, save, close, and list documents (Part, Product, Drawing).
"""

from __future__ import annotations

from typing import Any

from catia_mcp import dialogs  # noqa: F401 - re-exported for backward compat
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import ArgumentRejected
from catia_mcp.tools._schemas.document import (
    get_tool_definitions as _get_document_tool_definitions,
)
from catia_mcp.tools.document.lifecycle import DocumentLifecycleMixin
from catia_mcp.tools.document.session import DocumentSessionMixin
from catia_mcp.tools.document.storage import DocumentStorageMixin


class DocumentTools(
    DocumentLifecycleMixin,
    DocumentStorageMixin,
    DocumentSessionMixin,
):
    """Tools for managing CATIA V5 documents."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return _get_document_tool_definitions()

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_connect":
                return self.conn.connect()
            case "catia_disconnect":
                return self.conn.disconnect()
            case "catia_new_part":
                return self._new_part(arguments.get("name"),
                                      arguments.get("file_path"),
                                      bool(arguments.get("overwrite", False)),
                                      bool(arguments.get("ascii_fallback", False)),
                                      arguments.get("ascii_name"),
                                      bool(arguments.get("defer_save", False)))
            case "catia_new_product":
                return self._new_product(arguments.get("name"),
                                         arguments.get("file_path"),
                                         bool(arguments.get("overwrite", False)))
            case "catia_open_document":
                # A10 (2026-12-04 report): three tools, three spellings. The alias
                # costs nothing and the refusal below is what a caller reads when
                # neither spelling is there.
                opened = (arguments.get("file_path") or arguments.get("path")
                          or arguments.get("file"))
                if not opened:
                    raise ArgumentRejected(
                        "catia_open_document needs 'file_path' (alias: 'path') - the "
                        "file to open. Nothing was opened.",
                        code="BAD_ARGUMENT", stage="validate",
                        next_actions=[
                            "catia_open_document(file_path='C:/.../P01.CATPart')",
                        ])
                return self._open_document(opened)
            case "catia_save_document":
                return self._save_document(arguments.get("file_path"),
                                           bool(arguments.get("overwrite", False)),
                                           bool(arguments.get("ascii_fallback", False)),
                                           arguments.get("ascii_name"),
                                           arguments.get("document")
                                           or arguments.get("name"))
            case "catia_save_as_copy":
                return self._save_as_copy(
                    arguments["file_path"], bool(arguments.get("overwrite", True)),
                    arguments.get("part_number"))
            case "catia_close_document":
                return self._close_document(arguments.get("save", False),
                                            arguments.get("document")
                                            or arguments.get("name"),
                                            bool(arguments.get("all_unmodified",
                                                              False)))
            case "catia_list_documents":
                return self._list_documents()
            case "catia_get_active_document_info":
                return self._get_active_document_info()
            case "catia_activate_document":
                return self._activate_document(
                    arguments.get("name")
                    or arguments.get("document")
                    or arguments.get("document_name") or "")
            case "catia_set_part_number":
                return self._set_part_number(
                    arguments["part_number"], arguments.get("component_name"))
            case _:
                raise ArgumentRejected(f"Unknown document tool: {tool_name}")
