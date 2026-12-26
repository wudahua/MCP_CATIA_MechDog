"""Assembly tools for CATIA V5.

Product/Assembly management: add components, constraints (Fix, Coincidence,
Contact, Offset, Angle), move components, and manage the product tree.
"""

from __future__ import annotations

import json
import math
import os
from typing import Any

from catia_mcp.colours import hex_of, is_default, read_rgb
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    ComponentNotFound,
    PreconditionRejected,
    operation_result,
    success_result,
)


# `Position.GetComponents` fills 12 by-ref slots; pywin32 cannot call that
# directly (it fails with "方法 GetComponents 失败"), so it goes through
# SystemService.Evaluate, which is also how the other array reads work here.
POSITION_SCRIPT = (
    "Public Function position_components(p)\n"
    "    Dim a(11)\n"
    "    p.GetComponents a\n"
    "    position_components = a\n"
    "End Function\n"
)


def position_components(app: Any, position: Any) -> list[float]:
    """CATIA's 12 placement numbers: three basis vectors, then the origin."""
    raw = app.SystemService.Evaluate(POSITION_SCRIPT, 0, "position_components",
                                     [position])
    return [float(value) for value in raw]


# Every pose read is one Evaluate call, and one Evaluate call costs ~86 ms on
# B30 (measured 2026-10-28: 10 instances = 866 ms of components_doc_ms). For a
# 70-instance assembly that is the 5 036 ms an acceptance report measured as
# 90.5 % of the reply's whole overhead block - five seconds spent asking CATIA
# seventy times for twelve numbers. The same statements inside ONE script cost a
# fraction of that, exactly like the vertex sweep in 0.3.31.
#
# Layout: out[0 .. 12n-1] poses (12 per component), out[12n .. 13n-1] status
# (1 = read, 0 = CATIA refused for that component). A failed slot is left Empty
# and comes back as None, which the parser maps to 0.0 - the status byte is what
# decides, never the numbers.
POSES_SCRIPT = (
    "Public Function catia_mcp_poses(prods, count)\n"
    "    Dim i, j, out(), a(11)\n"
    "    ReDim out(13 * count - 1)\n"
    "    On Error Resume Next\n"
    "    For i = 1 To count\n"
    "        Err.Clear\n"
    "        prods.Item(i).Position.GetComponents a\n"
    "        out(12 * count + i - 1) = 0\n"
    "        If Err.Number = 0 Then\n"
    "            For j = 0 To 11\n"
    "                out(12 * (i - 1) + j) = a(j)\n"
    "            Next\n"
    "            out(12 * count + i - 1) = 1\n"
    "        End If\n"
    "    Next\n"
    "    catia_mcp_poses = out\n"
    "End Function\n"
)


def batch_positions(app: Any, products: Any,
                    count: int) -> list[list[float] | None] | None:
    """Every child's 12 placement numbers in ONE call; ``None`` per failure.

    Returns ``None`` when the script route is refused, so the caller keeps its
    per-component reader: a number a caller acts on must not depend on whether
    this build accepts CATScript.
    """
    if count <= 0:
        return []
    for attempt in (1, 2):
        try:
            raw = app.SystemService.Evaluate(POSES_SCRIPT, 0, "catia_mcp_poses",
                                             [products, int(count)])
            flat = [float(value) if value is not None else 0.0 for value in raw]
            break
        except Exception:  # noqa: BLE001 - the per-component route still works
            if attempt == 2:
                return None
            continue
    if len(flat) < 13 * count:
        return None
    poses: list[list[float] | None] = []
    for i in range(count):
        ok = flat[12 * count + i] >= 0.5
        poses.append(flat[12 * i:12 * i + 12] if ok else None)
    return poses


def assemblies_referencing(path: str, documents: Any) -> list[dict[str, Any]]:
    """Which OPEN assemblies hold instances of ``path``, and which instances.

    The 2026-11-21 report (P1-11) is the reason this exists: rebuilding a part
    with ``catia_new_part(overwrite=true)`` gives the file a new internal document
    id, and this build resolves an instance by that id - so every instance that
    pointed at the file keeps its pose and throws on ``PartNumber``. The caller
    only found out by listing components afterwards, eight times over.

    Read-only and best-effort by design: an assembly is listed only when at least
    one instance resolved to ``path`` (or when an instance could not be READ at
    all, which is the state this warning is trying to prevent - those are counted
    in ``unreadable`` rather than guessed at). Scope is the documents open in this
    session; a closed .CATProduct cannot be inspected without opening it.

    The document-type check is the AssemblyTools one, not a fourth copy of it: the
    three copies that already exist are three places that can disagree.
    """
    wanted = os.path.normcase(os.path.abspath(path))
    found: list[dict[str, Any]] = []
    try:
        count = int(documents.Count)
    except Exception:  # noqa: BLE001 - no documents, nothing to warn about
        return found
    for i in range(1, count + 1):
        try:
            doc = documents.Item(i)
        except Exception:  # noqa: BLE001
            continue
        if not AssemblyTools._is_product_document(doc):
            continue
        try:
            products = doc.Product.Products
            total = int(products.Count)
        except Exception:  # noqa: BLE001 - an unsaved product with no root
            continue
        instances: list[str] = []
        unreadable = 0
        for j in range(1, total + 1):
            try:
                component = products.Item(j)
            except Exception:  # noqa: BLE001
                continue
            try:
                full = str(component.ReferenceProduct.Parent.FullName or "")
            except Exception:  # noqa: BLE001 - a dead link is data here
                unreadable += 1
                continue
            if full and os.path.normcase(os.path.abspath(full)) == wanted:
                try:
                    instances.append(str(component.Name))
                except Exception:  # noqa: BLE001 - the count still matters
                    instances.append("?")
        if instances or unreadable:
            found.append({"document": str(doc.Name), "instances": instances,
                          "unreadable": unreadable})
    return found


