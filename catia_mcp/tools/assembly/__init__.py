"""Assembly tools subpackage for CATIA V5.

Product/Assembly management: add components, constraints (Fix, Coincidence,
Contact, Offset, Angle), move components, alignment solver, audit, and
manage the product tree.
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
from catia_mcp.tools.assembly.audit import AssemblyAuditMixin
from catia_mcp.tools.assembly.components import AssemblyComponentsMixin
from catia_mcp.tools.assembly.constraints import AssemblyConstraintsMixin
from catia_mcp.tools.assembly.helpers import (
    POSES_SCRIPT,
    POSITION_SCRIPT,
    AssemblyHelpersMixin,
    assemblies_referencing,
    batch_positions,
    position_components,
)
from catia_mcp.tools.assembly.placement import AssemblyPlacementMixin


class AssemblyTools(
    AssemblyHelpersMixin,
    AssemblyComponentsMixin,
    AssemblyConstraintsMixin,
    AssemblyPlacementMixin,
    AssemblyAuditMixin,
):
    """Manages CATIA V5 Product/Assembly operations."""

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
                        "verify_overlaps": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Run Stage 2 exact triangle-mesh narrow-phase checks on "
                                "AABB-overlapping / touching / near pairs to distinguish "
                                "TRUE_INTERFERENCE from NOMINAL_FIT and AABB-only false positives."
                            ),
                        },
                        "interference_tol_mm": {
                            "type": "number",
                            "default": 0.05,
                            "minimum": 0,
                            "description": (
                                "Penetration depth tolerance (mm) for Stage 2 narrow-phase "
                                "checks. Crossing meshes whose estimated penetration depth "
                                "is <= this value are classified as 'nominal_fit' instead "
                                "of 'true_interference' (absorbs STL chordal sagitta on "
                                "same-diameter shaft/bore mates). Pass 0 for strict checking."
                            ),
                        },
                        "report_path": {
                            "type": "string",
                            "description": (
                                "Optional path (.md or .json) to write the formatted "
                                "assembly audit report atomically."
                            ),
                        },
                        "bom_csv_path": {
                            "type": "string",
                            "description": (
                                "Optional path (.csv) to export the grouped BOM table "
                                "atomically (part_number, quantity, volumes, masses, instances)."
                            ),
                        },
                        "interference_closeup_dir": {
                            "type": "string",
                            "description": (
                                "Optional directory to save Top-K tree-free red-vs-blue "
                                "closeup screenshots isolating TRUE_INTERFERENCE pairs. "
                                "Visibility and colors are restored afterwards. Omit to "
                                "keep the audit 100% read-only."
                            ),
                        },
                        "interference_closeup_top_k": {
                            "type": "integer",
                            "default": 3,
                            "minimum": 1,
                            "maximum": 10,
                            "description": (
                                "Maximum number of deepest TRUE_INTERFERENCE pairs to "
                                "capture when interference_closeup_dir is supplied."
                            ),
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

__all__ = [
    "AssemblyTools",
    "POSES_SCRIPT",
    "POSITION_SCRIPT",
    "assemblies_referencing",
    "batch_positions",
    "position_components",
]
