"""Document management tools for CATIA V5.

Create, open, save, close, and list documents (Part, Product, Drawing).
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from catia_mcp import dialogs, sidecar
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import (
    ArgumentRejected,
    CodedError,
    ComponentNotFound,
    PathNotSupported,
    PreconditionRejected,
    envelope_message,
    success_result,
)


class DocumentTools:
    """Tools for managing CATIA V5 documents."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_connect",
                "description": (
                    "Connect to CATIA V5. Attaches to a running instance or launches a new one. "
                    "Must be called before any other CATIA tool."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_disconnect",
                "description": "Disconnect from CATIA V5 (does not close CATIA).",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_new_part",
                "description": (
                    "Create a new empty Part document in CATIA V5. "
                    "A Part is used for single-body 3D modeling (sketches + features). "
                    "Pass file_path to save it immediately: a part that has geometry "
                    "but no path cannot be saved later, and it cannot be inserted "
                    "into an assembly either - the caller only finds out when "
                    "catia_add_component cannot find the file (reported 2026-10-25). "
                    "The measured-safe order for a build is new_part(file_path=...) "
                    "then build. "
                    "THE FIRST SAVE IS doc.SaveAs(path) - a bare doc.Save() cannot "
                    "give a never-saved document a path, and this build refuses "
                    "it. Both failures carry the call they came from in their "
                    "first line ('this call was a bare doc.Save()' vs 'this call "
                    "was doc.SaveAs(...)'), because those are different problems "
                    "with different answers. "
                    "IF THIS CALL FAILS TO SAVE, the empty part is closed again "
                    "rather than left pathless, and the reply says the path in "
                    "full. "
                    "A NON-ASCII FOLDER is environment-dependent, with measurements "
                    "on both sides: nine successes here (2026-11-07/08, five and "
                    "four path shapes) against eight failures and no success on "
                    "the 2026-11-09 reporter's machine (0.3.81/0.3.83/0.3.85/0.3.87, "
                    "empty session and multi-document alike) - while a save of a "
                    "document that ALREADY has a path into that same folder "
                    "succeeded every time, on both. So the deterministic part is "
                    "not the folder, it is 'first save of a pathless document'. "
                    "Since 0.3.89 EVERY first save takes the staged route: SaveAs "
                    "into %TEMP%, then SaveAs onto the path asked for - the second "
                    "call is exactly the one measured working on both machines, "
                    "and no rule about what the folder looks like stands between "
                    "the caller and it (0.3.88 gated that on 'folder is "
                    "non-ASCII', and a report then described a folder shape where "
                    "the gate apparently never fired). If the staged route fails "
                    "too, the direct SaveAs is still attempted and the reply says "
                    "both. "
                    "A FAILED SAVE NOW CARRIES ITS ROUTE: data.save_route lists "
                    "every step this call took (enter, route_decision, "
                    "staging_save, staging_move, bare_save, save_as), with each COM "
                    "answer and the temp path used - so 'the staged branch never "
                    "ran' and 'its second step failed' can be told apart from the "
                    "envelope instead of re-derived from prose. route_decision "
                    "names the branch AND the facts it was chosen on (has_path, "
                    "same_file, file_exists, holder), because a 2026-11-10 report "
                    "had to infer the branch from a data.call. A document with no "
                    "path can never be sent to a bare Save: that call cannot give "
                    "it one, so it goes through the staged route whatever the "
                    "session says about its FullName. "
                    "A non-ASCII FILE NAME is refused outright (PATH_NOT_ASCII) - "
                    "this build cannot write or open one. The failure text carries "
                    "CATIA's own error; read it before assuming a permission "
                    "problem."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Optional name for the part",
                        },
                        "file_path": {
                            "type": "string",
                            "description": (
                                "Save the new part here straight away, e.g. "
                                "'E:/WB_CATIA/parts/P05.CATPart'. REQUIRED unless "
                                "defer_save=true: a part with no path cannot be "
                                "saved later (a first save needs a path) and "
                                "cannot be inserted into an assembly, so building "
                                "in one is wasted work (2026-11-19 report, P1-7). "
                                "Missing parent folders are created. The FILE NAME "
                                "must be ASCII (PATH_NOT_ASCII otherwise); a "
                                "non-ASCII folder is accepted - see the tool "
                                "description for what to do if CATIA refuses the "
                                "first save there."
                            ),
                        },
                        "defer_save": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Create the part WITHOUT a path on purpose - a "
                                "scratch document you intend to discard. Without "
                                "this flag, a call with no file_path is refused."
                            ),
                        },
                        "overwrite": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Replace an existing file at file_path. Without it "
                                "the call reports the existing file instead of "
                                "overwriting it - and until 0.3.106 that refusal "
                                "told callers to pass this parameter while the "
                                "schema did not have it. OVERWRITING A PART FILE "
                                "THAT AN ASSEMBLY REFERENCES BREAKS ITS INSTANCES: "
                                "CATIA identifies a part by an internal id, not by "
                                "path, so after the rebuild the assembly's "
                                "components keep their pose but cannot resolve "
                                "their part (reopening does not mend them; "
                                "measured 2026-11-21/2026-12-22). Close the "
                                "assembly first, and after rebuilding repair the "
                                "instances with catia_replace_component("
                                "component_name=[...], file_path=..., "
                                "keep_name=true) or repair several parts in one "
                                "call with file_path_map={...}."
                            ),
                        },
                        "ascii_fallback": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "ONE STEP instead of two, for a non-ASCII FILE NAME: "
                                "convert the name to ASCII, create the part there, "
                                "and put the original wording in the part number - "
                                "the combination the refusal otherwise tells you to "
                                "assemble by hand (2026-11-14 report, P1-5). "
                                "The conversion keeps the ASCII letters and digits "
                                "already in the name and drops the rest "
                                "('苹果AirPods一二代.CATPart' -> 'AirPods.CATPart'); "
                                "it is DETERMINISTIC, so repeating the call lands on "
                                "the same file instead of a second one beside it. "
                                "A non-ASCII FOLDER needs nothing here - it saves "
                                "normally (measured on B30 in nine attempts). "
                                "The reply always states the real path it used."
                            ),
                        },
                        "ascii_name": {
                            "type": "string",
                            "description": (
                                "With ascii_fallback: the file name to use, without "
                                "the extension - your choice instead of the "
                                "derivation. The projection keeps only the ASCII "
                                "characters already in the name, so '苹果AirPods一号' "
                                "and '苹果AirPods二代' both become 'AirPods', and the "
                                "second one could not be created at all "
                                "(2026-11-14 report, N5). ASCII only: a non-ASCII "
                                "value here is refused before anything is created."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_new_product",
                "description": (
                    "Create a new empty Product (assembly) document in CATIA V5. "
                    "A Product is used to assemble multiple Parts together. "
                    "READ THIS BEFORE PLANNING A CONSTRAINED ASSEMBLY: assembly "
                    "constraints are UNAVAILABLE on this build. "
                    "AddMonoEltCst answers E_FAIL for all 14 constraint codes "
                    "on the product collection while the same call succeeds on "
                    "a sketch, and Product.Connections('CATIAConstraints') "
                    "raises, so the constraint collection cannot even be read "
                    "(B30 2026-10-23 and 2026-11-19; re-confirmed on B32 SP6 "
                    "2026-12-13). catia_fix_constraint / coincidence / offset / "
                    "angle all refuse. An assembly here is PLACED, not "
                    "constrained: write each instance's pose with "
                    "catia_set_component_transform and accept that moving one "
                    "instance does not move its neighbours. Plan the poses from "
                    "a 13-tuple table, not from mates."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Optional name for the product/assembly",
                        },
                        "file_path": {
                            "type": "string",
                            "description": (
                                "Save the new Product here in the same call, the "
                                "way catia_new_part does. An assembly with no path "
                                "cannot be referenced by catia_add_component, so "
                                "leaving this out makes every plan two steps and "
                                "one forgotten save away from a product nothing "
                                "can be added to (reported 2026-11-01). The path "
                                "must not already be open in this session."
                            ),
                        },
                        "overwrite": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Replace an existing file at file_path, the way "
                                "catia_new_part(overwrite=true) does. Without it an "
                                "existing assembly file is refused rather than "
                                "replaced (A4, 2026-12-04 report: rebuilding an "
                                "assembly meant shipping 'Gripper_v2.CATProduct', "
                                "because the planned name was taken). The same "
                                "warning about saved assemblies that still "
                                "reference the file is printed here."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_open_document",
                "description": (
                    "Open an existing CATIA document from a file path (.CATPart, "
                    ".CATProduct, .CATDrawing). A document that is already open is "
                    "ACTIVATED instead of opened again: CATIA would ask whether to "
                    "reload it, and a reload discards unsaved edits. Opening a "
                    "product brings its components in without windows of their own."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": (
                                "Full path to the CATIA document to open. Alias: "
                                "'path' - the three file-taking tools used to want "
                                "three spellings (A10, 2026-12-04 report)."
                            ),
                        },
                        "path": {
                            "type": "string",
                            "description": "Alias of 'file_path'.",
                        },
                    },
                    "anyOf": [{"required": ["file_path"]},
                              {"required": ["path"]}],
                },
            },
            {
                "name": "catia_save_document",
                "description": (
                    "Save the active CATIA document. Optionally save to a new path (Save As). "
                    "Retries around CATIA's modal dialogs (overwrite prompt, first-SaveAs "
                    "dialog), which would otherwise freeze the worker thread. "
                    "With file_path this is Save As. On V5-6R2020 B30 the raw "
                    "Document.SaveAs refused a part that already had geometry (E_FAIL), "
                    "but this tool goes through the FileSystem service instead of the raw "
                    "call, and on V5-6R2022 B32 SP6 a part with 3 bodies and 35 features "
                    "saved-as in one call (measured by the reporter 2026-10-24). Try it "
                    "before assuming you must rebuild: if CATIA refuses, nothing is lost. "
                    "The order that always works is still to save the empty part to its "
                    "final path right after catia_new_part, then model, then call this "
                    "tool with no file_path - that goes through doc.Save(). "
                    "OVERWRITE IS REFUSED BY DEFAULT: if file_path already exists "
                    "and is not this document's own file, the call stops and names "
                    "the file (size, last modified) instead of replacing it. Pass "
                    "overwrite=true to mean it. Added after a verification run "
                    "saved a new empty part onto a finished P03_prop.CATPart and "
                    "lost it - the overwrite had been silent (reported 2026-10-25)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Optional new file path for Save As",
                        },
                        "overwrite": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Replace an existing file at file_path. Without "
                                "it, an existing file is reported instead of "
                                "overwritten."
                            ),
                        },
                        "ascii_fallback": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Convert a non-ASCII FILE NAME to ASCII and save "
                                "there, in one call (2026-11-14 report, P1-5). "
                                "It does NOT touch the part number - this document "
                                "already has one, and overwriting text the caller "
                                "may have set on purpose is not a repair; the reply "
                                "names the catia_set_part_number call to make if "
                                "you want the wording in the tree. Deterministic: "
                                "the same request produces the same file name."
                            ),
                        },
                        "ascii_name": {
                            "type": "string",
                            "description": (
                                "With ascii_fallback: the file name to save under, "
                                "without the extension, instead of the derived one. "
                                "The derivation keeps only what was already ASCII, so "
                                "two different Chinese names can land on one file "
                                "(N5). Refused if it is this document's own path - "
                                "that would be a re-save, not a second file."
                            ),
                        },
                        "document": {
                            "type": "string",
                            "description": (
                                "Save THIS open document in place, without making it "
                                "active first (alias: name). Cannot be combined with "
                                "file_path - that pair is refused, because 'save in "
                                "place' and 'save as' answer different questions. "
                                "catia_run_plan uses it to save every document its "
                                "steps touched; a caller that built two parts in one "
                                "session does not have to activate them one by one."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_save_as_copy",
                "description": (
                    "Save the active document, then copy the saved file to another path. "
                    "Use this to keep a snapshot once the model already has geometry: "
                    "catia_save_document's Save As is refused after the first solid exists "
                    "(E_FAIL on V5-6R2020 B30), but doc.Save() followed by a file-system "
                    "copy is not. The open document keeps its original path, so the working "
                    "file is untouched."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Target path for the copy (.CATPart/.CATProduct).",
                        },
                        "overwrite": {
                            "type": "boolean",
                            "description": "Replace the target if it exists (default true).",
                            "default": True,
                        },
                        "part_number": {
                            "type": "string",
                            "description": (
                                "Also rewrite the COPY's 零件编号 to this. Without "
                                "it the copy carries the original's part number, "
                                "so inserting it produces instances named after the "
                                "ORIGINAL part (copy P05_legrod -> P06_mir_legrod "
                                "and the tree says P05_legrod.6), which is also "
                                "what a {part_number, occurrence} lookup then "
                                "matches. Costs one open/save/close of the copy. "
                                "Omit to leave the copy byte-identical."
                            ),
                        },
                    },
                    "required": ["file_path"],
                },
            },
            {
                "name": "catia_close_document",
                "description": (
                    "Close a CATIA document - the ACTIVE one by default, or the one "
                    "named by 'document'.\n"
                    "'document' exists because the recovery advice for "
                    "DOCUMENT_IDENTITY_CONFLICT ('close the loaded copy first') used "
                    "to name this tool with a parameter it did not have, so following "
                    "the advice closed whatever happened to be active (reported "
                    "2026-11-08, M4). A name that matches more than one open document "
                    "is refused with the candidates listed, not resolved silently.\n"
                    "CATIA KEEPS a part that an open assembly references and defers "
                    "the close; that is reported as closed: false with the holders "
                    "named, because it is CATIA's ordinary behaviour rather than a "
                    "failure.\n"
                    "all_unmodified=true is the batch form: close every open document "
                    "CATIA reports as unmodified AND that has a real file on disk. "
                    "Both conditions are needed - measured 2026-11-13, a brand-new "
                    "part and a brand-new product both answer Saved=true while their "
                    "FullName is just 'Fresh.CATPart', so 'unmodified' alone would "
                    "close work that exists nowhere. The active document is left "
                    "alone (every other tool acts on it), and the reply counts what "
                    "it closed, what it left and why. Use it to clear the 98 stale "
                    "documents catia_diagnose reports."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "all_unmodified": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Close EVERY open document that CATIA reports as "
                                "unmodified and that exists as a file on disk. The "
                                "active document is kept, and documents with unsaved "
                                "changes or no file are named in the reply instead of "
                                "being closed. Cannot be combined with 'document' or "
                                "with save=true."
                            ),
                        },
                        "save": {
                            "type": "boolean",
                            "description": "Whether to save before closing (default: false)",
                            "default": False,
                        },
                        "document": {
                            "type": "string",
                            "description": (
                                "Name ('P05.CATPart') or full path of the document to "
                                "close. Omit to close the active one. A part held by "
                                "an open assembly or an unsaved document still needs "
                                "the active-document route. Alias: 'name' (A10, "
                                "2026-12-04 report: this tool takes 'document' while "
                                "catia_new_part takes 'name', and both were sent "
                                "wrong once)."
                            ),
                        },
                        "name": {
                            "type": "string",
                            "description": "Alias of 'document'.",
                        },
                    },
                },
            },
            {
                "name": "catia_list_documents",
                "description": "List all open documents in CATIA V5 with their types and paths.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_get_active_document_info",
                "description": (
                    "Get detailed info about the active CATIA document: "
                    "name, type, path, part bodies, features, etc."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_activate_document",
                "description": (
                    "Bring an already-open document to the front so the other tools act "
                    "on it. With a Part and a Product open at once there was no way back "
                    "to the Part except closing the Product (reported 2026-10-23). "
                    "Matches the document name exactly first, then as a stem, then both "
                    "again ignoring case, so 'P05_stand.CATPart', 'P05_stand' and "
                    "'p05_STAND' all work. The name is accepted as 'name', "
                    "'document' or 'document_name' - every other tool spells it "
                    "'document', and having exactly one tool insist on 'name' cost "
                    "a round trip (reported 2026-10-26)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Document name, as listed by catia_list_documents",
                        },
                        "document": {
                            "type": "string",
                            "description": "Alias of 'name'.",
                        },
                        "document_name": {
                            "type": "string",
                            "description": "Alias of 'name'.",
                        },
                    },
                    "anyOf": [
                        {"required": ["name"]},
                        {"required": ["document"]},
                        {"required": ["document_name"]},
                    ],
                },
            },
            {
                "name": "catia_set_part_number",
                "description": (
                    "Set the part number (零件编号) of the active part document, or of one "
                    "component when component_name is given. Every part built from the "
                    "same template carries the template's number, so an assembly of 24 "
                    "distinct parts can end up with 24 items all called 'Part1' — CATIA "
                    "then reports '零件编号 Part1 已存在。在装配中，零件编号必须是唯一的'. "
                    "The number, not the instance name, is what the BOM and "
                    "catia_list_components report."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "part_number": {
                            "type": "string",
                            "description": "New part number, e.g. 'drone stand'",
                        },
                        "component_name": {
                            "type": "string",
                            "description": (
                                "Optional: set this component's number inside the active "
                                "product instead of the whole document's"
                            ),
                        },
                    },
                    "required": ["part_number"],
                },
            },
        ]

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

    def _twin_documents(self, doc: Any) -> list[dict[str, Any]]:
        """Other open documents with the SAME ``Name`` as ``doc`` - not ``doc``.

        "Not doc" is the whole difficulty, and 0.3.36 got it wrong: it compared
        the handles with ``is``, which pywin32 never satisfies (``Documents.Item``
        returns a NEW Python wrapper each access, so even ``Item(1) is Item(1)``
        is False). Every document therefore had at least one "twin" - itself - and
        the warning fired on every new part and every activation, while the count
        was one higher than the truth (reported 2026-10-28, new P1: "Another open
        document is already called 'SOLO36.CATPart' (1 of them)" on the first
        document ever created under that name).

        Identity comes from ``CATIAConnection.same_document``, which compares
        through COM and knows the fallback. The result is "the OTHER documents",
        so a caller saying ``len(others) + 1`` counts documents correctly.

        Guarded, unlike every other connection call in this file: this is an
        advisory warning ("another document answers to this name"), and a
        connection stub that cannot enumerate documents should lose the warning,
        not the tool call. The refusal itself lives in the resolver, which has no
        such fallback.
        """
        rows = getattr(self.conn, "_document_rows", None)
        if not callable(rows):
            return []
        try:
            name = str(doc.Name)
            # Names only: this answer is a COUNT, and each document's FullName
            # read costs ~1.9 ms on B30 (measured 2026-10-28) for a field the
            # warning never prints.
            enumerated = rows(with_paths=False)
        except Exception:  # noqa: BLE001 - never turn a warning into a failure
            return []
        others: list[dict[str, Any]] = []
        for row in enumerated:
            if row["name"] != name:
                continue
            if self.conn.same_document(row["doc"], doc):
                continue
            others.append(row)
        return others

    def _name_collision_note(self, doc: Any) -> str:
        """A sentence when another open document already carries this name.

        ``name=`` sets the part number, and CATIA names an unsaved document after
        it - so calling this tool twice with one name leaves two documents called
        ``DUP35.CATPart``, and ``document='DUP35.CATPart'`` then means whichever
        one the resolver reaches first. That was a silent wrong answer for a
        whole release (reported 2026-10-28, P1), and this tool is what creates the
        situation, so it is where the caller has to hear about it: at the moment
        the second copy appears, when renaming is still cheap.
        """
        try:
            name = str(doc.Name)
        except Exception:  # noqa: BLE001 - no name, no claim
            return ""
        others = self._twin_documents(doc)
        if not others:
            return ""
        return (f" ⚠ Another open document is already called '{name}' "
                f"({len(others)} of them). CATIA names a document after its part "
                "number, so two documents can share one name - and then "
                "document='<name>' is ambiguous and this server refuses it with "
                "DOCUMENT_NAME_AMBIGUOUS instead of picking one. Save this one to a "
                "different path, or give it a different part number, before using "
                "document= by name.")

    def _new_part(self, name: str | None = None,
                  file_path: str | None = None,
                  overwrite: bool = False,
                  ascii_fallback: bool = False,
                  ascii_name: str | None = None,
                  defer_save: bool = False) -> str:
        # A PART WITH NO PATH IS A DEAD END, AND IT IS CHEAP TO REFUSE.
        # The 2026-11-19 report made one by accident and got a reply telling it
        # to save "because a part that has geometry but no path cannot be saved
        # later" - true, but said after the document exists, so the only way out
        # was close-and-rebuild. The refusal costs nothing: nothing has been
        # added to the document list at this point.
        if not file_path and not defer_save:
            raise ArgumentRejected(
                "catia_new_part was called without 'file_path'. Such a part "
                "cannot be saved (a first save needs a path) and cannot be "
                "inserted into an assembly, so the only thing left to do with it "
                "is close it - which is what the 2026-11-19 report had to do. "
                "Nothing was created. Pass file_path, or defer_save=true to say "
                "you know it is a scratch document.",
                code="MISSING_FILE_PATH", stage="validate", modified=False,
                next_actions=[
                    "catia_new_part(name='...', file_path='E:/WB_CATIA/parts/P01.CATPart')",
                    "or catia_new_part(name='...', defer_save=true) for a "
                    "document you intend to throw away",
                ])
        self._check_ascii_name(ascii_name)
        self.conn.ensure_connected()
        docs = self.conn.documents
        # Whether overwrite=true closed an UNMODIFIED document to free this path.
        closed_clean = ""
        close_error = ""
        # THE ONE-STEP WORKAROUND the 2026-11-14 report asked for (P1-5): the
        # refusal used to name the combination and leave the caller to build it.
        # Only a non-ASCII NAME reaches this - a Chinese FOLDER saves normally
        # (measured on B30 in nine attempts), so there is nothing to convert there.
        fallback_note = ""
        if file_path and ascii_fallback and not os.path.basename(
                str(file_path)).isascii():
            original = os.path.basename(str(file_path))
            converted, title = self._ascii_name_for(str(file_path), ascii_name)
            # Two Chinese names can project onto one ASCII name; only a document
            # that is open AND a different part proves it (see the method).
            plain = converted
            alternate = self._disambiguate_ascii(converted, title)
            disambiguated = alternate is not None
            if alternate is not None:
                converted = alternate
            file_path = converted
            if not name:
                # The Chinese wording goes where CATIA stores text properly. The
                # caller can still override it with 'name'.
                name = title
            fallback_note = (
                f" [ascii_fallback: '{original}' cannot be a CATIA file name on "
                f"this build, so the file is '{os.path.basename(converted)}'"
                + (f" and the wording was kept as the part number" if name == title
                   else "")
                + (". A DIFFERENT part was already open at the plain name "
                   f"'{os.path.basename(plain)}', so the suffix was added - it is "
                   "derived from this name, not a counter, so repeating this call "
                   "produces it again" if disambiguated else "")
                + ". Repeating this call produces the same name - the conversion is "
                  "not randomised.]")
        # Refuse BEFORE adding a document, because the failure is unrecoverable
        # once it has been added: `docs.Add` always makes a NEW document, and the
        # SaveAs onto a path another open document holds then fails (correctly -
        # the file is locked). What is left is a second document with the same
        # name and no path, and every later `document="P05_spherical_washer"`
        # answers "matches 2 open documents". Worse, the save had already put an
        # EMPTY part on disk, so the 14 steps of geometry went into the pathless
        # twin and the file looked finished-but-empty (reported 2026-11-01, P1,
        # hit three times in a 20-part build).
        if file_path:
            holder = self._document_at_path(str(file_path))
            # REBUILDING OVER AN UNMODIFIED DOCUMENT IS NOT A COLLISION
            # (2026-12-06 report, P2-6). A failed plan leaves its part in memory
            # and unsaved, on purpose - and then the same path cannot be built
            # again: catia_new_part answers DOCUMENT_ALREADY_OPEN, and
            # catia_close_document(all_unmodified=true) deliberately leaves the
            # ACTIVE document alone, so "start that part over" took two calls and
            # the reporter needed it six times in one 19-part build.
            #
            # The question is not whether the path is open, it is whether
            # anything would be LOST by closing it. `Document.Saved` answers that
            # (measured 2026-12-04: True after an empty new part, False once a pad
            # exists). With overwrite=true and nothing unsaved, the old document
            # is closed here and the call carries on as an ordinary overwrite;
            # with unsaved changes it stays the loud refusal, because closing
            # would throw work away.
            if holder is not None and overwrite:
                was = str(file_path)
                try:
                    was = str(holder.Name)
                except Exception:  # noqa: BLE001 - a name we cannot read
                    pass
                try:
                    clean = bool(holder.Saved)
                except Exception:  # noqa: BLE001 - unreadable is not "clean"
                    clean = False
                if clean:
                    try:
                        holder.Close()
                        closed_clean = was
                        holder = self._document_at_path(str(file_path))
                    except Exception as error:  # noqa: BLE001 - reported below
                        close_error = str(error).splitlines()[0][:120]
            if holder is not None:
                # WHERE THE WARNING ABOUT BREAKING AN ASSEMBLY BELONGS, measured
                # on B30 2026-11-21: with an assembly open, the parts it references
                # are in Application.Documents (catia_list_documents reports them
                # with component_of=<assembly>), and closing one is answered
                # "STILL OPEN ... the close request was accepted and deferred".
                # So this refusal - not a successful overwrite - is the ONLY moment
                # a caller is about to rebuild a file an assembly is using, and the
                # only moment the instances can still be read to name them.
                referenced = self._referenced_assemblies(str(file_path), docs)
                raise CodedError(
                    f"'{file_path}' is already open as '{holder.Name}', so this "
                    "call would leave a SECOND document with the same name and no "
                    "path, and the geometry would go into that one while the file "
                    "on disk stayed empty. Nothing was created."
                    + self._reference_warning(str(file_path), referenced,
                                              occurred=False)
                    + (f" overwrite=true tried to close it first, but the close "
                       f"failed ({close_error}) - so nothing was replaced "
                       "automatically." if close_error else
                       (" overwrite=true closes it automatically only when it has "
                        "NO unsaved changes; this one does, so closing it would "
                        "discard work." if overwrite else "")),
                    code="DOCUMENT_ALREADY_OPEN",
                    modified=False,
                    next_actions=[
                        "To keep building in the document that is already open: "
                        "catia_activate_document(name='...'), then continue - "
                        "nothing is lost",
                        "To start over on this file: catia_close_document(save=false) "
                        "first (or close it in CATIA), then call catia_new_part again",
                        "To write a second part beside it: pass a different file_path",
                    ] + ([
                        "A part an OPEN assembly references cannot be closed on its "
                        "own - close the assembly first, rebuild the part, then "
                        "reopen it and repair the instances in one call per part",
                    ] if referenced else []),
                    data={"path": str(file_path), "open_document": str(holder.Name),
                          **({"referenced_by": referenced} if referenced else {})},
                    stage="validate")
        # Reachable when the file is NOT loaded: an assembly whose instances are
        # already broken does not keep the part open, so this is the "rebuilding
        # the same file again" case. Same facts, past tense - the overwrite is
        # about to happen rather than blocked.
        overwrite_note = ""
        overwrite_facts: dict[str, Any] | None = None
        if file_path and overwrite and os.path.isfile(str(file_path)):
            overwrite_facts = self._referenced_assemblies(str(file_path), docs)
            overwrite_note = self._reference_warning(
                str(file_path), overwrite_facts, occurred=True)
            # The assemblies that are CLOSED cannot be seen by the guard above -
            # and that is the path the 2026-12-04 report walked (A2).
            overwrite_note += self._saved_reference_warning(str(file_path))
        doc = docs.Add("Part")
        # A fresh part has no sketches; carrying the previous part's would make
        # the first pad/pocket in this document use the wrong profile.
        self.conn.last_sketch = None
        self.conn.active_body = None
        try:
            self.conn.last_part_name = str(doc.Name)
        except Exception:  # noqa: BLE001 - drafting falls back to "pass part_name"
            self.conn.last_part_name = None
        part = self.conn.part_of(doc)
        # Part.Name is read-only on V5-6R2020/B32 (measured: "方法 Name 失败"), so
        # `name` cannot rename the part. What it CAN do is set 零件编号 - the field
        # the BOM and every assembly tree actually show - so do that instead of
        # reporting a half-success.
        note = ""
        part_number = None
        if name:
            try:
                product = doc.Product
                product.PartNumber = name
                part_number = name
                note = (f" Part number set to '{name}' (Part.Name is read-only on "
                        "V5, so this is what the tree and the BOM will show).")
            except Exception as exc:  # noqa: BLE001
                note = (f" Could not set the part number either ({exc}); rename "
                        "the instance later with catia_rename_component.")
        part_name = part.Name
        self.conn.refresh_display()
        saved = ""
        if file_path:
            # The one failure this prevents: a part built for half an hour,
            # never saved, and then unavailable to catia_add_component because
            # there is no file (reported 2026-10-25). Saving here means the
            # document has a path from its first feature on.
            try:
                # `overwrite` used to stop here, and it was not even in the schema:
                # the refusal that says "Pass overwrite=true if you mean to replace
                # it" told callers to pass something they had no way to pass (found
                # 2026-11-11 while writing a probe, which then stopped on its own
                # leftovers exactly as the 0.3.104 audit had to work around).
                saved = " " + envelope_message(self._save_document(str(file_path), overwrite))
                # SaveAs renames the document to the file name; a stale remembered
                # name would send drafting to a part that no longer exists.
                self.conn.last_part_name = str(doc.Name)
            except Exception as exc:  # noqa: BLE001 - the part itself exists
                # 0.3.71: this used to be a sentence glued into a SUCCESSFUL
                # reply ("ok" absent, first word "Created"), so catia_run_plan
                # marked the step done and the failure only surfaced at the last
                # save - after dozens of steps of modelling (reported 2026-11-06).
                # That report blamed the Chinese PARENT FOLDER as well as the file
                # name; 0.3.74 measured five combinations on B30 and only the NAME
                # triggered it, 0.3.82 measured four more and saw the same, so the
                # sentence that used to assert the folder here is gone - and the
                # reply no longer states which one it is until it knows.
                # 0.3.77: the empty part is CLOSED again. It holds nothing, so
                # nothing is lost, and leaving it open costs the caller every
                # later step: it has no path, so catia_add_component cannot use
                # it, and a run that ignores ok:false finishes a model it can
                # never save (reported 2026-11-07, P9 - the reporter had to
                # restart on an ASCII path).
                # 0.3.82: the staging attempt lives in _save_document, so every
                # first save gets it (new_part, new_product, save_document) and
                # this branch only runs when that failed too.
                discarded = self._discard_unsaved_document(doc)
                if isinstance(exc, CodedError):
                    self._attach_save_route(exc)
                    # A refusal this server made itself keeps its own code and
                    # its own next_actions: dressing "that file exists, pass
                    # overwrite=true" up as SAVE_FAILED (and then claiming a
                    # staging attempt that never happened) sends the caller to
                    # the wrong problem. Re-raised unchanged, after closing the
                    # empty part, so nothing is left behind either way.
                    raise
                raise CodedError(
                    f"Part '{part_name}' was created but COULD NOT BE SAVED to "
                    f"'{file_path}' ({str(exc).splitlines()[0][:120]}). "
                    + ("The empty part was closed again, so no unsaved document is "
                       "left behind and no later step can build on it. "
                       if discarded else
                       "The document is open and unsaved: it has no path, so it "
                       "cannot be referenced by an assembly. ")
                    + self._staging_sentence()
                    + (" The file NAME is not ASCII, which this build refuses on "
                       "every SaveAs (measured on B30 2026-11-07: "
                       "...\\中文目录\\probe_ascii.CATPart saved, "
                       "...\\ascii_dir\\probe_中文.CATPart was refused). Use an "
                       "ASCII name and put the Chinese wording in the part number."
                       if not os.path.basename(str(file_path)).isascii() else
                       " The file NAME is ASCII. A non-ASCII FOLDER saved in nine "
                       "attempts on B30 (2026-11-07 with five combinations, "
                       "2026-11-08 with four), so a Chinese folder is not by itself a "
                       "reason - although the 2026-11-08 report did hit this on "
                       "one, which is why the staging route above exists. What is "
                       "left to check: the folder's permissions, a read-only or "
                       "locked target, a path deeper than CATIA accepts, or a modal "
                       "dialog nobody answered on the CATIA thread. The error in "
                       "brackets above is CATIA's own."),
                    code="SAVE_FAILED",
                    stage="execute",
                    modified=not discarded,
                    data={"save_route": list(getattr(self, "_save_trace", [])),
                          "staging_route": self._staging_report(),
                          "direct_error": str(exc).splitlines()[0][:160]},
                    next_actions=(
                        ["Use an ASCII FILE NAME and put the Chinese wording in the "
                         "part number (catia_set_part_number) - that is what the "
                         "tree and the BOM show. Do NOT rename an ASCII save to a "
                         "Chinese name afterwards: on this build CATIA cannot OPEN "
                         "such a file either (measured 2026-11-07 - a Chinese name "
                         "in an ASCII folder is refused by Documents.Open, and the "
                         "attempt leaves a modal error dialog)"]
                        if not os.path.basename(str(file_path)).isascii() else
                        ["The name is ASCII, so this is not the naming limit: "
                         "write to a different folder (catia_new_part("
                         "file_path='C:/temp/part.CATPart')) to confirm the tool "
                         "works there, then move the file with "
                         "catia_save_document - a document that already has a path "
                         "saves into a Chinese folder in nine measured attempts"]
                    )
                    + ([] if discarded else
                       ["The part in memory is complete: save it before anything "
                        "else, or every later step builds on a document that "
                        "cannot be saved"]),
                ) from exc
        hint = (" Save it now - catia_save_document(file_path='...') - because a "
                "part that has geometry but no path cannot be saved later."
                if not file_path else "")
        if file_path:
            # The name a plan asserts on is the document CAPTION, i.e. the file
            # name - not PartNumber, and not Part.Name. Two round trips were spent
            # on this in a 2026-10-26 acceptance run: the part was created as
            # name='V322test' with file_path='..._v322_test.CATPart', and
            # expect.document='V322test.CATPart' was refused.
            file_name = str(file_path).replace("\\", "/").rsplit("/", 1)[-1]
            shown = part_number or part_name
            hint = (f" expect.document (and every document= argument) must use the "
                    f"FILE name '{file_name}', not the part name"
                    + (f" '{shown}'" if shown and shown != file_name else "")
                    + ".")
        reused_note = (
            f" The unmodified document '{closed_clean}' that held this path was "
            "closed first (overwrite=true), so this is one document, not two."
            if closed_clean else "")
        msg = (self._rebuild_warning_lead(overwrite_facts)
               + f"Created new Part document: '{part_name}'"
               + (f" [{part_number}]" if part_number else "")
               + f".{note}{saved}{hint}{fallback_note}"
               + self._name_collision_note(doc)
               + reused_note
               + overwrite_note)
        return success_result(
            "catia_new_part",
            msg,
            data={
                "document": str(getattr(doc, "Name", part_name)),
                "part_name": str(part_name),
                "part_number": part_number,
                "file_path": str(file_path) if file_path else None,
            },
            modified=True,
        )

    @staticmethod
    def _rebuild_warning_lead(facts: dict[str, Any] | None) -> str:
        """The overwrite warning, FIRST, when it applies.

        The detail was already in the reply - measured 0.3.x, ``_reference_warning``
        appends it to a sentence that is already long - and the 2026-12-02 report
        (§4) rebuilt a part its assembly used and never saw it: "that sentence is
        only in catia_replace_component's description, and you have to have
        stepped on it already to read that tool". A rebuild that breaks N
        instances does not belong at the end of a paragraph.
        """
        if not facts:
            return ""
        total = facts.get("total") or 0
        unreadable = facts.get("unreadable") or 0
        if total:
            who = f"{total} instance(s)"
        elif unreadable:
            who = f"{unreadable} instance(s) whose reference is already unreadable"
        else:
            return ""
        return (f"WARNING: this REBUILT a file that {who} in an open assembly "
                "point at. Those instances are broken now (their part number and "
                "reference answer None) - the repair is one catia_replace_component "
                "call per part, quoted at the end of this reply. ")

    def _referenced_assemblies(self, path: str, docs: Any) -> dict[str, Any] | None:
        """The open assemblies that hold instances of ``path``, or ``None``.

        Returns the FACTS only - total, unreadable, and per document the instance
        names - so the two places that word them (the refusal and the successful
        rebuild) cannot disagree about the numbers. Best-effort by design: a
        warning is not worth failing a build over.
        """
        try:
            from catia_mcp.tools.assembly import assemblies_referencing
            found = assemblies_referencing(path, docs)
        except Exception:  # noqa: BLE001 - a warning must never block the build
            return None
        if not found:
            return None
        return {
            "total": sum(len(item["instances"]) for item in found),
            "unreadable": sum(item["unreadable"] for item in found),
            "assemblies": found,
        }

    def _reference_warning(self, path: str, referenced: dict[str, Any] | None,
                           occurred: bool) -> str:
        """What a rewrite of ``path`` does to the instances pointing at it.

        One template, two tenses: ``occurred=False`` is the refusal (the rewrite
        was blocked, so the instances are still readable and the sentence is
        "would"), ``occurred=True`` is the rebuilt file (the damage is done). The
        sentence after that is identical on purpose - the advice does not depend
        on whether the call was stopped.

        Measured on B30 2026-11-21 by rebuilding a part over its own file and
        reopening the assembly: 4 of 4 instances kept their poses and answered
        None for PartNumber, a second close/reopen cycle changed nothing, and one
        catia_replace_component call per part put them back with their names (a
        two-instance probe answered the same way).
        """
        if not referenced:
            return ""
        total = referenced["total"]
        unreadable = referenced["unreadable"]
        found = referenced["assemblies"]
        parts = []
        for item in found:
            names = item["instances"]
            listed = ", ".join(f"'{name}'" for name in names[:6])
            if len(names) > 6:
                listed += f", +{len(names) - 6} more"
            parts.append(f"{item['document']} ({listed})" if listed
                         else f"{item['document']} (no readable instance name)")
        listing = "; ".join(parts)
        # "referenced by 0 instance(s)" is what a broken-only match produces, and
        # it reads like nothing is at stake exactly when four instances are. The
        # three cases say what they found instead of pouring it into one number.
        if total and unreadable:
            who = (f"{total} instance(s) in {len(found)} open assembly "
                   f"document(s): {listing}, plus {unreadable} more whose reference "
                   "cannot be read at all")
        elif total:
            who = (f"{total} instance(s) in {len(found)} open assembly "
                   f"document(s): {listing}")
        else:
            who = (f"{unreadable} instance(s) in {len(found)} open assembly "
                   f"document(s), not one of whose references can be read any more "
                   f"(their parts are already broken): {listing}")
        return (
            f" It is also pointed at by {who}. Overwriting the file gives it a NEW "
            "internal document id, and this build resolves an instance by that id, "
            "so those instances " + ("keep" if occurred else "would keep")
            + " their poses and " + ("throw" if occurred else "would throw")
            + " on PartNumber/ReferenceProduct - closing and reopening the assembly "
            "does NOT repair them (measured on B30 2026-11-21, report P1-11). The "
            "repair is ONE call per part: catia_replace_component(component_name=["
            + ("the names above" if total
               else "the instance names catia_list_components lists")
            + "], file_path='" + path + "', keep_name=true) - it rebuilds each "
            "instance at its own pose and takes its name back.")

    #: How many saved .CATProduct files one overwrite may look through, and how
    #: big one may be before it is skipped. A byte scan of an 18 KB product is
    #: microseconds; this is only here so a folder of parcels cannot stall a build.
    _PRODUCT_SCAN_FILES = 200
    _PRODUCT_SCAN_BYTES = 40 * 1024 * 1024

    def _saved_assemblies_using(self, path: str) -> list[str]:
        """Saved ``.CATProduct`` files whose bytes name this part (2026-12-04, A2).

        The open-assembly guard cannot see a product that was CLOSED before the
        part was rebuilt, and that is exactly the state the reporter hit: they
        rebuilt P12 with overwrite=true, reopened the saved Gripper.CATProduct,
        and its six instances answered "part not loaded" - the file had a new
        internal document id, and this build resolves an instance by that id, not
        by the path.

        A saved product carries the part's STEM in plain ASCII - measured on B30
        2026-12-04 on an 18 KB product holding two instances: the stem appeared
        once, the '.CATPart' suffix did not appear at all - so a byte scan finds
        the referencing files without opening CATIA or touching the model.
        """
        folder = os.path.dirname(os.path.abspath(str(path))) or "."
        stem = os.path.splitext(os.path.basename(str(path)))[0]
        if not stem:
            return []
        needles = [stem.encode("ascii", "ignore")]
        if not needles[0]:
            # A non-ASCII file name cannot be a CATIA file name on this build, so
            # there is nothing to look for; the save itself would have refused.
            return []
        needles.append(stem.encode("utf-16-le", "ignore"))
        hits: list[str] = []
        scanned = 0
        for root, folders, files in os.walk(folder):
            # One level down is enough for the "parts/ + out/" layout everyone
            # uses; deeper trees are reported as unscanned rather than guessed at.
            if root.count(os.sep) - folder.count(os.sep) > 1:
                folders[:] = []
                continue
            for filename in files:
                if not filename.lower().endswith(".catproduct"):
                    continue
                candidate = os.path.join(root, filename)
                scanned += 1
                if scanned > self._PRODUCT_SCAN_FILES:
                    return hits
                try:
                    if os.path.getsize(candidate) > self._PRODUCT_SCAN_BYTES:
                        continue
                    with open(candidate, "rb") as handle:
                        blob = handle.read()
                except Exception:  # noqa: BLE001 - unreadable is not "not used"
                    continue
                if any(needle and needle in blob for needle in needles):
                    hits.append(candidate)
        return hits

    def _saved_reference_warning(self, path: str) -> str:
        """The sentence that names the CLOSED assemblies an overwrite will break."""
        try:
            found = self._saved_assemblies_using(path)
        except Exception:  # noqa: BLE001 - a warning never fails a build
            return ""
        if not found:
            return ""
        listed = ", ".join(f"'{os.path.basename(item)}'" for item in found[:4])
        more = (f", +{len(found) - 4} more" if len(found) > 4 else "")
        return (
            f" {len(found)} SAVED assembly file(s) in the same folder also reference "
            f"this part ({listed}{more}). They are closed, so the open-assembly "
            "guard cannot see them - and their instances will come back UNLOADED "
            "when they are reopened (measured on B30 2026-12-04: 'part not loaded: "
            "方法 ReferenceProduct 失败', volume None, complete false), because the "
            "file now has a new internal document id. After the rebuild, open each "
            "one and repair it in a single call: catia_replace_component("
            "component_name=[<the instance names catia_list_components lists>], "
            f"file_path='{path}', keep_name=true) - measured: two instances, "
            "max_pose_difference_mm 0.0, volume back to the new part's.")

    def _new_product(self, name: str | None = None,
                     file_path: str | None = None,
                     overwrite: bool = False) -> str:
        self.conn.ensure_connected()
        docs = self.conn.documents
        # The same guard new_part got: a path another open document holds would
        # leave a second document with no path, and the model would be built in
        # that one while the file on disk stayed as it was (reported 2026-11-01).
        if file_path:
            holder = self._document_at_path(str(file_path))
            if holder is not None:
                raise CodedError(
                    f"'{file_path}' is already open as '{holder.Name}'. Nothing "
                    "was created.",
                    code="DOCUMENT_ALREADY_OPEN", modified=False, stage="validate",
                    next_actions=[
                        "catia_activate_document(name='...') to keep working in "
                        "the document that is already open",
                        "catia_close_document(save=false) first if you meant to "
                        "start over on this file",
                    ],
                    data={"path": str(file_path),
                          "open_document": str(holder.Name)})
        doc = docs.Add("Product")
        product = self.conn.product_of(doc)
        rename_note = ""
        if name:
            # Product.Name is the INSTANCE name and is read-only on the root of a
            # new product on B30 (it accepted the assignment and kept 'Product1'),
            # which is why the parameter looked like a no-op for three releases
            # (reported 2026-10-24). PartNumber is writable - catia_set_part_number
            # uses it - so try that first and only then the name.
            for attribute in ("PartNumber", "Name"):
                try:
                    setattr(product, attribute, name)
                except Exception as exc:  # noqa: BLE001 - try the next attribute
                    rename_note += (
                        f" ({attribute} not settable: {str(exc).splitlines()[0][:60]})")
                    continue
                try:
                    applied = str(getattr(product, attribute))
                except Exception:  # noqa: BLE001
                    applied = ""
                if applied == name:
                    rename_note = f" ({attribute} set to '{name}')"
                    break
            else:
                rename_note = (
                    f" (CATIA kept '{product.Name}': neither PartNumber nor Name "
                    f"accepted '{name}' on this build - rename it after saving with "
                    "catia_set_part_number)")
        product_name = product.Name
        try:
            doc_name = str(doc.Name)
        except Exception:  # noqa: BLE001
            doc_name = "the new document"
        self.conn.refresh_display()
        # The old sentence ended "an unsaved assembly is always 'Product1.CATProduct'",
        # which stopped being true once PartNumber started working: the document
        # is now named after it. Saying both in one breath made the reply
        # contradict itself (reported 2026-10-24, twice).
        # `file_path` was added because leaving it out made "create an assembly"
        # two calls in every plan, and the second one is the one people forget -
        # an assembly with no path cannot be referenced by catia_add_component,
        # which reads like "the component is missing" three steps later (reported
        # 2026-11-01, P6).
        saved = ""
        # A4 (2026-12-04 report): without this, rebuilding an assembly meant
        # renaming it - the reporter shipped 'Gripper_v2.CATProduct' because the
        # planned name was taken, and every later reference had to follow.
        overwrite_note = ""
        overwrite_facts: list[Any] = []
        if file_path and overwrite and os.path.isfile(str(file_path)) and \
                self._document_at_path(str(file_path)) is None:
            overwrite_facts = self._referenced_assemblies(str(file_path), docs)
            overwrite_note = self._reference_warning(
                str(file_path), overwrite_facts, occurred=True)
        if file_path:
            try:
                saved = " " + envelope_message(self._save_document(str(file_path), overwrite))
                # SaveAs renames the document to the FILE name. Reporting the name
                # it was CREATED with left the caller guessing which of the two
                # `document=` takes (reported 2026-11-06, P3-9: created as
                # 'Gripper.CATProduct', saved as 'ASM.CATProduct', and the reply
                # mentioned both).
                doc_name = str(doc.Name)
                saved += f" For every document= argument use '{doc_name}'."
            except Exception as exc:  # noqa: BLE001 - the product itself exists
                # Same defect as _new_part's, measured on B32 2026-11-06: the
                # Chinese path failed and the reply still began with "Created"
                # (reported 2026-11-06, §2 / §5.3). And, like _new_part since
                # 0.3.77, the empty product is closed again rather than left
                # behind with no path (reported 2026-11-07, P9).
                discarded = self._discard_unsaved_document(doc)
                raise CodedError(
                    f"Product '{doc_name}' was created but COULD NOT BE SAVED to "
                    f"'{file_path}' ({str(exc).splitlines()[0][:200]}). "
                    + ("The empty assembly was closed again, so no unsaved "
                       "document is left behind. " if discarded else
                       "The assembly is open and unsaved: it has no path, so no "
                       "component can reference it. ")
                    + "CATIA refuses a first SaveAs when the FILE NAME contains non-ASCII characters"
                    " (the FOLDER does not matter - measured on B30 2026-11-07) - and "
                    "it is only the FIRST save of this document that fails: once it "
                    "has a path, catia_save_document saves it normally, including into "
                    "a Chinese folder (measured 2026-11-08: a CATProduct under "
                    "...\\WokrBuddy Catia Space\\...\\out\\ saved and kept its colours "
                    "after reopening).",
                    code="SAVE_FAILED",
                    stage="execute",
                    modified=not discarded,
                    next_actions=[
                        "Create it again under an ASCII FILE NAME - "
                        "catia_new_product(name='...', file_path='C:/temp/asm.CATProduct'). "
                        "Renaming it to a Chinese name afterwards does not help: "
                        "CATIA cannot open such a file on this build either "
                        "(measured 2026-11-07). The Chinese wording belongs in "
                        "the root product's part number, which is what the BOM "
                        "and the tree show",
                    ],
                ) from exc
        msg = (
            f"Created a Product document '{doc_name}' whose root product is "
            f"'{product_name}'{rename_note}. In this session the document is called "
            f"'{doc_name}'; a path you save it to decides the FILE name "
            "(catia_save_document(file_path=...))."
            + overwrite_note
            + f" FOR LATER CALLS use document='{doc_name}': that is the DOCUMENT's "
            "name, and it is what catia_add_component, catia_list_components and "
            "catia_get_bounding_box(document=...) resolve"
            + ("" if doc_name == product_name else
               f". '{product_name}' is the ROOT PRODUCT's name (its PartNumber, the "
               "one the tree and the BOM show) - it is not a document name, and "
               "passing it as document= is the mistake this sentence exists to "
               "stop")
            + "."
            + saved
            + self._constraint_ceiling_note()
            + self._name_collision_note(doc)
        )
        return success_result(
            "catia_new_product",
            msg,
            data={
                "document": str(doc_name),
                "product_name": str(product_name),
                "file_path": str(file_path) if file_path else None,
            },
            modified=True,
        )

    #: Said ONCE, when the assembly is created, and measured rather than assumed.
    #:
    #: The 2026-11-19 report built 8 instances, then tried 4 constraint tools and
    #: found all of them refusing - by which point it had committed to an
    #: assembly that could not be constrained. Every route this surface offers has
    #: been tried on V5-6R2020 B30 (2026-10-23, then again 2026-11-19 with the
    #: routes that report suggested): AddMonoEltCst with the component, its
    #: ReferenceProduct, and the root product; AddBiEltCst for
    #: coincidence/offset/angle; ApplyWorkMode 0/1/2 on the component;
    #: StartWorkbench for four assembly workbench names; and
    #: CreateReferenceFromName for three path shapes - all E_FAIL, with the
    #: constraint count staying at 0. GenerateConstraints does not exist on the
    #: type. So the answer is said up front instead of 8 calls later.
    _CONSTRAINT_CEILING = (
        " ASSEMBLY CONSTRAINTS ARE NOT AVAILABLE IN THIS ENVIRONMENT, and this "
        "is now measured to the point of knowing WHY it is not our arguments: on "
        "V5-6R2020 B30 (2026-10-23, and twice on 2026-11-19) AddMonoEltCst "
        "answers E_FAIL for all 14 constraint type codes, on the root product's "
        "collection and a child's, in an assembly built in place and one built "
        "from saved parts, with the element given as the component, its "
        "ReferenceProduct, the root, and the Reference that "
        "Selection.Item(1).Reference returns - while the SAME call, same code, "
        "same Reference, SUCCEEDS ON A SKETCH in that session. The assembly "
        "workbench is active (GetWorkbenchId() = 'Assembly'), StartWorkbench is a "
        "no-op on this build, ApplyWorkMode(0/1/2) on the root and the child "
        "changes nothing, and the UI command route cannot be read either "
        "(StartCommand accepts any string here and opens the same '未知命令' box "
        "for a name that cannot exist, measured 2026-11-20 - so an earlier "
        "round's 'the commands are not registered' is withdrawn). WHICH LAYER "
        "REFUSES IS NOT ESTABLISHED: a licence and a configuration both "
        "remain possible and nothing this server can reach separates them. "
        "Product.GenerateConstraints does not exist on this type. "
        "WHAT TO DO INSTEAD: place components with catia_set_component_transform "
        "from a table of transforms - one call sets many, and the reply reports "
        "the residual it read back (a 24-instance quadcopter landed at 5e-7 mm, "
        "and the 2026-11-19 report's 17 instances at 4.45e-10 mm). What you get "
        "is absolute placement, NOT a parameterised assembly: the tree shows the "
        "root as not fixed, and moving one part will not carry any other. "
        "catia_fix_constraint and the three mate tools refuse with this same "
        "explanation - do not plan around them."
    )

    def _constraint_ceiling_note(self) -> str:
        return self._CONSTRAINT_CEILING

    def _open_document(self, file_path: str) -> str:
        # THE NAME IS CHECKED BEFORE THE CONNECTION, not after. Until 0.3.127 this
        # method connected first, so asking to open a Chinese-named file on a
        # machine with no CATIA running started CATIA and only then answered
        # PATH_NOT_ASCII - an argument error that cost thirty seconds and a
        # process. Found by the 0.3.127 test, which had no conn at all and got
        # AttributeError instead of the refusal.
        #
        # Refuse a non-ASCII FILE NAME before CATIA sees it. Measured on B30
        # 2026-11-07 (scripts/b30_v0374_zh_copy.py): Documents.Open on
        # '...\副本.CATPart' raises DISP_E_EXCEPTION - and pops a modal "突发事件
        # 报告" window on the automation thread, so the failure costs more than
        # the error: the next tool call finds a dialog in front. The same file
        # with an ASCII name in the same folder opens. This build's document
        # layer is ANSI in BOTH directions, which is also why the "rename it
        # afterwards" advice was wrong.
        name = os.path.basename(str(file_path))
        if name and not name.isascii():
            # Shortened in 0.3.127 for the same reason as the SaveAs refusal: the
            # probe dates and the screenshot evidence belong in the comment above,
            # not in a reply read on every failure (2026-11-14, P1-5).
            raise PathNotSupported(
                f"CATIA cannot open a document whose FILE NAME is non-ASCII: "
                f"'{name}'. Nothing was opened. The same file with an ASCII name "
                "opens normally, so the name is the limit and the Chinese FOLDER "
                "is not. Keep .CATPart/.CATProduct names ASCII and put the wording "
                "in the part number. Retrying is worse than useless: the refusal "
                "leaves a modal error dialog on the automation thread, which the "
                "next tool call then finds in front of it."
            )
        self.conn.ensure_connected()
        docs = self.conn.documents
        # Opening a file CATIA already holds raises "the document is already open,
        # reopen?" - a modal on the automation thread, and its Yes answer RELOADS
        # the document, discarding unsaved edits. Answering it is not our call, so
        # do not ask: activate the open document instead (measured 2026-10-26: a
        # call on an open assembly sat there until the caller was killed).
        existing = self._document_at_path(file_path)
        if existing is not None:
            self.conn.last_sketch = None
            self.conn.active_body = None
            # 0.3.74: this branch used to read "activated it" out of the fact that
            # Activate() returned. It returns for a document that has no window of
            # its own too - a part being edited in context as a component of an
            # open product - and leaves ActiveDocument on whatever was in front.
            # So the tool reported success, the next call answered "Active
            # document 'Drawing1.CATDrawing' exposes no 'Part'", and the two
            # tools disagreed about the same state: catia_activate_document
            # refused that exact part with ACTIVATION_FAILED while
            # catia_open_document claimed it had switched (reported 2026-11-07,
            # 70-1: four follow-up calls were rejected, all pointing back at this
            # sentence). Same post-check, same envelope, one implementation.
            self._activate_or_refuse(existing)
            msg = (f"Document '{existing.Name}' is already open and is now the "
                   "active document - not reopened (CATIA would ask whether to "
                   "reload it, and a reload discards unsaved edits).")
            return success_result(
                "catia_open_document",
                msg,
                data={"document": str(existing.Name), "file_path": str(file_path), "already_open": True},
                modified=False,
            )
        # CATIA's Documents.Open rejects forward-slash paths (E_FAIL);
        # normalize to native Windows separators first.
        doc = docs.Open(os.path.normpath(file_path))
        # Read back WHICH FILE this is. Open returns the session's copy when the
        # file has the same identity as one already loaded, and CATIA then puts a
        # modal on the automation thread ("会话中已存在具有相同标识的文件") - so the
        # reply announced the requested path while that path had not been opened
        # at all, and every later call worked on the other file (reported
        # 2026-11-08, N4: the ASCII copy under F:\WB_CATIA was what stayed open,
        # and `list_documents` proved it). Compare paths instead of trusting the
        # call, and clear the dialog so the next call is not blocked by it.
        requested = os.path.normcase(os.path.abspath(str(file_path)))
        opened_path = ""
        try:
            opened_path = str(doc.FullName)
        except Exception:  # noqa: BLE001 - unsaved or unreadable
            opened_path = ""
        if opened_path:
            actual = os.path.normcase(os.path.abspath(opened_path))
            if actual != requested:
                dialogs.dismiss(rounds=2, wait=0.3)
                raise CodedError(
                    f"'{file_path}' was NOT opened: the document CATIA handed back "
                    f"is '{opened_path}'. This build refuses a file whose identity "
                    "is already loaded in the session - it says so in a modal "
                    "('会话中已存在具有相同标识的文件' / 'a file with the same "
                    "identifier already exists in the session') and returns the "
                    "loaded copy instead, so the only thing that happened is a "
                    "dialog on the automation thread. Nothing was reloaded and "
                    "nothing was discarded. Close the loaded copy first "
                    "(catia_close_document), or work on the one that is open.",
                    code="DOCUMENT_IDENTITY_CONFLICT",
                    stage="execute",
                    modified=False,
                    next_actions=[
                        f"Use the document that is already open ('{opened_path}')"
                        " - it is the same model, so measuring or editing it gives "
                        "the same geometry",
                        "To open the other file instead, close the loaded copy "
                        "first: catia_close_document(document='"
                        + str(opened_path) + "', save=False)"
                        " - by full path, because a bare name can match more than "
                        "one open document",
                    ],
                )
        # Whatever sketch belonged to the previously active document does not
        # belong to this one.
        self.conn.last_sketch = None
        self.conn.active_body = None
        try:
            if str(doc.Name).lower().endswith(".catpart"):
                self.conn.last_part_name = str(doc.Name)
        except Exception:  # noqa: BLE001
            pass
        if sidecar.enabled():
            try:
                sidecar.load_sidecar(
                    self.conn, opened_path or os.path.normpath(file_path), str(doc.Name))
            except Exception:  # noqa: BLE001 - best-effort opt-in metadata
                pass
        return success_result(
            "catia_open_document",
            f"Opened document: '{doc.Name}' from {file_path}",
            data={"document": str(doc.Name), "file_path": str(file_path), "already_open": False},
            modified=False,
        )

    @staticmethod
    def _document_has_path(doc: Any) -> bool:
        """True when the document already lives in a file (Save has a target)."""
        try:
            full = doc.FullName or ""
        except Exception:  # noqa: BLE001 - unsaved docs may have no FullName
            return False
        return bool(full) and os.path.isabs(full)

    def _discard_unsaved_document(self, doc: Any) -> bool:
        """Close a document this call created and could not save.

        Only for a document that was made a moment ago and holds nothing: the
        alternative is a windowless part with no path, which no assembly can
        reference and no later SaveAs can rescue into a non-ASCII name (reported
        2026-11-07, P9). Returns True only when the document is really gone -
        a Close that raised, or a document still in the list, is reported as
        False so the caller is told the truth about what is left open.
        """
        try:
            name = str(doc.Name)
        except Exception:  # noqa: BLE001 - nothing to close by
            return False
        try:
            doc.Close()
        except Exception:  # noqa: BLE001 - a dialog refused it
            return False
        try:
            for i in range(1, int(getattr(self.conn.documents, "Count", 0)) + 1):
                if str(self.conn.documents.Item(i).Name) == name:
                    return False
        except Exception:  # noqa: BLE001 - cannot verify, do not claim it
            return False
        return True

    @staticmethod
    def _path_is_ascii(path: str) -> bool:
        """Whether the WHOLE path (folder included) is ASCII.

        Reported, not decided on (0.3.89). It used to choose whether the staged
        route ran at all, and a report then described a folder shape where - on
        their machine - it apparently did not. A blanket rule cannot be argued
        with, so the first save is always staged and this only says which kind of
        folder the file went into.
        """
        return str(path).isascii()

    #: The only punctuation kept when a non-ASCII name becomes an ASCII one.
    _ASCII_NAME_SAFE = "-_"

    @classmethod
    def _ascii_name_for(cls, file_path: str,
                        explicit: str | None = None) -> tuple[str, str]:
        """``(path with an ASCII file name, the wording to keep as the title)``.

        The 2026-11-14 report's P1-5 asked for a one-step workaround, because the
        refusal already names the combination - ASCII file name, Chinese wording in
        the part number - and then leaves the caller to assemble it. This is that
        step.

        IT IS DELIBERATELY DUMBER THAN IT COULD BE. It keeps the ASCII letters and
        digits already in the name, drops everything else, and falls back to
        "Part". No transliteration, no date stamp, no sequence number: a name this
        call invents twice has to be the same name twice, or a retry writes a
        second file beside the first and the caller ends up with two halves of one
        part. (A date stamp was the obvious alternative and it fails exactly that
        test.)

            '苹果AirPods一二代.CATPart' -> 'AirPods.CATPart', title '苹果AirPods一二代'
            '零件.CATPart'             -> 'Part.CATPart',    title '零件'
            '2号件.CATPart'            -> 'Part_2.CATPart',  title '2号件'

        `explicit` replaces the whole stem with what the caller named, which is the
        other half of that fix: the projection above maps EVERY "苹果AirPods..."
        name to the same file, so the second Chinese part could not be created at
        all (N5). Note that the projection is lossy in exactly one direction - two
        different Chinese names can land on one ASCII name - which is why the
        collision is resolved at the call site, where it can be checked against a
        document that is really there, rather than guessed at here.
        """
        folder, base = os.path.split(str(file_path))
        stem, ext = os.path.splitext(base)
        if explicit:
            return os.path.join(folder, cls._ascii_stem(explicit) +
                                (ext or ".CATPart")), stem
        return os.path.join(folder, cls._ascii_stem(stem) + (ext or ".CATPart")), stem

    @classmethod
    def _ascii_stem(cls, stem: str) -> str:
        """The deterministic projection of one name, and nothing else."""
        kept = "".join(character for character in stem
                       if character.isascii()
                       and (character.isalnum() or character in cls._ASCII_NAME_SAFE))
        kept = kept.strip(cls._ASCII_NAME_SAFE)
        if not kept:
            kept = "Part"
        elif not kept[0].isalpha():
            # A file name starting with a digit is legal on Windows but is a poor
            # thing to hand CATIA, and "Part_2号件" reads better than "2".
            kept = "Part_" + kept
        return kept

    def _disambiguate_ascii(self, path: str, title: str) -> str | None:
        """A second file name for `path`, or None when the plain one is fine.

        ONLY A DOCUMENT THAT IS OPEN AND PROVABLY A DIFFERENT PART COUNTS. The
        check reads the part number of the document sitting on that path: equal
        means this IS the part the caller is naming again (a retry), and the
        ordinary DOCUMENT_ALREADY_OPEN / overwrite answer is the right one. A
        different part number means the projection collapsed two names onto one
        file, which is the failure the report hit - and then the suffix is derived
        from the ORIGINAL Chinese name, so a retry of that call lands on the same
        file again. A `_2` counter would depend on which part was created first,
        and a retry after a restart would write a third file.

        A file on disk with nothing open is NOT disambiguated: whether it is this
        part cannot be read without opening it, and inventing a second name there
        would silently write beside a file the caller may have meant to replace.
        That case keeps its existing, explicit answer.
        """
        holder = self._document_at_path(str(path))
        if holder is None:
            return None
        try:
            other = str(holder.Product.PartNumber or "")
        except Exception:  # noqa: BLE001 - unreadable is not "different"
            return None
        if not other or other == title:
            return None
        folder, base = os.path.split(str(path))
        stem, ext = os.path.splitext(base)
        digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:6]
        candidate = os.path.join(folder, f"{stem}_{digest}{ext}")
        index = 2
        while self._document_at_path(candidate) is not None and index < 10:
            candidate = os.path.join(folder, f"{stem}_{digest}_{index}{ext}")
            index += 1
        return candidate

    @staticmethod
    def _check_ascii_name(ascii_name: str | None) -> None:
        """Refuse a non-ASCII `ascii_name` BEFORE anything is created.

        The projection would drop those characters silently and hand back a file
        name the caller never asked for - the same class of bug as connecting to
        CATIA before refusing a bad argument (0.3.127).
        """
        if ascii_name is None:
            return
        text = str(ascii_name)
        if not text:
            raise ArgumentRejected(
                "ascii_name was given but is empty. Pass a name without the "
                "extension, or omit it to let the conversion derive one. Nothing "
                "was created.", code="BAD_ARGUMENT", stage="validate")
        if not text.isascii():
            raise ArgumentRejected(
                f"ascii_name {text!r} is not ASCII - that is the one thing it "
                "cannot be. Nothing was created. Pass the ASCII file name you "
                "want (letters, digits, '-' and '_'), and keep the Chinese "
                "wording for the part number.",
                code="BAD_ARGUMENT", stage="validate")

    @staticmethod
    def _same_file(first: Any, second: Any) -> bool:
        """"These two documents hold the same FILE" - not "share a name".

        A name cannot answer it: CATIA gives two open documents the same name
        whenever their files do (and after a SaveAs renames one of them), which is
        why `document=` by name is refused elsewhere. Reading FullName fails for a
        document that has never been saved, and that failure is the answer here -
        a pathless document holds no file, so it can never be "the same file" as
        the target.
        """
        try:
            one = str(first.FullName or "")
            two = str(second.FullName or "")
        except Exception:  # noqa: BLE001 - never saved: no file to compare
            return False
        # EMPTY IS NOT A NAME (0.3.92). `str(None)` is "None", which is non-empty
        # and would make two pathless documents compare equal at abspath("None");
        # a relative FullName ("Part1.CATPart") would compare at the server's
        # working directory. Both turn "no file" into "the same file", and that
        # is the branch that sent a never-saved document to a bare Save it could
        # not survive (2026-11-10 report: SAVE_FAILED, data.call="Document.Save",
        # route=[enter], on one folder only).
        if not one or not two or not os.path.isabs(one) or not os.path.isabs(two):
            return False
        return (os.path.normcase(os.path.abspath(one))
                == os.path.normcase(os.path.abspath(two)))

    def _attach_save_route(self, error: CodedError) -> None:
        """Publish the route a failed save took, step by step.

        The 2026-11-09 report could show a failure whose data.call said
        "Document.Save" while the description promised a staged SaveAs, and
        nothing in the envelope could tell "the staged branch never ran" from
        "its second step failed". data.save_route does: each step, in order, with
        the COM answer.

        0.3.91 adds two things a SAVE_FAILED raised by `dialogs.save_as` never
        carried: the staging route as structure (`data.staging_route` - tried,
        whether %TEMP% really took the file, and each step's own error) and the
        sentence that says which of them failed. Without that, the production
        path (a CodedError from the COM call) told the caller less than the
        fake-doc path did, which is how the wrong staging sentence survived two
        versions.
        """
        trace = getattr(self, "_save_trace", None)
        if not trace:
            return
        data = dict(getattr(error, "data", None) or {})
        data.setdefault("save_route", list(trace))
        report = self._staging_report()
        if isinstance(error, PathNotSupported):
            # 0.3.127: a NAME problem is not a ROUTE problem. The staging file
            # could not carry a non-ASCII name either, so appending "which step of
            # the staging route refused" adds ~250 characters that answer a
            # question nobody asked - and the 2026-11-14 report's P1-5 counted
            # exactly that kind of tail when it measured a 1000+ character reply.
            # The route is still in data.save_route for anyone who wants it.
            error.data = data
            return
        if report["tried"] and "staging_route" not in data:
            data["staging_route"] = report
            message = str(error)
            sentence = self._staging_sentence()
            if sentence not in message:
                error.args = (message.rstrip() + " " + sentence, *error.args[1:])
        error.data = data

    def _staging_report(self) -> dict[str, Any]:
        """The staging route as data: what was tried, and what actually returned."""
        return {
            "tried": bool(getattr(self, "_staging_attempted", False)),
            "temp_file_saved": bool(getattr(self, "_staging_saved", False)),
            "tried_first": bool(getattr(self, "_staging_first", False)),
            "temp_error": self._first_line(
                getattr(self, "_staging_save_error", None)),
            "move_error": self._first_line(
                getattr(self, "_staging_move_error", None)),
        }

    def _trace(self, step: dict[str, Any]) -> None:
        """Add one step to data.save_route - if a route is being kept at all.

        _save_via_ascii_staging can be reached from a test (or a future caller)
        without _save_document having initialised the list; a missing route must
        not turn a save failure into an AttributeError.
        """
        trace = getattr(self, "_save_trace", None)
        if trace is not None:
            trace.append(step)

    @staticmethod
    def _first_line(error: Exception | None) -> str | None:
        """The first line of an exception, or None - for envelopes, not for prose."""
        if error is None:
            return None
        text = str(error).splitlines()
        if not text:
            return type(error).__name__
        return text[0] if len(text[0]) <= 160 else text[0][:157] + "..."

    def _staging_sentence(self) -> str:
        """What the staging route DID - past tense only where a call returned.

        0.3.89 set the flag before the call, so a staging SaveAs that failed still
        produced "this document was saved to %TEMP% first and then moved ... and
        THAT move was refused too", followed by a causal conclusion ("so this is
        not the 'first SaveAs' limitation") that rests on the move having been
        reached. A 2026-11-09 report reproduced it with a fake document: two
        SaveAs calls, no staging file on disk, and that sentence in the reply.
        Every branch below is keyed on a RETURNED call, and the causal claim is
        only made where both of its premises hold.
        """
        saved = bool(getattr(self, "_staging_saved", False))
        first = bool(getattr(self, "_staging_first", False))
        temp_error = self._first_line(getattr(self, "_staging_save_error", None))
        move_error = self._first_line(getattr(self, "_staging_move_error", None))
        if first and saved:
            return ("An ASCII staging file was tried FIRST: this document WAS "
                    "saved to %TEMP%, and the second SaveAs - onto the path asked "
                    "for, from a document that already had a path - was refused "
                    f"too ({move_error or 'no COM error recorded'}). So this is "
                    "not the 'first SaveAs' limitation of this build.")
        if first and temp_error is not None:
            return ("An ASCII staging file was tried FIRST and REFUSED at the "
                    f"%TEMP% step ({temp_error}) - nothing was ever saved there, "
                    "so the path asked for was never reached by a second SaveAs "
                    "from a document with a path, and the bracketed error is the "
                    "direct attempt's, not the folder's verdict. Cause undetermined.")
        if saved:
            return ("The direct SaveAs was refused first; the document was then "
                    "saved to %TEMP%, and the move onto the path asked for was "
                    f"refused as well ({move_error or 'no COM error recorded'}). "
                    "Two refusals, so 'the first SaveAs limitation' does not "
                    "account for both on its own.")
        if temp_error is not None:
            return ("The direct SaveAs was refused first, and the staged fallback "
                    f"was refused at its %TEMP% step ({temp_error}), so the "
                    "target folder was never reached by a document with a path - "
                    "the cause is undetermined, do not read the bracketed error as "
                    "the folder's verdict.")
        if getattr(self, "_staging_attempted", False) and not saved \
                and temp_error is None:
            return ("An ASCII staging file was entered and refused before its "
                    "first SaveAs (a non-ASCII file NAME is refused by this build "
                    "on every SaveAs, and a staging file cannot carry the name), "
                    "so nothing was written through it - the name is the problem, "
                    "not the folder.")
        return ("The refusal came before any staging attempt, so the ASCII route "
                "this fork has for a first SaveAs was not the problem and was not "
                "tried.")

    def _document_at_path(self, path: str) -> Any:
        """The open document whose file is ``path`` (None when nothing holds it)."""
        wanted = os.path.normcase(os.path.abspath(path))
        docs = self.conn.documents
        # `Count` may be absent on a connection double (tests) - the same reason
        # the per-document FullName read is guarded below.
        for i in range(1, int(getattr(docs, "Count", 0)) + 1):
            doc = docs.Item(i)
            try:
                full = str(doc.FullName or "")
            except Exception:  # noqa: BLE001 - never saved
                continue
            # Only an ABSOLUTE FullName names a file (0.3.92). `str(None)` is
            # "None" and a bare name would be resolved against this server's
            # working directory, and either one can make a document that has no
            # file look like the holder of the target.
            if not full or not os.path.isabs(full):
                continue
            if os.path.normcase(os.path.abspath(full)) == wanted:
                return doc
        return None

    def _save_via_ascii_staging(self, doc: Any, file_path: str) -> str:
        """First SaveAs into an ASCII temp file, then SaveAs onto ``file_path``.

        2026-11-08 report, P0: `catia_new_part(file_path='...\\饮料瓶瓶底曲面建模\\
        PET_Bottle_Bottom.CATPart')` answered SAVE_FAILED twice while the same
        folder accepted `catia_save_document` on a part that already had a path,
        and `catia_export` to it. Their control is what this uses: whatever
        refuses the FIRST SaveAs into that folder does not refuse the second, so
        an ASCII staging file gets the document a path and the move follows.

        NOT reproduced on B30 - the same four combinations saved and failed here
        exactly as this package documented (see the message in the caller). Since
        0.3.89 it runs on EVERY first save rather than only on a non-ASCII one:
        one code path means no folder shape can be reported as "the rule did not
        fire", and the cost is a single extra SaveAs on a document that has no
        path to lose.
        """
        import tempfile

        base = os.path.basename(file_path)
        if not base.isascii():
            # The name is the problem and staging cannot help: `save_as` refuses
            # it before CATIA sees it, both times.
            raise PreconditionRejected(
                "the file NAME is not ASCII, which this build refuses on every "
                "SaveAs - an ASCII staging file cannot carry it")
        staging_dir = os.path.join(tempfile.gettempdir(), "mechdog")
        os.makedirs(staging_dir, exist_ok=True)
        staging = os.path.join(staging_dir, base)
        # Two SaveAs calls, and they fail for different reasons. Until 0.3.91 both
        # of them were summarised as one `staging: ok=false`, so a reply could not
        # say whether %TEMP% was refused or the MOVE onto the caller's path was -
        # and the caller's prose claimed the first had worked (reported
        # 2026-11-09). Each step is now traced, and the two errors are kept apart.
        try:
            dialogs.save_as(doc, staging)
        except Exception as error:  # noqa: BLE001 - the caller reports it
            self._staging_save_error = error
            self._trace({"step": "staging_save", "ok": False,
                         "target": staging,
                         "error": str(error).splitlines()[0][:160]})
            raise
        self._staging_saved = True
        self._trace({"step": "staging_save", "ok": True, "target": staging})
        try:
            return dialogs.save_as(doc, file_path)
        except Exception as error:  # noqa: BLE001 - the move is what failed
            self._staging_move_error = error
            self._trace({"step": "staging_move", "ok": False,
                         "target": str(file_path),
                         "error": str(error).splitlines()[0][:160]})
            raise
        finally:
            try:
                if os.path.isfile(staging):
                    os.remove(staging)
            except OSError:  # noqa: BLE001 - a leftover temp file is not a failure
                pass

    def _clear_visibility_dirty(self, document: str | None = None) -> None:
        """Forget pending visibility changes once this document was saved.

        ``catia_set_visibility`` records the documents it changed in
        ``conn.visibility_dirty`` because a build can keep ``Document.Saved``
        True across a visibility change (2026-12-22 report on B32). This runs
        after a successful save and removes the saved document from that set.
        """
        try:
            store = getattr(self.conn, "visibility_dirty", None)
            if not store:
                return
            names: set[str] = set()
            if document:
                names.add(str(document).strip().casefold())
                stem = str(document).strip().replace("\\", "/").rsplit("/", 1)[-1]
                names.add(stem.casefold())
                names.add(stem.rsplit(".", 1)[0].casefold())
            try:
                names.add(str(self.conn.active_document.Name).strip().casefold())
            except Exception:  # noqa: BLE001 - nothing active
                pass
            for entry in list(store):
                folded = str(entry).strip().casefold()
                stem = folded.rsplit(".", 1)[0]
                if folded in names or stem in names:
                    store.discard(entry)
        except Exception:  # noqa: BLE001 - bookkeeping only
            pass

    def _save_sidecar_if_enabled(self, doc: Any, path: str | None = None,
                                 before_name: str = "") -> None:
        try:
            after_name = str(getattr(doc, "Name", "") or "")
            if before_name and after_name and before_name != after_name:
                sidecar.rename_document_entries(self.conn, before_name, after_name)
        except Exception:  # noqa: BLE001 - best-effort bookkeeping
            after_name = str(getattr(doc, "Name", "") or "")
        if not sidecar.enabled():
            return
        try:
            target = path or str(getattr(doc, "FullName", "") or "")
            name = after_name or str(getattr(doc, "Name", "") or "")
            if target and name:
                sidecar.save_sidecar(self.conn, target, name)
        except Exception:  # noqa: BLE001 - best-effort opt-in metadata
            pass

    def _save_document(self, file_path: str | None = None,
                       overwrite: bool = False,
                       ascii_fallback: bool = False,
                       ascii_name: str | None = None,
                       document: str | None = None) -> str:
        self._check_ascii_name(ascii_name)
        if document and file_path:
            raise ArgumentRejected(
                "'document' names a document to SAVE IN PLACE, and 'file_path' "
                "asks for a Save As - doing both in one call would be ambiguous "
                "about which file the copy belongs to. Nothing was saved. Send "
                "'document' alone, or activate the document and send 'file_path' "
                "alone.",
                code="BAD_ARGUMENT", stage="validate")
        # `document` exists because a plan has to save the documents IT touched,
        # including ones that are not active any more - and the only other route
        # was to activate each in turn, which moves the session's active document
        # as a side effect (2026-12-04 report, A1).
        doc = self._locate_document(document) if document else self.conn.active_document
        before_doc_name = str(getattr(doc, "Name", "") or "")
        # The save-side half of P1-5's one-step workaround. It converts the FILE
        # NAME and nothing else: this document already has a part number, and
        # overwriting text the caller may have set on purpose in order to "help"
        # is not a repair. catia_new_part's fallback does set it, because a new
        # part has no other identity to lose.
        fallback_note = ""
        if file_path and ascii_fallback and not os.path.basename(
                str(file_path)).isascii():
            original = os.path.basename(str(file_path))
            converted, title = self._ascii_name_for(str(file_path), ascii_name)
            # TWO DIFFERENT CHINESE NAMES CAN CONVERT TO ONE ASCII NAME, because
            # the conversion keeps only what was already ASCII: '苹果AirPods一二代'
            # and '苹果AirPods一二代_另存' both land on 'AirPods'. Saving the second
            # onto the first one's path is not a second file - it is a SAVE of the
            # document that already holds that path, which silently discards the
            # "save a copy" the caller asked for. Measured on B30 2026-11-14 while
            # writing this audit: the reply was "Document 'AirPods.CATPart' saved"
            # and no new file existed. Refused instead, naming what differs.
            try:
                current = str(doc.FullName or "")
            except Exception:  # noqa: BLE001 - a pathless document has no conflict
                current = ""
            if current and os.path.normcase(os.path.abspath(converted)) == \
                    os.path.normcase(os.path.abspath(current)):
                raise ArgumentRejected(
                    f"'{original}' converts to '{os.path.basename(converted)}', "
                    "which is THIS document's own path - so this call would "
                    "re-save the existing file rather than write a second one. "
                    "Nothing was saved. Pass an ASCII file_path that differs: the "
                    "conversion keeps only the ASCII characters of the name, so "
                    "two Chinese names can land on one ASCII name.",
                    code="ASCII_NAME_COLLIDES", stage="validate")
            # The OTHER collision: the converted name belongs to an open document
            # that is a different part. Before 0.3.130 this walked into the locked
            # file and came back as SAVE_FAILED, which reads like a permission
            # problem (N5's second half). Same rule as catia_new_part: only a
            # document that is open and provably different earns a suffix.
            disambiguated = False
            alternate = self._disambiguate_ascii(converted, title)
            if alternate is not None:
                converted = alternate
                disambiguated = True
            file_path = converted
            fallback_note = (
                f" [ascii_fallback: '{original}' cannot be a CATIA file name on "
                f"this build, so the file is '{os.path.basename(converted)}'"
                + (" (a different part already held the plain name, so the suffix "
                   "was added - it comes from this name, not a counter)"
                   if disambiguated else "")
                + f" - the part number was NOT changed; set it with "
                f"catia_set_part_number('{title}') if that is the wording you want "
                "the tree and the BOM to show.]")
        # Whether THIS call reached the ASCII staging route. The caller's failure
        # message says "a staging file was already tried" - a sentence that is
        # only true when it is, and that was being printed unconditionally
        # (found 2026-11-08 re-running the audit: the refusal was "that file
        # exists", and the reply talked about non-ASCII folders).
        self._staging_attempted = False
        # "Tried" and "worked" are two different facts, and 0.3.89 printed the
        # second while storing the first: the flag was set BEFORE the call, so a
        # staging SaveAs that failed left the caller telling the user the document
        # "was saved to %TEMP% first and then moved ... THAT move was refused too"
        # when in fact %TEMP% never received anything (reported 2026-11-09, with a
        # fake-doc reproduction: two SaveAs calls, no staging file, flag True).
        # Each step now has its own flag and its own exception.
        self._staging_saved = False
        self._staging_first = False
        self._staging_save_error: Exception | None = None
        self._staging_move_error: Exception | None = None
        # Every route this call takes, in order, with the COM answer for each.
        # A 2026-11-09 report could only say "the reply blames a bare doc.Save()
        # while the description promises a staged SaveAs" - and data.call alone
        # cannot tell "the staged branch never ran" from "its second step failed".
        # So the whole route travels with the failure (data.save_route), and the
        # next report settles it by reading instead of by re-deriving.
        self._save_trace: list[dict[str, Any]] = []
        if file_path:
            has_path = self._document_has_path(doc)
            self._save_trace.append({
                "step": "enter", "path": str(file_path),
                "has_path": has_path,
                "folder_ascii": self._path_is_ascii(os.path.dirname(str(file_path))
                                                    or "."),
            })
            # SaveAs onto the file of a document that is already open (very often
            # a part loaded as a component of an open assembly) cannot work: the
            # overwrite needs the file and the open document holds it. CATIA says
            # so by failing, six times, ~14 s later (reported 2026-10-25). Name
            # the holder instead of retrying into the same wall.
            holder = self._document_at_path(file_path)
            existing = self._existing_file_note(file_path)
            same = holder is not None and self._same_file(holder, doc)
            # WHICH BRANCH, AND ON WHAT FACTS (0.3.92). A 2026-11-10 report got a
            # SAVE_FAILED whose data.call was a bare doc.Save() and whose
            # data.save_route held nothing but `enter`, on ONE folder while four
            # structurally similar ones saved. That envelope is reproducible from
            # this file's branches with a single contradiction inside it: the
            # target reads as this document's own FullName (so `same` is True)
            # while the document reports no path (so `has_path` is False). Two
            # reads of one fact disagree, and the old code answered by calling
            # Save - which cannot give a pathless document a path, and left no
            # trace of why. The decision is now a step of its own, and a document
            # without a path can never take the bare-Save branch again.
            if same and has_path:
                branch = ("bare Save: the target is this document's own file and it "
                          "HAS a path, so Save writes to that file")
            elif same and not has_path:
                branch = ("staged first save: the target reads as this document's own "
                          "FullName but this document reports NO path, so a bare Save "
                          "could not write it")
            elif holder is not None:
                branch = "refused: the file is held by another open document"
            elif existing and not overwrite:
                branch = "refused: the file exists and overwrite is false"
            elif not has_path:
                branch = "staged first save: this document has never been saved"
            else:
                branch = ("direct SaveAs: this document already has a path and the "
                          "target is free")
            self._save_trace.append({
                "step": "route_decision", "branch": branch,
                "has_path": has_path, "same_file": bool(same),
                "file_exists": bool(existing), "overwrite": bool(overwrite),
                "holder": (str(holder.Name) if holder is not None else None),
            })
            if holder is not None and not same:
                users = self._component_usage().get(str(holder.Name)) or []
                raise ArgumentRejected(
                    # Report what is there FIRST, whichever guard fires: the two
                    # refusals lead to different next steps, and only "what is on
                    # disk" lets a caller tell a finished part from a stale one
                    # (reported 2026-10-25, where this branch reported neither the
                    # size nor the mtime).
                    f"'{file_path}' already exists ({existing or 'size unknown'}). "
                    f"It is the file of '{holder.Name}', which is open in this "
                    "session"
                    + (f" as a component of {', '.join(users)}" if users else "")
                    + ". CATIA cannot Save As onto a file an open document holds, "
                    "and overwrite=true does NOT help here - the file is locked by "
                    "the open document, so the call would only retry and fail. "
                    "Close that document (or the assembly that references it) and "
                    "save again, or write to a different path."
                )
            if same and has_path:
                # Asking to save a document onto its own file is a Save.
                try:
                    name = dialogs.save(doc)
                except Exception as error:  # noqa: BLE001 - the caller reports it
                    # "attempts: 3" used to travel alone, with a route that said
                    # nothing about it (reported 2026-11-10: an envelope whose
                    # route had one step for a call that retried three times).
                    self._trace({"step": "bare_save", "ok": False,
                                 "document": str(doc.Name),
                                 "attempts": int(((getattr(error, "data", None) or {}
                                                   ).get("attempts")) or 0) or None,
                                 "error": self._first_line(error)})
                    raise
                self._trace({"step": "bare_save", "ok": True,
                             "document": str(name)})
                self._clear_visibility_dirty(document)
                self._save_sidecar_if_enabled(
                    doc, str(getattr(doc, "FullName", "") or ""),
                    before_name=before_doc_name)
                from catia_mcp.tools.measurement.mesh_analysis import warm_audit_mesh_cache_from_doc
                warm_audit_mesh_cache_from_doc(self.conn, doc, str(getattr(doc, "FullName", "") or ""))
                return success_result(
                    "catia_save_document",
                    f"Document '{name}' saved",
                    data={"document": str(name), "file_path": str(getattr(doc, "FullName", "") or "")},
                    modified=False,
                )
            if existing and not overwrite:
                raise ArgumentRejected(
                    f"'{file_path}' already exists ({existing}) and is not this "
                    "document's file. Saving there would replace it, and a "
                    "verification run that did exactly that lost a finished part "
                    "(reported 2026-10-25). Pass overwrite=true if you mean to "
                    "replace it, or choose another path."
                )
            # A document that has NEVER been saved takes the staging route FIRST,
            # whatever the folder looks like (0.3.89).
            #
            # 0.3.88 gated this on "the folder is non-ASCII". The 2026-11-09
            # report then showed a path shape where - on their machine - the
            # staged route did not run: an ASCII ancestor folder containing a
            # space, with a Chinese subfolder below it. Nothing in this file can
            # behave that way (`_path_is_ascii` is `str(path).isascii()` on the
            # whole string; there is no whitespace split and no prefix test), and
            # that exact path was measured here through the staged route twice,
            # 40701 bytes on disk. So the branch is GONE rather than argued
            # about: a rule keyed on what the path looks like is what produced a
            # report nobody could settle, and the cost of not having it is one
            # extra SaveAs on a first save.
            #
            # Measured evidence for the route itself, both machines: on the
            # reporter's machine the FIRST SaveAs into a Chinese folder is refused
            # on 0.3.81/0.3.83/0.3.85/0.3.87 (8+ attempts, 0 successes, empty
            # session and multi-document alike), while `catia_save_document` into
            # the SAME folder succeeds for a document that already has a path -
            # and so does an export. Here the direct first SaveAs works (9
            # attempts, 2026-11-07/08) and so does the staged sequence. The staged
            # sequence is therefore the one that is measured working on BOTH, and
            # it only ever runs when the document has no path to lose.
            if not self._document_has_path(doc):
                try:
                    self._staging_attempted = True
                    self._staging_first = True
                    target = self._save_via_ascii_staging(doc, str(file_path))
                except Exception as staging_error:  # noqa: BLE001 - direct next
                    self._staging_attempted = True
                    self._save_trace.append({
                        "step": "staging", "ok": False,
                        "where": ("temp file" if self._staging_save_error
                                  is not None else "move onto the target"),
                        "error": str(staging_error).splitlines()[0][:160]})
                else:
                    folder = os.path.dirname(str(file_path)) or "."
                    # The replaced/new note is a SAFETY message (2026-10-25: a
                    # verification run silently replaced a finished part), so it
                    # has to survive the staged route - the last SaveAs is the one
                    # that touched the file either way.
                    note = (f" (replaced the existing file: {existing})"
                            if existing else
                            " (new file - nothing was overwritten)")
                    self._clear_visibility_dirty(document)
                    self._save_sidecar_if_enabled(
                        doc, str(target), before_name=before_doc_name)
                    from catia_mcp.tools.measurement.mesh_analysis import warm_audit_mesh_cache_from_doc
                    warm_audit_mesh_cache_from_doc(self.conn, doc, str(target))
                    msg = (
                        f"Document saved as: {target}{note} (through an ASCII "
                        "staging file: this document had never been saved, and a "
                        "first save is the one call this build refuses on some "
                        "machines. Every first save takes this route - it is not "
                        "chosen by looking at the folder, so no folder shape can "
                        f"miss it. Folder '{folder}' is "
                        f"{'ASCII' if self._path_is_ascii(folder) else 'non-ASCII'}, "
                        "which no longer decides anything)")
                    return success_result(
                        "catia_save_document",
                        msg,
                        data={"document": str(getattr(doc, "Name", "")), "file_path": str(target), "via_staging": True},
                        modified=False,
                    )
            # CATIA's SaveAs rejects forward-slash paths (E_FAIL) and pops a
            # modal prompt when the target exists, which freezes the STA worker.
            try:
                target = dialogs.save_as(doc, file_path)
                self._save_trace.append({"step": "save_as", "ok": True,
                                         "target": str(target)})
            except Exception as first_error:  # noqa: BLE001 - one other route
                # 0.3.82: a document that has NEVER been saved gets one more try
                # through an ASCII staging file. The 2026-11-08 report's control
                # is the reason: its Chinese folder refused the first SaveAs and
                # accepted the second (from a document that already had a path).
                # Not reproduced on B30 - four combinations saved here - so this
                # costs an extra SaveAs only on a path that has already failed.
                #
                # NOT for a refusal this server makes itself: a CodedError here
                # means "that file exists and overwrite is false" or "that name
                # is not ASCII", and retrying it through a staging file would
                # both misdescribe the cause and (because save_as removes an
                # existing target) OVERWRITE a file the caller was told would not
                # be touched. Found while re-running the audit script, whose
                # second run hit exactly that path.
                self._save_trace.append({
                    "step": "save_as", "ok": False,
                    "error": str(first_error).splitlines()[0][:160]})
                if isinstance(first_error, CodedError):
                    # The route travels with the failure from HERE, because
                    # catia_save_document reaches this function directly and its
                    # caller cannot add what it does not know.
                    self._attach_save_route(first_error)
                    raise
                if self._document_has_path(doc) or self._staging_attempted:
                    raise
                try:
                    self._staging_attempted = True
                    target = self._save_via_ascii_staging(doc, str(file_path))
                except Exception:  # noqa: BLE001 - the FIRST failure is the report
                    raise first_error from None
                self._clear_visibility_dirty(document)
                self._save_sidecar_if_enabled(
                    doc, str(target), before_name=before_doc_name)
                from catia_mcp.tools.measurement.mesh_analysis import warm_audit_mesh_cache_from_doc
                warm_audit_mesh_cache_from_doc(self.conn, doc, str(target))
                msg = (
                    f"Document saved as: {target} (moved here from an ASCII staging "
                    "file: the first SaveAs to this path was refused - "
                    f"{str(first_error).splitlines()[0][:90]} - and the move, from "
                    f"a document that already had a path, was not){fallback_note}")
                return success_result(
                    "catia_save_document",
                    msg,
                    data={"document": str(getattr(doc, "Name", "")), "file_path": str(target), "via_staging": True},
                    modified=False,
                )
            # Always say whether the path was free. A caller in a finished-parts
            # directory should never have to check the folder afterwards to know
            # whether it just replaced something (reported 2026-10-25).
            note = (f" (replaced the existing file: {existing})" if existing
                    else " (new file - nothing was overwritten)")
            self._clear_visibility_dirty(document)
            self._save_sidecar_if_enabled(
                doc, str(target), before_name=before_doc_name)
            from catia_mcp.tools.measurement.mesh_analysis import warm_audit_mesh_cache_from_doc
            warm_audit_mesh_cache_from_doc(self.conn, doc, str(target))
            return success_result(
                "catia_save_document",
                f"Document saved as: {target}{note}{fallback_note}",
                data={"document": str(getattr(doc, "Name", "")), "file_path": str(target), "via_staging": False},
                modified=False,
            )
        if not self._document_has_path(doc):
            # doc.Save() on a never-saved document raises E_FAIL and retrying it
            # is pure delay: there is no path to write to, and SaveAs is refused
            # once the part carries geometry. Say that instead of burning three
            # attempts and reporting "Save failed after 3 attempts".
            raise PreconditionRejected(
                f"'{doc.Name}' has never been saved, so there is no file for Save "
                "to overwrite"
                # Saying this explicitly: a plan that writes overwrite=true on
                # every step then hit this message on the FIRST save, where
                # overwrite is meaningless and looked like the cause
                # (reported 2026-10-25).
                + (" ('overwrite' had no file to act on - it only applies when "
                   "file_path already exists)" if overwrite else "")
                + ". Pass file_path to this same call - everything built "
                "so far is still in memory and Save As it now. (On B30 a SaveAs "
                "was refused once the part carried geometry; the FileSystem route "
                "this tool uses did succeed on B32 SP6 with 35 features, so it is "
                "worth trying - if it is refused, nothing is lost. Giving a new "
                "part its path right after catia_new_part avoids the question.)"
            )
        name = dialogs.save(doc)
        self._clear_visibility_dirty(document)
        self._save_sidecar_if_enabled(
            doc, str(getattr(doc, "FullName", "") or ""),
            before_name=before_doc_name)
        from catia_mcp.tools.measurement.mesh_analysis import warm_audit_mesh_cache_from_doc
        warm_audit_mesh_cache_from_doc(self.conn, doc, str(getattr(doc, "FullName", "") or ""))
        return success_result(
            "catia_save_document",
            f"Document '{name}' saved",
            data={"document": str(name), "file_path": str(getattr(doc, "FullName", "") or "")},
            modified=False,
        )

    @staticmethod
    def _existing_file_note(path: str) -> str | None:
        """``"12.3 KB, 2026-10-25 09:14"`` when the file is already there."""
        import datetime
        import os

        try:
            if not os.path.isfile(path):
                return None
            stat = os.stat(path)
        except OSError:
            return None
        size = stat.st_size
        for unit in ("B", "KB", "MB"):
            if size < 1024 or unit == "MB":
                amount = f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
                break
            size /= 1024.0
        stamp = datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
        return f"{amount}, last modified {stamp}"

    def _save_as_copy(self, file_path: str, overwrite: bool = True,
                      part_number: str | None = None) -> str:
        """Save, then copy the file - the only way to snapshot a finished model.

        SaveAs is refused once the document holds geometry, so copying the saved
        file through CATIA's own FileSystem service is what is left. The open
        document keeps its path.

        ``part_number`` rewrites the COPY's 零件编号 after the copy exists, by
        opening it, writing the number, saving and closing it again. Without that
        the copy is a file with a new name and the OLD number inside, so
        inserting it produces instances called after the original part: the
        2026-11-19 report copied P05_legrod.CATPart to P06_mir_legrod.CATPart and
        got ``P05_legrod.6`` in the tree, which is also what a
        ``{part_number, occurrence}`` lookup would then match (reported P4).
        """
        import os

        doc = self.conn.active_document
        # A document that has never been saved has no folder, and CATIA cannot
        # be given one once geometry exists - doc.Save() just raises the same
        # "method failed" as SaveAs. Say so instead of failing obscurely.
        try:
            current = doc.FullName
        except Exception:
            current = ""
        if not current or not os.path.dirname(current):
            raise PreconditionRejected(
                "This document has never been saved, so it has no path to copy from. "
                "CATIA only accepts a path before geometry exists: create the part, "
                "call catia_save_document(file_path=...) on the empty part, then build "
                "and call catia_save_as_copy again."
            )
        dialogs.save(doc)
        source = doc.FullName
        target = os.path.normpath(os.path.abspath(file_path))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            fs = self.conn.app.FileSystem
            fs.CopyFile(os.path.normpath(source), target, bool(overwrite))
        except Exception:
            # Same job without the CATIA service; a plain copy of a saved
            # document is identical.
            import shutil

            shutil.copyfile(source, target)
        reply = (
            f"Copied '{os.path.basename(source)}' -> '{target}'. "
            f"The open document still points at '{source}'."
        )
        wanted = (part_number or "").strip()
        if not wanted:
            return success_result(
                "catia_save_as_copy",
                reply,
                data={"source": str(source), "file_path": str(target)},
                modified=False,
            )
        msg = reply + " " + self._rewrite_part_number(target, wanted, doc)
        return success_result(
            "catia_save_as_copy",
            msg,
            data={"source": str(source), "file_path": str(target), "part_number": wanted},
            modified=False,
        )

    def _rewrite_part_number(self, path: str, part_number: str,
                             reactivate: Any) -> str:
        """Open the copy, write its 零件编号, save, close, re-activate ``reactivate``.

        A copy made by the operating system is a file; the number that names its
        instances lives INSIDE it, and only CATIA can change that. So the copy is
        opened exactly once, rewritten and closed - and the original is
        re-activated even if that fails, because leaving a caller's session on a
        different document than it started on is the kind of side effect that
        makes a later, unrelated tool call wrong.
        """
        docs = self.conn.documents
        opened = None
        try:
            opened = docs.Open(path)
            product = None
            try:
                product = opened.Product
            except Exception:  # noqa: BLE001 - a product document answers here
                product = self.conn.product_of(opened)
            was = str(product.PartNumber)
            product.PartNumber = part_number
            opened.Save()
        except Exception as error:  # noqa: BLE001 - the copy exists; say what failed
            if opened is not None:
                try:
                    opened.Close()
                except Exception:  # noqa: BLE001
                    pass
            try:
                reactivate.Activate()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(
                f"The copy exists at '{path}' but its part number could not be "
                f"rewritten to '{part_number}': {str(error).splitlines()[0][:160]}. "
                "The file is a usable copy of the original with the ORIGINAL part "
                "number inside it, so instances inserted from it will be named "
                f"after '{os.path.basename(path)}'s old number. Call "
                "catia_set_part_number on it after opening it, or delete it and "
                "copy again."
            ) from error
        try:
            opened.Close()
        except Exception:  # noqa: BLE001
            pass
        try:
            reactivate.Activate()
        except Exception:  # noqa: BLE001
            pass
        return (
            f"The copy's part number is now '{part_number}' (it was '{was}'), so "
            "instances inserted from it are named after that; the file itself is "
            f"still '{os.path.basename(path)}'.")

    def _document_names(self) -> list[str]:
        """Every open document name, read defensively."""
        try:
            docs = self.conn.documents
            return [str(docs.Item(i).Name) for i in range(1, docs.Count + 1)]
        except Exception:  # noqa: BLE001 - diagnostics only
            return []

    def _locate_document(self, wanted: str) -> Any:
        """The one open document called ``wanted`` - full path first, then name.

        Full path wins because a name is not an identity: several documents can
        answer to 'P05.CATPart' (a copy opened by hand, the same part opened twice),
        and ``Collection.Item(name)``-style resolution is exactly what turned
        "close the loaded copy" into "close something else" in the 2026-11-08
        report (M4). Anything ambiguous is refused with the candidates, so the
        caller can retry with a path instead of guessing which one died.

        THE STEM IS A NAME TOO, and this is the same four tiers
        ``catia_activate_document`` has used since 0.3.32: the name as given, the
        name without its extension, then both case-folded. It was not here, so
        the two tools disagreed about what "the document's name" is - the
        2026-11-17 report closed with "No open document matches 'Part1'. Open:
        'Part1.CATPart'" from one tool and a successful activation from the other.
        Ambiguity is still refused per tier rather than resolved by order.
        """
        wanted = str(wanted).strip()
        if not wanted:
            raise ArgumentRejected(
                "'document' was given but is empty - name the document to close, or "
                "omit the parameter to close the active one.")
        key = os.path.normcase(os.path.abspath(wanted))
        folded = wanted.casefold()
        tiers: list[list[Any]] = [[], [], [], [], []]
        every: list[str] = []
        for index in range(1, int(self.conn.documents.Count) + 1):
            doc = self.conn.documents.Item(index)
            try:
                name = str(doc.Name)
            except Exception:  # noqa: BLE001 - a half-dead document
                continue
            try:
                full = str(doc.FullName or "")
            except Exception:  # noqa: BLE001
                full = ""
            every.append(full or name)
            stem = name.split(".")[0]
            if full and os.path.normcase(os.path.abspath(full)) == key:
                tiers[0].append(doc)
            elif name == wanted:
                tiers[1].append(doc)
            elif stem == wanted:
                tiers[2].append(doc)
            elif name.casefold() == folded:
                tiers[3].append(doc)
            elif stem.casefold() == folded:
                tiers[4].append(doc)
        for tier in tiers:
            if len(tier) == 1:
                return tier[0]
            if len(tier) > 1:
                self._refuse_ambiguous(wanted, tier)
        raise CodedError(
            f"No open document matches '{wanted}', by name, by name without its "
            "extension, or case-insensitively. Open: "
            + ("; ".join(f"'{name}'" for name in every) or "none")
            + ". Nothing was closed.",
            code="DOCUMENT_NOT_FOUND",
            stage="validate",
            modified=False,
            next_actions=[
                "catia_list_documents shows every open document with its path "
                "and which assemblies use it",
            ],
        )

    @staticmethod
    def _refuse_ambiguous(wanted: str, matches: list[Any]) -> None:
        raise CodedError(
            f"'{wanted}' matches {len(matches)} open documents, so nothing was "
            "closed: "
            + "; ".join(
                "'%s'" % (str(getattr(doc, "FullName", "") or doc.Name))
                for doc in matches)
            + ". Retry with the full path of the one you mean.",
            code="DOCUMENT_AMBIGUOUS",
            stage="validate",
            modified=False,
            data={"requested": wanted, "matches": [
                str(getattr(doc, "FullName", "") or doc.Name)
                for doc in matches]},
        )

    def _close_document(self, save: bool = False,
                        document: str | None = None,
                        all_unmodified: bool = False) -> str:
        """Close the active document, or the one named by ``document``.

        ``doc.Close()`` returning without an exception is not evidence: CATIA
        silently keeps a document that another open document still references,
        and the old reply said "closed" anyway. The reporter then hit the same
        locked part again on the next SaveAs and spent a long time on it
        (2026-10-24). The count before/after is the only honest check.
        """
        if all_unmodified:
            # Two combinations that cannot mean anything, refused rather than
            # silently resolved into one of them.
            if document:
                raise ArgumentRejected(
                    "all_unmodified closes every unmodified document, so "
                    "'document' has nothing to select. Send one or the other.",
                    code="BAD_ARGUMENT", stage="validate")
            if save:
                raise ArgumentRejected(
                    "save=true and all_unmodified=true contradict each other: an "
                    "unmodified document has nothing to save. Send one or the "
                    "other.", code="BAD_ARGUMENT", stage="validate")
            return success_result(
            "catia_close_document",
            self._close_unmodified(),
            data={"scope": "unmodified"},
            modified=False,
        )
        if document:
            doc = self._locate_document(document)
            # Deliberately NOT activated first: Activate() on a document without
            # its own window returns success and moves nothing (measured 0.3.74),
            # so a "close by name" implemented as "activate, then close the
            # active one" can close the wrong document - the exact failure this
            # parameter exists to prevent. Close() works on a background document.
            named = str(getattr(doc, "FullName", "") or doc.Name)
        else:
            doc = self.conn.active_document
            named = ""
        name = doc.Name
        if save:
            dialogs.save(doc)
        before = self._document_names()
        doc.Close()
        after = self._document_names()
        still = after.count(name) >= max(1, before.count(name))
        if still:
            users = self._component_usage().get(str(name)) or []
            deep_checked = False
            if not users:
                # A SECOND, DEEPER READING BEFORE BLAMING A DIALOG. The shallow
                # walk sees top-level children only, so a part held by a
                # sub-assembly was reported as "NO open assembly references it -
                # usual cause: a modal dialog", which sends the caller off to
                # dismiss a box that does not exist (reported 2026-11-22, P2-23;
                # `catia_activate_document` had the true answer in the same
                # session). Measured while fixing it, on B30 2026-11-22: the
                # direct and the nested cases both name the holder, so the miss
                # is a narrow state - which is exactly why the message says what
                # was CHECKED rather than what is true. If the deep walk itself
                # fails, that is reported too: an unread tree is not "no holder".
                try:
                    users = self._component_usage(deep=True).get(str(name)) or []
                    deep_checked = True
                except Exception:  # noqa: BLE001 - reported in the refusal
                    users, deep_checked = [], False
            if users:
                # A part that an OPEN assembly references cannot be closed - that
                # is CATIA's ordinary semantics, not an error, and the caller did
                # nothing wrong by opening the assembly first. Reporting it as
                # "CLOSE NOT CONFIRMED" made a correct workflow look broken
                # (reported 2026-10-26). The state is still reported exactly:
                # closed: false, and who holds it.
                # Focus moves on its own here, so say where it went: "the next tool
                # acts on the active document" stopped being answerable from this
                # reply once the close was deferred (reported 2026-10-26).
                here = None
                try:
                    here = str(self.conn.active_document.Name)
                except Exception:  # noqa: BLE001 - nothing active afterwards
                    here = None
                if here:
                    focus = (
                        f"active_document_now: '{here}' ("
                        + ("CATIA moved focus to the assembly that references it"
                           if here in users
                           else "the document the next tool will act on")
                        + "). "
                    )
                else:
                    focus = "active_document_now: none (no document is active). "
                msg = (
                    f"Document '{name}' is STILL OPEN (closed: false). This is "
                    "not a failure: CATIA keeps a document that an open assembly "
                    "references, and "
                    + ", ".join(f"'{user}'" for user in users)
                    + (" does. " if len(users) == 1 else " do. ")
                    + "The close request was accepted and deferred. "
                    + focus
                    + "\nNext step: close the referencing assembly first "
                    "(catia_activate_document, then catia_close_document) - this "
                    "part goes with it. Until then a Save As of this part fails "
                    "with '方法 SaveAs 失败', and that error looks unrelated to "
                    "the assembly."
                )
                return success_result(
                    "catia_close_document",
                    msg,
                    data={"document": str(name), "closed": False, "referenced_by": list(users)},
                    modified=False,
                )
            products_open = self._product_document_count()
            checked = (
                f"every one of the {products_open} open Product document(s), to "
                "every level of sub-assembly"
                if deep_checked else
                "the top-level children of every open Product; the deeper walk "
                "could not be completed, so an assembly TWO levels down was NOT "
                "ruled out")
            raise CodedError(
                f"CLOSE NOT CONFIRMED: '{name}' is still open after Close() "
                f"({before.count(name)} entry/entries before, {after.count(name)} "
                f"after). WHAT WAS CHECKED: {checked}, and "
                + ("not one of them resolves a component to this document"
                   if deep_checked else "that shallow list named no holder")
                + " - so this is not the 'an assembly holds it' case, and it is "
                "not the ordinary deferred close either (that one answers STILL "
                "OPEN and names the assembly). The remaining causes, none of "
                "which this call can tell apart: a modal dialog holding the "
                "document (a save prompt, or 'document modified'), a product "
                "whose component link is BROKEN (a dead link cannot be resolved "
                "to this document, so it looks like no holder at all), or a "
                "close CATIA has queued behind something else. Answer or cancel "
                "any dialog, then retry; catia_list_documents shows whether the "
                "document is still listed and what else is open.",
                code="CLOSE_NOT_CONFIRMED", stage="execute",
                modified=False,
                next_actions=[
                    "Look at the CATIA window for a dialog and answer it, then "
                    "retry - nothing was changed by this call",
                    "If the part is inside an assembly whose link is broken, "
                    "catia_list_components(include_reference=true) reports it; "
                    "close that assembly first",
                    "catia_list_documents lists what is actually open, which is "
                    "the state this reply is about",
                ],
            )
        msg = (f"Document '{named or name}' closed"
               + (" (saved)" if save else ""))
        return success_result(
            "catia_close_document",
            msg,
            data={"document": str(named or name), "closed": True, "saved": bool(save)},
            modified=False,
        )

    def _close_unmodified(self) -> str:
        """Close every open document CATIA reports as unmodified.

        Why the criteria are three and not one (all measured on B30 2026-11-13,
        scripts/b30_v0418_probe_loft_saved.py):

        * ``Document.Saved`` is readable and honest about EDITS: False after a
          feature was added, True right after catia_save_document.
        * ``Saved`` is NOT honest about EXISTENCE. A brand-new part and a brand-new
          product both answered Saved=True while their FullName was a bare
          'Fresh.CATPart' / 'Prod.CATProduct' with no directory - so "unmodified"
          alone would have closed a document whose content exists nowhere. Hence
          the second condition: an absolute FullName that is a real file.
        * The active document is left alone. Every other tool acts on it, so
          closing it silently moves where the next call lands; the caller can
          activate something else and ask again.

        A document that an open assembly references is reported as deferred
        rather than failed - that is CATIA's ordinary behaviour, already handled
        one document at a time in _close_document.
        """
        self.conn.ensure_connected()
        docs = self.conn.documents
        try:
            active = self.conn.active_document
            active_name = str(active.Name)
            active_path = str(getattr(active, "FullName", "") or "")
        except Exception:  # noqa: BLE001 - no active document is a valid state
            active_name, active_path = "", ""

        entries: list[dict[str, Any]] = []
        for index in range(1, int(docs.Count) + 1):
            doc = docs.Item(index)
            try:
                name = str(doc.Name)
            except Exception:  # noqa: BLE001
                continue
            try:
                path = str(getattr(doc, "FullName", "") or "")
            except Exception:  # noqa: BLE001
                path = ""
            try:
                saved = bool(doc.Saved)
            except Exception:  # noqa: BLE001 - unreadable is NOT unmodified
                saved = None
            entries.append({"doc": doc, "name": name, "path": path,
                            "saved": saved})

        def on_disk(path: str) -> bool:
            return bool(path) and os.path.isabs(path) and os.path.exists(path)

        active_skip: list[str] = []
        modified: list[str] = []
        no_file: list[str] = []
        unknown: list[str] = []
        eligible: list[dict[str, Any]] = []
        for entry in entries:
            if entry["name"] == active_name and entry["path"] == active_path:
                active_skip.append(entry["name"])
                continue
            if entry["saved"] is None:
                unknown.append(entry["name"])
                continue
            if not entry["saved"]:
                modified.append(entry["name"])
                continue
            if not on_disk(entry["path"]):
                # Never saved, or saved somewhere that no longer exists: CATIA
                # says "unmodified", the disk says otherwise, and closing it
                # would destroy the only copy.
                no_file.append(entry["name"])
                continue
            eligible.append(entry)

        closed: list[str] = []
        deferred: list[str] = []
        failed: list[str] = []
        for entry in eligible:
            name = entry["name"]
            before = self._document_names().count(name)
            try:
                entry["doc"].Close()
            except Exception as error:  # noqa: BLE001 - reported, not raised
                failed.append(f"{name} ({str(error).splitlines()[0][:60]})")
                continue
            after = self._document_names().count(name)
            if after >= max(1, before):
                deferred.append(name)
            else:
                closed.append(name)

        # Closing documents can move focus on its own; say where it ended up
        # rather than letting the next tool discover it.
        try:
            here = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            here = ""

        def listed(names: list[str], limit: int = 8) -> str:
            shown = ", ".join(f"'{name}'" for name in names[:limit])
            if len(names) > limit:
                shown += f", ... ({len(names) - limit} more)"
            return shown

        parts = [f"Closed {len(closed)} of {len(entries)} open document(s) that "
                 "CATIA reported as unmodified and that exist on disk"]
        if closed:
            parts[0] += f": {listed(closed)}."
        else:
            parts[0] += " - there were none."
        if modified:
            parts.append(f" Left open, MODIFIED since the last save ({len(modified)}): "
                         f"{listed(modified)} - save them (catia_save_document) or "
                         "close them by name.")
        if no_file:
            parts.append(f" Left open, no file on disk ({len(no_file)}): "
                         f"{listed(no_file)} - CATIA says 'unmodified' for a "
                         "document that was never saved, so closing it would "
                         "destroy the only copy.")
        if active_skip:
            parts.append(f" Left open, ACTIVE ({len(active_skip)}): "
                         f"{listed(active_skip)} - every other tool acts on this "
                         "one. Activate another document and ask again to close "
                         "it too.")
        if unknown:
            parts.append(f" Left open, 'Saved' not readable ({len(unknown)}): "
                         f"{listed(unknown)} - the state could not be read, which "
                         "is not the same as unmodified.")
        if deferred:
            parts.append(f" STILL OPEN after Close() ({len(deferred)}): "
                         f"{listed(deferred)} - an open assembly references them, "
                         "so close the assembly first.")
        if failed:
            parts.append(f" Close() raised for {len(failed)}: "
                         + "; ".join(failed[:6]))
        parts.append(f"Active document now: {here or 'none'}.")
        return " ".join(parts)

    def _list_documents(self) -> str:
        """Every document in the session, and which assemblies use it.

        A part that exists only as a component of an open product IS in this
        collection, and it cannot be activated - so listing it beside real
        windows left the caller with two messages that contradict each other
        ("it is open" / "open it first"). Reproduced by a reporter who wrote the
        wrong call order from exactly this listing (2026-10-24). ``component_of``
        says which open assemblies reference the part; that is a fact this tool
        can read without touching the session, whereas "activatable" would need
        an Activate() per document.
        """
        self.conn.ensure_connected()
        docs = self.conn.documents
        uses = self._component_usage()
        result = []
        # How many open documents answer to each name. A count over 1 is the
        # precondition for every "document= returned the other model" report, and
        # this listing is where a caller can still see it BEFORE relying on the
        # name (reported 2026-10-28, P1).
        shared: dict[str, int] = {}
        for i in range(1, docs.Count + 1):
            try:
                key = str(docs.Item(i).Name)
            except Exception:  # noqa: BLE001
                continue
            shared[key] = shared.get(key, 0) + 1
        for i in range(1, docs.Count + 1):
            doc = docs.Item(i)
            doc_info = {
                "name": doc.Name,
                "path": doc.FullName if hasattr(doc, "FullName") else "unsaved",
            }
            # Detect document type; must go through the dynamic re-wrap, because a
            # gen_py-typed Document exposes only the base interface.
            try:
                self.conn.part_of(doc)
                doc_info["type"] = "CATPart"
            except Exception:
                try:
                    self.conn.product_of(doc)
                    doc_info["type"] = "CATProduct"
                except Exception:
                    # A CATDrawing is neither, and until 0.3.74 it fell through to
                    # "Other" - the same label this listing uses for a .CATfct
                    # catalogue, so a caller filtering by type could not tell a
                    # drawing from a feature catalogue (reported 2026-11-07,
                    # 70-2). `Sheets` is what a DrawingDocument exposes and the
                    # other two do not.
                    try:
                        self.conn.drawing_of(doc)
                        doc_info["type"] = "CATDrawing"
                    except Exception:
                        doc_info["type"] = "Other"
            # Notes are COLLECTED and joined, not appended to whatever was there:
            # 0.3.37 concatenated the two with a single space, so a document that
            # is both a component and a duplicate read "... (or measure it by name
            # with document=) 2 open documents carry this exact name ..." - no
            # full stop, and the "document=) 2" looked like an argument (reported
            # 2026-10-29, P3 on both reports).
            shared_count = shared.get(str(doc.Name), 0)
            notes: list[str] = []
            if doc_info["type"] == "CATPart" and str(doc.Name) in uses:
                doc_info["component_of"] = uses[str(doc.Name)]
                # The advice has to agree with the rest of the entry. "measure it
                # by name with document=" is exactly what the shared-name note
                # below forbids, and for a document that is both, only the path
                # works (reported 2026-10-29, §6.4 on the second report).
                #
                # It also has to be a route that WORKS. This note used to say
                # "open it with catia_open_document", which cannot: with the
                # product still open, that call takes its "already open" branch
                # and returns without giving the part a window. The reporter
                # followed it and collected four PRECONDITION_FAILED calls
                # (reported 2026-11-07, 70-1).
                notes.append(
                    "used by an open assembly, so it may have no window of its "
                    "own; if catia_activate_document refuses it, "
                    + ("pass this entry's PATH (the name is shared - see below) "
                       if shared_count > 1
                       else "measure it by name with document= ")
                    + "- or close that assembly and open the part, because "
                    "catia_open_document cannot give it a window while the "
                    "assembly is open (it takes its 'already open' branch and "
                    "stays there).")
            if shared_count > 1:
                doc_info["name_shared_by"] = shared_count
                notes.append(
                    f"This exact name is carried by {shared_count} open documents "
                    "(CATIA names an unsaved document after its part number), so "
                    "document='<name>' is ambiguous and is refused with "
                    "DOCUMENT_NAME_AMBIGUOUS - pass this entry's path instead.")
            if notes:
                doc_info["note"] = " ".join(notes)
            result.append(doc_info)

        if not result:
            # An empty session answers [] like a full one answers [ ... ]. It used
            # to return the bare string "No documents open in CATIA", which made
            # the reply's TYPE depend on the session - the same defect the three
            # listings were fixed for on 2026-10-28 (list_features / _components /
            # _constraints).
            return success_result(
                "catia_list_documents",
                "0 open documents in CATIA.",
                data={"documents": [], "count": 0},
                modified=False,
            )
        return success_result(
            "catia_list_documents",
            f"{len(result)} open document(s) in CATIA.",
            data={"documents": result, "count": len(result)},
            modified=False,
        )

    def _component_usage(self, deep: bool = False) -> dict[str, list[str]]:
        """Part document name -> the open assemblies whose components use it.

        Delegated: ``catia_get_inertia`` publishes the same reading (it has to
        tell "nested in an assembly" from "not in front"), and two walkers of one
        fact drift apart (reported 2026-10-28, §6.3). ``deep=True`` also walks
        into open sub-assemblies - the close path needs it, because a part two
        levels down used to be reported as "no open assembly references it"
        (reported 2026-11-22, P2-23).
        """
        # Only passed when it is True: the default call keeps the shape every
        # test double and every other caller already has (the same rule the
        # measurement code follows after 0.3.148).
        if deep:
            return self.conn.component_usage(deep=True)
        return self.conn.component_usage()

    def _product_document_count(self) -> int:
        """How many open documents are Products - what the deep walk covered."""
        try:
            docs = self.conn.documents
            count = 0
            for index in range(1, int(docs.Count) + 1):
                try:
                    self.conn.product_of(docs.Item(index))
                    count += 1
                except Exception:  # noqa: BLE001 - not a Product
                    continue
            return count
        except Exception:  # noqa: BLE001 - unreadable is reported as 0
            return 0

    def _activate_document(self, name: str) -> str:
        """Activate an open document by name so later calls act on it.

        Four tiers, tried in order: the document name as given, the same name
        without its extension, then both again case-folded. The last tier is
        not decoration: ``catia_new_part(name="CaseTest")`` followed by a save
        to ``casetest.CATPart`` gives a document whose only name is the file's,
        and the string the caller still holds is the one they created.
        """
        self.conn.ensure_connected()
        docs = self.conn.documents
        names = []
        key = (name or "").casefold()
        tiers: list[Any] = [None, None, None, None]
        for i in range(1, docs.Count + 1):
            doc = docs.Item(i)
            names.append(doc.Name)
            stem = doc.Name.split(".")[0]
            if tiers[0] is None and doc.Name == name:
                tiers[0] = doc
            if tiers[1] is None and stem == name:
                tiers[1] = doc
            if tiers[2] is None and doc.Name.casefold() == key:
                tiers[2] = doc
            if tiers[3] is None and stem.casefold() == key:
                tiers[3] = doc
        target = next((doc for doc in tiers if doc is not None), None)
        if target is None:
            # A name that is not in the session is a LOOKUP failure, and this is
            # the one tool whose whole job is document names - yet it was the one
            # tool that answered COM_ERROR and then appended the "CATIA reports
            # most failures as a bare 'method failed'" paragraph, complete with
            # advice to check whether in_work_object is a geometrical set, about
            # a call that never touched a body (reported 2026-10-29, P1: four
            # tools, two codes for one wrong name, and the odd one out was the
            # document tool).
            #
            # The code is raised here rather than inferred from the wording
            # downstream: 0.3.32 and 0.3.33 both fixed a contract that had been
            # bound to a phrase, and this message says "named" where the phrase
            # table looked for "matches".
            raise CodedError(
                f"No open document named '{name}'. Open: {', '.join(names) or 'none'}.",
                code="DOCUMENT_NOT_FOUND",
                modified=False,
                next_actions=[
                    "Pass a name from catia_list_documents (the 'name' field, with "
                    "its extension), or open the file first with "
                    "catia_open_document - this call changed nothing",
                    "A name that is not in this list is not open: if the part is "
                    "only a component of an open assembly, measure it by name "
                    "with document=, or close that assembly and open the part - "
                    "catia_open_document cannot add a window to a part while the "
                    "assembly that holds it is open",
                ],
                stage="validate",
            )
        # Activating one of two same-named documents is a coin toss the caller
        # cannot see either: the reply would name the document, and both answer to
        # that name. Say so - and say how many (reported 2026-10-28, P1).
        twins = self._twin_documents(target)
        self._activate_or_refuse(target)
        # Activating a document also decides which BODY is in work, and the answer
        # is not "the one you had": a part whose solid sits in a second body comes
        # back with the empty main body in work, and the next measurement then
        # says "no solid in '零件几何体'" (2026-11-15 report C4). That is a fact
        # about this call, so it is said here rather than three steps later.
        msg = (f"Activated document: '{target.Name}'"
               + self._work_body_note(target)
               + (f" - but {len(twins) + 1} open documents carry that name, and "
                  "this activated the first match, which may not be the one you "
                  f"mean. Tell them apart with catia_list_documents (a saved copy "
                  "shows its path) and measure by full path, or close one."
                  if twins else ""))
        return success_result(
            "catia_activate_document",
            msg,
            data={"document": str(target.Name), "name_collision": bool(twins)},
            modified=False,
        )

    def _work_body_note(self, target: Any) -> str:
        """Which body the next feature will land in, when that is a surprise.

        ``Part.InWorkObject`` is not the answer: it reads back the Pad that is
        being edited (measured on B30 2026-11-15, '凸台.1', with a bare Item that
        cannot even report ``Shapes``). The body a tool will use is the one
        ``get_active_part_body`` resolves - this session's remembered body when it
        belongs to this part, MainBody otherwise. Activating another document
        invalidates that memory, so a multi-body part can come back with an EMPTY
        main body in work and the next measurement then says "no solid" about a
        part that has one (2026-11-15 report C4).
        """
        try:
            part = self.conn.part_of(target)
        except Exception:  # noqa: BLE001 - an unreadable answer says nothing
            return ""
        remembered = getattr(self.conn, "active_body", None)
        try:
            kept = (remembered is not None
                    and self.conn.body_in_part(part, remembered))
        except Exception:  # noqa: BLE001 - "could not ask" is not "kept"
            kept = False
        try:
            chosen = self.conn.get_active_part_body()
            name = str(chosen.Name)
            empty = int(chosen.Shapes.Count) == 0
        except Exception:  # noqa: BLE001 - the note is a courtesy
            return ""
        if not empty:
            return ""
        others: list[str] = []
        try:
            for index in range(1, int(part.Bodies.Count) + 1):
                candidate = part.Bodies.Item(index)
                if str(candidate.Name) != name and int(candidate.Shapes.Count):
                    others.append(str(candidate.Name))
        except Exception:  # noqa: BLE001 - the note is a courtesy
            others = []
        note = ""
        if remembered is not None and not kept:
            note = (" The body this session had in work belongs to another "
                    f"document, so it fell back to '{name}' - which holds NO solid.")
        else:
            note = f" Its work body is '{name}', which holds NO solid."
        if others:
            note += (" This part's solids are in "
                     + ", ".join(f"'{other}'" for other in others[:4])
                     + f"; call catia_set_active_body(name='{others[0]}') before "
                       "measuring.")
        return note

    def _activate_or_refuse(self, target: Any) -> None:
        """``target.Activate()``, then read the state back and refuse if it did not.

        Activate() returning without an exception means "the call was accepted",
        not "the document is now active": a part that exists only as a component
        of an open assembly is reachable as a document object, accepts
        Activate(), and leaves ActiveDocument on the product - so every later
        call silently measured the ASSEMBLY instead of the part (reported
        2026-10-24 on B32, twice, with get_inertia returning 16000 mm3 for an
        8000 mm3 part as the proof).

        One implementation because there are two entry points now: 0.3.74 put
        catia_open_document's "already open" branch behind the same check after a
        report where the two tools answered the same state in opposite ways
        (2026-11-07, 70-1).
        """
        target.Activate()
        self.conn.refresh_display()
        try:
            active = str(self.conn.app.ActiveDocument.Name)
        except Exception:  # noqa: BLE001 - nothing active at all
            active = ""
        if active and active != str(target.Name):
            raise self._activation_refusal(target, active)

    def _activation_refusal(self, target: Any, active: str) -> CodedError:
        """The ACTIVATION_FAILED envelope for a document that is not in front.

        Three variants, because the cause decides the fix and CATIA does not
        report it: a window that exists (a focus refusal) is repaired by finding
        the window, a document with NO window is repaired by closing the product
        that holds it first - and when the window list cannot be read, both are
        said instead of one being picked.
        """
        window = self._window_state(str(target.Name))
        # 0.3.74: route (b) used to say "open the part as its own document with
        # catia_open_document, then activate it" - on a path that CANNOT work
        # while the product is open, because catia_open_document takes the
        # "already open" branch and cannot give the part a second window. The
        # reporter followed it, got the same refusal, and the advice was the only
        # thing they had (2026-11-07, 70-1).
        routes = (
            f" Two routes that work: (a) measure it by name without activating "
            f"anything - catia_get_inertia(document='{target.Name}') or "
            f"catia_get_bounding_box(document='{target.Name}', method='mesh'); "
            f"(b) close what holds it, then open it again - "
            f"catia_close_document on the product that references "
            f"'{target.Name}', then catia_open_document with its path. A product "
            f"that is open keeps its parts windowless, so opening the part while "
            f"it is open changes nothing."
        )
        if window is True:
            # It HAS its own window - so this is a focus problem, not a
            # "component with no window" one. 0.3.19 wrote the latter here
            # unconditionally, and 0.3.22 was still asserting it about a part
            # the caller had just opened and closed by name (reported
            # 2026-10-26), which sends them off to re-open a document that is
            # already open.
            #
            # 0.3.159 stops at what the reading supports. Measured on B30
            # 2026-11-22: a part loaded as a component of an open product is
            # LISTED in Application.Windows and still refuses Activate() - so
            # "a window exists" does not by itself make this a focus refusal,
            # and the same state answers False on another session (the
            # 2026-11-22 report's P2-23 saw the no-window wording). The holder
            # is read instead of guessed.
            try:
                holders = self._component_usage(deep=True).get(str(target.Name)) or []
            except Exception:  # noqa: BLE001 - the sentence survives without it
                holders = []
            why = ("it is a component of " + ", ".join(f"'{u}'" for u in holders)
                   + ", and CATIA will not bring a component forward on its own"
                   if holders else
                   "nothing open references it as a component, so the cause is a "
                   "foreground/focus state this call cannot read")
            return CodedError(
                f"CATIA did not switch to '{target.Name}': ActiveDocument is "
                f"still '{active}'. CATIA's window list DOES include "
                f"'{target.Name}', and {why}." + routes,
                code="ACTIVATION_FAILED", stage="execute", modified=False)
        if window is False:
            return CodedError(
                f"CATIA did not switch to '{target.Name}': ActiveDocument is "
                f"still '{active}'. '{target.Name}' has no window of its own - "
                "it is being edited in context as a component of an open "
                "product." + routes,
                code="ACTIVATION_FAILED", stage="execute", modified=False)
        # None: no usable window list (not exposed, or no windows at all), so
        # neither cause can be ruled out - say both instead of picking one.
        return CodedError(
            f"CATIA did not switch to '{target.Name}': ActiveDocument is "
            f"still '{active}'. CATIA reported no usable window list, so the "
            "cause cannot be told apart: either the part has no window of its "
            "own (a component of an open assembly, edited in context), or "
            "CATIA refused it the foreground while the assembly still "
            "references it." + routes,
            code="ACTIVATION_FAILED", stage="execute", modified=False)

    def _window_state(self, name: str) -> bool | None:
        """True/False when this build can tell whether ``name`` has a window.

        ``None`` means "cannot tell", and the callers must not guess: a wrong
        guess here sends the caller to re-open a document that is already open.

        Measured on B30 (2026-10-26): ``Application.Windows`` answers, and its
        caption is the document name WITHOUT the extension (``'Part1'`` for
        ``Part1.CATPart``) - while ``Document.Windows`` raises ``Add.Windows``,
        which is what a probe that only tried the per-document route concluded
        "not exposed" from. A caption is compared as a whole, never as a
        substring: ``'P1'`` must not match ``'P10_prop'``.
        """
        try:
            windows = self.conn.app.Windows
            count = int(windows.Count)
        except Exception:  # noqa: BLE001 - not exposed on this build
            return None
        if count <= 0:
            return None
        wanted = name.strip()
        targets = {wanted.casefold(), wanted.rsplit(".", 1)[0].casefold()}
        for i in range(1, count + 1):
            try:
                caption = str(windows.Item(i).Caption)
            except Exception:  # noqa: BLE001 - one unreadable window
                continue
            # '*' marks an unsaved document in CATIA's caption, '[ ]' a path.
            clean = caption.strip().strip("[]").strip().rstrip("*").strip()
            if not clean:
                continue
            if clean.casefold() in targets:
                return True
            if "." in clean and clean.rsplit(".", 1)[0].casefold() in targets:
                return True
        return False

    def _set_part_number(self, part_number: str, component_name: str | None = None) -> str:
        """Set 零件编号 on the active part, or on one component of the active product."""
        self.conn.ensure_connected()
        part_number = (part_number or "").strip()
        if not part_number:
            raise ArgumentRejected(
                "part_number must not be empty",
                next_actions=[
                    "Pass the 零件编号 you want written - an empty string would "
                    "clear it, which this tool does not do; nothing was changed",
                ],
            )
        doc = self.conn.active_document

        if component_name:
            product = self.conn.product_of(doc)
            products = product.Products
            target, index = None, 0
            for i in range(1, products.Count + 1):
                if products.Item(i).Name == component_name:
                    target, index = products.Item(i), i
                    break
            if target is None:
                available = [products.Item(i).Name for i in range(1, products.Count + 1)]
                raise ComponentNotFound(
                    f"No component '{component_name}'. Available: {available}")
            old = target.PartNumber
            target.PartNumber = part_number
            note = ""
            if old != part_number:
                note = (
                    " A component's number lives in the part it references, so every "
                    "instance of that file now reports the same new number."
                )
            clashes = [
                products.Item(i).Name
                for i in range(1, products.Count + 1)
                if i != index and products.Item(i).PartNumber == part_number
            ]
            if clashes:
                note += f" Still duplicated with: {', '.join(clashes)}."
            self.conn.refresh_display()
            return success_result(
                "catia_set_part_number",
                f"'{component_name}' part number: '{old}' -> '{part_number}'.{note}",
                data={
                    "component": str(component_name),
                    "old_part_number": old,
                    "part_number": part_number,
                    "clashes": clashes,
                },
                modified=True,
            )

        # The late-bound Part exposes no PartNumber, so a part's 零件编号 lives on
        # the implicit product every PartDocument carries.
        try:
            product = doc.Product
            old = product.PartNumber
            product.PartNumber = part_number
            kind = "part number (on the part document's implicit product)"
        except Exception:
            product = self.conn.product_of(doc)
            old = product.PartNumber
            product.PartNumber = part_number
            kind = "product number"
        self.conn.refresh_display()
        return success_result(
            "catia_set_part_number",
            f"Document {kind}: '{old}' -> '{part_number}'",
            data={
                "old_part_number": old,
                "part_number": part_number,
                "target": kind,
            },
            modified=True,
        )

    def _get_active_document_info(self) -> dict[str, Any]:
        doc = self.conn.active_document
        info: dict[str, Any] = {
            "name": doc.Name,
            "path": doc.FullName if hasattr(doc, "FullName") else "unsaved",
        }

        # Try Part document
        try:
            part = self.conn.part_of(doc)
            info["type"] = "CATPart"
            info["part_name"] = part.Name
            try:
                info["part_number"] = doc.Product.PartNumber
            except Exception:
                pass

            # List bodies
            bodies = part.Bodies
            body_list = []
            for i in range(1, bodies.Count + 1):
                body = bodies.Item(i)
                shapes = []
                for j in range(1, body.Shapes.Count + 1):
                    shapes.append(body.Shapes.Item(j).Name)
                body_list.append({
                    "name": body.Name,
                    "features": shapes,
                })
            info["bodies"] = body_list

            # List geometrical sets (hybrid bodies)
            try:
                hbs = part.HybridBodies
                geo_sets = []
                for i in range(1, hbs.Count + 1):
                    geo_sets.append(hbs.Item(i).Name)
                info["geometrical_sets"] = geo_sets
            except Exception:
                pass

            # Parameters count
            try:
                info["parameters_count"] = part.Parameters.Count
            except Exception:
                pass

            return success_result(
                "catia_get_active_document_info",
                json.dumps(info, indent=2, ensure_ascii=False),
                data=info,
                modified=False,
            )
        except Exception:
            pass

        # Try Product document
        try:
            product = doc.Product
            info["type"] = "CATProduct"
            info["product_name"] = product.Name
            info["part_number"] = product.PartNumber

            # List sub-products
            prods = product.Products
            children = []
            for i in range(1, prods.Count + 1):
                child = prods.Item(i)
                children.append({
                    "name": child.Name,
                    "part_number": child.PartNumber,
                })
            info["components"] = children
            return success_result(
                "catia_get_active_document_info",
                json.dumps(info, indent=2, ensure_ascii=False),
                data=info,
                modified=False,
            )
        except Exception:
            pass

        info["type"] = "Unknown"
        return success_result(
            "catia_get_active_document_info",
            json.dumps(info, indent=2, ensure_ascii=False),
            data=info,
            modified=False,
        )