class AssemblyTools:
    """Tools for assembly (Product) operations in CATIA V5."""

    #: Tools that must run with no CATIA session. `catia_relative_placement`
    #: with TWO LITERAL POSES is pure algebra — it advertises "no CATIA needed"
    #: and a spec table is exactly what a machine with no session has. But the
    #: component path (`basis` / `target`) reads placements from CATIA and does
    #: need one, so the tool connects for itself at that point instead of
    #: letting the server gate connect for everything (2026-12-12 report, P1:
    #: the literal path answered COM_ERROR/failure_stage=connect on a machine
    #: with no CATIA, while all 12 offline tests passed because they called the
    #: tool method directly and never crossed `_execute_tool`'s gate).
    NO_SESSION = frozenset({
        "catia_relative_placement",
        "catia_solve_alignment",
        "catia_assembly_audit",
    })

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_add_component",
                "description": (
                    "Add an existing CATPart or CATProduct file as a component in the "
                    "active assembly. The component is inserted at the origin. The "
                    "insert runs in a separate process attached to the same CATIA, "
                    "because this is the one call that can raise a file dialog on the "
                    "automation thread and freeze the whole server; if it does not "
                    "come back within CATIA_MCP_GUARD_TIMEOUT (60 s) it is killed, "
                    "the dialog is cancelled, and the reply says how many components "
                    "the assembly holds so you can tell whether it happened anyway."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Full path to the .CATPart or .CATProduct file to add",
                        },
                        "count": {
                            "type": "integer",
                            "minimum": 1,
                            "default": 1,
                            "description": (
                                "Insert this many instances of the same file, all at "
                                "the origin - then place them with one "
                                "catia_set_component_transform(placements=[...]) call. "
                                "Each instance is still its own guarded insert; a "
                                "failure part-way says how many landed."
                            ),
                        },
                    },
                    "required": ["file_path"],
                },
            },
            {
                "name": "catia_add_new_part",
                "description": (
                    "Create a new empty Part directly inside the active assembly. "
                    "Returns the name of the created component."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Name for the new part component",
                        },
                    },
                },
            },
            {
                "name": "catia_fix_constraint",
                "description": (
                    "UNAVAILABLE_ON_THIS_BUILD - do not plan around it, and do not expect the "
                    "call to reach CATIA: without force: true it refuses here with "
                    "UNSUPPORTED_CAPABILITY and modified: false. CATIA "
                    "V5-6R2020 on B30 refuses every constraint route this server "
                    "can reach, measured three times (2026-10-23, 2026-11-19 twice "
                    "more): AddMonoEltCst answers E_FAIL for all 14 constraint type "
                    "codes, on the root product's collection and on a child's, for "
                    "products created in place and products loaded from disk, with "
                    "the element given as the product, as its ReferenceProduct, as "
                    "the root, and as the Reference the visible selection returns "
                    "(Selection.Item(1).Reference - a route the earlier rounds had "
                    "not tried). In the same session and the same CATIA, "
                    "AddMonoEltCst(0, Reference) on a SKETCH works, so the method "
                    "and the marshalling are fine and the assembly collection is "
                    "what refuses. The assembly workbench IS active "
                    "(Application.GetWorkbenchId() = 'Assembly'), and StartWorkbench "
                    "is a no-op on this build: it returns None even for a name that "
                    "does not exist and does not change the id even when asked for "
                    "Part Design. The UI command route cannot answer this either, "
                    "because StartCommand does not validate its argument on this "
                    "build: 'Update', 'Fix', 'CATAssembly.CreateFix' and the "
                    "nonsense name 'ZzzNoSuchCommand' all return None and all open "
                    "a '未知命令' box (measured 2026-11-20, nonsense name as the "
                    "control), so the box says nothing about whether the command "
                    "exists. An earlier round read it as 'the command is not "
                    "registered' and pointed at the licence - that inference is "
                    "withdrawn, and what is left is: the assembly constraint "
                    "collection refuses, the sketch collection accepts, and this "
                    "surface cannot see which layer between them is responsible. "
                    "Build the assembly from a table of "
                    "(catia_set_component_transform) and read the reply's "
                    "`parameterised: false` as the honest description of what you "
                    "get. Re-tested 2026-12-03 with force: true: still E_FAIL, so "
                    "this is the fourth round. FOR A DELIVERABLE THAT SHOULD NOT "
                    "DRIFT: catia_freeze_assembly writes every instance's pose to "
                    "one JSON file and puts it back in one call - not a constraint, "
                    "and it does not stop a human from dragging an instance, but the "
                    "delivered pose is on disk and recoverable."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component_name": {
                            "type": "string",
                            "description": "Name of the component to fix",
                        },
                        "force": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Try the real CATIA call anyway. Without it this "
                                "tool refuses before CATIA is touched "
                                "(modified: false) and returns "
                                "UNSUPPORTED_CAPABILITY. Use it only after a "
                                "licence/CATIA configuration change, or to "
                                "capture what CATIA says for a bug report - the "
                                "2026-11-20 re-test showed that a bare "
                                "COM_ERROR from here reads like a bad "
                                "argument, which it is not."
                            ),
                        },
                    },
                    "required": ["component_name"],
                },
            },
            {
                "name": "catia_coincidence_constraint",
                "description": (
                    "UNAVAILABLE_ON_THIS_BUILD - same measured refusal as "
                    "catia_fix_constraint, and the same declaration-first refusal "
                    "(force: true to reach CATIA). AddBiEltCst answers E_FAIL: tested "
                    "with code 2 between two instance references on a disk-built "
                    "assembly, 2026-11-19). Use catia_set_component_transform with "
                    "absolute placements instead; there is no constraint to read "
                    "back because none can be created."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component1": {
                            "type": "string",
                            "description": "Name of first component",
                        },
                        "component2": {
                            "type": "string",
                            "description": "Name of second component",
                        },
                        # element1 / element2 used to be declared here and read
                        # nowhere: the implementation calls AddBiEltCst(0, comp1,
                        # comp2) and never touches an element, so a caller who
                        # passed one got a constraint between two whole components
                        # and a reply saying it worked. Removing them turns a
                        # silent no-op into the only honest answer - "this tool
                        # does not take that" (found while fixing the
                        # unknown-argument check, 2026-10-31).
                        #
                        # Coincidence takes components, not elements. Aligning two
                        # specific faces is catia_offset_constraint with an offset
                        # of 0, or catia_gsd_* for the geometry itself.
                        "force": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Try the real CATIA call anyway. Without it this "
                                "tool refuses before CATIA is touched "
                                "(modified: false) and returns "
                                "UNSUPPORTED_CAPABILITY. Use it only after a "
                                "licence/CATIA configuration change, or to "
                                "capture what CATIA says for a bug report - the "
                                "2026-11-20 re-test showed that a bare "
                                "COM_ERROR from here reads like a bad "
                                "argument, which it is not."
                            ),
                        },
                    },
                    "required": ["component1", "component2"],
                },
            },
            {
                "name": "catia_offset_constraint",
                "description": (
                    "UNAVAILABLE_ON_THIS_BUILD - same measured refusal as "
                    "catia_fix_constraint. An offset is a translation, so put the "
                    "component where the offset would have put it with "
                    "catia_set_component_transform; the difference is that nothing "
                    "keeps it there when the other component moves. Without force: "
                    "true this tool refuses here (modified: false) instead of "
                    "reaching CATIA - three rounds measured why."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component1": {
                            "type": "string",
                            "description": "Name of first component",
                        },
                        "component2": {
                            "type": "string",
                            "description": "Name of second component",
                        },
                        "offset": {
                            "type": "number",
                            "description": "Offset distance in mm",
                        },
                        "force": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Try the real CATIA call anyway. Without it this "
                                "tool refuses before CATIA is touched "
                                "(modified: false) and returns "
                                "UNSUPPORTED_CAPABILITY. Use it only after a "
                                "licence/CATIA configuration change, or to "
                                "capture what CATIA says for a bug report - the "
                                "2026-11-20 re-test showed that a bare "
                                "COM_ERROR from here reads like a bad "
                                "argument, which it is not."
                            ),
                        },
                    },
                    "required": ["component1", "component2", "offset"],
                },
            },
            {
                "name": "catia_angle_constraint",
                "description": (
                    "UNAVAILABLE_ON_THIS_BUILD - same measured refusal as "
                    "catia_fix_constraint. An angle is part of the placement "
                    "matrix: build it with rotation_rows (or transform_13) in "
                    "catia_set_component_transform. Without force: true this tool "
                    "refuses here (modified: false) instead of reaching CATIA."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component1": {
                            "type": "string",
                            "description": "Name of first component",
                        },
                        "component2": {
                            "type": "string",
                            "description": "Name of second component",
                        },
                        "angle": {
                            "type": "number",
                            "description": "Angle in degrees",
                        },
                        "force": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Try the real CATIA call anyway. Without it this "
                                "tool refuses before CATIA is touched "
                                "(modified: false) and returns "
                                "UNSUPPORTED_CAPABILITY. Use it only after a "
                                "licence/CATIA configuration change, or to "
                                "capture what CATIA says for a bug report - the "
                                "2026-11-20 re-test showed that a bare "
                                "COM_ERROR from here reads like a bad "
                                "argument, which it is not."
                            ),
                        },
                    },
                    "required": ["component1", "component2", "angle"],
                },
            },
            {
                "name": "catia_move_component",
                "description": (
                    "Move a component by translation and/or rotation. "
                    "Translation in mm, rotation in degrees."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component_name": {
                            "type": "string",
                            "description": "Name of the component to move",
                        },
                        "tx": {"type": "number", "description": "Translation X (mm)", "default": 0},
                        "ty": {"type": "number", "description": "Translation Y (mm)", "default": 0},
                        "tz": {"type": "number", "description": "Translation Z (mm)", "default": 0},
                        "rx": {"type": "number", "description": "Rotation around X (degrees)", "default": 0},
                        "ry": {"type": "number", "description": "Rotation around Y (degrees)", "default": 0},
                        "rz": {"type": "number", "description": "Rotation around Z (degrees)", "default": 0},
                    },
                    "required": ["component_name"],
                },
            },
            {
                "name": "catia_rename_component",
                "description": (
                    "Rename a component INSTANCE inside the active assembly. This is the "
                    "only way to get a readable tree on CATIA V5-6R2020: the part's own "
                    "Name is read-only there (Part.Name raises E_NOTIMPL), so every part "
                    "added from file arrives as Part1.1, Part2.1, ... regardless of the "
                    "file name. The instance name is writable."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component_name": {
                            "type": ["string", "object"],
                            "description": (
                                "Component name, its 1-based index as a string, or "
                                '{"part_number": "P02_motor", "occurrence": 3} - '
                                "the last form survives an insert that silently "
                                "failed, where the '.N' suffix no longer means what "
                                "it did."
                            ),
                        },
                        "new_name": {
                            "type": "string",
                            "description": "Instance name to set, e.g. 'P01_CylinderBlock'",
                        },
                    },
                    "required": ["component_name", "new_name"],
                },
            },
            {
                "name": "catia_list_components",
                "description": (
                    "List all components in the active assembly/product with their "
                    "names and positions. The 'rotation' it returns is the MATRIX "
                    "form (row-major A in P_asm = A*P_local + T), which is the "
                    "TRANSPOSE of what catia_set_component_transform reads when you "
                    "pass rotation_convention='basis'. Each entry says so in its own "
                    "'convention' field, so a first comparison does not look like a "
                    "wrong placement (reported 2026-10-25). ALWAYS an object, even "
                    "for a product with no component: 'components' is [] and 'count' "
                    "is 0 then, with a 'note' saying so. Pass 'part_number' to "
                    "see just the instances of one part - it filters before reading "
                    "any placement, so 'which instances exist' no longer costs one "
                    "pose read per component. 'names_only' skips the placements "
                    "entirely for the same question (reported 2026-10-26: a "
                    "two-component listing took 5 s on a 70-instance assembly). "
                    "'occurrence' is the ordinal of the instance AMONG INSTANCES OF "
                    "THE SAME PART (occurrence 2 of P02_motor), which is what "
                    "'{part_number, occurrence}' resolves against; 'index' is the "
                    "position in the assembly and is what a bare index resolves "
                    "against. The reply also states 'occurrence_scope'. "
                    "'include_color=true' adds each component's colour and whether it "
                    "matches this build's uncoloured default - one COM read per "
                    "instance, so it is off by default. A component whose part "
                    "cannot be resolved is marked 'broken' (its pose is still "
                    "readable); the reply then also carries 'broken_instances' and "
                    "'broken_by_part', and its note names the ONE call per part that "
                    "repairs them - catia_replace_component with a list. Rebuilding a "
                    "part file over one an assembly already references is what "
                    "usually breaks them."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "part_number": {
                            "type": "string",
                            "description": (
                                "Only list components whose PartNumber or "
                                "instance-name stem matches this (e.g. 'P02_motor')."
                            ),
                        },
                        "names_only": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Return index, name, part_number and occurrence only - "
                                "no position, no rotation, no broken-link check, and "
                                "no 'convention' (it describes a rotation that is not "
                                "in the reply). Use it to confirm that the instances "
                                "are all there; each placement costs about 70 ms."
                            ),
                        },
                        "include_color": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Add a 'color' field per component ('#RRGGBB') and "
                                "'color_matches_default' - measured by selecting each "
                                "component, so it is one COM call per instance and "
                                "off by default. Read after catia_set_color or "
                                "catia_colorize_assembly to see which instance did not "
                                "take. True means the instance shows CATIA's own "
                                "uncoloured appearance: a never-set instance reads "
                                "(255, 255, 255), and (210, 210, 255) is the same "
                                "appearance - a part explicitly painted that exact "
                                "value reads back identically, because "
                                "GetRealColor's first element is 0 in every state "
                                "(measured on B30 2026-11-08)."
                            ),
                        },
                        "include_reference": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Add 'reference_path' (the FullName of the file the "
                                "instance ACTUALLY references, read from "
                                "ReferenceProduct.Parent) and 'reference_error' when "
                                "it cannot be read (a dead link). This is the only "
                                "way to ask whether an assembly is self-contained: "
                                "compare each reference_path with the folder you "
                                "expect. catia_replace_component checks the same "
                                "fact itself, so use this to audit an assembly you "
                                "did not just build."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_replace_component",
                "description": (
                    "Point an existing instance at a DIFFERENT file and keep its "
                    "placement - the way to make an assembly self-contained after the "
                    "parts were copied to another folder, and the way to REPAIR the "
                    "instances a rebuilt part file leaves behind (they keep their "
                    "pose but throw on PartNumber/ReferenceProduct, and reopening the "
                    "assembly does not mend them).\n"
                    "PASS A LIST to repair every instance of one part in a SINGLE "
                    "call: component_name=['P01_Piston.1', 'P01_Piston.2', ...] with "
                    "one file_path. Every name is resolved BEFORE the first insert, "
                    "so a typo in the last entry changes nothing; the swaps then run "
                    "one after another, and the call STOPS at the first failure, "
                    "naming what was already replaced and what was not attempted (a "
                    "failed replace can leave both instances in the tree, so carrying "
                    "on would pile up unknown state).\n"
                    "This build has NO native replace: measured on B30 2026-11-08, "
                    "Product and ProductDocument expose no ReplaceComponent / Replace "
                    "/ Relink / Repath at all, while Products.Remove and "
                    "Products.AddComponent both work. So the tool does what is "
                    "available: insert the new file, copy the old instance's twelve "
                    "placement numbers onto it, READ THE POSE BACK, and only then "
                    "remove the old instance. A pose that does not match leaves BOTH "
                    "instances in place and says so - nothing is removed on a guess.\n"
                    "IT ALSO READS BACK THE REFERENCE: after the insert it compares "
                    "the new instance's ReferenceProduct.Parent.FullName with the "
                    "path you gave, and if they differ it removes the instance it "
                    "just added and answers REPLACE_REFERENCE_MISMATCH. That check "
                    "is not pedantry: this build identifies a document by an "
                    "internal id, so inserting a BYTE COPY of a file that is "
                    "already open silently hands back the loaded document - the "
                    "count grows, the pose matches, and the assembly is still "
                    "linked to the original (measured on B30 2026-11-08). Close the "
                    "duplicated document first if that is what you hit; "
                    "catia_list_components(include_reference=true) asks the same "
                    "question for an assembly you did not just build.\n"
                    "WHAT IS LOST: the constraints that referenced the old instance "
                    "(CATIA stores them on the component) and - unless "
                    "keep_name=true - the instance name, because the insert lands "
                    "under the next free suffix (P05.1 becomes P05.5). keep_name "
                    "renames it back AFTER the old instance is gone, which is the "
                    "only moment that name is free, and reads the result back. The "
                    "colour is carried over when the old instance had a non-default "
                    "one. The reply states what was removed, what the new pose "
                    "measured, and what the caller has to redo."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component_name": {
                            "type": ["string", "object", "array"],
                            "description": (
                                "The instance to replace: a name, a 1-based index, "
                                "{\"part_number\": ..., \"occurrence\": n}, or a LIST "
                                "of those to replace several instances of the same "
                                "part in one call. A list is resolved in full before "
                                "anything is inserted, so one bad name changes "
                                "nothing."
                            ),
                        },
                        "file_path": {
                            "type": "string",
                            "description": (
                                "Full path of the .CATPart or .CATProduct that should "
                                "take the instance's place."
                            ),
                        },
                        "keep_name": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Give the new instance the OLD instance's name, and "
                                "read it back. Without it every replace ends in "
                                "P05.5 where P05.1 was, so the tree stops matching "
                                "the call table the caller planned with, and one "
                                "catia_rename_component per instance is needed to "
                                "undo that (reported 2026-11-21, P1-12)."
                            ),
                        },
                        "file_path_map": {
                            "type": "object",
                            "additionalProperties": {"type": "string"},
                            "description": (
                                "REPAIR-EVERYTHING mode: map each broken part to its "
                                "rebuilt .CATPart path and send NO component_name / "
                                "file_path. Keys may be instance names "
                                "('P01_Base.1'), part stems ('P01_Base') or part "
                                "numbers; a stem key covers every broken instance of "
                                "that part. The tool finds every broken instance by "
                                "itself, matches each to a key (exact instance name "
                                "first, then stem), repairs the matched ones one "
                                "after another the same way a named replace does, "
                                "and reports unmatched instances by name. All paths "
                                "are checked to exist BEFORE the first change. "
                                "SCOPE: TOP-LEVEL instances only (product.Products, "
                                "the same range as catia_list_components) - it does "
                                "not descend into nested sub-assemblies. "
                                "(2026-12-22 report: rebuilding several parts left "
                                "one broken instance per part, and repairing them "
                                "took one call per part; 2026-12-23 report P3-3: "
                                "the range has to be stated, not assumed.)"
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_copy_component",
                "description": (
                    "Add more INSTANCES of a component already in the assembly - the "
                    "same reference, not another copy of the file. "
                    "catia_add_component inserts the file again (one isolated process "
                    "per call, and N peer components rather than N instances of one "
                    "reference, which matters for a BOM or a drawing); this repeats "
                    "an existing component in one call. Measured on B30 2026-10-25: "
                    "Products.AddComponent(component.ReferenceProduct) creates "
                    "'INST2.2' whose ReferenceProduct is the very same product, so it "
                    "is a true instance. Selection.Copy/Paste is NOT usable: Paste "
                    "fails with E_FAIL and raises CATIA's 'cannot insert this product "
                    "under the selected part' dialog. "
                    "Pass component_name as a name, a 1-based index string, or "
                    '{"part_number": "...", "occurrence": n}.'
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component_name": {
                            "type": ["string", "object"],
                            "description": (
                                "Instance to copy: 'P02_motor.1', '3', or "
                                '{"part_number": "P02_motor", "occurrence": 1}.'
                            ),
                        },
                        "count": {
                            "type": "integer",
                            "default": 1,
                            "minimum": 1,
                            "description": "How many extra instances to add",
                        },
                    },
                    "required": ["component_name"],
                },
            },
            {
                "name": "catia_list_constraints",
                "description": "List all assembly constraints in the active product.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_get_component_transform",
                "description": (
                    "Read a component's absolute placement as an explicit rotation + "
                    "translation, with the rotation matrix in BOTH conventions. Native "
                    "CATIA stores the nine rotation values as the three basis vectors "
                    "(columns of R, i.e. where local X/Y/Z point in the assembly); "
                    "specs usually quote R row-major. Returns det and orthogonality so a "
                    "transpose mistake is visible immediately."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "component_name": {
                            "type": ["string", "object"],
                            "description": (
                                "Component name, its 1-based index as a string, or "
                                '{"part_number": "P02_motor", "occurrence": 3} - '
                                "the last form survives an insert that silently "
                                "failed, where the '.N' suffix no longer means what "
                                "it did."
                            ),
                        },
                    },
                    "required": ["component_name"],
                },
            },
            {
                "name": "catia_relative_placement",
                "description": (
                    "Express one component's placement and points in another component's "
                    "LOCAL coordinates — the reading an insert/fit/seat check needs and "
                    "that no other tool returns. `basis` is the reference component, "
                    "`target` the one being checked; both are resolved like "
                    "catia_get_component_transform accepts. Returns the target's origin "
                    "in the reference frame, the relative rotation, and for every point "
                    "in `points` its coordinates in the reference frame, in the target "
                    "frame and in world. Also accepts literal poses via "
                    "`reference_pose`/`target_pose` — that path needs NO CATIA and "
                    "NO open document, so a spec table can be checked on a machine "
                    "with no session; naming components instead (`basis`/`target`) "
                    "does need one, and says `failure_stage: connect` if it cannot "
                    "open it. Each literal pose is {rotation_rows, translation, "
                    "translation_unit}; use `translation_unit: 'm'` for source tables "
                    "that write metres. The convention is always P_world = A·P_local + t "
                    "with A = rotation_rows (row-major, columns = local axes in world). "
                    "A transposed rotation is itself orthogonal, so it passes every "
                    "orthonormality check — the two readings are only told apart by "
                    "naming the convention here, never inferred from one matrix."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "basis": {
                            "type": ["string", "object"],
                            "description": (
                                "Reference component (its frame the answers are in), "
                                "as a name, 1-based index string or "
                                '{"part_number": ..., "occurrence": ...}. '
                                "Not needed if reference_pose is given."
                            ),
                        },
                        "target": {
                            "type": ["string", "object"],
                            "description": (
                                "Component being located. Not needed if target_pose "
                                "is given."
                            ),
                        },
                        "reference_pose": {
                            "type": "object",
                            "description": (
                                "Literal reference pose instead of reading CATIA: "
                                "{rotation_rows: 3x3, translation: [x,y,z], "
                                "translation_unit: 'mm'|'cm'|'m'}."
                            ),
                        },
                        "target_pose": {
                            "type": "object",
                            "description": "Literal target pose, same shape as reference_pose.",
                        },
                        "points": {
                            "type": "array",
                            "description": (
                                "Points to convert. Each {label, point:[x,y,z], "
                                "frame:'world'|'basis'|'target', unit:'mm'|'cm'|'m'}. "
                                "frame says which coordinate system the point is "
                                "written in; the reply gives it in all three."
                            ),
                            "items": {"type": "object"},
                        },
                        "position_unit": {
                            "type": "string",
                            "enum": ["mm", "cm", "m"],
                            "default": "mm",
                            "description": (
                                "Unit of CATIA's Position values for THIS session, "
                                "as in catia_get_inertia; applies to component poses "
                                "read from CATIA, not to literal poses."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_solve_alignment",
                "description": (
                    "Pure-math declarative geometric alignment pose solver — the "
                    "practical replacement for assembly constraints on builds where "
                    "AddMonoEltCst / AddBiEltCst return E_FAIL. Given a moving part's "
                    "local anchor (source_origin, source_axis) and a target anchor "
                    "(target_origin, target_axis), computes the exact rigid pose "
                    "(rotation_rows, basis_rows, position_components, translation) "
                    "for mode='mate' (anti-parallel normals), 'align' (parallel), or "
                    "'coaxial', with optional axial offset_mm, secondary-axis roll "
                    "lock, and spin_deg. Runs completely offline when neither "
                    "target_component nor apply_to_component is passed; pass "
                    "target_component to read the reference pose from CATIA, and "
                    "apply_to_component to write the solved pose directly via "
                    "catia_set_component_transform."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "source_origin": {
                            "type": "array", "items": {"type": "number"},
                            "minItems": 3, "maxItems": 3,
                            "description": "Anchor point [x, y, z] in the moving part's local frame (mm).",
                        },
                        "source_axis": {
                            "type": "array", "items": {"type": "number"},
                            "minItems": 3, "maxItems": 3,
                            "description": "Direction/normal [dx, dy, dz] in the moving part's local frame.",
                        },
                        "target_origin": {
                            "type": "array", "items": {"type": "number"},
                            "minItems": 3, "maxItems": 3,
                            "description": "Anchor point [x, y, z] in world or target_component local frame (mm).",
                        },
                        "target_axis": {
                            "type": "array", "items": {"type": "number"},
                            "minItems": 3, "maxItems": 3,
                            "description": "Direction/normal [dx, dy, dz] in world or target_component local frame.",
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["mate", "align", "coaxial"],
                            "default": "mate",
                            "description": "'mate' makes normals anti-parallel; 'align'/'coaxial' make axes parallel.",
                        },
                        "offset_mm": {
                            "type": "number", "default": 0.0,
                            "description": "Shift along +target_axis (world frame) in mm.",
                        },
                        "spin_deg": {
                            "type": "number", "default": 0.0,
                            "description": "Extra right-hand rotation around target_axis (degrees).",
                        },
                        "flip": {
                            "type": "boolean", "default": False,
                            "description": "Invert the primary axis direction relative to the mode default.",
                        },
                        "source_secondary": {
                            "type": "array", "items": {"type": "number"},
                            "minItems": 3, "maxItems": 3,
                            "description": "Optional secondary direction in moving part's local frame to lock roll.",
                        },
                        "target_secondary": {
                            "type": "array", "items": {"type": "number"},
                            "minItems": 3, "maxItems": 3,
                            "description": "Optional secondary direction in world/target frame to lock roll.",
                        },
                        "target_pose": {
                            "type": "object",
                            "description": "Optional literal pose {rotation_rows, translation, translation_unit} of the reference component.",
                        },
                        "target_component": {
                            "type": ["string", "object"],
                            "description": "Optional reference component name/index in the active assembly (reads target_pose from CATIA).",
                        },
                        "apply_to_component": {
                            "type": ["string", "object"],
                            "description": "Optional moving component name/index in the active assembly to apply the solved pose to immediately.",
                        },
                        "position_unit": {
                            "type": "string", "enum": ["mm", "cm", "m"], "default": "mm",
                            "description": "Unit of CATIA Position values when reading target_component.",
                        },
                    },
                    "required": ["source_origin", "source_axis", "target_origin", "target_axis"],
                },
            },
            {
                "name": "catia_set_component_transform",
                "description": (
                    "Set a component's absolute placement from a rotation matrix and a "
                    "translation. `rotation_rows` is 3x3; say with `rotation_convention` "
                    "which form it is: 'matrix' (default) reads it row-major as A in "
                    "P_asm = A·P_local + T, while 'basis' reads row i as 'where does local "
                    "axis i point in global' — CATIA's own form, the form reverse-engineered "
                    "spec tables list, and the form whose maths is P_asm = Rᵀ·P_local + T. "
                    "Pass either screenshot-verified form verbatim; picking the wrong one "
                    "yields a valid-looking placement that is the transpose of what you "
                    "asked for. `position_components` takes CATIA's raw 12 numbers instead. "
                    "`transform_13` takes the 13-number column-major form SolidWorks and "
                    "most spec tables emit (plus `translation_unit`), and converts it here. "
                    "Reads the placement back and reports deviation, det, orthogonality and "
                    "where each local axis actually ended up - including "
                    "`if_read_transposed.differs_by_deg`, the angle a transposed feed would "
                    "have introduced, so a convention error is visible in the reply instead "
                    "of in the model. Pass `placements` - a "
                    "list of {component_name, rotation_rows, translation, ...} - to "
                    "place many components in ONE call with one display refresh; "
                    "the reply reports each component's max deviation, so a batch "
                    "cannot hide a placement that did not take."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "placements": {
                            "type": "array",
                            "description": (
                                "Batch form: each entry takes the same keys as a "
                                "single call (component_name plus rotation_rows / "
                                "position_components / rotation_convention / "
                                "translation). The top-level `rotation_convention` "
                                "is inherited by every entry that does not set its "
                                "own, so a basis table only has to say so once. "
                                "When given, the top-level "
                                "component_name/rotation_rows/translation are "
                                "ignored - and named in `ignored_top_level_keys`."
                            ),
                            "items": {"type": "object"},
                        },
                        "component_name": {
                            "type": ["string", "object"],
                            "description": (
                                "Component name, its 1-based index as a string, or "
                                '{"part_number": "P02_motor", "occurrence": 3} - '
                                "the last form survives an insert that silently "
                                "failed, where the '.N' suffix no longer means what "
                                "it did."
                            ),
                        },
                        "rotation_rows": {
                            "type": "array",
                            "description": (
                                "3x3 rotation; see rotation_convention. With 'basis' each "
                                "row is where one local axis points in global."
                            ),
                            "items": {"type": "array", "items": {"type": "number"}},
                        },
                        "rotation_convention": {
                            "type": "string",
                            "enum": ["matrix", "basis"],
                            "description": (
                                "'matrix' (default): rotation_rows is row-major A in "
                                "P_asm = A·P_local + T. 'basis': row i = where local axis i "
                                "points in global, i.e. P_asm = Rᵀ·P_local + T. With "
                                "`placements` this value is the DEFAULT for every entry; "
                                "an entry may set its own to override it."
                            ),
                        },
                        "position_components": {
                            "type": "array",
                            "description": (
                                "12 numbers in CATIA's native order: "
                                "[i0,i1,i2, j0,j1,j2, k0,k1,k2, Tx,Ty,Tz]"
                            ),
                            "items": {"type": "number"},
                        },
                        "translation": {
                            "type": "array",
                            "description": "Translation (Tx, Ty, Tz) in mm; defaults to 0,0,0",
                            "items": {"type": "number"},
                        },
                        "transform_13": {
                            "type": "array",
                            "description": (
                                "13 numbers in the order SolidWorks and most spec "
                                "tables write them: [0..8] are the COLUMNS of the "
                                "rotation (values 0-2 = the image of local x, 3-5 "
                                "of local y, 6-8 of local z), [9..11] the "
                                "translation in `translation_unit`, [12] the scale, "
                                "which must be 1. This is the transpose of what "
                                "`rotation_rows` with rotation_convention='matrix' "
                                "expects, and the conversion is done here so a "
                                "13-tuple can be passed verbatim - the 2026-11-19 "
                                "report fed one to a row-major tool and got 17 "
                                "instances with correct positions and transposed "
                                "orientations, 20.3-180.0 deg out. Pass either "
                                "this or rotation_rows/position_components, not "
                                "both."
                            ),
                            "items": {"type": "number"},
                            "minItems": 13,
                            "maxItems": 13,
                        },
                        "translation_unit": {
                            "type": "string",
                            "enum": ["mm", "cm", "m"],
                            "default": "mm",
                            "description": (
                                "Unit of transform_13's translation only (the "
                                "rotation is dimensionless). SolidWorks writes "
                                "metres, so 'm' multiplies by 1000."
                            ),
                        },
                        "verify": {
                            "type": "boolean",
                            "description": "Read the placement back and report the deviation",
                            "default": True,
                        },
                        "tolerance": {
                            "type": "number",
                            "default": 0.001,
                            "exclusiveMinimum": 0,
                            "description": (
                                "How close the read-back has to be, in mm, for "
                                "`verified.matches_request` to be true. Default "
                                "0.001 mm (1 micron), NOT bit-for-bit: a caller "
                                "who feeds unit vectors rounded to 4 decimals - a "
                                "spec table, a spreadsheet, this server's own "
                                "`basis_rows` - gets 1e-5…1e-4 mm of deviation "
                                "from the rounding alone, and 13 of 25 correct "
                                "placements answered `matches_request: false` "
                                "because the test was `< 1e-6` (reported "
                                "2026-11-06, P2-4). Raise it to tolerate a sloppier "
                                "input table. It cannot be 0: `verified.max_deviation` "
                                "and `verified.tolerance` are both published, so "
                                "the number is never a guess."
                            ),
                        },
                    },
                    # Either a single placement or the batch form - never neither.
                    "anyOf": [
                        {"required": ["component_name"]},
                        {"required": ["placements"]},
                    ],
                },
            },
            {
                "name": "catia_freeze_assembly",
                "description": (
                    "Write every instance's pose to a JSON file (mode='capture'), or "
                    "put the assembly back from one (mode='restore'). This is what "
                    "'freeze the assembly' can mean on this build: a Fix constraint "
                    "is NOT available - re-measured 2026-12-03 with force=true, "
                    "AddMonoEltCst answers E_FAIL for all 14 type codes, the fourth "
                    "round to do so - so nothing in the CATProduct is marked fixed. "
                    "What the file gives you is the exact pose of every instance, "
                    "captured in ONE call and restorable in ONE call through the same "
                    "verified batch path catia_set_component_transform uses (each "
                    "instance reports its read-back deviation). A human can still drag "
                    "an instance in CATIA; the point is that the delivered pose is "
                    "recoverable, and that the file is the spec table you can diff. "
                    "The capture is also the input a re-publish needs after any edit "
                    "that moves something by accident."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "Where the pose table is written (capture) "
                                           "or read (restore). JSON, UTF-8.",
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["capture", "restore"],
                            "default": "capture",
                            "description": (
                                "capture: read every instance's 12 position numbers "
                                "and write them out. restore: apply that file back "
                                "with catia_set_component_transform's batch path, "
                                "verifying each instance."
                            ),
                        },
                        "verify": {
                            "type": "boolean",
                            "default": True,
                            "description": "restore only: read every placement back "
                                           "and report its deviation.",
                        },
                        "tolerance": {
                            "type": "number",
                            "default": 0.001,
                            "exclusiveMinimum": 0,
                            "description": "restore only: the read-back tolerance in "
                                           "mm, the same meaning as on "
                                           "catia_set_component_transform.",
                        },
                    },
                    "required": ["file_path"],
                },
            },
            {
                "name": "catia_assembly_audit",
                "description": (
                    "Read-only assembly quality audit: grouped BOM, total volume/area/mass, "
                    "weighted centre of gravity, and pairwise AABB envelope clearance/overlap "
                    "checks. Runs offline when literal `components` records are supplied "
                    "(no CATIA session required), or reads the active .CATProduct live."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "components": {
                            "type": "array",
                            "description": (
                                "Optional literal component records for offline pure-math audit "
                                "(each with name, part_number, volume_mm3, area_mm2, mass_kg, "
                                "center_of_gravity_mm, bbox={min, max}). Omit to audit the "
                                "active CATProduct live."
                            ),
                            "items": {"type": "object"},
                        },
                        "clearance_threshold_mm": {
                            "type": "number",
                            "default": 1.0,
                            "minimum": 0,
                            "description": "Minimum gap in mm below which a pair is flagged 'near'.",
                        },
                        "touch_tol_mm": {
                            "type": "number",
                            "default": 0.05,
                            "minimum": 0,
                            "description": "Tolerance in mm separating touching from overlap/gap.",
                        },
                        "include_clearance": {
                            "type": "boolean",
                            "default": True,
                            "description": "Compute pairwise AABB clearance/overlap checks.",
                        },
                        "bbox_method": {
                            "type": "string",
                            "enum": ["auto", "vertices", "mesh"],
                            "default": "auto",
                            "description": "Bounding-box method used when auditing live CATIA.",
                        },
                        "max_pairs": {
                            "type": "integer",
                            "default": 500,
                            "minimum": 1,
                            "description": "Upper bound on checked component pairs.",
                        },
                    },
                    "required": [],
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_add_component":
                return self._add_components(arguments["file_path"],
                                            int(arguments.get("count", 1) or 1))
            case "catia_add_new_part":
                return self._add_new_part(arguments.get("name"))
            case "catia_fix_constraint":
                self._refuse_constraint("Fix", arguments)
                return self._fix_constraint(arguments["component_name"])
            case "catia_coincidence_constraint":
                self._refuse_constraint("Coincidence", arguments)
                return self._coincidence_constraint(arguments)
            case "catia_offset_constraint":
                self._refuse_constraint("Offset", arguments)
                return self._offset_constraint(arguments)
            case "catia_angle_constraint":
                self._refuse_constraint("Angle", arguments)
                return self._angle_constraint(arguments)
            case "catia_move_component":
                return self._move_component(arguments)
            case "catia_rename_component":
                return self._rename_component(arguments)
            case "catia_list_components":
                return self._list_components(arguments.get("part_number"),
                                             bool(arguments.get("names_only", False)),
                                             bool(arguments.get("include_color", False)),
                                             bool(arguments.get("include_reference",
                                                                False)))
            case "catia_copy_component":
                return self._copy_component(arguments)
            case "catia_replace_component":
                return self._replace_component(arguments)
            case "catia_list_constraints":
                return self._list_constraints()
            case "catia_get_component_transform":
                return self._get_component_transform(arguments["component_name"])
            case "catia_relative_placement":
                return self._relative_placement(arguments)
            case "catia_solve_alignment":
                return self._solve_alignment(arguments)
            case "catia_set_component_transform":
                return self._set_component_transform(arguments)
            case "catia_freeze_assembly":
                return self._freeze_assembly(arguments)
            case "catia_assembly_audit":
                return self._assembly_audit(arguments)
            case _:
                raise ArgumentRejected(f"Unknown assembly tool: {tool_name}")

    def _add_component(self, file_path: str) -> str:
        """Insert a part file, in a process that a dialog cannot take hostage.

        Measured by the reporter on V5-6R2020 B32 (2026-10-24): this API rejects
        FORWARD-slash paths (``AddComponentsFromFiles`` answers E_FAIL and then
        puts up a modal "打开" dialog), and a modal dialog blocks the COM worker
        for as long as nobody answers it - their call sat there for 2 h 14 min,
        and the old code would have claimed success anyway. So: normalise the
        path to backslashes for this call only (every other tool is fine with
        forward slashes), silence file alerts, and check that a component
        actually appeared before saying so.

        The count check catches the quiet version of the failure. It cannot catch
        the loud one - a dialog that is up keeps the worker blocked, so no check
        ever runs. That is why the call itself happens in a separate process
        (:mod:`catia_mcp.guard`): CATIA is an out-of-process server, a second
        client can attach to the same instance, and a client that does not come
        back can be killed. The dialog is then answered by the recovery sweep,
        and the reply says the call was abandoned instead of the session dying.
        """
        import os

        from catia_mcp import dialogs, guard

        product = self._require_active_product()
        products = product.Products
        # Only this call gets the Windows form; open_document / save_document /
        # export are field-verified with forward slashes and stay untouched.
        native_path = os.path.normpath(file_path)
        activated = getattr(self, "_activated_for_insert", None)
        lead = (f" (activated '{activated}' first: it was the only assembly open "
                "and a Part document was active)") if activated else ""
        before = 0
        try:
            before = products.Count
        except Exception:  # noqa: BLE001 - the comparison is best-effort
            pass

        if guard.enabled():
            try:
                active_name = str(self.conn.active_document.Name)
            except Exception:  # noqa: BLE001
                active_name = None
            outcome = guard.run("add_components",
                                {"path": native_path,
                                 "active_document": active_name},
                                seconds=guard.timeout())
            if outcome.timed_out:
                # The child was killed, so CATIA is ours again; the dialog it
                # raised is not. Cancel it, then look at what actually happened.
                clicks = guard.cleanup()
                after = before
                try:
                    after = products.Count
                except Exception:  # noqa: BLE001
                    pass
                added = after - before
                raise CodedError(
                    f"catia_add_component was abandoned after "
                    f"{outcome.data.get('seconds', guard.timeout()):.0f} s: CATIA put up "
                    "a modal dialog and never returned, so the call was run in a "
                    "separate process and that process was killed. The dialog has "
                    f"been cancelled ({clicks} button(s) pressed). The assembly now "
                    f"holds {after} component(s) - {added} more than before, so the "
                    f"insert {'DID happen' if added > 0 else 'did not happen'}; "
                    "verify with catia_list_components before retrying. Path used: "
                    f"'{native_path}'. If it was a file prompt, the file may not be "
                    "a saved .CATPart, or another application holds it open."
                , code="CALL_ABANDONED", stage="execute")
            if not outcome.unavailable:
                if not outcome.ok:
                    raise CodedError(
                        f"CATIA did not add the component ({outcome.code}): "
                        f"{outcome.message}. Path used: '{native_path}'."
                        + self._insert_blocked_hint(native_path)
                    , code="COMPONENT_NOT_ADDED", stage="execute")
                after = int(outcome.data.get("after") or before)
                added = outcome.data.get("added") or []
                self.conn.refresh_display()
                return (f"Component added from: {native_path} "
                        f"({after - before} instance(s), assembly now holds {after})"
                        + (f" - {', '.join(added)}" if added else "")
                        + lead
                        + ". The insert ran in an isolated process, so a CATIA "
                          "dialog could not block the session.")
            # The child could not start or could not attach (different desktop,
            # COM not registered for a second client...). Falling back keeps the
            # tool working; it only loses the protection, so say so once the
            # in-process call has run.

        alerts = None
        try:
            alerts = self.conn.app.DisplayFileAlerts
            self.conn.app.DisplayFileAlerts = False
        except Exception:  # noqa: BLE001 - not every build exposes it
            alerts = None
        try:
            with dialogs.watch():
                products.AddComponentsFromFiles([native_path], "All")
        finally:
            if alerts is not None:
                try:
                    self.conn.app.DisplayFileAlerts = alerts
                except Exception:  # noqa: BLE001
                    pass
        after = products.Count
        self.conn.refresh_display()
        if after <= before:
            # CATIA was called and the count did not move: that is an execution
            # result, not a refusal of the argument - `stage` says so, and
            # `modified` is a measured FALSE (the collection is the same size).
            raise CodedError(
                f"CATIA accepted the call but no component appeared (count stayed "
                f"{before}). Path used: '{native_path}'. On this build "
                "AddComponentsFromFiles rejects forward-slash paths and then opens a "
                "modal dialog that blocks the automation thread; if the file is not "
                "a saved .CATPart, save it first - or build it in place with "
                "catia_add_new_part.",
                code="COMPONENT_NOT_ADDED",
                stage="execute",
                modified=False,
                next_actions=[
                    "Pass a Windows path with backslashes to a saved .CATPart, or "
                    "build the part in place with catia_add_new_part - the "
                    "assembly's component count did not change",
                ],
            )
        note = ""
        if guard.enabled():
            note = (" (ran in-process: the isolated worker could not attach to "
                    "CATIA, so a dialog would have blocked this call)")
        return (f"Component added from: {native_path} "
                f"({after - before} instance(s), assembly now holds {after}).{note}{lead}")

    def _add_components(self, file_path: str, count: int = 1) -> str:
        """Insert the same part ``count`` times.

        Each insert still runs as its own guarded call - the isolated process is
        what keeps a CATIA dialog from blocking the session, and batching inside
        one process would put every instance behind a single dialog. What the
        batch saves is the round trip, and what it must not do is report success
        for a run where instance 7 failed: the reply states how many of the
        requested instances actually landed.
        """
        if count < 1:
            raise ArgumentRejected(f"count must be at least 1; got {count}.")
        if count == 1:
            message = self._add_component(file_path)
            inst_name: str | None = None
            try:
                product = self._require_active_product()
                inst_name = str(product.Products.Item(product.Products.Count).Name)
            except Exception:  # noqa: BLE001 - name readback is best-effort
                inst_name = None
            return success_result(
                "catia_add_component",
                message,
                data={
                    "inserted": 1,
                    "requested": 1,
                    "component": inst_name,
                    "instances": [inst_name] if inst_name else [],
                },
            )
        import os

        done = 0
        last = ""
        product = self._require_active_product()
        # The names of the instances this call created, in order. The reply used
        # to name only the LAST one, so a caller that had asked for six had to
        # call catia_list_components to work out the {part_number, occurrence}
        # pairs it could already have been told (reported 2026-11-06, P3-8).
        instances: list[str] = []
        for index in range(1, count + 1):
            try:
                last = self._add_component(file_path)
            except Exception as error:  # noqa: BLE001 - reported with the count
                raise CodedError(
                    f"Inserted {done} of {count} instance(s) of "
                    f"'{os.path.basename(file_path)}', then instance {index} "
                    f"failed: {error}. The {done} that landed are untouched - "
                    "check catia_list_components before retrying, and note that "
                    "a retry of the full count would double the ones that already "
                    "succeeded.",
                    code="COMPONENT_NOT_ADDED",
                    stage="execute",
                    modified=True,
                    next_actions=[
                        f"Add the remaining {count - done} one at a time (count=1) "
                        "after reading catia_list_components - the ones already "
                        "inserted stay",
                    ],
                ) from error
            done += 1
            try:
                instances.append(str(product.Products.Item(product.Products.Count).Name))
            except Exception:  # noqa: BLE001 - the name is a convenience
                pass
        try:
            total = int(product.Products.Count)
        except Exception:  # noqa: BLE001
            total = None
        holds = f"; the assembly now holds {total} component(s)" if total is not None else ""
        # INDEX, not just the name (2026-12-04 report, P2-1): a caller that places
        # instances by {part_number, occurrence} had to count them itself, and a
        # batch that silently landed 5 of 6 would shift every later pose by one.
        listed = (f" Instances (index: name): "
                  + ", ".join(f"{i}: {name}"
                              for i, name in enumerate(instances, start=1))
                  + "." if instances else "")
        message = (f"{done} instance(s) of '{os.path.basename(file_path)}' inserted"
                   f"{holds}.{listed} Each insert ran in its own isolated process, so a "
                   "CATIA dialog could not block the session. Last: " + last)
        return success_result("catia_add_component", message,
                              data={"inserted": done, "requested": count,
                                    "instances": instances})

    def _insert_blocked_hint(self, path: str) -> str:
        """Extra sentence when the refused file is already open in this session.

        Two measurements, and they disagree, so the wording has to carry both.
        On B30 (2026-10-24) inserting a part whose document was open but never
        activated worked, and the same insert failed with
        'AddComponentsFromFiles 失败' right after that document had been
        activated (catia_activate_document, or the temporary activation a tensor
        measurement does). On B32 the reporter could not reproduce it. An open
        document is therefore a *candidate* cause worth naming - not a fact, and
        not something to state as one (corrected 2026-10-25 by the reporter).
        """
        target = os.path.normcase(os.path.abspath(path))
        for i in range(1, self.conn.documents.Count + 1):
            doc = self.conn.documents.Item(i)
            try:
                full = os.path.normcase(os.path.abspath(str(doc.FullName)))
            except Exception:  # noqa: BLE001 - unsaved document
                continue
            if full == target:
                return (
                    f" Note: '{doc.Name}' is already open in this session, which is "
                    "the first thing to rule out - on V5-6R2020 B30 an insert of a "
                    "file whose document had been activated failed this way, while "
                    "the same insert worked before the activation (not reproduced "
                    "on B32, so treat it as a suspect, not a diagnosis). Save it if "
                    "needed, close it (catia_close_document), then insert again - "
                    "the components already in the assembly are untouched."
                )
        return ""

    def _add_new_part(self, name: str | None = None) -> str:
        """Create an empty part component, and say whether the name took.

        ``Name`` is the instance name and is frequently refused on a fresh
        component; ``PartNumber`` is the writable one (same split as
        catia_new_product). Before 0.3.12 this reported CATIA's name and stayed
        silent about the requested one, so a caller that passed 'EMPTY1' and read
        'Part' back had no way to tell whether the argument had been ignored
        (reported 2026-10-24).
        """
        # Not get_active_product(): on a Part document that returns the stub
        # Product every PartDocument carries, and AddNewProduct on the stub
        # fails. Same trap as catia_add_component (reported 2026-10-25).
        product = self._require_active_product()
        products = product.Products
        new_product = products.AddNewProduct("Part")
        note = ""
        if name:
            for attribute in ("Name", "PartNumber"):
                try:
                    setattr(new_product, attribute, name)
                    applied = str(getattr(new_product, attribute))
                except Exception as exc:  # noqa: BLE001 - try the next attribute
                    note = f" ({attribute} not settable: {str(exc).splitlines()[0][:60]})"
                    continue
                if applied == name:
                    note = f" ({attribute} set to '{name}')"
                    break
                note = (f" (requested '{name}' was not applied by CATIA; it kept "
                        f"'{applied}' - rename it with catia_rename_component)")
        self.conn.refresh_display()
        msg = (f"New Part component created in assembly: '{new_product.Name}'"
               f"{note}.")
        return success_result(
            "catia_add_new_part",
            msg,
            data={"component": str(new_product.Name)},
            modified=True,
        )

    @staticmethod
    def _is_product_document(doc: Any) -> bool:
        """Whether ``doc`` is an assembly, decided by its type - not by ``.Product``.

        ``PartDocument`` answers ``.Product`` too (a stub created for the
        document's single component), so probing for the property proves
        nothing: ``get_active_product()`` happily returns that stub while a Part
        is active, and the insert then fails on it with '_AddComponentsFromFiles
        失败'. Measured on B30 2026-10-25 (reported 2026-10-25).
        """
        try:
            kind = str(doc.Type)
        except Exception:  # noqa: BLE001 - fall back to the file name
            kind = ""
        if kind:
            # "Product" on B30, "ProductDocument" through other bindings: both
            # contain PRODUCT, and no other document type does.
            return "PRODUCT" in kind.upper()
        try:
            return str(doc.FullName).upper().endswith(".CATPRODUCT")
        except Exception:  # noqa: BLE001 - unsaved and untyped: assume no
            return False

    def _require_active_product(self) -> Any:
        """The active Product, or a message that names the actual state.

        ``AddComponentsFromFiles`` is a method of ``Products``, so it needs a
        Product document to be active. Measuring a part by name leaves the PART
        active (``document=`` restores what was active before, which is often the
        part), so the very next insert failed with a bare
        'AddComponentsFromFiles 失败' plus a diagnostic about Part Design
        factories - neither of which is true (reported 2026-10-24). If exactly one
        product is open, activate it and say so.

        The type check is what makes the fallback reachable at all: before
        0.3.15 it asked ``get_active_product()`` first, which succeeds on a Part
        document, so "activate the only open assembly for you" never ran and the
        caller got the Part Design diagnostic instead (reported 2026-10-25).
        """
        try:
            active_doc = self.conn.active_document
        except Exception:  # noqa: BLE001 - no document at all
            active_doc = None
        self._activated_for_insert = None
        if active_doc is not None and self._is_product_document(active_doc):
            return self.conn.product_of(active_doc)

        try:
            active = str(active_doc.Name)
        except Exception:  # noqa: BLE001
            active = "<none>"
        open_products = []
        for i in range(1, self.conn.documents.Count + 1):
            doc = self.conn.documents.Item(i)
            if self._is_product_document(doc):
                open_products.append(str(doc.Name))
        if len(open_products) == 1:
            for i in range(1, self.conn.documents.Count + 1):
                doc = self.conn.documents.Item(i)
                if str(doc.Name) == open_products[0]:
                    doc.Activate()
                    # Only one assembly is open, so activating it is unambiguous -
                    # but it changes what the caller has in front of them, so the
                    # reply has to say it happened.
                    self._activated_for_insert = open_products[0]
                    return self.conn.product_of(doc)
        raise PreconditionRejected(
            f"catia_add_component needs the ASSEMBLY to be the active document, and "
            f"'{active}' is active. A component can only be inserted into a Product. "
            + (f"Open assemblies: {', '.join(open_products)} - activate one with "
               "catia_activate_document." if open_products
               else "No Product document is open - create one with catia_new_product.")
        )

    def _rename_component(self, args: dict[str, Any]) -> dict[str, Any]:
        """Rename a component instance and report whether CATIA kept it."""
        product = self.conn.get_active_product()
        component = self._resolve_component(product, str(args["component_name"]))
        before = str(component.Name)
        wanted = str(args["new_name"])
        component.Name = wanted
        after = str(component.Name)
        self.conn.refresh_display()
        if after != wanted:
            return success_result(
                "catia_rename_component",
                f"Rename not applied: CATIA kept '{after}' instead of '{wanted}' "
                f"(component was '{before}').",
                data={"before": before, "requested": wanted,
                      "after": after, "applied": False},
                modified=False,
                code="RENAME_NOT_APPLIED",
            )
        return success_result(
            "catia_rename_component",
            f"Component '{before}' renamed to '{after}'.",
            data={"before": before, "requested": wanted,
                  "after": after, "applied": True},
            modified=True,
        )

    _CONSTRAINT_EXPLAIN = (
        "CATIA refused the constraint. Measured on V5-6R2020 B30, three rounds "
        "(2026-10-23, and twice on 2026-11-19 after the second report asked for "
        "the routes the first one suggested), constraints cannot be created "
        "through this automation surface at all:\n"
        "  · AddMonoEltCst returns E_FAIL for EVERY constraint type code 0-13, on "
        "the root product's 'CATIAConstraints' collection and on a child "
        "product's, in an assembly whose part was created in place and in one "
        "built from saved .CATPart files, with the element given as the product, "
        "as its ReferenceProduct, as the root product, and as the Reference the "
        "visible selection returns (Selection.Item(1).Reference - this route "
        "works and had not been tried before);\n"
        "  · the same call WITH THE SAME CODE 0 AND A REFERENCE SUCCEEDS ON A "
        "SKETCH in the same session ('固定的.1' created), so the method, the "
        "argument type and the marshalling are not the problem - the assembly "
        "collection is;\n"
        "  · the workbench is not the problem either: Application.GetWorkbenchId() "
        "answers 'Assembly' with this document active, and StartWorkbench is a "
        "no-op on this build (it returns None for a name that does not exist and "
        "does not change the id even when asked for 'Part Design'), so the older "
        "wording that read its 'OK' as meaningless was right about the return "
        "value and wrong about the reason;\n"
        "  · AddBiEltCst fails the same way (code 2, coincidence, between two "
        "instance references);\n"
        "  · the UI command cannot settle it either: Application.StartCommand "
        "does NOT validate its argument on this build - 'Update', 'Fix', "
        "'CATAssembly.CreateFix' and the nonsense name 'ZzzNoSuchCommand' all "
        "return None and all open a '未知命令' box (measured 2026-11-20, nonsense "
        "name as the control), so the box proves nothing about the command set. "
        "An earlier round read it as 'the commands are not registered' and "
        "pointed at the licence; THAT IS WITHDRAWN - nothing measured here "
        "separates a licence problem from a configuration one, so this reply "
        "does not name a culprit either;\n"
        "  · Product.GenerateConstraints does not exist on the type.\n"
        "What to do instead: place components with absolute transforms. "
        "catia_set_component_transform writes the position directly, which is "
        "how a 24-instance quadcopter assembly was placed with a 5e-7 mm "
        "residual and the 2026-11-19 report's 17 instances at 4.45e-10 mm. The "
        "tree then shows the root as not fixed and nothing moves because of it: "
        "that is not a parameterised assembly, and no tool on this surface can "
        "make it one. Build it from a spec table of transforms instead."
    )

    def _constraint_failed(self, kind: str, exc: Exception) -> RuntimeError:
        return RuntimeError(f"{kind}: {self._CONSTRAINT_EXPLAIN} Original error: {exc}")

    #: Tools that create assembly constraints, by the name a caller reads.
    CONSTRAINT_TOOLS = ("catia_fix_constraint", "catia_coincidence_constraint",
                        "catia_offset_constraint", "catia_angle_constraint")

    def _refuse_constraint(self, kind: str, args: dict[str, Any]) -> None:
        """Refuse BEFORE reaching CATIA unless the caller says ``force: true``.

        The 2026-11-20 re-test of 0.3.152 made the point sharply: the tool
        DESCRIPTIONS said "unavailable", and the tools still went to CATIA and
        came back with a bare ``COM_ERROR`` / ``方法 AddMonoEltCst 失败`` - which
        reads like a bad argument or a broken model, not like a machine that
        cannot do it. A caller who did not read the description learns nothing
        from the tenth call that the first one could have told it.

        So the refusal is now a DECISION this server makes, with
        ``modified: false`` (nothing was touched, because CATIA was never asked)
        and the way to re-test written down: ``force: true`` runs the old path
        and reports what CATIA says, which is what to use after a licence or
        configuration change. Three independent measurements are behind it; the
        probe tool re-checks the machine instead of trusting them.
        """
        if args.get("force"):
            return
        raise CodedError(
            f"{kind} constraint: NOT AVAILABLE ON THIS BUILD - refused here, "
            "before CATIA was called, so nothing was changed. Three measurement "
            "rounds on V5-6R2020 B30 (2026-10-23, 2026-11-19 twice, and the "
            "2026-11-20 re-test of 0.3.152) all answer E_FAIL for every route: "
            "all 14 constraint type codes, the root product's collection and a "
            "child's, parts created in place and parts loaded from disk, and the "
            "element given as the component, its ReferenceProduct, the root, or "
            "the Reference from Selection.Item(1).Reference. The same call on a "
            "SKETCH works in the same session and the assembly workbench IS active "
            "(GetWorkbenchId() = 'Assembly'), so the method and the marshalling "
            "are fine and the assembly constraint collection is what refuses. "
            "The UI command cannot narrow it further: StartCommand does not "
            "validate its argument on this build ('Fix', 'CATAssembly.CreateFix' "
            "and a nonsense name all open the same '未知命令' box, measured "
            "2026-11-20), so WHICH LAYER REFUSES IS NOT ESTABLISHED: nothing "
            "here can name a licence or a configuration as the cause. WHAT TO "
            "DO: place "
            "components with catia_set_component_transform from a table of "
            "transforms - that is absolute placement, NOT a parameterised "
            "assembly, and no tool here can make it one. To re-test the machine "
            "after a licence/config change, call "
            "catia_probe_assembly_constraints, or pass force: true to this tool.",
            code="UNSUPPORTED_CAPABILITY", stage="validate", modified=False,
            next_actions=[
                "Use catia_set_component_transform (transform_13 or "
                "rotation_rows + translation) to place the component where the "
                "constraint would have put it - nothing was changed here",
                "Call catia_probe_assembly_constraints once to confirm this "
                "machine's verdict, and paste its 'conclusion' into a bug report",
                "If the licence or the CATIA configuration changed, pass "
                "force: true to let this tool try the real call again",
            ])

    def _fix_constraint(self, component_name: str) -> str:
        """Fix (reference) one component so the assembly is not floating.

        AddMonoEltCst(0, product) fails with E_FAIL on V5-6R2020 B30 unless the
        component is in the selection first - the same "CATIA needs the object
        selected" rule that bites every constraint API. Field case: placing a
        24-instance quadcopter, every transform applied correctly, then the Fix
        constraint refused with '方法 AddMonoEltCst 失败' and took the whole
        script down with it.
        """
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        component = product.Products.Item(component_name)
        selector = self.conn.hso
        try:
            selector.Clear()
            selector.Add(component)
            cst = constraints.AddMonoEltCst(0, component)  # catCstTypeReference
        except Exception as exc:  # noqa: BLE001 - explained below
            raise self._constraint_failed(
                f"Fix constraint on '{component_name}'", exc) from exc
        finally:
            try:
                selector.Clear()
            except Exception:
                pass
        cst.Name = f"Fix.{component_name}"

        self.conn.refresh_display()
        return success_result(
            "catia_fix_constraint",
            f"Fix constraint applied to '{component_name}'",
            data={"component": str(component_name)},
            modified=True,
        )

    def _coincidence_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        comp1 = product.Products.Item(args["component1"])
        comp2 = product.Products.Item(args["component2"])

        try:
            cst = constraints.AddBiEltCst(0, comp1, comp2)  # Coincidence
        except Exception as exc:  # noqa: BLE001 - explained by _constraint_failed
            raise self._constraint_failed("Coincidence constraint", exc) from exc
        self.conn.refresh_display()
        msg = (
            f"Coincidence constraint created between "
            f"'{args['component1']}' and '{args['component2']}'"
        )
        return success_result(
            "catia_coincidence_constraint",
            msg,
            data={"component1": str(args["component1"]), "component2": str(args["component2"])},
            modified=True,
        )

    def _offset_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        comp1 = product.Products.Item(args["component1"])
        comp2 = product.Products.Item(args["component2"])

        try:
            cst = constraints.AddBiEltCst(1, comp1, comp2)  # Offset
            cst.Dimension.Value = args["offset"]
        except Exception as exc:  # noqa: BLE001 - explained by _constraint_failed
            raise self._constraint_failed("Offset constraint", exc) from exc

        self.conn.refresh_display()
        msg = (
            f"Offset constraint: {args['offset']} mm between "
            f"'{args['component1']}' and '{args['component2']}'"
        )
        return success_result(
            "catia_offset_constraint",
            msg,
            data={"component1": str(args["component1"]), "component2": str(args["component2"]), "offset": args["offset"]},
            modified=True,
        )

    def _angle_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        comp1 = product.Products.Item(args["component1"])
        comp2 = product.Products.Item(args["component2"])

        try:
            cst = constraints.AddBiEltCst(2, comp1, comp2)  # Angle
            cst.Dimension.Value = args["angle"]
        except Exception as exc:  # noqa: BLE001 - explained by _constraint_failed
            raise self._constraint_failed("Angle constraint", exc) from exc

        self.conn.refresh_display()
        msg = (
            f"Angle constraint: {args['angle']}° between "
            f"'{args['component1']}' and '{args['component2']}'"
        )
        return success_result(
            "catia_angle_constraint",
            msg,
            data={"component1": str(args["component1"]), "component2": str(args["component2"]), "angle": args["angle"]},
            modified=True,
        )

    # ---- placement matrices -------------------------------------------------
    # Position.GetComponents fills a CATSafeArrayVariant *out* parameter. That
    # does not marshal through late-bound IDispatch: the Python list passed in
    # comes back untouched, i.e. twelve zeros. Upstream then wrote those zeros
    # straight back with SetComponents — which erases the component's rotation —
    # and reported every component at (0, 0, 0). Same root cause as the GetCOG
    # bug fixed in 0.2.2, same fix: fill the array inside CATIA.
    _POSITION_SCRIPT = POSITION_SCRIPT

    def _position_components(self, position: Any) -> list[float]:
        return position_components(self.conn.app, position)

    @staticmethod
    def _resolve_component(product: Any, name: Any) -> Any:
        """Accept a name, a 1-based index (as a string), or part+occurrence.

        ``{"part_number": "P02_motor", "occurrence": 3}`` exists because an
        instance name carries a CATIA-assigned suffix: after one silent insert
        failure ``P02_motor.3`` is no longer the third motor anyone meant, and an
        assembly-wide index has to be counted by hand (reported 2026-10-25).
        """
        products = product.Products
        if isinstance(name, dict):
            wanted = str(name.get("part_number") or name.get("name") or "").strip()
            occurrence = int(name.get("occurrence", 1))
            if not wanted:
                raise ArgumentRejected(
                    "The component object needs 'part_number' (and optionally "
                    "'occurrence', 1-based)."
                )
            matches = []
            for i in range(1, products.Count + 1):
                component = products.Item(i)
                stem = str(component.Name).rsplit(".", 1)[0]
                try:
                    part_number = str(component.PartNumber)
                except Exception:  # noqa: BLE001 - broken link, still match on name
                    part_number = ""
                if wanted in (stem, part_number):
                    matches.append(component)
            if not matches:
                available = [products.Item(i).Name
                             for i in range(1, products.Count + 1)]
                raise ArgumentRejected(
                    f"No component whose part is '{wanted}'. Available: {available}"
                )
            if not 1 <= occurrence <= len(matches):
                names = [str(c.Name) for c in matches]
                raise ArgumentOutOfRange(
                    f"'{wanted}' has {len(matches)} instance(s) in this assembly "
                    f"({', '.join(names)}), so occurrence {occurrence} does not "
                    "exist. Occurrence is 1-based, in tree order."
                )
            return matches[occurrence - 1]
        name = str(name)
        if name.isdigit():
            index = int(name)
            if 1 <= index <= products.Count:
                return products.Item(index)
        for i in range(1, products.Count + 1):
            component = products.Item(i)
            if component.Name == name:
                return component
        available = [products.Item(i).Name for i in range(1, products.Count + 1)]
        raise ComponentNotFound(
            f"No component '{name}'. Available: {available}")

    @staticmethod
    def _rotation_components(rows: list[list[float]],
                             convention: str = "matrix") -> list[float]:
        """Flatten `rotation_rows` into CATIA's nine placement numbers.

        CATIA keeps the placement as the three basis vectors: the first three
        numbers are where local X points in global, then Y, then Z. Those vectors
        are the *columns* of A in ``P_asm = A · P_local + T``.

        Two ways of writing the same 3x3 are in circulation, so the caller says
        which one it means:

        ``convention="matrix"`` (default, unchanged since 0.3.0)
            ``rows`` is A read row-major, i.e. the maths form
            ``P_asm = A · P_local + T``.
        ``convention="basis"``
            ``rows[i]`` is where local axis i points in global — the form CATIA
            prints, and the form a spec table gives when it says
            ``P_asm = Rᵀ · P_local + T`` with R's rows being those axes. The nine
            numbers then go in verbatim and ``get → set`` round-trips.
        """
        if convention == "basis":
            return [float(value) for row in rows for value in row]
        return [float(rows[r][c]) for c in range(3) for r in range(3)]

    @staticmethod
    def _matrix_report(components9: list[float]) -> dict[str, Any]:
        """Describe nine placement values in both conventions."""
        i_vec, j_vec, k_vec = components9[0:3], components9[3:6], components9[6:9]
        # rows = A (P_asm = A · P_local + T), whose columns are the three axes.
        rows = [[components9[0], components9[3], components9[6]],
                [components9[1], components9[4], components9[7]],
                [components9[2], components9[5], components9[8]]]
        det = (
            rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1])
            - rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0])
            + rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0])
        )
        ortho = max(
            abs(sum(rows[a][b] * rows[c][b] for b in range(3)) - (1.0 if a == c else 0.0))
            for a in range(3)
            for c in range(3)
        )
        transposed = AssemblyTools._transposed_reading_deg(components9)
        return {
            "basis_columns": {
                "local_x_maps_to": [round(v, 9) for v in i_vec],
                "local_y_maps_to": [round(v, 9) for v in j_vec],
                "local_z_maps_to": [round(v, 9) for v in k_vec],
            },
            "basis_rows": [[round(v, 9) for v in row] for row in (i_vec, j_vec, k_vec)],
            "rotation_rows": [[round(v, 9) for v in row] for row in rows],
            "matrix_a": [[round(v, 9) for v in row] for row in rows],
            "checks": {
                "det": round(det, 9),
                "right_handed": abs(det - 1.0) < 1e-6,
                "orthogonality_error": round(ortho, 12),
                "orthogonal": ortho < 1e-6,
            },
            # The 2026-11-19 report's P1: a transposed feed is invisible in the
            # reply, because every number in it is then self-consistent. It is
            # visible HERE - the angle between this placement and its transpose -
            # so a caller can check a 13-tuple before trusting a whole table. 0
            # deg means the placement is symmetric (180 deg rotations, mirrors)
            # and the convention cannot be verified from this instance at all.
            "if_read_transposed": {
                "differs_by_deg": round(transposed, 6),
                "verdict": (
                    "the two readings coincide for this instance, so it cannot "
                    "tell you which convention was used - check one that is not "
                    "symmetric"
                    if transposed < 1e-6 else
                    "a transposed feed would have put this instance this many "
                    "degrees away from the placement reported here"),
            },
        }

    # ── the 13-number convention other CAD systems write ─────────────────────
    # SolidWorks and most spec tables hand out THIRTEEN numbers: nine rotation
    # entries in COLUMN order, then a translation, then a scale. Feeding that to
    # a tool whose default is row-major produces a placement that is exactly the
    # transpose of what was meant - positions right, orientations wrong, and
    # nothing in the reply looks odd. Measured cost of getting it wrong once: 17
    # instances placed and re-placed, rotation off by 20.3-180.0 deg (2026-11-19
    # report, P1 and its appendix G). So the conversion lives here, once, and the
    # reply names which reading was used.
    _TRANSLATION_UNITS = {"mm": 1.0, "m": 1000.0, "cm": 10.0}

    def _from_transform_13(self, values: Any,
                           unit: str = "mm") -> tuple[list[float], list[float]]:
        """``(CATIA's nine placement numbers, translation_mm)`` from a 13-tuple.

        ``values[0:9]`` are the COLUMNS of the rotation, i.e. the images of the
        local x, y and z axes, in that order; ``values[9:12]`` is the translation
        in ``unit``; ``values[12]`` is the scale and must be 1.

        Those nine numbers go in VERBATIM: CATIA's own order is the same one -
        "where does local X point, then Y, then Z" - so a column-major 13-tuple
        needs a unit conversion and a scale check, not a transpose. Measured on
        B30 2026-11-19 (acceptance v0486, cell A): transposing here put the
        instance 180 deg out on a 90 deg turn, and the only reason it was noticed
        is that the reply reports where local X actually ended up.
        """
        if not isinstance(values, (list, tuple)) or len(values) != 13:
            raise ArgumentRejected(
                "transform_13 must hold exactly thirteen numbers: nine rotation "
                "entries in COLUMN order, three translation, one scale"
            )
        try:
            numbers = [float(v) for v in values]
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"transform_13 must hold numbers, got {values!r}"
            ) from None
        if unit not in self._TRANSLATION_UNITS:
            raise ArgumentRejected(
                f"translation_unit must be one of "
                f"{', '.join(sorted(self._TRANSLATION_UNITS))} - got {unit!r}"
            )
        scale = numbers[12]
        if abs(scale - 1.0) > 1e-9:
            raise ArgumentRejected(
                f"transform_13 carries scale {scale:g}; this tool places a rigid "
                "body, so the scale must be 1 (scale the geometry in the part, not "
                "the instance)"
            )
        factor = self._TRANSLATION_UNITS[unit]
        translation = [round(v * factor, 9) for v in numbers[9:12]]
        return [round(v, 12) for v in numbers[0:9]], translation

    @staticmethod
    def _transposed_reading_deg(components9: list[float]) -> float:
        """How far apart the two readings of these nine numbers are, in degrees.

        The difference between A and Aᵀ is the rotation A·A (A and Aᵀ are both
        rotations, and A⁻¹·Aᵀ = Aᵀ·Aᵀ = (A·A)ᵀ), so its trace gives the angle: a
        90 deg turn about Z comes out 180 deg, the identity 0 deg, and a 180 deg
        turn about Z 0 deg - because that one IS its own transpose, which is the
        case the reply has to call out rather than report as agreement.
        """
        a = [[components9[0], components9[3], components9[6]],
             [components9[1], components9[4], components9[7]],
             [components9[2], components9[5], components9[8]]]
        product = [[sum(a[i][k] * a[k][j] for k in range(3)) for j in range(3)]
                   for i in range(3)]
        trace = product[0][0] + product[1][1] + product[2][2]
        cosine = max(-1.0, min(1.0, (trace - 1.0) / 2.0))
        return math.degrees(math.acos(cosine))

    def _get_component_transform(self, name: str) -> str:
        product = self.conn.get_active_product()
        component = self._resolve_component(product, name)
        values = self._position_components(component.Position)
        report = {
            "component": component.Name,
            "position_components": [round(v, 9) for v in values],
            "translation": [round(v, 6) for v in values[9:12]],
            **self._matrix_report(values[:9]),
            "note": (
                "position_components is CATIA's native order: the three basis vectors — "
                "where local X, then Y, then Z point in global — followed by the origin. "
                "`basis_rows` repeats them as a 3x3 and is what a spec table lists when it "
                "writes P_asm = Rᵀ·P_local + T; pass that back with "
                "rotation_convention='basis'. `rotation_rows` is the maths matrix A of "
                "P_asm = A·P_local + T (the default convention), i.e. basis_rowsᵀ."
            ),
        }
        t = report["translation"]
        return success_result(
            "catia_get_component_transform",
            f"Transform for '{report['component']}': translation=[{t[0]}, {t[1]}, {t[2]}] mm.",
            data=report,
            modified=False,
        )

    def _pose_from_args(self, pose_arg: Any, name_arg: Any,
                        position_unit: str) -> tuple[dict[str, Any], str]:
        """Build a relative-module pose from a literal pose or a CATIA component."""
        from catia_mcp import relative as rel

        if pose_arg is not None:
            if not isinstance(pose_arg, dict):
                raise ArgumentRejected(
                    "reference_pose/target_pose must be an object with "
                    "rotation_rows and translation")
            checked = rel.validate_pose(pose_arg)
            return {
                "rotation_rows": checked["rotation_rows"],
                "translation": checked["translation"],
                "translation_unit": "mm",
            }, "literal pose"

        if name_arg is None:
            raise ArgumentRejected(
                "give both components (basis + target), or both literal poses "
                "(reference_pose + target_pose)")
        # NO_SESSION spares the literal-pose path from the server's gate; a
        # component name has to be read from CATIA, so connect here, now that
        # there is something to read. Nothing below this line runs on the
        # literal path, which is what keeps that path exportable to a machine
        # with no CATIA at all.
        #
        # The server's gate is skipped for this tool, so a failure HERE is the
        # tool's own first contact with CATIA — declare stage="connect", or the
        # envelope says `execute` and a caller reads "CATIA ran and the result
        # was not what was asked" about a session that never opened (the same
        # mis-reporting the server's own gate avoids by setting the stage before
        # the call).
        try:
            self.conn.ensure_connected()
        except Exception as error:  # noqa: BLE001 - re-staged, not swallowed
            raise CodedError(
                f"catia_relative_placement needs a CATIA session to read the "
                f"placement of '{name_arg}': {error}. Pass literal poses "
                f"(reference_pose / target_pose) to work with no session at all.",
                stage="connect",
                modified=False,
            ) from error
        product = self.conn.get_active_product()
        component = self._resolve_component(product, name_arg)
        values = self._position_components(component.Position)
        # CATIA's nine values are the three basis vectors: columns of the maths
        # matrix A in P_world = A·P_local + t. `values[0:3]` is where local X
        # points, so basis rows are Aᵀ; A is their transpose.
        basis_rows = [values[0:3], values[3:6], values[6:9]]
        rows = [[basis_rows[c][r] for c in range(3)] for r in range(3)]
        checked = rel.validate_pose({
            "rotation_rows": rows,
            "translation": values[9:12],
            "translation_unit": position_unit,
        })
        return {
            "rotation_rows": checked["rotation_rows"],
            "translation": checked["translation"],
            "translation_unit": "mm",
        }, component.Name

    def _relative_placement(self, args: dict[str, Any]) -> dict[str, Any]:
        """Points and placements of one component in another's local frame."""
        from catia_mcp import relative as rel

        position_unit = str(args.get("position_unit", "mm") or "mm")
        reference, ref_name = self._pose_from_args(
            args.get("reference_pose"), args.get("basis"), position_unit)
        target, tgt_name = self._pose_from_args(
            args.get("target_pose"), args.get("target"), position_unit)

        rel_pose = rel.relative_pose(reference, target)
        report: dict[str, Any] = {
            "basis": ref_name,
            "target": tgt_name,
            "convention": (
                "P_world = rotation_rows · P_local + translation, in mm; "
                "rotation_rows columns are where local X/Y/Z point in world"),
            "relative": {
                "origin_of_target_in_basis_mm": [
                    round(v, 6) for v in rel_pose["origin_of_target_in_reference_mm"]],
                "rotation_rows": [
                    [round(v, 9) for v in row] for row in rel_pose["rotation_rows"]],
            },
            "pose_checks": {
                "basis": {
                    "orthogonality_error": rel.validate_pose(reference)["orthogonality_error"],
                    "determinant": rel.validate_pose(reference)["determinant"]},
                "target": {
                    "orthogonality_error": rel.validate_pose(target)["orthogonality_error"],
                    "determinant": rel.validate_pose(target)["determinant"]},
            },
        }

        points = args.get("points")
        if points:
            converted = []
            for item in points:
                if not isinstance(item, dict) or "point" not in item:
                    raise ArgumentRejected(
                        "each point needs {point: [x,y,z], frame: ..., label: ...}")
                coords = item["point"]
                if not isinstance(coords, (list, tuple)) or len(coords) != 3:
                    raise ArgumentRejected("point must hold exactly three numbers")
                frame = str(item.get("frame", "world") or "world")
                if frame not in ("world", "basis", "target"):
                    raise ArgumentRejected(
                        f"point frame must be 'world', 'basis' or 'target', got {frame!r}")
                unit = str(item.get("unit", "mm") or "mm")
                factor = rel.unit_factor(unit)
                in_world = [float(c) * factor for c in coords]
                if frame == "basis":
                    in_world = rel.world_point(reference, in_world)
                elif frame == "target":
                    in_world = rel.world_point(target, in_world)
                converted.append({
                    "label": str(item.get("label", "")),
                    "given_in": frame,
                    "world_mm": [round(v, 6) for v in in_world],
                    "in_basis_mm": [round(v, 6) for v in rel.local_point(reference, in_world)],
                    "in_target_mm": [round(v, 6) for v in rel.local_point(target, in_world)],
                })
            report["points"] = converted

        report["note"] = (
            "in_basis_mm is the point in the reference's local coordinates — "
            "compare it directly with a spec table drawn in that part's frame. "
            "Use axis/centre readings from catia_get_inertia or a literal point; "
            "a transposed basis would still pass the orthonormality checks, so "
            "the convention is stated, never inferred."
        )
        # ONE SHAPE, SUCCESS OR FAILURE. A bare json string reaches the client
        # as text with structuredContent=None and no `ok`, while every refusal
        # arrives as {ok:false, code, message, data} — the same defect 0.3.178
        # fixed for catia_face_loops (2026-12-05 report, P2), which this tool
        # then repeated (2026-12-12 report, P2). The numbers go under `data`
        # exactly where a refusal puts them.
        origin = report["relative"]["origin_of_target_in_basis_mm"]
        return {
            "ok": True,
            "code": "OK",
            "tool": "catia_relative_placement",
            "message": (
                f"{tgt_name} in the frame of {ref_name}: origin at "
                f"({origin[0]:.4f}, {origin[1]:.4f}, {origin[2]:.4f}) mm; "
                + (f"{len(report['points'])} point(s) converted"
                   if points else "no points converted")),
            "modified": False,
            "data": report,
        }

    def _solve_alignment(self, args: dict[str, Any]) -> dict[str, Any]:
        """Solve a rigid alignment pose, optionally against/onto live components."""
        from catia_mcp.alignment import solve_alignment

        position_unit = str(args.get("position_unit", "mm") or "mm")
        target_pose = args.get("target_pose")
        target_component = args.get("target_component")
        apply_to = args.get("apply_to_component")
        ref_label = "world"

        if target_component is not None:
            self.conn.ensure_connected()
            target_pose, ref_label = self._pose_from_args(
                None, target_component, position_unit)
            ref_label = str(ref_label)
        elif target_pose is not None:
            ref_label = "target_pose"

        solved = solve_alignment(
            source_origin=args["source_origin"],
            source_axis=args["source_axis"],
            target_origin=args["target_origin"],
            target_axis=args["target_axis"],
            mode=str(args.get("mode", "mate") or "mate"),
            offset_mm=float(args.get("offset_mm", 0.0)),
            spin_deg=float(args.get("spin_deg", 0.0)),
            flip=bool(args.get("flip", False)),
            source_secondary=args.get("source_secondary"),
            target_secondary=args.get("target_secondary"),
            target_pose=target_pose,
        )
        solved["reference_frame"] = ref_label

        applied = False
        apply_reply = None
        if apply_to is not None:
            self.conn.ensure_connected()
            apply_payload = {
                "component_name": apply_to,
                "rotation_rows": solved["rotation_rows"],
                "rotation_convention": "matrix",
                "translation": solved["translation"],
            }
            apply_reply = self._set_component_transform(apply_payload)
            solved["applied_to"] = str(apply_to)
            solved["apply_reply"] = apply_reply
            applied = True

        t = solved["translation"]
        msg = (
            f"Solved {solved['mode']} alignment against {ref_label} "
            f"(offset={solved['offset_mm']} mm, spin={solved['spin_deg']} deg): "
            f"translation=[{t[0]:.6f}, {t[1]:.6f}, {t[2]:.6f}] mm, "
            f"axis_err={solved['axis_alignment_error_deg']:.3e} deg, "
            f"origin_err={solved['origin_residual_mm']:.3e} mm, "
            f"det={solved['determinant']:.6f}"
            + (f". Applied to '{apply_to}'." if applied else ".")
        )
        return success_result(
            "catia_solve_alignment",
            msg,
            data=solved,
            modified=applied,
        )

    #: How far a read-back placement may sit from the request, in mm, before it
    #: counts as "CATIA stored something else". 1 micron: below anything a
    #: placement table means, above the 1e-5…1e-4 mm that rounding a unit vector
    #: to 4 decimals produces (measured on the 2026-11-06 report's 25 instances).
    _PLACEMENT_TOLERANCE = 0.001

    def _placement_tolerance(self, value: Any) -> float:
        """Validate the tolerance, so a typo cannot silence verification."""
        if value is None:
            return self._PLACEMENT_TOLERANCE
        try:
            tolerance = float(value)
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"tolerance must be a number of millimetres, got {value!r}"
            ) from None
        if not tolerance > 0:
            raise ArgumentRejected(
                "tolerance must be greater than 0 mm - use a small one (0.001) "
                "rather than zero: 'exactly equal' is not a property a COM "
                "read-back can promise, and a zero tolerance would report every "
                "placement as failed"
            )
        return tolerance

    def _sibling_distances(self, product: Any,
                           component: Any) -> dict[str, Any] | None:
        """How far the OTHER instances sit from the assembly origin, in mm.

        ``None`` when there is nothing to compare with (a one-instance
        assembly), when CATIA will not answer, or when every sibling failed to
        read: a scale check that guesses is worse than no scale check.
        """
        try:
            products = product.Products
            count = int(products.Count)
            if count <= 1:
                return None
            poses = batch_positions(self.conn.app, products, count)
            distances = []
            for index in range(1, count + 1):
                item = products.Item(index)
                if str(getattr(item, "Name", "")) == str(getattr(component, "Name", "")):
                    continue
                pose = (poses[index - 1] if poses and index - 1 < len(poses)
                        else None)
                if pose is None:
                    try:
                        pose = self._position_components(item.Position)
                    except Exception:            # noqa: BLE001 - skip that one
                        continue
                distances.append(math.sqrt(sum(float(v) ** 2
                                               for v in pose[9:12])))
            if not distances:
                return None
            distances.sort()
            middle = len(distances) // 2
            median = (distances[middle] if len(distances) % 2
                      else 0.5 * (distances[middle - 1] + distances[middle]))
            return {"count": len(distances), "median_mm": median}
        except Exception:                        # noqa: BLE001 - the pose matters
            return None

    def _set_component_transform(self, args: dict[str, Any]) -> str:
        # Read and check the convention BEFORE the batch branch. It used to be
        # read inside the rotation_rows branch only, so `placements=[...]` plus
        # a top-level `rotation_convention` returned early and dropped it: every
        # entry fell back to 'matrix', the nine numbers went in transposed, and
        # the reply still said "convention=matrix" - true, and useless, because
        # the caller had asked for 'basis'. A spec-table assembly then placed 32
        # of 80 instances wrong with no error (reported 2026-10-29, §1), and the
        # 48 mirrored instances hid it because their rotation is symmetric.
        convention = args.get("rotation_convention")
        if convention is not None and convention not in ("matrix", "basis"):
            raise ArgumentRejected(
                "rotation_convention must be 'matrix' (P_asm = A·P_local + T, the "
                "default) or 'basis' (row i = where local axis i points in global)"
            )
        # Only the transform_13 branch sets this; None means "not a 13-tuple".
        transform_spread: float | None = None
        placements = args.get("placements")
        tolerance = self._placement_tolerance(args.get("tolerance"))
        if placements:
            return self._apply_placements(placements,
                                          verify=args.get("verify", True),
                                          convention=convention,
                                          top_level=args,
                                          tolerance=tolerance)
        product = self.conn.get_active_product()
        component = self._resolve_component(product, args["component_name"])

        rows = args.get("rotation_rows")
        components = args.get("position_components")
        # THE 12 RAW NUMBERS INCLUDE THE TRANSLATION, so a missing 'translation'
        # must not zero it. Until 0.3.173 this read `args.get("translation") or
        # [0,0,0]` and then ALWAYS wrote it over values[9:12]: a caller who passed
        # CATIA's own twelve numbers - what this tool's own replies publish, and
        # what catia_freeze_assembly writes - placed every instance at the ORIGIN,
        # and the read-back agreed with the request because both had been zeroed
        # (measured on B30 2026-12-03 while accepting the pose table: an instance
        # restored from its own capture came back at x=0 instead of x=40, with
        # worst_max_deviation 0.0 - a green light on a moved part).
        given = args.get("translation")
        translation = [float(v) for v in (given or [0.0, 0.0, 0.0])]
        if len(translation) != 3:
            raise ArgumentRejected("translation must hold exactly three numbers")
        # THE DECLARED UNIT MUST BE HONOURED ON EVERY PATH (2026-12-11 report,
        # P0-3). It was applied inside `_from_transform_13` and nowhere else, so
        # the same numbers through rotation_rows/translation landed 1000x closer
        # than the caller meant when the unit was 'm', and the reply said
        # "matches_request: true" because it compared CATIA's read-back with the
        # numbers it had just written. CATIA's Position is in MILLIMETRES -
        # measured 2026-12-12: writing 20 moved a 20 mm cube's world box to
        # x 20..40, not 20 000 - so every route converts into mm here, once.
        unit = str(args.get("translation_unit") or "mm").lower()
        if unit not in self._TRANSLATION_UNITS:
            raise ArgumentRejected(
                f"translation_unit must be one of "
                f"{', '.join(sorted(self._TRANSLATION_UNITS))} - got {unit!r}")
        factor = self._TRANSLATION_UNITS[unit]
        translation = [round(value * factor, 9) for value in translation]

        if components is not None:
            values = [float(v) for v in components]
            if len(values) != 12:
                raise ArgumentRejected("position_components must hold exactly twelve numbers")
            if given is not None:
                values[9:12] = translation
            else:
                # CATIA's own twelve numbers are already in mm.
                translation = [float(v) for v in values[9:12]]
            source = "position_components"
        elif args.get("transform_13") is not None:
            rotation, trans13 = self._from_transform_13(
                args["transform_13"],
                str(args.get("translation_unit") or "mm").lower())
            values = rotation + trans13
            translation = trans13
            source = (
                "transform_13 (column-major: values 0-2 / 3-5 / 6-8 are the "
                "columns of R, i.e. CATIA's own order - where local x, y and z "
                "point; 9-11 the translation in "
                f"{args.get('translation_unit') or 'mm'}; 12 the scale)")
            # A 13-tuple written ROW-major is a transpose of what this entry
            # point expects, and the result is self-consistent: positions
            # right, orientations wrong. The TXT nail-clipper table is written
            # row-major (R's columns are the local axes), so a reader feeding
            # it verbatim lands here (2026-12-12 report, §4). Measure the gap
            # now; the report below carries it BEFORE the caller trusts the
            # pose, not only in `verified.if_read_transposed` afterwards.
            transform_spread = self._transposed_reading_deg(
                [float(v) for v in args["transform_13"]][:9])
        elif rows is not None:
            if len(rows) != 3 or any(len(row) != 3 for row in rows):
                raise ArgumentRejected("rotation_rows must be a 3x3 array")
            convention = convention or "matrix"
            values = self._rotation_components(rows, convention) + translation
            source = (
                "rotation_rows, convention=basis (row i = where local axis i points "
                "in global)"
                if convention == "basis"
                else "rotation_rows, convention=matrix (row-major A with "
                     "P_asm = A·P_local + T)"
            )
        elif translation != [0.0, 0.0, 0.0]:
            # Translation-only move: keep the existing orientation.
            current = self._position_components(component.Position)
            values = current[:9] + translation
            source = "translation only (orientation preserved)"
        else:
            raise ArgumentRejected(
                "Provide rotation_rows, position_components, or a non-zero translation"
            )

        component.Position.SetComponents(values)
        if args.get("refresh", True):
            self.conn.refresh_display()

        report: dict[str, Any] = {
            "component": component.Name,
            "source": source,
            # 0.3.190: the assembly this tool delivers is placed, not
            # constrained. AddMonoEltCst answers E_FAIL on every route this
            # server can reach (four measurement rounds, the last 2026-12-03),
            # so a dragged instance does not carry its neighbours. Stated here,
            # in every write reply, because the 2026-12-12 report had to
            # discover it from a separate refusal and read the delivered
            # assembly as parametric until then.
            "parameterised": False,
            "parameterised_because": (
                "assembly constraints are unavailable on this build: the write "
                "is an absolute placement, and moving this instance will not "
                "move the parts mated to it"
            ),
            # the machine-readable predicate the 2026-12-17 report (issue 1)
            # asked for: false on this build, by the same measurement as
            # catia_diagnose.capabilities.assembly_constraints
            "constraints_available": False,
            "requested": {
                "position_components": [round(v, 9) for v in values],
                "translation": [round(v, 6) for v in translation],
                # In MILLIMETRES, whatever unit came in - the number CATIA
                # actually holds, so a 1000x is visible in the reply instead of
                # only in the viewport (2026-12-11 report, P0-3).
                "translation_mm": [round(v, 6) for v in translation],
                "translation_unit_used": unit,
                "translation_unit_factor": factor,
            },
        }
        if transform_spread is not None and transform_spread > 1e-6:
            report["transpose_risk"] = {
                "differs_by_deg": round(transform_spread, 6),
                "verdict": (
                    "reading these nine numbers as ROW-major instead of "
                    "column-major would put the orientation this many degrees "
                    "away. If the table you copied from writes R's rows as "
                    "(local-x image | local-y image | local-z image), it is "
                    "row-major and must be transposed before it reaches this "
                    "tool - the positions will look right and the orientations "
                    "will not."),
            }
        # A pose that is 1000x out is self-consistent, so `matches_request` cannot
        # see it: the report's step 2 wrote mm numbers under translation_unit='m'
        # and got `matches_request: true` on an instance parked 147 m away. The
        # read-back proves the WRITE; only a comparison with the rest of the
        # assembly can question the SCALE.
        others = None if args.get("_batch") else self._sibling_distances(
            product, component)
        if others is not None:
            mine = max(abs(v) for v in translation)
            median = others["median_mm"]
            report["scale_check"] = {
                "this_mm": round(mine, 6),
                "median_other_mm": round(median, 6),
                "others": others["count"],
            }
            far_alone = median <= 1.0 and mine > 1000.0
            far_ratio = median > 0.0 and mine > 1000.0 and mine > 100.0 * median
            if far_ratio or far_alone:
                report["scale_check"]["verdict"] = "SCALE_SUSPECT"
                report["scale_check"]["why"] = (
                    f"this instance sits {mine:.1f} mm from the assembly origin "
                    + (f"while the median of the other {others['count']} sits "
                       f"{median:.1f} mm from it - {mine / max(median, 1e-9):.0f}x "
                       "further"
                       if median > 0.0 else
                       f"while all {others['count']} other instance(s) sit at the "
                       "origin")
                    + ". A placement this far out is usually a unit mix-up - mm "
                    "numbers declared as 'm', or metres declared as 'mm' - and "
                    "`matches_request` cannot see it, because it only checks what "
                    "was written. Compare requested.translation_mm with the "
                    "numbers you meant before trusting this pose.")
            else:
                report["scale_check"]["verdict"] = "plausible"
        if args.get("verify", True):
            actual = self._position_components(component.Position)
            deviation = max(abs(a - b) for a, b in zip(actual, values))
            report["verified"] = {
                "position_components": [round(v, 9) for v in actual],
                "max_deviation": round(deviation, 12),
                # 0.3.73: a tolerance, not bit equality. The old test was
                # `deviation < 1e-6`, which answers a question nobody asked: a
                # placement whose input vectors were rounded to 4 decimals comes
                # back 1e-5…1e-4 mm off BY CONSTRUCTION, and 13 of 25 correct
                # placements were reported as not matching (reported 2026-11-06,
                # P2-4). `max_deviation` was 4.10e-05 in each of them.
                "tolerance": tolerance,
                "matches_request": deviation <= tolerance,
                **self._matrix_report(actual[:9]),
            }
            if not report["verified"]["checks"]["right_handed"]:
                report["warning"] = (
                    "det R != +1: the matrix mirrors the part. Check for a transposed or "
                    "sign-flipped row before trusting this placement."
                )
            elif deviation > tolerance:
                report["warning"] = (
                    f"CATIA did not store the requested placement within "
                    f"{tolerance:g} mm (off by {deviation:.3g} mm); inspect "
                    "verified.position_components before continuing."
                )
        warns = [report["warning"]] if report.get("warning") else None
        return success_result(
            "catia_set_component_transform",
            f"Component '{report.get('component', '?')}' transform applied.",
            data=report,
            modified=True,
            warnings=warns,
        )

    def _apply_placements(self, placements: list[Any], verify: bool = True,
                          convention: str | None = None,
                          top_level: dict[str, Any] | None = None,
                          tolerance: float | None = None) -> str:
        """Place many components in one call, and report each one's deviation.

        Reported 2026-10-25: seventy instances meant seventy calls that each
        changed twelve numbers. The verification is what makes batching safe -
        a batch that says "70 applied" without saying "all 70 read back at 0 mm"
        is exactly the claim this tool exists to avoid.

        ``convention`` is the top-level ``rotation_convention``, handed down to
        every entry that does not carry its own. It is inherited rather than
        copied because 'basis' is a property of the SPEC TABLE, not of one row:
        a caller who says "these rows are axes" means all of them. Before
        0.3.40 the batch never saw this argument, so all entries silently fell
        back to 'matrix' and a basis table was applied transposed (reported
        2026-10-29, §1).
        """
        inherited = 0
        overridden = 0
        results: list[dict[str, Any]] = []
        for index, entry in enumerate(placements, start=1):
            if not isinstance(entry, dict) or not entry.get("component_name"):
                raise ArgumentRejected(
                    f"placements[{index - 1}] must be an object with "
                    "'component_name' plus the same arguments a single call takes "
                    "(rotation_rows / position_components / translation)."
                )
            entry = dict(entry)
            # The batch compares scales once, at the end, not per entry: seventy
            # instances would otherwise pay seventy reads of all seventy poses.
            entry.setdefault("_batch", True)
            if convention is not None:
                if entry.get("rotation_convention") in (None, convention):
                    entry["rotation_convention"] = convention
                    inherited += 1
                else:
                    overridden += 1
            # The batch tolerance is the DEFAULT for every entry; an entry that
            # carries its own keeps it (setdefault, not assignment).
            if tolerance is not None:
                entry.setdefault("tolerance", tolerance)
            try:
                raw = self._set_component_transform(
                    {**entry, "verify": verify, "refresh": False})
            except Exception as error:  # noqa: BLE001 - one placement, not the batch
                results.append({
                    "component": entry.get("component_name"),
                    "ok": False,
                    "error": str(error).splitlines()[0][:200],
                })
                continue
            if isinstance(raw, dict) and "ok" in raw and isinstance(raw.get("data"), dict):
                data = raw["data"]
            else:
                data = raw if isinstance(raw, dict) else json.loads(raw)
            verified = data.get("verified") or {}
            results.append({
                "component": data.get("component"),
                "ok": True,
                "source": data.get("source"),
                "max_deviation": verified.get("max_deviation"),
                "matches_request": verified.get("matches_request"),
                # Carried up from the entry: a table written row-major into a
                # column-major entry is self-consistent (positions right,
                # orientations wrong), so `matches_request` cannot see it. The
                # batch used to drop this field, so the one call shape a spec
                # table actually uses was the one that stayed silent about it.
                **({"transpose_risk": data["transpose_risk"]}
                   if data.get("transpose_risk") else {}),
            })
        self.conn.refresh_display()
        placed = [r for r in results if r["ok"]]
        failed = [r for r in results if not r["ok"]]
        worst = None
        if verify and placed:
            deviations = [r["max_deviation"] for r in placed
                          if isinstance(r.get("max_deviation"), (int, float))]
            worst = round(max(deviations), 12) if deviations else None
        reply: dict[str, Any] = {
            "count": len(results),
            "placed": len(placed),
            "failed": len(failed),
            "worst_max_deviation": worst,
            # The single-component path carries this since 0.3.190; the batch
            # did not, and the batch is how a table is actually applied (the
            # 2026-12-12 report wrote all five instances through
            # placements=[...]). A caller reading only the batch reply was told
            # nothing about the delivery being placed rather than constrained.
            "parameterised": False,
            "parameterised_because": (
                "assembly constraints are unavailable on this build: these are "
                "absolute placements, and moving one instance will not move the "
                "parts mated to it"
            ),
            "constraints_available": False,
        }
        if convention is not None:
            reply["rotation_convention"] = {
                "value": convention,
                "from": "top level",
                "inherited_by": inherited,
                "overridden_by": overridden,
            }
        if verify:
            # The threshold every entry was judged against, published once. A
            # batch of 25 that says "worst_max_deviation: 4.9e-05" and nothing
            # else leaves the reader to guess whether that is good.
            reply["tolerance"] = (tolerance if tolerance is not None
                                  else self._PLACEMENT_TOLERANCE)
            reply["tolerance_note"] = (
                "an entry's 'matches_request' is max_deviation <= tolerance; the "
                "default is 1 micron, because a spec table rounded to 4 decimals "
                "cannot do better than 1e-5…1e-4 mm")
        ignored = [key for key in ("component_name", "rotation_rows",
                                   "position_components", "translation")
                   if (top_level or {}).get(key) not in (None, [], [0.0, 0.0, 0.0])]
        if ignored:
            reply["ignored_top_level_keys"] = ignored
        reply["placements"] = results
        # A FAILED ENTRY GETS THE FIRST SENTENCE, NOT THE SEVENTH (2026-12-06
        # report, §9). The batch already answered `failed: 1` and listed the
        # entry with its error - and the reporter, reading a 16-instance table
        # whose centroid was 10.7 mm off, had to suspect on their own that one
        # occurrence never moved. The failures asked for a top-level warning;
        # naming the components in the first line is the version of that which
        # cannot be read past.
        if failed:
            named = ", ".join(str(entry.get("component") or "?")
                              for entry in failed)
            first_error = str(failed[0].get("error") or "").splitlines()[0][:160]
            reply["failed_components"] = [str(entry.get("component") or "?")
                                          for entry in failed]
            reply["note"] = (
                f"{len(failed)} of {len(results)} placement(s) DID NOT MOVE: "
                f"{named}. Nothing was guessed about where they are - each is "
                f"still at the pose it had, and the other {len(placed)} did move. "
                f"First error: {first_error}")
        else:
            reply["note"] = ("One call, one display refresh. Every entry in "
                             "'placements' moved and was verified.")
        if ignored:
            reply["note"] += (
                f" The top-level {', '.join(ignored)} conflicted with the batch and "
                "was not used; put per-component arguments inside the entry."
            )
        # A row-major table written into column-major entries is self-consistent,
        # so `matches_request` passes on every row while every orientation is
        # wrong - and the per-entry field is easy to read past in a 70-row reply.
        # Name it at the top when any entry saw a meaningful gap.
        risks = [entry for entry in placed if entry.get("transpose_risk")]
        if risks:
            worst_deg = max(float(entry["transpose_risk"]["differs_by_deg"])
                            for entry in risks)
            reply["transpose_risk"] = {
                "entries": len(risks),
                "of": len(placed),
                "max_differs_by_deg": round(worst_deg, 6),
                "verdict": (
                    f"{len(risks)} of {len(placed)} placement(s) would land up to "
                    f"{worst_deg:.3f} deg away if the nine numbers were read "
                    "row-major rather than column-major. If your table writes R's "
                    "rows as (local-x image | local-y image | local-z image) it is "
                    "row-major and needs transposing before it reaches "
                    "transform_13 - the read-back will agree either way, because "
                    "both readings are self-consistent."),
            }
        return success_result(
            "catia_set_component_transform",
            f"Applied {len(placed)}/{len(results)} placement(s)"
            + (f" ({len(failed)} failed)." if failed else "."),
            data=reply,
            modified=bool(placed),
        )

    #: What a pose file says it is. Read back before anything is applied, because
    #: a JSON that is not this format is not a pose table however plausible it looks.
    POSE_FORMAT = "catia_mcp_poses/1"

    def _pose_table(self, document: str, rows: list[dict[str, Any]],
                    captured: str) -> dict[str, Any]:
        """The JSON a capture writes - pure, so the shape has a test.

        ``placements`` is deliberately the argument list of
        ``catia_set_component_transform``: a restore is that call, not a second
        format that has to be kept in step with it.
        """
        return {
            "format": self.POSE_FORMAT,
            "document": document,
            "captured": captured,
            "count": len(rows),
            "placements": [
                {"component_name": row["name"],
                 "position_components": [round(float(v), 9)
                                         for v in row["position_components"]],
                 # The twelve numbers already carry it; stated separately too,
                 # because that is the key a reader looks for.
                 "translation": [round(float(v), 6)
                                 for v in row["position_components"][9:12]]}
                for row in rows
            ],
            "instances": rows,
            "note": (
                "placements is exactly what catia_set_component_transform takes; "
                "pass this file to catia_freeze_assembly(mode='restore'). No Fix "
                "constraint is involved: CATIA cannot create one here (measured "
                "four times, latest 2026-12-03), so the file IS the freeze."
            ),
        }

    def _read_pose_file(self, text: str,
                        source: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Validate a pose table and return it with its placements.

        Refuses rather than guesses: applying the wrong file moves every instance,
        which is worse than not restoring at all.
        """
        try:
            table = json.loads(text)
        except json.JSONDecodeError as error:
            raise ArgumentRejected(
                f"'{source}' is not JSON ({error.msg} at line {error.lineno}). "
                "Nothing was moved. A capture writes this file; do not hand-write "
                "one unless you keep the 'format' key."
            ) from None
        if not isinstance(table, dict):
            raise ArgumentRejected(
                f"'{source}' holds a {type(table).__name__}, not a pose table "
                "object. Nothing was moved.")
        if table.get("format") != self.POSE_FORMAT:
            raise ArgumentRejected(
                f"'{source}' says format {table.get('format')!r}; this tool reads "
                f"{self.POSE_FORMAT!r}. Nothing was moved - a file from another "
                "tool would move every instance to numbers nobody checked.")
        placements = table.get("placements")
        if not isinstance(placements, list) or not placements:
            raise ArgumentRejected(
                f"'{source}' holds no 'placements' list, so there is nothing to "
                "apply. Nothing was moved.")
        for index, entry in enumerate(placements):
            if not isinstance(entry, dict) or not entry.get("component_name"):
                raise ArgumentRejected(
                    f"'{source}' placements[{index}] has no component_name. "
                    "Nothing was moved.")
            values = entry.get("position_components")
            if not isinstance(values, list) or len(values) != 12:
                raise ArgumentRejected(
                    f"'{source}' placements[{index}] needs twelve "
                    "position_components. Nothing was moved.")
        return table, placements

    def _freeze_assembly(self, args: dict[str, Any]) -> str:
        """Capture every instance's pose to a file, or put them back from one.

        The 2026-12-02 report (F-12) asked for ``catia_fix_root`` /
        ``catia_freeze_all`` so a delivered assembly could not be dragged apart.
        A Fix constraint is not available on this build, and that is measured
        rather than assumed - four rounds (2026-10-23, twice 2026-11-19,
        2026-11-20, and today 2026-12-03 with ``force: true``): AddMonoEltCst
        answers E_FAIL for all 14 type codes, while the same call on a sketch
        works, so the assembly constraint collection is what refuses.

        What is available is the POSE, and a pose table is what a "freeze" can be
        in data: every instance's twelve numbers in one file, restorable in one
        call through the verified batch path. It does not stop a human from
        dragging an instance in CATIA - nothing on this surface does - but it
        makes the delivered pose recoverable and diffable, which is the part a
        downstream consumer can act on.
        """
        mode = str(args.get("mode") or "capture").lower()
        if mode not in ("capture", "restore"):
            raise ArgumentRejected(
                f"mode must be 'capture' or 'restore'; got {args.get('mode')!r}. "
                "Nothing was done.")
        path = args.get("file_path")
        if not isinstance(path, str) or not path.strip():
            raise ArgumentRejected(
                "file_path is required: the JSON pose table to write or read.")

        if mode == "capture":
            message = self._capture_poses(path)
            return success_result("catia_freeze_assembly", message,
                                  data={"mode": "capture", "file": path})
        payload = json.loads(self._restore_poses(path, args))
        failed = int(payload.get("failed") or 0)
        message = (f"Restored poses from '{path}': {payload.get('placed', 0)} "
                   f"of {payload.get('count', 0)} instance(s) placed, "
                   f"{failed} failed. " + str(payload.get("note") or ""))
        # A restore that placed 9 of 10 is NOT ok: the invariant this code
        # base keeps is that a partial success is a failure state, and the
        # bare JSON it used to return left the caller to notice 'failed: 1'.
        return operation_result(
            tool="catia_freeze_assembly",
            ok=failed == 0,
            code="OK" if failed == 0 else "RESTORE_PARTIAL",
            message=message,
            modified=True,
            data=payload,
        )

    def _capture_poses(self, path: str) -> str:
        import datetime

        product = self.conn.get_active_product()
        products = product.Products
        count = int(products.Count)
        if count == 0:
            raise ArgumentRejected(
                f"'{product.Name}' holds no instances, so there is no pose to "
                "freeze. Nothing was written.")
        rows: list[dict[str, Any]] = []
        for index in range(1, count + 1):
            component = products.Item(index)
            values = self._position_components(component.Position)
            rows.append({
                "name": str(component.Name),
                "part_number": str(getattr(component, "PartNumber", "") or ""),
                "position_components": [round(float(v), 9) for v in values],
                "translation": [round(float(v), 6) for v in values[9:12]],
            })
        document = str(getattr(product, "Name", "") or "")
        captured = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        table = self._pose_table(document, rows, captured)
        directory = os.path.dirname(os.path.abspath(path))
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(table, handle, indent=2, ensure_ascii=False)
        worst = max((abs(v) for row in rows for v in row["position_components"]),
                    default=0.0)
        return (
            f"Captured {count} instance pose(s) of '{document}' to '{path}' "
            f"(format {self.POSE_FORMAT}). Restore with "
            "catia_freeze_assembly(file_path=..., mode='restore'). "
            "NOTHING IN THE CATIA MODEL WAS MARKED FIXED: a Fix constraint is not "
            "available on this build (AddMonoEltCst answers E_FAIL, re-measured "
            "2026-12-03), so this file is the freeze. Largest absolute position "
            f"component written: {worst:.6f}.")

    def _restore_poses(self, path: str, args: dict[str, Any]) -> str:
        """Put every instance back from a pose table, through the batch path."""
        if not os.path.isfile(path):
            raise ArgumentRejected(
                f"'{path}' does not exist, so there is no pose table to restore. "
                "Nothing was moved.")
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        table, placements = self._read_pose_file(text, path)

        product = self.conn.get_active_product()
        document = str(getattr(product, "Name", "") or "")
        captured_document = str(table.get("document") or "")
        note = ""
        if captured_document and captured_document != document:
            # NOT A REFUSAL: the same names in another document is a legitimate
            # replay (a re-published assembly). But a caller who opened the wrong
            # document must be able to see that is what happened.
            note += (f" The file was captured from '{captured_document}', not "
                     f"'{document}' - the poses were applied to the names in "
                     "THIS document.")

        wanted = {entry["component_name"] for entry in placements}
        present = set()
        products = product.Products
        for index in range(1, int(products.Count) + 1):
            present.add(str(products.Item(index).Name))
        missing = sorted(wanted - present)
        extra = sorted(present - wanted)

        reply = self._apply_placements(
            placements, verify=bool(args.get("verify", True)),
            convention="matrix", top_level=args,
            tolerance=self._placement_tolerance(args.get("tolerance")))
        data = reply if isinstance(reply, dict) else json.loads(reply)
        data["source_file"] = path
        data["captured"] = table.get("captured")
        data["captured_from"] = captured_document
        if missing:
            data["missing_instances"] = missing
        if extra:
            data["instances_not_in_file"] = extra
        data["freeze_note"] = (
            "A restore writes Poses, not constraints: this build cannot create a "
            "Fix constraint (AddMonoEltCst E_FAIL, re-measured 2026-12-03), so the "
            "assembly is 'frozen' only in that its pose is on disk and can be put "
            "back in one call." + note
            + (f" {len(missing)} instance(s) in the file are not in this document "
               "and were reported as failed by the batch." if missing else "")
        )
        return json.dumps(data, indent=2, ensure_ascii=False)

    def _move_component(self, args: dict[str, Any]) -> str:
        import math
        product = self.conn.get_active_product()
        component = self._resolve_component(product, args["component_name"])

        # Read through SystemService.Evaluate: a plain Python list would come back
        # as twelve zeros and writing it back would erase the rotation.
        position = component.Position
        matrix = self._position_components(position)

        # Apply translation (values 9, 10, 11 are tx, ty, tz)
        matrix[9] += args.get("tx", 0)
        matrix[10] += args.get("ty", 0)
        matrix[11] += args.get("tz", 0)

        # Apply rotations if specified (simplified: sequential Euler rotations)
        rx = math.radians(args.get("rx", 0))
        ry = math.radians(args.get("ry", 0))
        rz = math.radians(args.get("rz", 0))

        if rx != 0 or ry != 0 or rz != 0:
            # Build rotation matrix (Rz * Ry * Rx convention)
            cx, sx = math.cos(rx), math.sin(rx)
            cy, sy = math.cos(ry), math.sin(ry)
            cz, sz = math.cos(rz), math.sin(rz)

            # Rotation matrix components
            rot = [
                [cy * cz, cz * sx * sy - cx * sz, sx * sz + cx * cz * sy],
                [cy * sz, cx * cz + sx * sy * sz, cx * sy * sz - cz * sx],
                [-sy, cy * sx, cx * cy],
            ]

            # Apply to the current orientation. In CATIA's layout index 3*j + i is
            # A[i][j], so column j of the new matrix is rot · (column j of the old).
            old = matrix[:9]
            for j in range(3):
                for i in range(3):
                    matrix[3 * j + i] = sum(rot[i][k] * old[3 * j + k] for k in range(3))

        position.SetComponents(matrix)
        self.conn.refresh_display()

        msg = (
            f"Component '{args['component_name']}' moved: "
            f"T=({args.get('tx', 0)}, {args.get('ty', 0)}, {args.get('tz', 0)}) mm, "
            f"R=({args.get('rx', 0)}, {args.get('ry', 0)}, {args.get('rz', 0)})°"
        )
        return success_result(
            "catia_move_component",
            msg,
            data={
                "component": str(args["component_name"]),
                "translation": [args.get("tx", 0), args.get("ty", 0), args.get("tz", 0)],
                "rotation_deg": [args.get("rx", 0), args.get("ry", 0), args.get("rz", 0)],
            },
            modified=True,
        )

    @staticmethod
    def _reference_path(component: Any) -> tuple[str | None, str]:
        """(the file this instance really references, why not when unreadable).

        ``ReferenceProduct`` is a Product and its ``Parent`` is the document that
        owns it, so ``FullName`` is the answer the insert cannot give: measured on
        B30 2026-11-08, the same call on a freshly inserted instance answered the
        full path of the part's own document. Returns ``(None, reason)``
        instead of raising, because "the reference is a dead link" is a fact the
        reply should carry, not an error that hides the rest of the work.
        """
        try:
            parent = component.ReferenceProduct.Parent
        except Exception as error:  # noqa: BLE001 - a broken link is data
            return None, (f"its ReferenceProduct.Parent could not be read "
                          f"({str(error).splitlines()[0][:60]})")
        try:
            full = str(parent.FullName or "")
        except Exception as error:  # noqa: BLE001
            return None, (f"its ReferenceProduct.Parent has no readable FullName "
                          f"({str(error).splitlines()[0][:60]})")
        if not full:
            return None, ("its ReferenceProduct.Parent has no FullName - a dead "
                          "link, or a document that was never saved")
        return full, ""

    @staticmethod
    def _undo_insert(products: Any, component: Any) -> str:
        """Remove an instance this call just added. Returns what happened."""
        try:
            products.Remove(component)
        except Exception as error:  # noqa: BLE001 - the report says so
            return ("the instance this call inserted could NOT be removed again "
                    f"({str(error).splitlines()[0][:70]}) - it is still in the tree")
        return "the instance this call inserted was removed again"

    def _replace_component(self, args: dict[str, Any]) -> str:
        """Re-point an instance by rebuilding it at the same pose.

        The 2026-11-08 report (P1-2) is the reason: an assembly whose components
        pointed at ``F:\\WB_CATIA_Gripper`` could not be made self-contained after
        the files were byte-copied elsewhere, because ``Documents.Open`` on the copy
        answers DOCUMENT_IDENTITY_CONFLICT (CATIA identifies a document by an
        internal id, not by its path) and no tool could change what an instance
        references.

        Measured on B30 2026-11-08: no ``ReplaceComponent`` / ``Replace`` /
        ``Relink`` / ``Repath`` on Product or ProductDocument, but ``Products.Remove``
        works and the twelve placement numbers can be written onto a fresh instance
        with no drift (read back identical). So: add, pose, verify, then remove.

        0.3.157 adds the two shapes the 2026-11-21 report (P1-11/P1-12) asked for:
        a LIST of instances swapped in one call (a rebuilt part breaks every
        instance that pointed at it, so the repair is naturally a batch), and
        ``keep_name`` (the insert lands under the next free suffix, so the caller
        otherwise needs one more call per instance to get the tree's names back).
        """
        self.conn.ensure_connected()
        product = self.conn.get_active_product()
        path = str(args.get("file_path") or "").strip()
        wanted = args.get("component_name")
        keep_name = bool(args.get("keep_name"))
        # REPAIR-BY-MAP mode (2026-12-22 report, issue 2 suggestion 1): find the
        # broken instances the assembly already marks, match each to a path, and
        # repair them all in one call. Kept as a parameter of this tool rather
        # than a new tool name: same machinery, same measured semantics.
        mapping = args.get("file_path_map")
        if mapping is not None:
            if wanted not in (None, "", []) or path:
                raise ArgumentRejected(
                    "'file_path_map' is the repair-all mode and takes the broken "
                    "instances from the assembly itself - do not send "
                    "component_name or file_path with it. Nothing was changed.",
                    code="BAD_ARGUMENT", stage="validate")
            raw = self._repair_component_links(product, mapping, keep_name)
            payload = json.loads(raw)
            failed = int(payload.get("failed") or 0)
            return operation_result(
                tool="catia_replace_component",
                ok=failed == 0,
                code="OK" if failed == 0 else "REPLACE_PARTIAL",
                message=self._replace_reply_sentence(payload),
                modified=True,
                data=payload,
            )
        if isinstance(wanted, (list, tuple)):
            self._check_replace_target(path)
            raw = self._replace_components(product, list(wanted), path, keep_name)
            payload = json.loads(raw)
            failed = int(payload.get("failed") or 0)
            return operation_result(
                tool="catia_replace_component",
                ok=failed == 0,
                code="OK" if failed == 0 else "REPLACE_PARTIAL",
                message=self._replace_reply_sentence(payload),
                modified=True,
                data=payload,
            )
        target = self._resolve_component(product, wanted)
        self._check_replace_target(path)
        fact = self._replace_one(product, target, path, keep_name)
        return success_result("catia_replace_component",
                              self._replace_sentence(fact, path), data=fact)

    def _assembly_audit(self, args: dict[str, Any]) -> dict[str, Any]:
        """BOM, total volume/area/mass/COG, and pairwise AABB clearance audit."""
        from catia_mcp.assembly_audit import audit_assembly_records

        threshold = float(args.get("clearance_threshold_mm", 1.0))
        touch_tol = float(args.get("touch_tol_mm", 0.05))
        include_clearance = bool(args.get("include_clearance", True))
        bbox_method = str(args.get("bbox_method", "auto") or "auto").strip().lower()
        max_pairs = int(args.get("max_pairs", 500))
        if bbox_method not in ("auto", "vertices", "mesh"):
            raise ArgumentRejected(
                f"Invalid bbox_method {bbox_method!r}; choose auto, vertices, or mesh."
            )

        literal_components = args.get("components")
        if literal_components is not None:
            report = audit_assembly_records(
                literal_components,
                clearance_threshold_mm=threshold,
                touch_tol_mm=touch_tol,
                include_clearance=include_clearance,
                max_pairs=max_pairs,
            )
            report["source"] = "literal"
        else:
            self.conn.ensure_connected()
            product = self._require_active_product()
            doc = self.conn.active_document
            from catia_mcp.tools.measurement import MeasurementTools

            meas = MeasurementTools(self.conn)
            inertia_raw = json.loads(meas._assembly_inertia(doc=doc))
            inertia_leaves = inertia_raw.get("components") or []

            boxes_by_key: dict[str, dict[str, Any]] = {}
            if include_clearance:
                box_raw = json.loads(meas._assembly_box(doc, method=bbox_method))
                for entry in box_raw.get("components") or []:
                    key = str(entry.get("path") or entry.get("name") or "")
                    if key and isinstance(entry.get("min"), dict) and isinstance(entry.get("max"), dict):
                        boxes_by_key[key] = {"min": entry["min"], "max": entry["max"]}
                    nm = str(entry.get("name") or "")
                    if nm and nm not in boxes_by_key and isinstance(entry.get("min"), dict) and isinstance(entry.get("max"), dict):
                        boxes_by_key[nm] = {"min": entry["min"], "max": entry["max"]}

            records: list[dict[str, Any]] = []
            for leaf in inertia_leaves:
                key = str(leaf.get("path") or leaf.get("name") or "")
                nm = str(leaf.get("name") or key)
                bbox = boxes_by_key.get(key) or boxes_by_key.get(nm)
                records.append({
                    "name": nm,
                    "path": key,
                    "part_number": str(leaf.get("component") or nm),
                    "volume_mm3": leaf.get("volume_mm3"),
                    "area_mm2": leaf.get("area_mm2"),
                    "center_of_gravity_mm": leaf.get("center_of_gravity_mm"),
                    "bbox": bbox,
                })
            report = audit_assembly_records(
                records,
                clearance_threshold_mm=threshold,
                touch_tol_mm=touch_tol,
                include_clearance=include_clearance,
                max_pairs=max_pairs,
            )
            report["source"] = "live"
            report["document"] = str(getattr(doc, "Name", "") or getattr(product, "Name", ""))

        totals = report["totals"]
        cs = report["clearance_summary"]
        msg = (
            f"Assembly audit: {report['verdict']} · {totals['instance_count']} instance(s) "
            f"({totals['unique_parts']} unique part(s))"
            + (
                f" · total volume {totals['total_volume_mm3']} mm3"
                if totals["total_volume_mm3"] is not None else ""
            )
            + (
                f" · {cs['overlaps']} overlap(s), {cs['near']} near, "
                f"{cs['touching']} touching, {cs['clear']} clear"
                if include_clearance else ""
            )
            + "."
        )
        return success_result("catia_assembly_audit", msg, data=report, modified=False)

    @staticmethod
    def _replace_reply_sentence(payload: dict[str, Any]) -> str:
        """One sentence for the file_path_map and batch replies (JSON modes)."""
        if payload.get("mode") == "file_path_map":
            return (
                f"file_path_map repaired {payload.get('repaired', 0)} of "
                f"{payload.get('broken_before', 0)} broken instance(s) "
                f"({len(payload.get('unmatched', []))} unmatched, "
                f"{len(payload.get('remaining_broken', []))} still broken). "
                + str(payload.get("note") or ""))
        return (
            f"Replaced {payload.get('replaced', 0)} of "
            f"{payload.get('count', 0)} instance(s) from "
            f"'{payload.get('file_path', '')}'. "
            + str(payload.get("note") or ""))

    def _repair_component_links(self, product: Any, mapping: Any,

                                keep_name: bool) -> str:
        """Repair every broken instance named by a ``{name: path}`` map.

        2026-12-22 report, issue 2 suggestion 1: rebuilding several part files
        left one broken instance per part (``P01_Base.1`` with
        ``ReferenceProduct.Parent could not be read``), and the repair was one
        ``catia_replace_component`` call per part. This walks the assembly for
        broken instances itself, matches each to a key of ``file_path_map``
        (exact instance name, then part stem, then PartNumber), and replays the
        same insert -> copy pose -> read back -> remove -> rename sequence per
        instance.

        Nothing is inserted until EVERY mapped path is checked to exist, and a
        broken instance with no matching key is reported by name instead of
        being guessed at.
        """
        if not isinstance(mapping, dict) or not mapping:
            raise ArgumentRejected(
                "'file_path_map' must be an object of {instance or part: path}. "
                "Nothing was changed.", code="BAD_ARGUMENT", stage="validate")
        cleaned: dict[str, str] = {}
        folded: dict[str, str] = {}
        for key, value in mapping.items():
            name = str(key or "").strip()
            target_path = str(value or "").strip()
            if not name or not target_path:
                raise ArgumentRejected(
                    f"file_path_map entry {key!r}: {value!r} is incomplete - both a "
                    "name and a .CATPart path are required. Nothing was changed.",
                    code="BAD_ARGUMENT", stage="validate")
            cleaned[name] = target_path
            folded[name.casefold()] = target_path
        for target_path in cleaned.values():
            self._check_replace_target(target_path)

        # WHICH INSTANCES ARE BROKEN: the same reading catia_list_components
        # uses - an instance whose ReferenceProduct.Parent cannot be read.
        broken: list[tuple[str | None, str | None]] = []
        products = product.Products
        for index in range(1, int(products.Count) + 1):
            comp = products.Item(index)
            try:
                _ = comp.ReferenceProduct.Parent
                continue
            except Exception:          # noqa: BLE001 - this IS the broken link
                pass
            try:
                comp_name = str(comp.Name)
            except Exception:          # noqa: BLE001 - unnamed broken instance
                comp_name = None
            try:
                part_number = str(comp.PartNumber)
            except Exception:          # noqa: BLE001 - usually the same failure
                part_number = None
            broken.append((comp_name, part_number))

        if not broken:
            reply = {
                "mode": "file_path_map",
                "broken_before": 0,
                "repaired": 0,
                "unmatched": [],
                "remaining_broken": [],
                "components": [],
                "scope": "top_level",
                "note": ("no broken instance in the active assembly - every "
                         "component resolves its part. Nothing was changed. "
                         "SCOPE: top-level instances only (product.Products; "
                         "nested sub-assemblies were not scanned)."),
            }
            return json.dumps(reply, indent=2, ensure_ascii=False)

        matched: list[tuple[str, str]] = []
        unmatched: list[str] = []
        for comp_name, part_number in broken:
            path = None
            if comp_name:
                path = folded.get(comp_name.casefold())
                if path is None:
                    stem = comp_name.rsplit(".", 1)[0]
                    path = folded.get(stem.casefold())
            if path is None and part_number:
                path = folded.get(part_number.casefold())
            if path is None:
                unmatched.append(comp_name or "<unnamed broken instance>")
                continue
            if comp_name is None:
                unmatched.append("<unnamed broken instance>")
                continue
            matched.append((comp_name, path))

        if not matched:
            raise ArgumentRejected(
                f"file_path_map matched none of the {len(broken)} broken "
                "instance(s): "
                + ", ".join(unmatched[:8])
                + ". Keys given: "
                + ", ".join(list(cleaned)[:8])
                + ". Keys may be instance names ('P01_Base.1'), part stems or "
                "part numbers. Nothing was changed.",
                code="REPAIR_MAP_UNMATCHED", stage="validate",
                data={"broken": unmatched, "map_keys": list(cleaned)})

        done: list[dict[str, Any]] = []
        for index, (comp_name, path) in enumerate(matched):
            try:
                target = self._resolve_component(product, comp_name)
                done.append(self._replace_one(product, target, path, keep_name))
            except Exception as error:  # noqa: BLE001 - reported with what landed
                remaining = [name for name, _ in matched[index:]]
                raise CodedError(
                    f"Repaired {len(done)} of {len(matched)} broken instance(s), "
                    f"then '{comp_name}' failed: {error} The remaining "
                    f"{len(matched) - index} matched instance(s) were NOT attempted "
                    f"({', '.join(remaining) or 'none'}). The batch stops there on "
                    "purpose: a replace that fails its pose check leaves BOTH "
                    "instances in the tree, so continuing would add unknown state. "
                    "catia_list_components shows what is there now.",
                    code="REPAIR_INCOMPLETE", stage="execute",
                    modified=(True if done else getattr(error, "modified", None)),
                    data={"repaired": [fact["component"] for fact in done],
                          "failed_at": comp_name,
                          "not_attempted": remaining,
                          "unmatched": unmatched},
                    next_actions=[
                        "Run catia_list_components(include_reference=true) and "
                        "repeat the file_path_map call with what is still broken",
                    ]) from error

        remaining_broken: list[str] = []
        try:
            for index in range(1, int(products.Count) + 1):
                comp = products.Item(index)
                try:
                    _ = comp.ReferenceProduct.Parent
                except Exception:      # noqa: BLE001 - still broken
                    try:
                        remaining_broken.append(str(comp.Name))
                    except Exception:  # noqa: BLE001
                        remaining_broken.append("<unnamed>")
        except Exception:              # noqa: BLE001 - a courtesy field
            pass
        tree_changed = any(fact.get("tree_order_changed") for fact in done)
        worst = max((fact["max_pose_difference_mm"] for fact in done), default=0.0)
        note = ("Insert -> copy pose -> read back -> remove -> rename, the same "
                "sequence a named replace runs. Every pose was read back before "
                "its old instance was removed. SCOPE: top-level instances only "
                "(product.Products) - components inside nested sub-assemblies "
                "were not scanned. Not saved yet: call catia_save_document.")
        if unmatched:
            note += (" UNMATCHED broken instance(s) left alone: "
                     + ", ".join(unmatched[:8])
                     + " - no key in file_path_map named them (a key may be the "
                       "instance name, its part stem, or its part number).")
        if tree_changed:
            note += (" TREE ORDER CHANGED: a repaired instance is appended and the "
                     "old one removed, so it can land at a different index than "
                     "before; catia_colorize_assembly assigns palette colours IN "
                     "TREE ORDER.")
        self.conn.refresh_display()
        reply = {
            "mode": "file_path_map",
            "scope": "top_level",
            "broken_before": len(broken),
            "requested": len(matched),
            "repaired": len(done),
            "failed": 0,
            "keep_name": keep_name,
            "max_pose_difference_mm": worst,
            "tree_order_changed": tree_changed,
            "components": [
                {"component": fact["component"],
                 "replaced_by": fact["replaced_by"],
                 "inserted_as": fact["inserted_as"],
                 "name_kept": fact["name_kept"],
                 "tree_index_before": fact.get("tree_index_before"),
                 "tree_index_after": fact.get("tree_index_after"),
                 "tree_order_changed": fact.get("tree_order_changed"),
                 "max_pose_difference_mm": fact["max_pose_difference_mm"],
                 "reference_path": fact["reference_path"],
                 "colour_note": fact["colour_note"]}
                for fact in done
            ],
            "unmatched": unmatched,
            "remaining_broken": remaining_broken,
            "note": note,
        }
        return json.dumps(reply, indent=2, ensure_ascii=False)

    @staticmethod
    def _check_replace_target(path: str) -> None:
        """The file must exist before anything is inserted - no partial swaps."""
        if not path:
            raise ArgumentRejected("file_path is required - the file the instance "
                                   "should reference instead.")
        if not os.path.isfile(path):
            raise ArgumentRejected(
                f"No file at '{path}', so there is nothing to point the instance at "
                "(the assembly was not changed). Check the path, or copy the file "
                "there first - catia_save_as_copy writes a part, it does not move one."
            )

    def _replace_components(self, product: Any, refs: list[Any], path: str,
                            keep_name: bool) -> str:
        """Swap several instances of one part in a single call.

        EVERY name is resolved before the first insert. Two reasons, both measured
        in the 2026-11-21 report's scene: the collection changes under the loop
        (so an index resolved later can name a different instance), and a typo in
        the last entry would otherwise only surface after three inserts had already
        landed.

        A failure STOPS the batch instead of skipping to the next entry. A replace
        that fails at the pose check leaves BOTH instances in the tree (that is by
        design - nothing is removed on a guess), so carrying on would pile up
        unknown state that the reply then has to describe from memory. What landed
        and what was not attempted are both named.
        """
        if not refs:
            raise ArgumentRejected(
                "component_name was an empty list, so there is no instance to "
                "replace (the assembly was not changed).")
        names: list[str] = []
        for position, ref in enumerate(refs, start=1):
            name = str(self._resolve_component(product, ref).Name)
            if name in names:
                raise ArgumentRejected(
                    f"component_name lists '{name}' twice (entry {position}). The "
                    "second replace would resolve that name to whatever instance "
                    "holds it by then, which is not the instance you listed. "
                    "Nothing was changed - name each instance once.")
            names.append(name)

        done: list[dict[str, Any]] = []
        for index, name in enumerate(names):
            try:
                target = self._resolve_component(product, name)
                done.append(self._replace_one(product, target, path, keep_name))
            except Exception as error:  # noqa: BLE001 - reported with what landed
                error_modified = getattr(error, "modified", None)
                raise CodedError(
                    f"Replaced {len(done)} of {len(names)} instance(s) from "
                    f"'{path}', then '{name}' failed: {error} The remaining "
                    f"{len(names) - index - 1} instance(s) were NOT attempted "
                    f"({', '.join(names[index + 1:]) or 'none'}). The batch stops "
                    "there on purpose: a replace that fails its pose check leaves "
                    "BOTH instances in the tree, so continuing would add more "
                    "unknown state. catia_list_components shows what is there now.",
                    code="REPLACE_BATCH_INCOMPLETE", stage="execute",
                    modified=(True if done else error_modified),
                    data={"file_path": path, "requested": names,
                          "replaced": [fact["component"] for fact in done],
                          "failed_at": name,
                          "not_attempted": names[index + 1:],
                          "components": done,
                          "error": str(error).splitlines()[0][:200]},
                    next_actions=[
                        "Run catia_list_components: a failed replace can leave two "
                        "instances of the same part, so the tree may hold more than "
                        "it did before this call",
                        "Retry with the instances that were not attempted"
                        + (f": {', '.join(names[index + 1:])}"
                           if names[index + 1:] else " - there were none"),
                    ]) from error
        self.conn.refresh_display()
        worst = max((fact["max_pose_difference_mm"] for fact in done), default=0.0)
        tree_changed = any(fact.get("tree_order_changed") for fact in done)
        reply: dict[str, Any] = {
            "count": len(names),
            "replaced": len(done),
            "failed": 0,
            "file_path": path,
            "keep_name": keep_name,
            "max_pose_difference_mm": worst,
            "tree_order_changed": tree_changed,
            "components": [
                {"component": fact["component"],
                 "replaced_by": fact["replaced_by"],
                 "inserted_as": fact["inserted_as"],
                 "name_kept": fact["name_kept"],
                 "tree_index_before": fact.get("tree_index_before"),
                 "tree_index_after": fact.get("tree_index_after"),
                 "tree_order_changed": fact.get("tree_order_changed"),
                 "max_pose_difference_mm": fact["max_pose_difference_mm"],
                 "reference_path": fact["reference_path"],
                 "colour_note": fact["colour_note"]}
                for fact in done
            ],
            "note": ("One call, one display refresh, and one isolated insert per "
                     "instance. Every pose was read back before its old instance "
                     "was removed, so 'replaced' means the new instance sits where "
                     "the old one did. The constraints that referenced the old "
                     "instances went with them: this is a rebuild, not a re-point. "
                     + ("TREE ORDER CHANGED: an instance that was not last is now "
                        "appended at the end of the tree (its old slot closed up) "
                        "- catia_colorize_assembly assigns palette colours IN "
                        "TREE ORDER, so a palette applied before this call no "
                        "longer maps to the same parts; re-apply with "
                        "catia_set_color by instance name or colour again. "
                        if tree_changed else "")
                     + "Not saved yet: call catia_save_document."),
        }
        return json.dumps(reply, indent=2, ensure_ascii=False)

    def _replace_one(self, product: Any, target: Any, path: str,
                     keep_name: bool) -> dict[str, Any]:
        """Swap one instance, and return what was measured rather than a sentence.

        The batch needs the same numbers per instance, and a sentence is not
        something to parse back out; :meth:`_replace_sentence` is the only place
        that words them for the single-instance reply.
        """
        products = product.Products
        old_name = str(target.Name)
        old_index = None
        try:
            for position in range(1, int(products.Count) + 1):
                if str(products.Item(position).Name) == old_name:
                    old_index = position
                    break
        except Exception:              # noqa: BLE001 - the note is a courtesy
            old_index = None
        before = self._position_components(target.Position)
        doc = self.conn.active_document
        old_colour = None
        try:
            doc.Selection.Clear()
            doc.Selection.Add(target)
            old_colour = read_rgb(doc.Selection)
            doc.Selection.Clear()
        except Exception:  # noqa: BLE001 - a colour is a bonus, not the job
            old_colour = None

        count_before = int(products.Count)
        self._add_component(path)          # guarded insert, same path as add_component
        count_after = int(products.Count)
        if count_after != count_before + 1:
            raise CodedError(
                f"'{path}' did not add exactly one component to the assembly "
                f"({count_before} before, {count_after} after), so '{old_name}' was "
                "NOT replaced and nothing was removed. The tree may hold a partial "
                "insert - catia_list_components shows what is there.",
                code="REPLACE_INSERT_FAILED",
                stage="execute",
                modified=count_after > count_before,
                next_actions=[
                    "Run catia_list_components and delete anything the failed insert "
                    "left behind with catia_delete_feature, or close the assembly "
                    "without saving",
                ],
            )
        new = products.Item(count_after)
        new_name = str(new.Name)

        # The pose, in the convention the reader just produced.
        self._set_component_transform({
            "component_name": new_name,
            "rotation_rows": [[before[0], before[3], before[6]],
                              [before[1], before[4], before[7]],
                              [before[2], before[5], before[8]]],
            "rotation_convention": "matrix",
            "translation": [before[9], before[10], before[11]],
            "verify": True,
        })
        after = self._position_components(new.Position)
        drift = max(abs(a - b) for a, b in zip(before, after))
        if drift > 1e-6:
            raise CodedError(
                f"'{new_name}' was inserted from '{path}' but its pose does not match "
                f"'{old_name}' (largest difference {drift:.6f} mm), so NOTHING was "
                "removed: the assembly still holds both instances. Move the new one by "
                "hand (catia_set_component_transform) and delete the old one, or close "
                "without saving to undo the insert.",
                code="REPLACE_POSE_MISMATCH",
                stage="execute",
                modified=True,
                next_actions=[
                    f"catia_set_component_transform(component_name='{new_name}', "
                    f"translation={[round(v, 3) for v in before[9:12]]}, ...) then "
                    f"delete '{old_name}'",
                ],
            )

        # A matching pose and a growing count say nothing about WHICH FILE the new
        # instance points at. When the target is a byte copy of a document that is
        # already loaded, CATIA answers the insert with the loaded document: on
        # B30 2026-11-08, asked for B\PZ81A.CATPart while A\PZ81A.CATPart was
        # open, the new instance resolved to A\PZ81A.CATPart - with count+1 and
        # drift 0.00e+00 both satisfied. That is the tool's whole reason to exist,
        # so the reference is read back before anything is removed (reported
        # 2026-11-08: "announces the path, never reads it").
        resolved, reference_note = self._reference_path(new)
        if resolved is not None and (
                os.path.normcase(os.path.abspath(resolved))
                != os.path.normcase(os.path.abspath(path))):
            undone = self._undo_insert(products, new)
            same_file = (os.path.basename(resolved).lower()
                         == os.path.basename(path).lower())
            raise CodedError(
                f"'{new_name}' was inserted from '{path}' but the instance "
                f"references '{resolved}' instead, so '{old_name}' was NOT "
                f"replaced and nothing was deleted ({undone}). "
                + ("This build identifies a document by an INTERNAL id, not by its "
                   "path, so a byte copy of a file that is already open in the "
                   "session is silently answered with the loaded document - the "
                   "same mechanism that makes catia_open_document answer "
                   "DOCUMENT_IDENTITY_CONFLICT. "
                   if same_file else "")
                + "The pose alone cannot detect this, which is why the reference is "
                "read back.",
                code="REPLACE_REFERENCE_MISMATCH",
                stage="execute",
                modified=False,
                data={"requested_path": path, "resolved_path": resolved,
                      "same_file_name": same_file, "rolled_back": bool(undone)},
                next_actions=(
                    ["Close the document the copy duplicates "
                     f"(catia_close_document(document='{os.path.basename(resolved)}', "
                     "save=True) if you have unsaved work in it), then run this "
                     "replace again: with nothing loaded, the insert resolves to "
                     "the path you ask for"]
                    if same_file else
                    ["Check the path itself: the insert produced an instance that "
                     "points somewhere else, so the file it opened is not the file "
                     "you named (a short name, a mapped drive, or a copy with a "
                     "different identity)"]
                ),
            )

        colour_note = "no colour to carry over"
        if old_colour is not None and not is_default(old_colour, instance=True):
            try:
                doc.Selection.Clear()
                doc.Selection.Add(new)
                doc.Selection.VisProperties.SetRealColor(old_colour[0], old_colour[1],
                                                          old_colour[2], 1)
                back = read_rgb(doc.Selection)
                doc.Selection.Clear()
                colour_note = (f"the instance colour {hex_of(old_colour)} was carried "
                               f"over" + ("" if back == old_colour
                                          else f", though it reads back {back}"))
            except Exception as error:  # noqa: BLE001 - the replace still stands
                colour_note = (f"its colour could not be carried over "
                               f"({str(error).splitlines()[0][:60]})")

        try:
            products.Remove(target)
        except Exception as error:  # noqa: BLE001 - constraints are the usual cause
            raise CodedError(
                f"'{new_name}' is in place at the right pose, but '{old_name}' could "
                f"NOT be removed ({str(error).splitlines()[0][:120]}): an assembly "
                "constraint usually holds it. Both instances are in the tree - delete "
                f"'{old_name}' after removing the constraint.",
                code="REPLACE_STUCK",
                stage="execute",
                modified=True,
                next_actions=[
                    "catia_list_constraints shows what holds the old instance; "
                    "delete the reference and then remove the component",
                ],
            ) from error

        # The name the old instance had is free NOW - after Remove, not before -
        # so this is the only safe moment to take it back. Reported 2026-11-21
        # (P1-12): the insert lands as P01_Piston.5, and restoring '.1' took one
        # more call per instance. The rename is read back, because this build's
        # writable Name is a promise CATIA keeps or does not; saying "renamed"
        # from the assignment alone is the class of claim this file exists to
        # avoid.
        name_kept = False
        rename_note = ""
        if keep_name:
            try:
                new.Name = old_name
            except Exception as error:  # noqa: BLE001 - the replace still stands
                rename_note = (f"the rename back to '{old_name}' was refused "
                               f"({str(error).splitlines()[0][:60]})")
            else:
                applied = str(new.Name)
                if applied == old_name:
                    name_kept = True
                else:
                    rename_note = f"CATIA kept '{applied}' instead of '{old_name}'"
        final_name = str(new.Name)
        new_index = None
        try:
            for position in range(1, int(products.Count) + 1):
                if str(products.Item(position).Name) == final_name:
                    new_index = position
                    break
        except Exception:              # noqa: BLE001 - the note is a courtesy
            new_index = None
        tree_changed = (old_index is not None and new_index is not None
                        and old_index != new_index)
        self.conn.refresh_display()
        return {
            "component": old_name,
            "replaced_by": final_name,
            "inserted_as": new_name,
            "name_kept": name_kept,
            "keep_name_requested": keep_name,
            "rename_note": rename_note,
            "tree_index_before": old_index,
            "tree_index_after": new_index,
            "tree_order_changed": tree_changed,
            "max_pose_difference_mm": drift,
            "colour_note": colour_note,
            "reference_path": resolved,
            "reference_note": reference_note,
        }

    def _replace_sentence(self, fact: dict[str, Any], path: str) -> str:
        """The single-instance reply, worded from the facts the swap measured."""
        if fact["name_kept"]:
            head = (
                f"Component '{fact['component']}' replaced IN PLACE from '{path}': "
                f"the fresh instance was inserted as '{fact['inserted_as']}', the "
                f"old one was removed, and the name was then set back to "
                f"'{fact['component']}' and read back (pose copied exactly, largest "
                f"difference {fact['max_pose_difference_mm']:.2e} mm; "
                f"{fact['colour_note']}).\n")
        else:
            head = (
                f"Component '{fact['component']}' replaced by "
                f"'{fact['replaced_by']}' from '{path}' (pose copied exactly, "
                f"largest difference {fact['max_pose_difference_mm']:.2e} mm; "
                f"{fact['colour_note']})."
                + (f" keep_name was asked for but the name was NOT restored: "
                   f"{fact['rename_note']} - catia_rename_component sets it by hand."
                   if fact["keep_name_requested"] else "")
                + "\n")
        if fact["reference_path"] is not None:
            reference_sentence = (
                f"  - read back, not assumed: the new instance references "
                f"'{fact['reference_path']}', which is the file you named; the "
                "assembly is self-contained only once every component has been "
                "replaced this way.\n")
        else:
            reference_sentence = (
                "  - the POSE was verified but the REFERENCE was not: "
                f"{fact['reference_note']}. Treat the assembly as still linked to "
                "the old file until catia_list_components(include_reference=true) "
                "shows otherwise.\n")
        tree_note = ""
        if fact.get("tree_order_changed"):
            tree_note = (
                f"  - TREE ORDER CHANGED: the rebuilt instance is appended and the "
                f"old one removed, so it now sits at index "
                f"{fact.get('tree_index_after')} (was "
                f"{fact.get('tree_index_before')}). catia_colorize_assembly hands "
                "out the palette IN TREE ORDER, so colours applied before this call "
                "no longer map to the same parts - re-apply with catia_set_color by "
                "instance name, or call catia_colorize_assembly again and check its "
                "mapping.\n")
        return (
            head
            + "Two things to know:\n"
            "  - any CONSTRAINT that referenced the old instance went with it: this "
            "is a rebuild, not a re-point (this build exposes no replace member). "
            "Re-create the constraints against the new instance.\n"
            + reference_sentence
            + tree_note
            + "Not saved yet: call catia_save_document."
        )

    def _copy_component(self, args: dict[str, Any]) -> str:
        """Repeat an existing component as instances of the same reference.

        ``Products.AddComponent(Reference)`` is the documented route and the only
        one measured to work: ``Selection.Copy`` + ``Paste`` fails and puts up a
        modal dialog ("this product does not have a valid type"), which is exactly
        the kind of interruption the isolated-insert work exists to avoid.
        """
        product = self._require_active_product()
        source = self._resolve_component(product, args["component_name"])
        count = int(args.get("count", 1))
        if count < 1:
            raise ArgumentRejected("count must be at least 1")

        products = product.Products
        before = products.Count
        try:
            reference = source.ReferenceProduct
        except Exception as exc:  # noqa: BLE001 - the classic dead link
            raise RuntimeError(
                f"'{source.Name}' has no reachable ReferenceProduct, so it cannot be "
                f"instantiated ({str(exc).splitlines()[0][:100]}). Reopen the part it "
                "points to, or re-insert it with catia_add_component."
            ) from exc
        try:
            part_number = str(source.PartNumber)
        except Exception:  # noqa: BLE001
            part_number = str(source.Name).rsplit(".", 1)[0]

        made = []
        for _ in range(count):
            try:
                fresh = products.AddComponent(reference)
            except Exception as exc:  # noqa: BLE001 - reported with what did happen
                raise RuntimeError(
                    f"CATIA refused instance {len(made) + 1} of {count} "
                    f"({str(exc).splitlines()[0][:120]}). {len(made)} instance(s) "
                    f"were added before it; the assembly now holds "
                    f"{products.Count} component(s), {before} before the call."
                ) from exc
            made.append(str(getattr(fresh, "Name", "?")))
        self.conn.refresh_display()

        instances = self._instances_of(product, part_number)
        msg = (
            f"Added {len(made)} instance(s) of '{part_number}' "
            f"({', '.join(made)}). They share one reference, so this is one part "
            f"with {len(instances)} instance(s) - {', '.join(instances)}. "
            f"Assembly now holds {products.Count} component(s) "
            f"({before} before)."
        )
        return success_result(
            "catia_copy_component",
            msg,
            data={"part_number": str(part_number), "added": list(made), "instances": list(instances), "count": int(products.Count)},
            modified=True,
        )

    @staticmethod
    def _instances_of(product: Any, part_number: str) -> list[str]:
        """Every component name in the assembly whose part is ``part_number``."""
        names = []
        try:
            products = product.Products
        except Exception:  # noqa: BLE001
            return names
        for i in range(1, products.Count + 1):
            component = products.Item(i)
            try:
                matches = str(component.PartNumber) == part_number
            except Exception:  # noqa: BLE001 - fall back to the name stem
                matches = str(component.Name).rsplit(".", 1)[0] == part_number
            if matches:
                try:
                    names.append(str(component.Name))
                except Exception:  # noqa: BLE001
                    continue
        return names

    def _no_active_assembly_text(self) -> str:
        """Why a component listing cannot be answered right now, and what is open."""
        name = "?"
        try:
            name = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - nothing active
            name = "none"
        open_products: list[str] = []
        try:
            docs = self.conn.documents
            for i in range(1, docs.Count + 1):
                doc = docs.Item(i)
                # By document TYPE, not by ".Product answers": a PartDocument
                # returns a Product stub, so probing the property listed 13
                # .CATPart files as "Open assemblies" and sent the caller to
                # activate documents that cannot hold components (reported
                # 2026-10-26). Same judgement, same helper as add_component.
                if self._is_product_document(doc):
                    open_products.append(str(doc.Name))
        except Exception:  # noqa: BLE001 - listing is best effort
            open_products = []
        if open_products:
            return (
                f"The active document is '{name}', a Part - a component list needs "
                "an assembly (Product) document to be active. Open assemblies: "
                + ", ".join(f"'{p}'" for p in open_products)
                + ". Activate one (catia_activate_document) and repeat."
            )
        return (
            f"The active document is '{name}', a Part - a component list needs an "
            "assembly (Product) document to be active, and no assembly is open. "
            "Open one with catia_open_document (or build one with "
            "catia_new_product), then list again."
        )

    #: One fact, one string: "is this instance fixed" cannot be read on this build.
    #: It is published in BOTH shapes of catia_list_components (names_only and the
    #: full listing) because the 2026-11-23 report looked at one of them and said
    #: the field was missing - a fact that lives in two places has to be one value.
    FIXED_STATE_NOTE = (
        "unknown - this build cannot read it. Probed on B30 2026-11-23: "
        "Product.IsFixed, Product.Move.IsFixed, Product.IsInactive, "
        "Product.IsRoot and Product.IsReference all raise. What DOES work is "
        "the assembly's own default: the FIRST component inserted is fixed by "
        "CATIA, every later one floats - and there is no call here that can "
        "change that, because a fixed component is a constraint and "
        "catia_fix_constraint refuses on this environment (AddMonoEltCst "
        "E_FAIL on 14 codes). Measured again on B30 2026-12-12 for the 2026-12-11 "
        "report's P2-1: Product.Connections('CATIAConstraints') raises "
        "'方法 Connections 失败' as well, so the constraint collection that IS the "
        "fix cannot even be reached - which is the same missing capability, and "
        "means the default above is stated by CATIA's documentation and NOT "
        "confirmed by this tool. `fixed_evidence` carries what can be read: the "
        "first child's index and name. Put the instance that must be fixed "
        "FIRST.")

    def _list_components(self, part_number: str | None = None,
                         names_only: bool = False,
                         include_color: bool = False,
                         include_reference: bool = False) -> str:
        """Every component with its placement, surviving broken links.

        One dead link used to abort the whole listing (reported 2026-10-24:
        "方法 PartNumber 失败" on a component whose part had been rebuilt), so a
        bad instance made the assembly impossible to diagnose AND impossible to
        fix. Each component is now read in its own try/except and reported as
        broken with the reason, and the rotation is published next to the
        translation - a placement is not a translation.
        """
        self.conn.ensure_connected()
        # A PartDocument HAS a Product (the part's own node in the tree) whose
        # Products collection is empty, so asking it for components answered
        # "No components in the active assembly" - which reads like "the assembly
        # is empty" when in fact no assembly was active at all (reported
        # 2026-10-26).
        try:
            self.conn.part_of(self.conn.active_document)
        except Exception:  # noqa: BLE001 - not a Part, i.e. the expected case
            pass
        else:
            raise PreconditionRejected(self._no_active_assembly_text())
        product = self.conn.get_active_product()
        products = product.Products

        components = []
        broken = 0
        per_part: dict[str, int] = {}
        wanted = (part_number or "").strip().casefold() or None
        for i in range(1, products.Count + 1):
            comp = products.Item(i)
            entry: dict[str, Any] = {"index": i}
            problems = []
            for key, getter in (("name", lambda c: str(c.Name)),
                                ("part_number", lambda c: str(c.PartNumber))):
                try:
                    entry[key] = getter(comp)
                except Exception as exc:  # noqa: BLE001 - reported per field
                    entry[key] = None
                    problems.append(f"{key}: {str(exc).splitlines()[0][:80]}")
            # Filter BEFORE reading the placement. The name and the part number are
            # cheap; the 12 numbers cost about 70 ms each, so filtering afterwards
            # made "list just P24" take 5 s on a 70-instance assembly (reported
            # 2026-10-26).
            if wanted is not None:
                stem = (entry.get("name") or "").rsplit(".", 1)[0].casefold()
                pn = (entry.get("part_number") or "").casefold()
                if wanted not in (stem, pn):
                    continue
            if not names_only:
                try:
                    matrix = self._position_components(comp.Position)
                    # NINE decimals, not three (2026-12-12 report, §6.2). Three
                    # decimals of a value that CATIA holds in the session's length
                    # unit is 1 mm of resolution when that unit is metres - the
                    # reporter's instance at (-47.809, -39.580, 147.313) mm read
                    # back as (-0.048, -0.05, 0.147), useless for a 1e-6 mm check.
                    # The number was always a double; only the rounding was lossy.
                    entry["position"] = {
                        "x": round(matrix[9], 9),
                        "y": round(matrix[10], 9),
                        "z": round(matrix[11], 9),
                    }
                    # A = the three axis images: columns 0/3/6, 1/4/7, 2/5/8.
                    entry["rotation"] = [
                        [round(matrix[0], 6), round(matrix[3], 6), round(matrix[6], 6)],
                        [round(matrix[1], 6), round(matrix[4], 6), round(matrix[7], 6)],
                        [round(matrix[2], 6), round(matrix[5], 6), round(matrix[8], 6)],
                    ]
                except Exception as exc:  # noqa: BLE001
                    entry["position"] = None
                    entry["rotation"] = None
                    problems.append(f"position: {str(exc).splitlines()[0][:80]}")
                try:
                    ref = comp.ReferenceProduct
                    _ = ref.Parent
                except Exception as exc:  # noqa: BLE001 - the classic dead link
                    problems.append(f"reference: {str(exc).splitlines()[0][:80]}")
                # The convention belongs to the rotation that sits next to it. In
                # names_only mode there is no rotation, so naming a convention
                # described something that was not in the reply (reported
                # 2026-10-26).
                entry["convention"] = "matrix"
            if include_reference:
                # The file the instance ACTUALLY points at. Nothing else answers
                # "is this assembly self-contained": the count and the pose are
                # both satisfied by an instance that silently resolved to a
                # different document (measured on B30 2026-11-08, see
                # catia_replace_component).
                ref_path, ref_why = self._reference_path(comp)
                entry["reference_path"] = ref_path
                if ref_why:
                    entry["reference_error"] = ref_why
            if problems:
                entry["broken"] = True
                entry["error"] = "; ".join(problems)
                broken += 1
            # PER-PART ordinal, not the position in this reply. `occurrence` is
            # what {"part_number": ..., "occurrence": n} resolves against, so a
            # full listing that numbered instances 1..70 made occurrence mean two
            # things: the 3rd component overall was reported as occurrence 3 but
            # resolving P02_motor with occurrence 3 found the THIRD motor, not the
            # one listed (reported 2026-10-26). `index` keeps the assembly
            # position, which is what a bare index resolves against.
            group = (entry.get("part_number") or "").strip() or \
                    (entry.get("name") or "").rsplit(".", 1)[0]
            per_part[group] = per_part.get(group, 0) + 1
            entry["occurrence"] = per_part[group]
            if include_color:
                # Opt-in: one Selection + VisProperties read per instance, which a
                # 70-instance assembly pays 70 times. The primitives are shared
                # with the colour tools (catia_mcp/colours.py) so the four-value
                # GetRealColor and its RGB-in-the-last-three layout are stated
                # once, not twice.
                try:
                    selection = self.conn.active_document.Selection
                    selection.Clear()
                    selection.Add(comp)
                    value = read_rgb(selection)
                    selection.Clear()
                except Exception as exc:  # noqa: BLE001 - one field, not the list
                    entry["color"] = None
                    entry["color_error"] = str(exc).splitlines()[0][:80]
                else:
                    entry["color"] = hex_of(value) if value is not None else None
                    entry["color_matches_default"] = is_default(value, instance=True)
            components.append(entry)

        # An empty assembly answers with the SAME shape as a full one. Returning
        # the bare string "No components in the active assembly" made the reply's
        # type depend on the data, so `resp["components"]` worked until the day
        # the product was empty and then raised (reported 2026-10-28, called out
        # as the second instance of one pattern, the first being
        # catia_list_features).
        if not components:
            payload: dict[str, Any] = {
                "components": [],
                "count": 0,
                "occurrence_scope": "per_part",
                "fixed_state": self.FIXED_STATE_NOTE,
                "note": ("the active assembly holds no component, so this is an "
                         "empty list and not a failure - add one with "
                         "catia_add_component"),
            }
            if names_only:
                payload["read"] = ("index, name, part_number, occurrence and fixed "
                                   "only")
            else:
                payload["convention"] = "matrix"
            return success_result(
                "catia_list_components",
                "0 component(s) in the active assembly.",
                data=payload,
                modified=False,
            )
        # Same shape in both branches, and the same rule for the convention key:
        # it is present exactly when a rotation is present. A caller that knows
        # names_only was asked for can rely on that instead of guessing whether
        # "matrix" describes something.
        payload: dict[str, Any] = {"components": components, "count": len(components),
                                   "occurrence_scope": "per_part"}
        # WHAT UNIT 'position' IS IN. It is CATIA's own Position, which is
        # expressed in the SESSION's length unit - a global option that no API
        # reads on this build (measured 2026-12-12: SettingControllers.Count=84
        # but Item(i) raises, and no Document/Part/Product attribute names it).
        # B30 returns millimetres; the 2026-12-12 report's machine returned
        # metres, which is why its positions looked 1000x small and had 1 mm of
        # resolution. Saying which is what stops the next caller reading a
        # metre-valued number as a millimetre one.
        payload["position_unit"] = (
            "CATIA's Position, in this session's length unit - mm on B30 (writing "
            "(-50,-40,140) reads back exactly that), and metres on the machine "
            "behind the 2026-12-12 report (its 20 mm-wide instance read 0.02). It "
            "cannot be detected: the option is not exposed to automation. The "
            "measurement tools take position_unit= so a caller who knows can say.")
        # "IS THIS INSTANCE FIXED?" CANNOT BE ANSWERED ON THIS BUILD, and saying
        # so once is better than a field that is silently missing. Measured on B30
        # 2026-11-23: Product.Visibility, Product.IsFixed, Product.IsInactive,
        # Product.IsRoot, Product.IsReference and Product.Move.IsFixed all raise
        # ("Item.IsFixed" / "<unknown>.IsFixed"), and a fixed instance is
        # represented by a constraint that catia_fix_constraint cannot create here
        # either (AddMonoEltCst E_FAIL on 14 codes). The 2026-11-23 report asked
        # for this field three times in one paragraph; `fixed: null` plus this note
        # is the honest answer, and it stops the next caller looking.
        for entry in components:
            entry["fixed"] = None
        payload["fixed_state"] = self.FIXED_STATE_NOTE
        # THE TREE POSITION IS THE ONLY EVIDENCE THIS BUILD CAN GIVE (2026-12-11
        # report, P2-1). The reporter rebuilt a whole assembly to control which
        # instance is fixed and then had no way to check the result. `fixed` stays
        # null because nothing reads it, but WHICH instance sits first IS
        # readable, and that is the term the rule is stated in - so it is
        # published rather than left for the caller to count.
        first = components[0]
        payload["fixed_evidence"] = {
            "first_child_index": first.get("index"),
            "first_child_name": first.get("name"),
            "reading": ("tree position, NOT a reading of the fix state"),
            "why": ("CATIA's documented default is that the first inserted "
                    "instance is fixed; this build cannot confirm it (IsFixed "
                    "raises, and Product.Connections('CATIAConstraints') raises, "
                    "measured 2026-12-12). Compare the name above with the "
                    "instance you inserted first - that comparison is the "
                    "verification this build allows, and it is the one the "
                    "2026-12-11 report had to do by rebuilding the assembly."),
        }
        if broken:
            # The repair is ONE call per part, not one per instance (2026-11-21
            # report P1-11: 8 broken instances meant 8 calls, each of which then
            # lost its instance name and needed a ninth). The prose names the
            # call; `broken_by_part` is there so a caller does not have to parse
            # the prose to build it - the same rule as every other listing here.
            by_part: dict[str, list[str]] = {}
            unnamed = 0
            for entry in components:
                if not entry.get("broken"):
                    continue
                name = entry.get("name")
                if not name:
                    # A broken instance whose NAME could not be read cannot be
                    # named in a repair call, so it is counted, not listed.
                    unnamed += 1
                    continue
                stem = entry.get("part_number") or name.rsplit(".", 1)[0]
                by_part.setdefault(stem, []).append(name)
            payload["broken"] = broken
            payload["broken_instances"] = [e.get("name") for e in components
                                           if e.get("broken") and e.get("name")]
            payload["broken_by_part"] = by_part
            if not by_part:
                payload["note"] = (
                    f"{broken} component(s) are broken, but not one of them could "
                    "even be NAMED (its Name read failed too), so no repair call "
                    "can address them. They can still be reached by index; a "
                    "catia_rename_component makes the tree addressable again.")
            else:
                first_names = next(iter(by_part.values()))
                payload["note"] = (
                    "Components marked broken cannot resolve their part - the file "
                    "was rebuilt (a new internal document id) or moved. Their poses "
                    "are still readable, so repairing them is one call per PART, "
                    "not one per instance: catia_replace_component(component_name=["
                    + ", ".join(f"'{n}'" for n in first_names)
                    + "], file_path='<the current .CATPart of that part>', "
                    "keep_name=true) inserts a fresh instance, copies the old pose "
                    "onto it, removes the broken one and takes its name back. "
                    "Reopening the assembly does NOT mend them. Parts involved: "
                    + ", ".join(f"{part} ({len(names)})"
                                for part, names in by_part.items())
                    + "."
                    + (f" {unnamed} further broken instance(s) could not even be "
                       "named, so they are not in that call." if unnamed else "")
                )
        if names_only:
            # `fixed` is in every entry in BOTH shapes; it is `null` because it
            # cannot be read (see FIXED_STATE_NOTE). Omitting the key in this
            # shape is what made the report say the field did not exist.
            for entry in components:
                entry.setdefault("fixed", None)
            payload["read"] = ("index, name, part_number, occurrence and fixed "
                               "only - no position, no rotation, no broken-link "
                               "check, so no 'convention' anywhere in this reply")
        else:
            payload["convention"] = "matrix"
        # Always an object, never a bare list: a caller that has to branch on the
        # SHAPE of a listing before it can read it will one day branch wrong (the
        # same drift the 2026-10-25 reports describe for plan results).
        return success_result(
            "catia_list_components",
            f"{len(components)} component(s) in the active assembly.",
            data=payload,
            modified=False,
        )

    def _list_constraints(self) -> str:
        product = self.conn.get_active_product()
        # On B30/B32 the constraint collection is not reachable at all:
        # Product.Connections('CATIAConstraints') raises '方法 Connections 失败'
        # (measured B30 2026-12-12, and the 2026-12-12 B32 report §2.2 again).
        # This used to escape as a bare COM_ERROR, which also answers "before
        # reading that as a bad name, check the session" — about a build where
        # the collection itself is missing. A read-only query has two honest
        # answers and must not merge them: "read it, here they are" and
        # "cannot read it on this build". Returning `count: 0` for the second
        # would say the assembly holds no constraint, which is a claim this
        # tool cannot make (2026-12-12 report §2.4-2 asked for exactly this).
        try:
            constraints = product.Connections("CATIAConstraints")
        except Exception as error:  # noqa: BLE001 - reported, not swallowed
            unreadable_payload = {
                "constraints": [],
                "count": None,
                "readable": False,
                "note": (
                    "this build cannot read the constraint collection, so the "
                    "assembly's constraints are UNKNOWN — not zero. "
                    "Product.Connections('CATIAConstraints') answered: "
                    f"{error}. Assembly constraints are unavailable on this "
                    "environment (AddMonoEltCst E_FAIL on 14 codes), which is "
                    "why the collection cannot be reached; use "
                    "catia_list_components for the placements, which is what a "
                    "table-built assembly actually consists of."
                ),
            }
            return success_result(
                "catia_list_constraints",
                "Constraint collection is unreadable on this CATIA build (count unknown).",
                data=unreadable_payload,
                modified=False,
            )

        cst_list = []
        for i in range(1, constraints.Count + 1):
            cst = constraints.Item(i)
            info = {
                "index": i,
                "name": cst.Name,
                "type": cst.Type if hasattr(cst, "Type") else "unknown",
            }
            try:
                info["status"] = "resolved" if cst.Status == 0 else "broken"
            except Exception:
                pass
            cst_list.append(info)

        # Same rule, and this one was worse: a full assembly answered with a
        # bare LIST and an empty one with a STRING, so the shape changed twice.
        payload: dict[str, Any] = {"constraints": cst_list, "count": len(cst_list),
                                   "readable": True}
        if not cst_list:
            payload["note"] = ("the active assembly holds no constraint - an empty "
                               "list, not a failure")
        return success_result(
            "catia_list_constraints",
            f"{len(cst_list)} constraint(s) in the active assembly.",
            data=payload,
            modified=False,
        )
