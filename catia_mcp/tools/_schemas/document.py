"""Tool JSON schemas for CATIA V5 document management tools."""

from __future__ import annotations

from typing import Any


def get_tool_definitions() -> list[dict[str, Any]]:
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
                "Parametric assembly constraints (9 types: fix, offset, "
                "coincidence, concentric, tangent, angle, parallel, perpendicular, "
                "contact) and nested sub-assemblies work via "
                "catia_add_assembly_constraint (verified on B30 SP0 & B32 SP6; "
                "use catia_probe_assembly_constraints to verify a new machine, or "
                "set CATIA_MCP_ASSEMBLY_CONSTRAINTS=off to opt out). "
                "catia_set_component_transform and catia_solve_alignment remain "
                "available for fast absolute placement or initial pre-positioning."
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
