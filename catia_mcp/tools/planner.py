"""Run a whole build plan in a single tool call, with geometric assertions.

Why this exists
---------------
Every MCP tool call is one round trip through the agent. Building one revolved
part from a spec takes 4-8 calls (sketch, close, revolve, close surface,
pocket...), so a 9-part assembly costs dozens of round trips and the model is
irreproducible: the recipe lives in the conversation, not in an artefact.

``catia_run_plan`` takes the recipe as data — a list of ``{tool, args}`` steps —
executes it serially on the worker thread, then verifies the result against
expected geometry. The expectations are the point: a volume check alone lets a
part grow an isolated boss, cut a pocket the wrong way, or drill a hole into
air without changing the volume by more than a rounding error. Face/edge/vertex
counts and the centre of gravity catch those.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from catia_mcp.connection import CATIAConnection
from catia_mcp.results import CodedError
from catia_mcp.results import ArgumentRejected, PreconditionRejected
from catia_mcp.results import reject_validation
from catia_mcp.results import failure_code as shared_failure_code
from catia_mcp.topo_search import topology_cells

#: Result text longer than this is truncated in the per-step report, so a plan
#: with fifty steps does not return a megabyte of chatter.
MAX_RESULT_CHARS = 600


def _failure_code(message: str, error: BaseException | None = None) -> str:
    """Kept as the planner's name for the shared classifier.

    The table lives in ``catia_mcp.results.failure_code`` because it used to live
    HERE only: a failed step read the message while a bare call read the
    exception type, so one failed pad answered ``NO_MATERIAL`` in a plan and
    ``COM_ERROR`` on its own (reported 2026-10-28). Two paths, one table.
    """
    return shared_failure_code(message, error)


class PlannerTools:
    """Batch executor for build plans and CrossCAD-IR graphs."""

    NO_SESSION = frozenset({"catia_execute_ir", "catia_export_ir"})

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        self._router: dict[str, Any] | None = None
        self._schemas: dict[str, dict[str, Any]] | None = None

    def bind(self, router: dict[str, Any]) -> None:
        """Give the planner access to every registered tool module."""
        self._router = router
        self._schemas = None

    @staticmethod
    def _export_schema_versions() -> tuple[str, ...]:
        from catia_mcp.crosscad.exporter import SUPPORTED_EXPORT_SCHEMA_VERSIONS

        return SUPPORTED_EXPORT_SCHEMA_VERSIONS

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        _ir_versions = ", ".join(
            v.split("/", 1)[-1] for v in self._export_schema_versions()
        )
        return [
            {
                "name": "catia_run_plan",
                "description": (
                    "Execute a build plan as one call: an ordered list of {tool, args} steps "
                    "(any catia_* tool except this one), followed by optional geometric "
                    "assertions. Returns per-step outcomes plus measured volume, area, "
                    "face/edge/vertex counts and centre of gravity compared against the "
                    "expected values. Use it to make a build reproducible instead of "
                    "replaying dozens of individual calls. "
                    "NOT nestable: 'catia_run_plan' and 'catia_measure_topology' - a plan "
                    "containing either is rejected before any step runs, with the step "
                    "number and the tool named (a topology count is already part of the "
                    "measurements, and nesting a plan gives nothing but ambiguity). "
                    "Every step's args are validated against that tool's own schema "
                    "before the first step runs: a missing argument comes back as "
                    "code BAD_ARGS with details[{step, tool, missing, path, schema}], "
                    "not as a KeyError halfway through the model."
                ),
                "inputSchema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "steps": {
                            "type": "array",
                            "description": "Ordered steps; each is {tool, args, id?}",
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "properties": {
                                    "tool": {"type": "string"},
                                    "args": {"type": "object"},
                                    "id": {
                                        "type": "string",
                                        "description": (
                                            "Optional unique label echoed back in the "
                                            "report and referenceable by later steps "
                                            "as '$<id>.data.<path>', '$<id>.created.0', "
                                            "or '$<id>.result' (e.g. sketch_name: "
                                            "'$sk.created.0')"
                                        ),
                                    },
                                    "measure": {
                                        "type": "boolean",
                                        "default": False,
                                        "description": (
                                            "Measure the active part after THIS step "
                                            "and store it in the step's report as "
                                            "'measurements'. That is how a plan that "
                                            "builds several parts keeps one volume "
                                            "per part without thirty separate calls."
                                        ),
                                    },
                                },
                                "required": ["tool"],
                            },
                        },
                        "expect": {
                            "anyOf": [
                                {"type": "object"},
                                {"type": "array", "items": {"type": "object"}},
                            ],
                            "description": (
                                "Assertions measured after the last step. An object "
                                "checks the last active document. A LIST checks one "
                                "entry each, and any entry carrying "
                                "'document': 'P06' is measured on THAT open document - "
                                "so one plan can build thirty parts and assert all "
                                "thirty (reported 2026-10-25: a merged plan returned "
                                "only the last part's numbers)."
                            ),
                            "additionalProperties": False,
                            "properties": {
                                "document": {
                                    "type": "string",
                                    "description": (
                                        "Measure this OPEN document instead of the "
                                        "active one (alias: doc)."
                                    ),
                                },
                                "doc": {"type": "string",
                                        "description": "Alias of 'document'."},
                                "volume_mm3": {"type": "number"},
                                "volume_tolerance_pct": {"type": "number", "default": 1.0},
                                "area_mm2": {"type": "number"},
                                "area_tolerance_pct": {"type": "number", "default": 1.0},
                                "faces": {"type": "integer"},
                                "edges": {"type": "integer"},
                                "vertices": {"type": "integer"},
                                "cog": {
                                    "type": "array",
                                    "items": {"type": "number"},
                                    "description": "Expected centre of gravity (local, mm)",
                                },
                                "cog_tolerance_mm": {"type": "number", "default": 0.5},
                                "saved": {
                                    "type": "boolean",
                                    "description": (
                                        "Assert that the document has NO UNSAVED "
                                        "CHANGES (Document.Saved) when the plan "
                                        "finishes. This is the assertion that "
                                        "catches the 2026-12-04 report's failure: "
                                        "'expect.volume_mm3' is measured on the "
                                        "MODEL, which lives in memory, so a plan "
                                        "that built the part and never saved it "
                                        "passes every volume assertion while the "
                                        ".CATPart on disk still holds only the empty "
                                        "part catia_new_part wrote. Measured on B30 "
                                        "2026-12-04: after a pad, Document.Saved is "
                                        "false; close without saving and reopen and "
                                        "the part is empty ('holds no solid')."
                                    ),
                                },
                            },
                        },
                        "auto_save": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Save every document the plan touched, after the "
                                "LAST step, when the plan succeeded. On by default "
                                "because a plan's assertions measure the MODEL, and "
                                "an unsaved model is a file that looks finished and "
                                "is empty: the 2026-12-04 report built 16 parts this "
                                "way, passed every volume assertion, and found 11 of "
                                "them empty on disk - one assembly then held six "
                                "instances of an empty part. A plan that FAILED is "
                                "never saved (that would commit a half-built model); "
                                "it says so instead. A document with no path "
                                "(defer_save=true) cannot be saved and is reported "
                                "as 'no_path'. data.saved lists every document with "
                                "its outcome, and the reply's first sentence says "
                                "how many still have unsaved changes."
                            ),
                        },
                        "plan_file": {
                            "type": "string",
                            "description": (
                                "Read the plan from this JSON file instead of from "
                                "the call's own payload: either {'steps': [...], "
                                "'expect': {...}} or a bare list of steps. For a plan "
                                "too long to pass through a client's tool-call "
                                "payload - the 2026-12-04 report's 5-6 KB plan was "
                                "refused twice by the bridge and only ran through "
                                "the stdio client's --script file (A7). 'steps' and "
                                "'plan_file' are alternatives; the file wins if both "
                                "are given, and the reply says which was read. "
                                "Relative paths are resolved against the server's "
                                "working directory."
                            ),
                        },
                        "measure": {
                            "type": "boolean",
                            "default": True,
                            "description": "Measure the part even when `expect` is absent",
                        },
                        "stop_on_error": {
                            "type": "boolean",
                            "default": True,
                            "description": "Abort the remaining steps after the first failure",
                        },
                        "skip_on_no_material": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Treat a step that cut NOTHING (code NO_MATERIAL) as "
                                "skipped instead of as the end of the plan. Off by "
                                "default, because a cut with no material usually "
                                "means the profile is in the wrong place. On, a "
                                "243-step plan whose third cut lands beside the "
                                "material finishes the other 240 steps instead of "
                                "returning nine, and the skipped steps are listed in "
                                "data.skipped_steps with the reason. WHAT IT DOES "
                                "NOT FIX: the rolled-back feature and its sketch are "
                                "gone, so a LATER step that names that sketch will "
                                "fail on its own - this keeps the plan moving, it "
                                "does not put the cut back (2026-12-06 report, P0-2)."
                            ),
                        },
                        "summary": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Return only the steps that FAILED, plus the totals "
                                "and the final measurement. A 285-step plan "
                                "otherwise answers with 285 step records, which is "
                                "more than most clients will pass through - and the "
                                "two failed steps end up inside the truncation, "
                                "which costs a re-run of the whole plan to find "
                                "them (reported 2026-10-31). 'executed', "
                                "'measurements' and 'assertions' are unaffected; "
                                "data.steps_omitted says how many records were "
                                "left out."
                            ),
                        },
                        "dry_run": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Validate the plan without executing it. SINCE "
                                "0.3.126 this runs the tools' own semantic checks "
                                "as well as the argument schemas: a step that "
                                "would die on 'major (5.2) is shorter than minor "
                                "(5.8)' is now refused here, before anything is "
                                "built. Before that, dry_run answered PLAN_VALID "
                                "for a plan that then failed at step 10 of 21 after "
                                "nine steps had put geometry in the model (reported "
                                "2026-11-14, P1-1). The rules are declared by the "
                                "tools themselves (PRE_CHECKS), so this cannot "
                                "disagree with what a tool enforces; a tool without "
                                "one is checked against its schema only. "
                                "data.semantic_checks says how many steps were "
                                "checked that way, so an empty answer is not read "
                                "as 'every tool was checked'."
                            ),
                        },
                        "rollback": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "If a step fails, DELETE WHAT THE PLAN ALREADY "
                                "BUILT, newest first, and report which names went "
                                "and which could not. Off by default: a plan that "
                                "failed may still be worth keeping so the next call "
                                "can continue instead of rebuilding - that is what "
                                "the 2026-11-14 report did, and it took 12 manual "
                                "steps to avoid colliding with its own leftovers. "
                                "WHAT IT DOES NOT DO: it does not undo a step's "
                                "partial work inside one feature, and it cannot "
                                "delete what CATIA keeps by dependency - those are "
                                "reported in data.rollback.left, never silently "
                                "left out. The yes/no is read back from the tree, "
                                "so 'deleted' in the reply means the name is gone "
                                "now, not that a call returned without an error. "
                                "created_features is reported whether or not this "
                                "is set."
                            ),
                        },
                    },
                    "anyOf": [
                        {"required": ["steps"]},
                        {"required": ["plan_file"]},
                    ],
                },
            },
            {
                "name": "catia_measure_topology",
                "description": (
                    "Count faces, edges and vertices of the active part. These counts are "
                    "the cheapest guard against a part that has the right volume but the "
                    "wrong shape: an isolated boss, an inverted pocket or a hole drilled "
                    "into air all leave the volume nearly unchanged while changing the "
                    "topology. Pass 'document' to count another OPEN part by name without "
                    "activating it - the same argument catia_get_inertia and "
                    "catia_get_bounding_box take, and the reason checking nine parts used "
                    "to cost nine open + activate pairs (reported 2026-10-25). A part "
                    "that exists only as a component of an open assembly is not in "
                    "Documents and cannot be counted this way: open it first. "
                    "'include_vertex_points=true' adds the coordinates behind the "
                    "vertex count - the counted ones and, separately by reason, "
                    "the construction cells the counting rule dropped. That is "
                    "what settles a count that disagrees with another kernel: on "
                    "the 2026-11-21 report's P01 (33 faces / 65 edges matching, "
                    "30 vertices against the source's 33) the 26 dropped "
                    "sketch-wire corners were all at least 5.0 mm from every "
                    "counted vertex, so the rule was not merging coincident "
                    "corners - the totals alone could not show that."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "document": {
                            "type": "string",
                            "description": (
                                "Name or stem of an open document to measure "
                                "(e.g. 'P01' or 'P01.CATPart'). Default: the "
                                "active document."
                            ),
                        },
                        "include_vertex_points": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Add 'vertex_points' (the counted vertices, mm, 4 "
                                "decimals) and 'construction_vertex_points' (the "
                                "dropped cells grouped by reason). One batched "
                                "read - measured at 424 ms for 335 points - so it "
                                "is off by default. Truncated at 500 points with "
                                "'vertex_points_truncated' saying so; the count "
                                "itself is never truncated."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_execute_ir",
                "description": (
                    "Validate, compile offline, and execute a CrossCAD-IR Layer 1 "
                    f"graph (crosscad-ir/{_ir_versions}, parts and assemblies) on CATIA V5 with deterministic "
                    "direction basis (auto_flip=False), S0/S1 rollback hard assertions, "
                    "optional final_reload save/close/reopen verification, and "
                    "crosscad_ir.baseline.compare(). Rejects invalid or GAP graphs "
                    "offline without touching CATIA (native_called=false)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "ir": {
                            "type": "object",
                            "description": "Inline CrossCAD-IR JSON object (mutually exclusive with ir_file).",
                        },
                        "ir_file": {
                            "type": "string",
                            "description": "Path to .ir.json or .analysis.json (<= 16 MiB; mutually exclusive with ir).",
                        },
                        "base_dir": {
                            "type": "string",
                            "description": "Optional base directory for resolving assembly child IR paths.",
                        },
                        "baseline": {
                            "type": "object",
                            "description": "Optional SI baseline dict to compare against after execution.",
                        },
                        "baseline_file": {
                            "type": "string",
                            "description": "Optional path to a CrossCAD SI baseline JSON file.",
                        },
                        "baseline_tier": {
                            "type": "string",
                            "enum": ["core_strict", "approximated"],
                            "default": "core_strict",
                        },
                        "model_name": {
                            "type": "string",
                            "description": "Optional PartNumber for the newly created CATPart.",
                        },
                        "verify_mode": {
                            "type": "string",
                            "enum": ["final_reload", "memory"],
                            "default": "final_reload",
                        },
                        "allow_partial": {
                            "type": "boolean",
                            "default": False,
                            "description": "When true, execute supported Batch-1 nodes as transfer_tier='hybrid'.",
                        },
                        "create_part": {
                            "type": "boolean",
                            "default": True,
                            "description": "Create a new CATPart before executing (default true).",
                        },
                        "save_path": {
                            "type": "string",
                            "description": "Optional .CATPart output path to keep after execution.",
                        },
                        "keep_open": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Keep created/reloaded document open after returning "
                                "(default false closes after final_reload so CATIA_OPEN_DOCS stays 0)."
                            ),
                        },
                    },
                    "required": [],
                },
            },
            {
                "name": "catia_export_ir",
                "description": (
                    "Export the active .CATPart (PartBody feature tree) or .CATProduct "
                    "(recursive multi-level sub-assemblies, row_major poses, datum plane "
                    "and BRep face/axis CATIAConstraints mates) "
                    "to a validated CrossCAD-IR Layer 1 graph (units='meters', "
                    "source_cad='catia', extrude_direction_basis='sketch_frame') using "
                    "exact GetAbsoluteAxisData frames, CATScript 2D sketch geometry, "
                    "and geometric anchors. Optionally emits a sibling .baseline.json "
                    "or crosscad-package/1 directory. Self-validates via "
                    "crosscad_ir.validate() before writing."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "output_path": {
                            "type": "string",
                            "description": "Optional output file path (.ir.json) or package directory.",
                        },
                        "format": {
                            "type": "string",
                            "enum": ["ir", "package"],
                            "default": "ir",
                        },
                        "schema_version": {
                            "type": "string",
                            "enum": list(self._export_schema_versions()),
                            "default": "crosscad-ir/1.1",
                        },
                        "include_baseline": {
                            "type": "boolean",
                            "default": True,
                            "description": "Measure and include SI baseline (inertia + tight_bbox_m).",
                        },
                    },
                    "required": [],
                },
            },
        ]

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        match tool_name:
            case "catia_run_plan":
                return self._run_plan(arguments)
            case "catia_execute_ir":
                from catia_mcp.crosscad.executor import execute_ir

                if self._router is None:
                    raise CodedError(
                        "Planner router is not bound; cannot execute CrossCAD-IR.",
                        code="INTERNAL_ERROR",
                        stage="validate",
                        modified=False,
                    )
                return execute_ir(self.conn, self._router, arguments)
            case "catia_export_ir":
                from catia_mcp.crosscad.exporter import export_part_to_ir

                return export_part_to_ir(self.conn, self._router, arguments)
            case "catia_measure_topology":
                return json.dumps(
                    self._count_topology(arguments.get("document"),
                                         bool(arguments.get("include_vertex_points",
                                                            False))),
                    indent=2, ensure_ascii=False)
            case _:
                raise ArgumentRejected(f"Unknown planner tool: {tool_name}")

    # ---- step output references ($<step_id>.<data|created|result>...) -------
    _STEP_REF_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_-]*)\.([A-Za-z0-9_.\-]+)")
    _STEP_REF_ROOTS = ("data", "created", "result")

    @classmethod
    def _iter_step_refs(cls, value: Any) -> list[tuple[str, str]]:
        """Return every (step_id, path) placeholder found inside args."""
        found: list[tuple[str, str]] = []
        if isinstance(value, str):
            for match in cls._STEP_REF_RE.finditer(value):
                found.append((match.group(1), match.group(2)))
        elif isinstance(value, dict):
            for item in value.values():
                found.extend(cls._iter_step_refs(item))
        elif isinstance(value, list):
            for item in value:
                found.extend(cls._iter_step_refs(item))
        return found

    @classmethod
    def _has_step_ref(cls, value: Any) -> bool:
        return bool(cls._iter_step_refs(value))

    @classmethod
    def _resolve_step_ref_path(cls, outputs: dict[str, dict[str, Any]],
                               ref_id: str, path: str) -> Any:
        if ref_id not in outputs:
            known = sorted(outputs.keys())
            raise CodedError(
                f"step '{ref_id}' has no recorded output (available: {known})",
                code="UNRESOLVED_STEP_REFERENCE", stage="execute", modified=False)
        current: Any = outputs[ref_id]
        parts = path.split(".")
        if parts[0] not in cls._STEP_REF_ROOTS:
            raise CodedError(
                f"root '{parts[0]}' is invalid; use one of {cls._STEP_REF_ROOTS}",
                code="UNRESOLVED_STEP_REFERENCE", stage="execute", modified=False)
        for segment in parts:
            if isinstance(current, dict):
                if segment not in current:
                    raise CodedError(
                        f"key '{segment}' not found (available: "
                        f"{sorted(current.keys())[:12]})",
                        code="UNRESOLVED_STEP_REFERENCE", stage="execute",
                        modified=False)
                current = current[segment]
            elif isinstance(current, list):
                if not segment.isdigit():
                    raise CodedError(
                        f"list index '{segment}' must be a non-negative integer",
                        code="UNRESOLVED_STEP_REFERENCE", stage="execute",
                        modified=False)
                idx = int(segment)
                if idx < 0 or idx >= len(current):
                    raise CodedError(
                        f"list index {idx} out of range (length {len(current)})",
                        code="UNRESOLVED_STEP_REFERENCE", stage="execute",
                        modified=False)
                current = current[idx]
            else:
                raise CodedError(
                    f"cannot descend into '{segment}' on {type(current).__name__}",
                    code="UNRESOLVED_STEP_REFERENCE", stage="execute",
                    modified=False)
        return current

    @classmethod
    def _resolve_step_args(cls, value: Any,
                           outputs: dict[str, dict[str, Any]]
                           ) -> tuple[Any, bool]:
        """Recursively resolve ``$<id>.<path>`` placeholders inside ``value``."""
        if isinstance(value, str):
            whole = cls._STEP_REF_RE.fullmatch(value)
            if whole is not None:
                ref_id, path = whole.group(1), whole.group(2)
                return cls._resolve_step_ref_path(outputs, ref_id, path), True
            changed = False

            def repl(match: re.Match[str]) -> str:
                nonlocal changed
                changed = True
                resolved = cls._resolve_step_ref_path(
                    outputs, match.group(1), match.group(2))
                return str(resolved)

            return cls._STEP_REF_RE.sub(repl, value), changed
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            changed = False
            for key, item in value.items():
                resolved, item_changed = cls._resolve_step_args(item, outputs)
                out[key] = resolved
                changed = changed or item_changed
            return out, changed
        if isinstance(value, list):
            out_list: list[Any] = []
            changed = False
            for item in value:
                resolved, item_changed = cls._resolve_step_args(item, outputs)
                out_list.append(resolved)
                changed = changed or item_changed
            return out_list, changed
        return value, False

    # ---- plan execution -----------------------------------------------------
    def _validate_steps(self, steps: list[dict[str, Any]]) -> list[str]:
        if self._router is None:
            raise CodedError("Planner is not bound to the tool router", code="INTERNAL_ERROR", stage="validate", modified=False)
        problems: list[str] = []
        # 0.3.68: remember which problems are literally "the tool does not read
        # that argument", so the refusal can publish the SAME code a bare call
        # answers (UNKNOWN_ARGUMENT) beside its own INVALID_PLAN. Reported
        # 2026-11-05 (P3): the behaviour matched, the code did not, so a caller
        # branching on `code` took two paths for one mistake.
        self._unknown_argument_problems = 0
        seen_ids: set[str] = set()
        for index, step in enumerate(steps, start=1):
            tool = step.get("tool")
            if not tool:
                problems.append(f"step {index}: missing 'tool'")
                continue
            if tool in {"catia_run_plan", "catia_measure_topology", "catia_execute_ir", "catia_export_ir"}:
                problems.append(f"step {index}: '{tool}' cannot be nested")
                continue
            if tool not in self._router:
                problems.append(f"step {index}: unknown tool '{tool}'")
                continue
            step_id = step.get("id")
            if step_id is not None and str(step_id) != "":
                sid = str(step_id)
                if sid in seen_ids:
                    problems.append(f"step {index}: duplicate step id '{sid}'")
            args = step.get("args") or {}
            for ref_id, path in self._iter_step_refs(args):
                root = path.split(".", 1)[0]
                if root not in self._STEP_REF_ROOTS:
                    problems.append(
                        f"step {index}: reference '${ref_id}.{path}' has invalid "
                        f"root '{root}' (use one of {', '.join(self._STEP_REF_ROOTS)})")
                if ref_id not in seen_ids:
                    problems.append(
                        f"step {index}: reference '${ref_id}.{path}' targets "
                        f"unknown or non-preceding step id '{ref_id}'")
            if step_id is not None and str(step_id) != "":
                seen_ids.add(str(step_id))
            # The same check the server makes for a bare call, applied to a step:
            # without it a plan could pass an argument the tool never reads and
            # get a plan of successful, wrong steps back. Plan validation is the
            # only place a dry run can catch it, so it belongs here rather than
            # at execution time (reported 2026-10-31, P2).
            schema = self._tool_schemas().get(tool) or {}
            props = schema.get("properties")
            if isinstance(props, dict):
                unknown = [key for key in args if key not in props]
                if unknown:
                    self._unknown_argument_problems += 1
                    problems.append(
                        f"step {index}: {tool} does not read "
                        f"{', '.join(repr(k) for k in sorted(unknown))} - it takes "
                        f"{', '.join(sorted(props)) or 'no arguments'}")
        return problems

    def _tool_schemas(self) -> dict[str, dict[str, Any]]:
        """Every registered tool's inputSchema, keyed by tool name."""
        if self._schemas is not None:
            return self._schemas
        schemas: dict[str, dict[str, Any]] = {}
        modules = {}
        for module in (self._router or {}).values():
            modules[id(module)] = module
        for module in modules.values():
            try:
                definitions = module.get_tool_definitions()
            except Exception:  # noqa: BLE001 - a schema is a courtesy
                continue
            for definition in definitions:
                schemas[definition["name"]] = definition.get("inputSchema") or {}
        self._schemas = schemas
        return schemas

    def _validate_args(self, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Check each step's args against its own tool schema before running it.

        A step with a missing argument used to surface as a bare
        ``STEP_FAILED / KeyError: 'name'`` after the plan had already changed the
        model (reported 2026-10-25), while the same call made directly to the
        tool was rejected with a readable message. Same check, same wording,
        before anything runs.
        """
        from jsonschema import Draft7Validator  # noqa: PLC0415 - only for plans

        schemas = self._tool_schemas()
        problems: list[dict[str, Any]] = []
        for index, step in enumerate(steps, start=1):
            tool = step.get("tool")
            schema = schemas.get(tool) if tool else None
            if not schema:
                continue
            args = step.get("args") or {}
            try:
                raw_errors = sorted(
                    Draft7Validator(schema).iter_errors(args),
                    key=lambda error: [str(p) for p in error.path],
                )
            except Exception:  # noqa: BLE001 - never fail a plan over this
                continue
            errors = [
                error for error in raw_errors
                if not (
                    error.validator not in ("required", "additionalProperties")
                    and isinstance(error.instance, str)
                    and self._STEP_REF_RE.search(error.instance) is not None
                )
            ]
            if not errors:
                continue
            required = list(schema.get("required") or [])
            # A schema may accept several spellings (catia_activate_document takes
            # 'name', 'document' or 'document_name') and express it as anyOf of
            # required lists. Name the shortest unsatisfied branch, so the message
            # still says "missing: name" instead of listing every alternative.
            alternatives = [
                list(branch.get("required") or [])
                for branch in (schema.get("anyOf") or [])
                if isinstance(branch, dict) and branch.get("required")
            ]
            missing = [name for name in required if name not in args]
            if not required and alternatives:
                unsatisfied = [branch for branch in alternatives
                               if any(name not in args for name in branch)]
                if unsatisfied:
                    best = min(unsatisfied, key=len)
                    required, missing = list(best), list(best)
            first = errors[0]
            where = "/".join(str(part) for part in first.path) or "args"
            problems.append({
                "step": index,
                "tool": tool,
                "code": "BAD_ARGS",
                "missing": missing,
                "path": where,
                "message": (
                    f"step {index} ({tool}): {first.message}"
                    + (f" [missing: {', '.join(missing)}]" if missing else "")
                ),
                "schema": {
                    "required": required,
                    "properties": sorted((schema.get("properties") or {}).keys()),
                    **({"alternatives": alternatives} if alternatives else {}),
                },
            })
        return problems

    def _semantic_problems(self, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Every step whose arguments are well-typed but cannot work.

        The 2026-11-14 report (P1-1) is the case: a 21-step plan was rejected at
        step 10 because ``catia_sketch_ellipse`` got major=5.2, minor=5.8, and
        ``dry_run: true`` had already answered PLAN_VALID for the same plan. Schema
        validation cannot see it - both numbers are numbers - and nine steps had
        already built geometry by the time the tool's own check fired.

        THE RULES LIVE WITH THE TOOLS, not here. A table in this file would drift
        the first time a tool's argument meaning changed and nothing would fail;
        ``_sweep_stations`` can be called by the planner exactly as the tool calls
        it, because it is already a pure function that raises the tool's own
        CodedError. A tool that declares no PRE_CHECKS is simply not checked - this
        is an addition to schema validation, not a replacement for it.
        """
        problems: list[dict[str, Any]] = []
        if self._router is None:
            # Not bound to a router yet, so there is nothing to ask. Returning
            # here rather than raising keeps the planner usable for the pure
            # helpers (assertions, expect validation) without a server.
            return problems
        for index, step in enumerate(steps, start=1):
            tool = step.get("tool")
            handler = self._router.get(tool) if tool else None
            checks = getattr(type(handler), "PRE_CHECKS", None) if handler else None
            check = (checks or {}).get(tool)
            if check is None:
                continue
            args = step.get("args") or {}
            if self._has_step_ref(args):
                # Deferred values are resolved at runtime from earlier step outputs.
                continue
            code = "SEMANTIC_ARGS"
            try:
                message = getattr(handler, check)(args)
            except Exception as error:  # noqa: BLE001 - the tool's own refusal
                # The tool raised its real CodedError, so the code it would have
                # answered at run time is the code the caller sees here. Without
                # this the dry run would report a different code than the run,
                # which is the one thing a dry run must not do.
                message = str(error)
                code = getattr(error, "code", None) or code
                if not message:
                    continue
            if not message:
                continue
            problems.append({
                "step": index,
                "tool": tool,
                "code": code,
                "message": f"step {index} ({tool}): {message}",
            })
        return problems

    #: `expect` keys whose value has to be a NUMBER. A string here used to
    #: reach `float()` inside `_check`, i.e. AFTER the model had been built, and
    #: surfaced as an assertion failure about a measurement that was fine.
    _EXPECT_NUMBERS = ("volume_mm3", "area_mm2", "volume_tolerance_pct",
                       "area_tolerance_pct", "cog_tolerance_mm", "mass_kg",
                       "density_kg_m3")

    # ── what a plan built, and how to take it back ───────────────────────────

    def _snapshot_names(self) -> dict[str, Any] | None:
        """Every element name in the active part, plus WHICH document that was.

        A plan's report says which STEP failed, and never what the steps before it
        left behind. The 2026-11-14 report hit that at step 10 of 21: three
        sketches and three datum planes stayed in the model, nothing named them,
        and the recovery was a manual 12-step continuation that had to dodge what
        was already there.

        Names rather than objects, because the whole point is to compare two
        moments and a COM handle cannot be compared reliably across calls. A name
        CATIA duplicated would collapse into one key - which is exactly why the
        delete this feeds into documents its own duplicate-name refusal.

        THE DOCUMENT IS PART OF THE SNAPSHOT. Comparing two name sets across two
        documents answers "which names are new to me", not "what did this plan
        build": a plan whose first step creates a part, and whose second step
        imports a drawing, produces ``草图.1`` in the NEW part while the OLD part
        already had a ``草图.1`` - so the diff said "nothing was created" and a
        sketch stood in the tree (2026-11-14 report, N2). The count of that defect
        is that the answer is not merely wrong, it is confidently empty.
        """
        try:
            part = self.conn.get_active_part()
        except Exception:  # noqa: BLE001 - no part, no snapshot
            return None
        document = getattr(self.conn, "active_document", None)
        key = ""
        for attribute in ("FullName", "Name"):
            try:
                key = str(getattr(document, attribute, "") or "")
            except Exception:  # noqa: BLE001 - a document being closed
                key = ""
            if key:
                break
        names: dict[str, int] = {}

        def note(label: Any) -> None:
            text = str(label or "")
            if text and text not in names:
                names[text] = len(names)

        def walk(holder: Any, depth: int = 0) -> None:
            if depth > 4:
                return
            for collection in ("HybridShapes", "HybridSketches"):
                try:
                    items = getattr(holder, collection)
                    count = int(items.Count)
                except Exception:  # noqa: BLE001 - not this collection
                    continue
                for position in range(1, count + 1):
                    try:
                        note(items.Item(position).Name)
                    except Exception:  # noqa: BLE001 - one element
                        pass
            try:
                nested = holder.HybridBodies
                count = int(nested.Count)
            except Exception:  # noqa: BLE001 - no nested sets
                return
            for position in range(1, count + 1):
                try:
                    child = nested.Item(position)
                    note(child.Name)
                except Exception:  # noqa: BLE001 - one nested set
                    continue
                walk(child, depth + 1)

        try:
            for index in range(1, int(part.Bodies.Count) + 1):
                body = part.Bodies.Item(index)
                for collection in ("Shapes", "Sketches", "HybridShapes"):
                    try:
                        items = getattr(body, collection)
                        count = int(items.Count)
                    except Exception:  # noqa: BLE001 - not this collection
                        continue
                    for position in range(1, count + 1):
                        try:
                            note(items.Item(position).Name)
                        except Exception:  # noqa: BLE001 - one element
                            pass
            for index in range(1, int(part.HybridBodies.Count) + 1):
                try:
                    holder = part.HybridBodies.Item(index)
                    note(holder.Name)
                except Exception:  # noqa: BLE001 - one set
                    continue
                walk(holder)
        except Exception:  # noqa: BLE001 - a half-readable part still helps
            pass
        return {"document": key, "names": names}

    def _created_since(self, before: dict[str, Any],
                       made_document: bool = False) -> tuple[list[str], bool]:
        """``(names this plan created, whether the plan switched documents)``.

        A DOCUMENT THIS PLAN CREATED means everything in it is new: nothing
        predates the plan, and comparing names against the part that happened to
        be active first is how ``草图.1`` disappeared from the answer while
        standing in the tree.

        A document the plan merely ACTIVATED is the opposite case, and 0.3.136 got
        it wrong: a plan whose first step was ``catia_activate_document`` listed
        36 pre-existing elements as "36 element(s) this plan had already built"
        and offered ``rollback: true`` - which would have deleted somebody else's
        model (2026-11-15 report C7). Nothing in a switched-to document can be
        attributed to the plan, so nothing is listed.
        """
        after = self._snapshot_names()
        if after is None:
            return [], False
        if str(after.get("document")) != str(before.get("document")):
            return (list(after["names"]) if made_document else []), True
        return [name for name in after["names"] if name not in before["names"]], False

    def _rollback(self, names: list[str]) -> dict[str, Any]:
        """Delete what a failed plan created, newest first, and say what happened.

        NEWEST FIRST is the only order that works without asking the model what
        depends on what: a plan builds sections and then the solid, and the solid
        cannot be deleted before them.

        THE VERDICT IS READ BACK FROM THE TREE, not from the reply. A delete can
        answer "deleted" for a name CATIA resolved to a different element - this
        same tool documents that two elements can share one name - so the only
        statement worth making is which names are gone now. That is also why the
        result carries ``verified``: a tree that cannot be read back leaves the
        outcome UNKNOWN rather than successful.
        """
        ordered = list(reversed(names))
        report: dict[str, Any] = {"requested": len(ordered), "names": ordered,
                                  "deleted": [], "left": [], "verified": False,
                                  "error": None}
        if not ordered:
            report["verified"] = True
            return report
        # A SKETCH STILL OPEN IN THE EDITOR CANNOT BE DELETED, and asking anyway
        # freezes the session: CATIA answers with a modal dialog and the COM call
        # does not return until a human clicks OK (2026-11-23 report, P0-3 - the
        # reply said "partly_rolled_back" while CATIA sat behind a message box,
        # and the root cause was never named). The plan built that sketch, so the
        # plan may close it; anything else is leaving the session stuck for a
        # rollback that could not finish.
        closed, still_open = self._close_open_sketch()
        if closed:
            report["open_sketch_closed"] = closed
        if still_open:
            report["open_sketch_still_open"] = still_open
        handler = self._router.get("catia_delete_feature")
        if handler is None:
            report["error"] = "catia_delete_feature is not bound to this planner"
            return report
        try:
            report["reply"] = self._trim(str(handler.execute(
                "catia_delete_feature", {"names": ordered})))
        except Exception as error:  # noqa: BLE001 - the tree check decides below
            report["error"] = f"{type(error).__name__}: {error}"
        after = self._snapshot_names()
        if after is None:
            return report
        left_names = after["names"]
        report["deleted"] = [name for name in ordered if name not in left_names]
        report["left"] = [name for name in ordered if name in left_names]
        report["verified"] = True
        return report

    def _close_open_sketch(self) -> tuple[str | None, str | None]:
        """``(the sketch that was closed, the sketch that is still open)``.

        Both are needed: "I closed it" is what makes the delete possible, and
        "it is still open" is what explains a rollback that could not finish.
        Neither is the same fact as "there was nothing open", which is
        ``(None, None)``.
        """
        name = getattr(self.conn, "open_sketch", None)
        if not name:
            return None, None
        handler = self._router.get("catia_close_sketch") if self._router else None
        if handler is None:
            return None, str(name)
        try:
            handler.execute("catia_close_sketch", {})
        except Exception:  # noqa: BLE001 - reported as "still open"
            return None, str(name)
        still = getattr(self.conn, "open_sketch", None)
        if still:
            return None, str(still)
        return str(name), None

    def _validate_expect(self, expect: Any) -> list[str]:
        """Everything wrong with `expect`, before a single step runs.

        `expect` is checked with the same seriousness as `steps`, because it is
        the half of a plan that says whether the plan WORKED. Its failures used
        to be discovered after the model had changed, and reported as
        `ASSERTION_FAILED` (a verdict on the model) or `COM_ERROR` (a verdict on
        CATIA) for what is a typo in the request (reported 2026-10-29, §5.5).
        """
        if expect is None:
            return []
        if isinstance(expect, dict):
            entries: list[Any] = [expect]
        elif isinstance(expect, list):
            entries = expect
        else:
            return [
                f"expect: must be an object (or a list of objects), not "
                f"{type(expect).__name__} - nothing was executed"]
        problems: list[str] = []
        for index, entry in enumerate(entries, start=1):
            where = f"expect[{index}]" if len(entries) > 1 else "expect"
            if not isinstance(entry, dict):
                problems.append(
                    f"{where}: must be an object, not {type(entry).__name__} - it "
                    "used to be skipped silently, so the plan answered PLAN_OK "
                    "with no assertions at all")
                continue
            for key in self._EXPECT_NUMBERS:
                if key not in entry:
                    continue
                value = entry[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    problems.append(
                        f"{where}.{key}: must be a number, got {value!r} - a "
                        "string here fails inside the comparison, after the model "
                        "has been built")
            if "cog" in entry:
                cog = entry["cog"]
                if (not isinstance(cog, (list, tuple)) or len(cog) != 3
                        or any(isinstance(v, bool) or not isinstance(v, (int, float))
                               for v in cog)):
                    problems.append(
                        f"{where}.cog: must be three numbers [x, y, z], got "
                        f"{cog!r}")
            if "saved" in entry and not isinstance(entry["saved"], bool):
                problems.append(
                    f"{where}.saved: must be true or false, got "
                    f"{entry['saved']!r} - it asserts whether the document has "
                    "unsaved changes when the plan finishes")
        return problems

    def _run_plan(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._router is None:
            raise CodedError("Planner is not bound to the tool router", code="INTERNAL_ERROR", stage="validate", modified=False)
        steps = arguments.get("steps") or []
        plan_source = "the call's 'steps'"
        # A7: a 5-6 KB plan does not always survive a client's tool-call payload
        # (the 2026-12-04 report had two attempts refused by the bridge and only
        # got through the stdio client's --script file). Reading the same JSON from
        # disk removes the size from the question.
        plan_file = arguments.get("plan_file")
        if plan_file:
            try:
                with open(str(plan_file), "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
            except Exception as error:  # noqa: BLE001 - reported as an argument
                return reject_validation(
                    tool="catia_run_plan",
                    code="INVALID_PLAN",
                    message=(
                        f"'plan_file' could not be read as JSON ({str(error)[:120]}). "
                        "Nothing was executed."),
                    next_actions=[
                        "Point plan_file at a JSON file holding either "
                        "{'steps': [...], 'expect': {...}} or a bare list of steps",
                        "Or pass the plan inline as 'steps' - nothing was opened, "
                        "measured or changed by this call",
                    ],
                )
            if isinstance(loaded, dict):
                steps = loaded.get("steps") or []
                if arguments.get("expect") is None and loaded.get("expect"):
                    arguments = dict(arguments)
                    arguments["expect"] = loaded["expect"]
                if loaded.get("auto_save") is not None and \
                        arguments.get("auto_save") is None:
                    arguments = dict(arguments)
                    arguments["auto_save"] = loaded["auto_save"]
                # 0.3.203 (2026-12-23 report A3): a plan_file that said
                # stop_on_error:false was ignored - the file's own key was
                # never read, while a top-level argument was. Merge it the
                # same way auto_save is merged (explicit argument wins).
                if loaded.get("stop_on_error") is not None and \
                        arguments.get("stop_on_error") is None:
                    arguments = dict(arguments)
                    arguments["stop_on_error"] = loaded["stop_on_error"]
            elif isinstance(loaded, list):
                steps = loaded
            else:
                steps = []
            plan_source = f"the file '{plan_file}'"
        if not steps:
            # Used to raise ValueError, which the server turned into COM_ERROR
            # plus "inspect the CATIA model before retrying" and a recovery block
            # - for a plan that never opened a document (reported 2026-10-29,
            # report B §5.1). A missing argument is an argument problem.
            return reject_validation(
                tool="catia_run_plan",
                code="INVALID_PLAN",
                message=(
                    "Plan rejected before touching the model: 'steps' is empty. A "
                    "plan needs at least one step; to check a document without "
                    "changing it, call catia_measure_topology or "
                    "catia_get_inertia directly."),
                next_actions=[
                    "Pass 'steps' as a list of {tool, args} objects - nothing "
                    "was opened, measured or changed by this call",
                    "If you only want to read the model, use the reading tools: "
                    "catia_measure_topology, catia_get_inertia, "
                    "catia_get_bounding_box",
                ],
            )

        problems = self._validate_steps(steps)
        arg_problems = self._validate_args(steps)
        semantic_problems = self._semantic_problems(steps)
        expect_problems = self._validate_expect(arguments.get("expect"))
        if problems or arg_problems or semantic_problems or expect_problems:
            messages = (problems + [p["message"] for p in arg_problems]
                        + [p["message"] for p in semantic_problems]
                        + expect_problems)
            # "BAD_ARGS" is the honest code when the only thing wrong is a step's
            # arguments: the plan itself is fine, and the caller has to fix a
            # call, not a sequence. "INVALID_EXPECT" separates the assertion half
            # from the step half - they are fixed in different places.
            if problems:
                code = "INVALID_PLAN"
            elif arg_problems or semantic_problems:
                code = "BAD_ARGS"
            else:
                code = "INVALID_EXPECT"
            # The same mistake answered UNKNOWN_ARGUMENT on the bare-call path
            # (server._execute_tool) and INVALID_PLAN inside a plan, which is
            # one mistake with two codes - the thing 0.3.34 fixed for step
            # failures. `problem_code` carries the bare-call answer without
            # changing what a plan-level refusal means (reported 2026-11-05, P3).
            data: dict[str, Any] = {
                "problems": messages,
                "expect_problems": expect_problems,
            }
            if semantic_problems:
                # Each entry keeps the code the TOOL would have answered, so a
                # caller branching on BAD_ARGUMENT / T_NOT_INCREASING still works
                # - this refusal is a pre-run of the same check, not a new one.
                data["semantic_problems"] = semantic_problems
            if self._unknown_argument_problems and (
                    self._unknown_argument_problems == len(problems)):
                data["problem_code"] = "UNKNOWN_ARGUMENT"
                data["problem_code_note"] = (
                    "the only problem is an argument a step's tool does not "
                    "declare; a bare call of the same tool answers "
                    "UNKNOWN_ARGUMENT for it, so this is the same refusal with "
                    "the plan's own code on top")
            return reject_validation(
                tool="catia_run_plan",
                code=code,
                message="Plan rejected before touching the model: "
                        + "; ".join(messages[:3]),
                details=(arg_problems or semantic_problems) or None,
                data=data,
                next_actions=[
                    "Fix the named argument and re-submit: this plan was rejected "
                    "before its first step, so nothing was opened, measured or "
                    "changed",
                    "catia_run_plan(dry_run=true) checks a plan without running "
                    "it - the same validation, no execution",
                ],
            )
        if arguments.get("dry_run"):
            return {
                "ok": True,
                "code": "PLAN_VALID",
                "tool": "catia_run_plan",
                "message": (f"Plan of {len(steps)} steps is valid; nothing executed. "
                            "This includes the tools' own semantic checks, not just "
                            "the argument schemas - the 0.3.126 addition, because a "
                            "2026-11-14 plan passed dry_run and then died at step 10 "
                            "on 'major (5.2) is shorter than minor (5.8)'."),
                "data": {
                    "steps": [
                        {"index": i, "tool": s["tool"], "id": s.get("id")}
                        for i, s in enumerate(steps, start=1)
                    ],
                    "semantic_checks": sum(
                        1 for s in steps
                        if s.get("tool") in getattr(
                            type(self._router.get(s.get("tool"))), "PRE_CHECKS", {})),
                },
            }

        stop_on_error = arguments.get("stop_on_error", True)
        # 2026-12-06 report, P0-2: a pocket with no material aborted the plan, so
        # 19 parts x 243 steps had to be re-driven by hand three times. The
        # refusal itself is right; ending the plan is what cost the run.
        skip_no_material = bool(arguments.get("skip_on_no_material"))
        skipped_steps: list[int] = []
        rollback_wanted = bool(arguments.get("rollback"))
        # A SNAPSHOT BEFORE THE FIRST STEP. What a plan BUILT can only be answered
        # by comparing two moments, and this is the first one. Taken even when
        # rollback is not asked for, because "the model now holds six elements it
        # did not hold before" is worth saying to every caller of a failed plan -
        # the 2026-11-14 report had to find that out by looking at the tree.
        before_tree = self._snapshot_names()
        # 0.3.203 (2026-12-23 report A2): per-step attribution. The old code
        # compared only the start and the end of the plan and called every
        # new name an orphan - so the features built by steps that SUCCEEDED
        # were offered for deletion (`orphans_call`) when a later step failed.
        # Each step now gets the names that appeared during THAT step.
        step_created: dict[int, list[str]] = {}
        step_outputs: dict[str, dict[str, Any]] = {}
        last_tree = before_tree
        report: list[dict[str, Any]] = []
        failed_at: int | None = None
        #: Every document a step acted on, in the order the steps reached them.
        #: Auto-save works from this list rather than "every dirty document":
        #: saving somebody else's unsaved work is not this plan's business.
        touched: list[str] = []

        for index, step in enumerate(steps, start=1):
            tool = step["tool"]
            args = step.get("args") or {}
            entry: dict[str, Any] = {"index": index, "tool": tool, "id": step.get("id")}
            step_before = last_tree
            started = time.perf_counter()
            raw: Any = None
            raw_json_data: Any = None
            unresolved_error: str | None = None
            try:
                resolved_args, was_resolved = self._resolve_step_args(args, step_outputs)
            except CodedError as ref_exc:
                unresolved_error = (
                    f"step {index} ({tool}): unresolved step reference — "
                    f"{ref_exc}")
                resolved_args, was_resolved = args, False
            if unresolved_error is not None:
                entry.update(
                    ok=False,
                    code="UNRESOLVED_STEP_REFERENCE",
                    error=unresolved_error,
                    error_type="CodedError",
                )
            else:
                if was_resolved:
                    entry["resolved_args"] = resolved_args
                try:
                    raw = self._router[tool].execute(tool, resolved_args)
                except Exception as error:  # noqa: BLE001 - COM raises opaque errors
                    message = str(error)
                    # `RuntimeError: …` in front of a sentence that already explains
                    # itself is noise, and every failed step used to carry the same
                    # code, so a script could not branch at all (reported 2026-10-27).
                    # The class name is kept as its own field, and the handful of
                    # failures this server produces on purpose get their own code.
                    entry.update(
                        ok=False,
                        code=_failure_code(message, error),
                        error=message,
                        error_type=type(error).__name__,
                    )
                else:
                    if isinstance(raw, dict):
                        entry.update(
                            ok=raw.get("ok") is True,
                            code=raw.get("code"),
                            result=raw.get("message"),
                        )
                        # THE NUMBERS, AS NUMBERS. A tool that answers structurally
                        # puts them in 'data', and they used to be dropped here: the
                        # step kept the sentence and not the measurement, so a plan
                        # could only be gated by parsing prose (2026-11-18 report, P3:
                        # "the spline's sampling / drawn error only exists inside
                        # result"). They arrive as 'metrics', the name it asked for.
                        if isinstance(raw.get("data"), dict):
                            entry["metrics"] = raw["data"]
                            raw_json_data = raw["data"]
                        elif "data" in raw:
                            raw_json_data = raw["data"]
                        if isinstance(raw.get("warnings"), list) and raw["warnings"]:
                            entry["warnings"] = list(raw["warnings"])
                        if raw.get("ok") is not True:
                            entry["error"] = raw.get("message")
                    else:
                        text_value = str(raw)
                        entry.update(ok=True, result=self._trim(text_value))
                        try:
                            parsed = json.loads(text_value)
                        except Exception:  # noqa: BLE001 - not JSON text
                            parsed = None
                        if isinstance(parsed, (dict, list)):
                            raw_json_data = parsed
                        # Detect the warning on the FULL text, and keep the warning
                        # itself untrimmed. MAX_RESULT_CHARS used to be applied
                        # first, so a 735-char loft reply lost its "WARNING: ..."
                        # tail entirely: the step then looked clean to
                        # `_step_has_warning`, and `step_warnings` - the machine-
                        # readable channel - was never written (reported 2026-11-08,
                        # N3, whose whole point was the sentence AFTER the cut).
                        found = self._warning_text(text_value)
                        if found:
                            entry["warnings"] = found
            if entry["ok"] and step.get("measure"):
                # Opt-in per step: measuring costs an inertia call, but it is the
                # only way one plan can report one volume per part it built.
                try:
                    entry["measurements"] = self._measure_part()
                except Exception as error:  # noqa: BLE001 - reported, not fatal
                    entry["measurements_error"] = f"{type(error).__name__}: {error}"
            entry["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
            report.append(entry)
            step_after = self._snapshot_names()
            if (step_before is not None and step_after is not None
                    and str(step_after.get("document"))
                    == str(step_before.get("document"))):
                step_created[index] = [
                    name for name in step_after["names"]
                    if name not in step_before["names"]]
            last_tree = step_after
            step_id = step.get("id")
            if entry["ok"] and step_id is not None and str(step_id) != "":
                step_outputs[str(step_id)] = {
                    "data": raw_json_data,
                    "created": list(step_created.get(index, [])),
                    "result": entry.get("result", ""),
                }
            try:
                active = str(self.conn.app.ActiveDocument.Name)
            except Exception:  # noqa: BLE001 - a step may leave nothing active
                active = ""
            if active and active not in touched:
                touched.append(active)

            if not entry["ok"]:
                if skip_no_material and entry.get("code") == "NO_MATERIAL":
                    # The cut did nothing, which is a fact about the geometry; it
                    # is not a fact about the remaining 240 steps.
                    entry["skipped"] = True
                    entry["skip_reason"] = (
                        "NO_MATERIAL - this step removed nothing, so it was "
                        "skipped and the plan continued")
                    skipped_steps.append(index)
                    continue
                failed_at = index
                if stop_on_error:
                    break

        measure = arguments.get("measure", True) or bool(arguments.get("expect"))
        # A1, 2026-12-04 report: a plan's assertions measure the MODEL, and the
        # model lives in memory until something saves it. 11 of that reporter's 16
        # parts passed every volume assertion and were empty on disk, because only
        # the four plans ending in an explicit catia_save_document wrote anything.
        # So the plan saves what it touched, by default, and says what happened.
        ran_to_the_end = (len(report) == len(steps))
        failed_but_ran_to_the_end = (failed_at is not None
                                     and not stop_on_error
                                     and ran_to_the_end)
        saved_report = self._save_touched(
            touched,
            auto_save=bool(arguments.get("auto_save", True)),
            failed=failed_at is not None,
            completed=failed_but_ran_to_the_end)
        # WHAT THE FAILED PLAN LEFT BEHIND, and the chance to take it back.
        # Both are answered from the tree, not from the step reports: a step that
        # answered ok:true can still be the one that created the element, and a
        # step that failed may have created half of its output before giving up.
        created: list[str] = []
        document_changed = False
        rollback_report: dict[str, Any] | None = None
        # Did the plan itself bring a document into being? A step that opened an
        # existing file, or activated one, did not.
        made_document = any(
            str(step.get("tool")) in ("catia_new_part", "catia_new_product",
                                      "catia_new_drawing")
            and step.get("ok") for step in report)
        residual_from_failed: list[str] = []
        kept_from_succeeded: list[str] = []
        if failed_at is not None and before_tree is not None:
            created, document_changed = self._created_since(before_tree,
                                                            made_document)
            final_tree = self._snapshot_names()
            if final_tree is not None:
                final_names = set(final_tree["names"])
                failed_indices = {entry["index"] for entry in report
                                  if not entry["ok"]}
                residual_set: set[str] = set()
                succeeded_set: set[str] = set()
                for step_index, names_here in step_created.items():
                    alive = [name for name in names_here if name in final_names]
                    if step_index in failed_indices:
                        residual_set.update(alive)
                    else:
                        succeeded_set.update(alive)
                residual_from_failed = [name for name in created
                                        if name in residual_set]
                kept_from_succeeded = [name for name in created
                                       if name in succeeded_set
                                       and name not in residual_set]
            if created and rollback_wanted:
                rollback_report = self._rollback(created)
        measurements: dict[str, Any] = {}
        assertions: list[dict[str, Any]] = []
        assertions_skipped_because = None
        measurements_note = None
        if measure and failed_at is None:
            measurements = self._measure_part()
            assertions = self._check_all(arguments.get("expect"), measurements)
        elif measure and failed_at is not None and not stop_on_error and ran_to_the_end:
            # The plan went on after a failure and reached its last step, so the
            # document HAS a final state - and an empty `measurements` made
            # "everything after the failure is unknown" out of "one step failed
            # and the rest ran and saved" (reported 2026-10-27). Measure it, but
            # do not evaluate `expect`: a broken plan cannot pass its assertions.
            try:
                measurements = self._measure_part()
                measurements_note = (
                    f"final state of the document after all {len(steps)} step(s) "
                    f"ran ({sum(1 for entry in report if not entry['ok'])} failed). "
                    "'expect' was NOT evaluated against it - a plan with a failed "
                    "step cannot pass its assertions")
            except Exception as error:  # noqa: BLE001 - reported, not fatal
                measurements_note = (
                    "the final state could not be measured: "
                    f"{type(error).__name__}: {error}")
        if arguments.get("expect") and failed_at is not None:
            # Say it out loud, whether or not a final measurement was taken.
            # Returning an empty `assertions` after a failed step is correct - the
            # plan is already broken - but a caller doing
            # `assert r["assertions"][0]["pass"]` then gets an IndexError, and one
            # reading `if r["assertions"]` reads it as "no assertions were asked
            # for" (reported 2026-10-27).
            failed = sum(1 for entry in report if not entry["ok"])
            assertions_skipped_because = (
                f"{failed} step(s) failed, so the plan's expect was not evaluated - "
                "'assertions' is empty because it was skipped, not because none "
                "were requested")

        failed_assertions = [a for a in assertions if not a["pass"]]
        ok = failed_at is None and not failed_assertions
        if failed_at is not None:
            code = "STEP_FAILED"
            message = self._failure_summary(report, stop_on_error, len(steps))
            # What the plan had already built, in the sentence a caller reads
            # first - the 2026-11-14 report's plan left six elements in the model
            # and said only "1 of 21 planned steps failed".
            if created:
                names = ", ".join(created[:4]) + (
                    f", ... ({len(created) - 4} more)" if len(created) > 4 else "")
                if rollback_report is not None:
                    closed = rollback_report.get("open_sketch_closed")
                    if closed:
                        message += (f" The sketch '{closed}' was still open in the "
                                    "editor, so it was CLOSED before the rollback: "
                                    "CATIA will not delete an open sketch, and it "
                                    "asks with a modal dialog that blocks the "
                                    "session until someone clicks OK.")
                    still_open = rollback_report.get("open_sketch_still_open")
                    if still_open:
                        message += (f" The sketch '{still_open}' is STILL OPEN and "
                                    "could not be closed, so CATIA will refuse to "
                                    "delete it - and the refusal arrives as a modal "
                                    "dialog that blocks the session. Close it with "
                                    "catia_close_sketch before rolling anything "
                                    "else back.")
                    if not rollback_report.get("verified"):
                        message += (f" {len(created)} element(s) had already been "
                                    f"built ({names}) and rollback=true was asked "
                                    "for, but the tree could not be read back - "
                                    "whether they are still there is UNKNOWN.")
                    elif rollback_report.get("left"):
                        message += (f" {len(created)} element(s) had already been "
                                    f"built ({names}) and rollback=true was asked "
                                    f"for: {len(rollback_report['deleted'])} were "
                                    "deleted, "
                                    f"{len(rollback_report['left'])} could NOT be "
                                    f"({', '.join(rollback_report['left'][:4])}) "
                                    "- they are still in the model.")
                    else:
                        message += (f" The {len(created)} element(s) this plan had "
                                    f"already built ({names}) were deleted again "
                                    "(rollback=true).")
                else:
                    # 0.3.203 (2026-12-23 report A2): ONLY what the failed step(s)
                    # left behind is an orphan. Elements built by the steps that
                    # succeeded are the model itself - the old wording listed them
                    # as orphans and handed out a delete call for them (a pocket
                    # that failed at step 19 named three ThickSurface features and
                    # a datum that earlier successful steps had built).
                    if residual_from_failed:
                        rnames = ", ".join(residual_from_failed[:4]) + (
                            f", ... ({len(residual_from_failed) - 4} more)"
                            if len(residual_from_failed) > 4 else "")
                        rcall = self._orphans_call(residual_from_failed)
                        message += (
                            f" {len(residual_from_failed)} element(s) the FAILED "
                            f"step(s) left in the tree are STILL IN THE MODEL "
                            f"({rnames}) - pass rollback=true to have a failed plan "
                            "take its own work back, or delete them with "
                            + (rcall if len(residual_from_failed) <= 6 else
                               "the call in data.orphans_call, which lists all "
                               f"{len(residual_from_failed)} names newest first")
                            + ".")
                    if kept_from_succeeded:
                        knames = ", ".join(kept_from_succeeded[:4]) + (
                            f", ... ({len(kept_from_succeeded) - 4} more)"
                            if len(kept_from_succeeded) > 4 else "")
                        message += (
                            f" {len(kept_from_succeeded)} element(s) built by the "
                            f"steps that SUCCEEDED are in the model ({knames}); "
                            "they are NOT orphans and are not offered for "
                            "deletion.")
                    if not residual_from_failed and not kept_from_succeeded:
                        message += (
                            f" {len(created)} element(s) appeared during the plan "
                            f"({names}) but could not be attributed to a step "
                            "(the document changed or the tree was unreadable), "
                            "so no delete call is offered.")
            elif before_tree is not None:
                message += " Nothing had been created in the document when it failed."
            if assertions_skipped_because:
                message += f" (assertions not evaluated: {len(report)} step(s) ran, " \
                           f"{sum(1 for e in report if not e['ok'])} failed)"
        elif failed_assertions:
            code = "ASSERTION_FAILED"
            message = "; ".join(self._assertion_line(a) for a in failed_assertions)
            # The open-document list belongs here ONCE. It used to be inside the
            # "X is not open" error, so twelve assertions against a document that
            # was never built copied all nineteen open paths twelve times - about
            # 8000 tokens of the same sentence (2026-12-04 report, P3-4).
            if any("is not open" in str(a.get("unavailable") or "")
                   for a in failed_assertions):
                message += self._open_documents_sentence()
        else:
            code = "PLAN_OK"
            message = (
                f"{len(report)} steps executed"
                + (f", {len(assertions)} assertions passed" if assertions else "")
            )
            # The disk sentence belongs in the FIRST line a caller reads: every
            # assertion above measured the model, and an unsaved model is a file
            # that looks finished and is empty (2026-12-04 report, A1).
            message += self._saved_sentence(saved_report)

        # Say WHY `measurements` is empty when it is. `assertions_status` got this
        # treatment on 2026-10-27 for the same reason, and the identical hole was
        # left one field over: a stopping plan (stop_on_error, failed at step 2)
        # answered `measurements: {}` with nothing to distinguish "skipped on
        # purpose" from "the measurement failed silently" (reported 2026-10-28,
        # §7.1).
        if measurements:
            measurements_status = "taken"
        elif measure and failed_at is not None:
            measurements_status = "not_taken"
            measurements_note = (
                f"stop_on_error aborted the plan at step {len(report)} of "
                f"{len(steps)}, so the document's final state was NOT measured - "
                "'measurements' is empty because it was skipped, not because "
                "nothing was asked for")
        else:
            measurements_status = "not_requested"
        data: dict[str, Any] = {
            "steps": report,
            "measurements": measurements,
            "measurements_status": measurements_status,
            "assertions": assertions,
            "executed": len(report),
            "planned": len(steps),
            "saved": saved_report,
            "plan_source": plan_source,
        }
        if skipped_steps:
            data["skipped_steps"] = skipped_steps
            data["skipped_note"] = (
                f"{len(skipped_steps)} step(s) cut nothing and were skipped "
                "(skip_on_no_material). They are not in the model, so anything "
                "downstream that depends on them is missing too - the tree, not "
                "this list, is what the next measurement describes.")
            if failed_at is None:
                message += (f", and {len(skipped_steps)} step(s) were skipped "
                            "because they removed no material")
        if failed_at is not None:
            # Always present on a failure, so a caller can branch without asking
            # whether the key exists. "Nothing was created" and "I could not tell"
            # are different answers and get different statuses.
            data["created_features"] = created
            data["kept_features_from_succeeded_steps"] = list(kept_from_succeeded)
            data["residual_from_failed_step"] = list(residual_from_failed)
            switched = ""
            if document_changed:
                # Said out loud because it changes what the list MEANS: these are
                # not "elements added to the part you were working on", they are
                # "the contents of the part this plan opened".
                data["created_features_document"] = "the plan switched document"
                if made_document:
                    switched = (
                        " One of the steps opened or created a document, so every "
                        "element in the part that is active now is listed - the plan "
                        "started in a different one.")
                else:
                    switched = (
                        " A step ACTIVATED another document and the plan created no "
                        "document, so nothing in it can be attributed to this plan: "
                        "what was already there is NOT listed (listing it read as "
                        "'the plan built these' and a rollback would have deleted "
                        "it), and rollback never touches a document it did not "
                        "create. Read catia_list_features on that document yourself.")
            if before_tree is None:
                data["created_features_status"] = "unknown"
                data["created_features_note"] = (
                    "the tree could not be read before the first step, so what this "
                    "plan created cannot be named - and nothing was rolled back. "
                    "Compare with catia_list_features / catia_gsd_list_elements.")
            elif rollback_report is not None:
                survived = rollback_report.get("left") or []
                if not rollback_report.get("verified"):
                    data["created_features_status"] = "rollback_unverified"
                elif survived:
                    data["created_features_status"] = "partly_rolled_back"
                else:
                    data["created_features_status"] = "rolled_back"
                data["rollback"] = rollback_report
            elif created:
                data["created_features_status"] = "kept"
                # 0.3.203 (2026-12-23 report A2): the fields are split. Only
                # the FAILED step's residual is an orphan and only that gets a
                # delete call; the features of the succeeded steps are named
                # separately and are NOT offered for deletion.
                if residual_from_failed:
                    data["orphans"] = list(residual_from_failed)
                    data["orphans_call"] = self._orphans_call(residual_from_failed)
                    data["created_features_note"] = (
                        "these are IN THE MODEL NOW: the FAILED step(s) created "
                        "them and they survived. Add 'rollback': true to the same "
                        "call to have a failed plan take its own work back, or run "
                        "data.orphans_call - it is the exact catia_delete_feature "
                        "call, with the names newest first. Features built by the "
                        "steps that succeeded are in "
                        "kept_features_from_succeeded_steps and are NOT orphans."
                        + switched)
                else:
                    data["created_features_note"] = (
                        "nothing the FAILED step(s) created is left in the tree. "
                        "Everything here was built by the steps that succeeded "
                        "and is the model itself (also in "
                        "kept_features_from_succeeded_steps): NOT orphans, and no "
                        "delete call is offered for them." + switched)
            elif document_changed and not made_document:
                data["created_features_status"] = "not_attributable"
                data["created_features_note"] = (
                    "Nothing is attributed to this plan.")
            else:
                data["created_features_status"] = "nothing_created"
            if switched and data["created_features_status"] in (
                    "rolled_back", "partly_rolled_back", "nothing_created",
                    "not_attributable"):
                data["created_features_note"] = (
                    str(data.get("created_features_note") or "").strip()
                    + switched).strip()
        if assertions_skipped_because:
            data["assertions_status"] = "skipped"
            data["assertions_skipped_because"] = assertions_skipped_because
        if measurements_note:
            data["measurements_note"] = measurements_note
        if arguments.get("summary"):
            # A 285-step plan answered with 285 step records: the caller's client
            # truncated the reply and the two failed steps were somewhere inside
            # the cut, so the plan had to be re-run to find them (reported
            # 2026-10-31, §13). The full list is worth having; it is not worth
            # having INSTEAD of the failures.
            failures = [entry for entry in report if not entry["ok"]]
            if failures:
                data["steps"] = failures
                data["steps_omitted"] = len(report) - len(failures)
                data["failed_indices"] = [entry["index"] for entry in failures]
                data["summary_note"] = (
                    f"summary=true: data.steps lists ONLY the {len(failures)} "
                    f"step(s) that failed. The other {len(report) - len(failures)} "
                    "succeeded and are counted in 'executed'; any successful step "
                    "whose reply carried a WARNING is kept in 'step_warnings' "
                    "(always present, possibly empty) with the warning text "
                    "untruncated, because it is usually the reason a later step "
                    "failed. Re-run without summary for every step record.")
            elif code != "PLAN_OK":
                # NOTHING FAILED AS A STEP, so the trimming above would answer
                # with an empty list on the one failure this tool can report
                # without a failed step: a failed ASSERTION. A 20-50 step plan
                # whose expect did not hold used to answer with the measurement
                # and the verdict and no trace at all (reported 2026-11-17).
                #
                # But "keep everything" is not the fix either: the 2026-11-19
                # report got 19 full records - about 9 KB - on exactly the plan
                # that needed a SHORT reply, because an assertion failed. So the
                # records are kept COMPACT: what a caller needs to find the step
                # that moved the number (its index, tool, code, the numbers it
                # produced, and the head of its sentence), not the whole prose.
                data["steps"] = [
                    {"index": entry["index"], "tool": entry["tool"],
                     "ok": entry["ok"], "code": entry.get("code"),
                     "metrics": entry.get("metrics"),
                     "result": " ".join(str(entry.get("result") or "").split())[:160]}
                    for entry in report
                ]
                data["steps_omitted"] = 0
                data["failed_indices"] = []
                data["summary_note"] = (
                    "summary=true, but no STEP failed - the plan ran and its "
                    f"assertions did not hold (or it has no assertions). All "
                    f"{len(report)} step record(s) are kept in COMPACT form: "
                    "index, tool, code, metrics and the first 160 characters of "
                    "each result, which is what locates the step that moved the "
                    "number. 'assertions' holds the per-item verdicts, "
                    "'step_warnings' (always present) the untruncated warnings. "
                    "Re-run without summary for every record in full.")
            else:
                # A plan that PASSED is the case summary was built for: nothing to
                # show but what a step warned about (2026-11-01).
                data["steps"] = failures
                data["steps_omitted"] = len(report)
                data["failed_indices"] = []
                data["summary_note"] = (
                    "summary=true: every step succeeded, so data.steps is empty and "
                    f"the {len(report)} record(s) are counted in 'executed'. Any "
                    "step that printed a WARNING is kept in 'step_warnings' (always "
                    "present, possibly empty). Re-run without summary for every step "
                    "record.")
            # A step can succeed and still be the reason the NEXT one failed:
            # an arc drawn 355 degrees the wrong way round builds fine and then
            # takes the shaft down with it, and its "MAJOR arc" line is the only
            # thing that explains the failure. Dropping every successful step's
            # text dropped that too, so the whole plan had to be re-run without
            # summary to see it (reported 2026-11-01, P3).
            warned = [
                {"index": entry["index"], "tool": entry["tool"],
                 "message": " ".join(entry.get("warnings")
                                     or [self._trim(str(entry.get("result") or ""))])}
                for entry in report
                if entry["ok"] and (entry.get("warnings")
                                    or self._step_has_warning(entry.get("result")))
            ]
            # Always present under summary=true, empty or not: the note below
            # promises this field, and a caller that has to distinguish "absent"
            # from "none" cannot use it (reported 2026-11-08, N3).
            data["step_warnings"] = warned
        return {
            "ok": ok,
            "code": code,
            "tool": "catia_run_plan",
            "message": message,
            "data": data,
        }

    @staticmethod
    def _failure_summary(report: list[dict[str, Any]], stop_on_error: bool,
                         planned: int | None = None) -> str:
        """Name every failed step, not just the last one, when the plan ran on.

        ``stop_on_error: false`` means "keep going after a failure", so a plan can
        finish with two or three broken steps. ``data.steps`` always listed them
        all, but the top-level ``message`` named one - and the message is often the
        only field that reaches a log (reported 2026-10-26: a 5-step plan with two
        failures read as one failure).

        A stopping plan says how many steps it never reached: "Step 13 (catia_pad)
        failed" leaves a caller unable to tell a 13-step plan from a 60-step one,
        and the report that asked for the count form asked for this too
        (2026-10-27, §5.1).
        """
        failed = [entry for entry in report if not entry["ok"]]
        first = failed[0]
        if stop_on_error:
            total = planned if planned is not None else len(report)
            not_run = max(total - len(report), 0)
            message = (f"1 of {total} planned steps failed at step "
                       f"{first['index']} ({first['tool']})")
            if not_run:
                message += f"; {not_run} step(s) were not run"
            return message
        listed = ", ".join(f"step {e['index']} ({e['tool']})" for e in failed)
        # One failure gets the same shape as two, because a script that parses this
        # message should not have to handle two grammars (reported 2026-10-27).
        # 0.3.203 (2026-12-23 report A3): when stop_on_error=false let every
        # step run, say so - '2 of 12 steps failed' read as if the other 10
        # had not run.
        if planned is not None and len(report) == planned:
            return (f"{len(failed)} of {planned} planned steps failed; all "
                    f"{planned} step(s) ran to the end (stop_on_error=false): "
                    f"{listed}")
        return f"{len(failed)} of {len(report)} steps failed: {listed}"

    @staticmethod
    def _orphans_call(names: list[str]) -> str:
        """The exact ``catia_delete_feature`` call that removes what a plan built.

        The 2026-12-02 report (F-10) cleaned up after two failed plans by hand,
        because the reply offered ``catia_delete_feature(names=[...])`` - prose
        shaped like code. Newest first: a feature cannot be deleted while a later
        one still consumes it, and one call takes the whole list.
        """
        quoted = ", ".join(repr(str(name)) for name in reversed(names))
        return f"catia_delete_feature(names=[{quoted}])"

    #: Above this many vertex cells the coordinate listing stops, and says so.
    #: The COUNT is unaffected - this only bounds a diagnostic dump.
    _VERTEX_POINT_CAP = 500

    def _vertex_point_lists(self, body: Any) -> dict[str, Any]:
        """Where the counted vertices are, and which cells were dropped.

        The 2026-11-21 report (P2-20) had 33 faces and 65 edges that matched its
        source part and three vertices that did not, with no way to ask which
        points were being counted - a total cannot answer that, coordinates can.
        Measured on that part on B30 2026-11-21: 30 counted points, 26 dropped
        sketch-wire corners, and **not one of the 26 was within 5.0 mm of a
        counted vertex**, so the rule was not merging coincident corners. That
        result is why this list exists: it is the measurement a caller needs to
        make the same check on their own part instead of trusting a count.
        """
        from catia_mcp.tools.measurement import (MeasurementTools,
                                                 read_measurable_points)
        from catia_mcp.topo_search import vertex_references

        kept_refs, excluded = vertex_references(self.conn, body)
        tools = MeasurementTools(self.conn)
        spa = tools._spa_workbench()

        # A datum plane has no border, so its "corners" read 1e6 mm out (the
        # same artefact `_bounded` filters in the bounding-box path). Listing
        # them would send a reader looking for vertices that are not there, so
        # they are counted and left out, not silently dropped.
        omitted = {"unbounded": 0}

        def read(refs: list[Any]) -> list[list[float]]:
            points = read_measurable_points(
                self.conn.app, spa, refs,
                fallback=lambda ref: tools._read_measurable_array(
                    spa.GetMeasurable(ref), "GetPoint", 3))
            kept: list[list[float]] = []
            for point in points:
                if any(abs(float(value)) >= tools._UNBOUNDED for value in point):
                    omitted["unbounded"] += 1
                    continue
                kept.append([round(float(value), 4) for value in point])
            return kept

        kept = kept_refs
        truncated = None
        if len(kept_refs) > self._VERTEX_POINT_CAP:
            kept = kept_refs[:self._VERTEX_POINT_CAP]
            truncated = f"{self._VERTEX_POINT_CAP} of {len(kept_refs)}"
        result: dict[str, Any] = {
            "vertex_points": read(kept),
            "vertex_points_note": (
                "The SOLID's vertices, in mm with 4 decimals, as the Vertex "
                "search returns them - 'vertices' is this list's length. "
                "'construction_vertex_points' is what the counting rule dropped, "
                "by reason: sketch-wire corners and datum-plane borders, which "
                "are not vertices of the solid. A count that disagrees with "
                "another kernel is settled by comparing these coordinates, not "
                "by comparing totals; a point that appears in BOTH lists is one "
                "the rule would have to keep, and on the part that raised this "
                "question none did."),
        }
        # The one number that separates "this build counts fewer PLACES" from
        # "this build counts the same places twice": the 2026-11-21 and
        # 2026-11-22 reports both ask for a rule that settles 30 against 33, and
        # a total cannot. Two vertices at the same coordinate (a seam, a
        # degenerate face) count twice in `vertices`; here they count once, so
        # `distinct_vertex_positions` below `vertices` is itself a finding.
        points = result["vertex_points"]
        distinct: dict[tuple[float, float, float], int] = {}
        for point in points:
            key = (round(float(point[0]), 3), round(float(point[1]), 3),
                   round(float(point[2]), 3))
            distinct[key] = distinct.get(key, 0) + 1
        result["distinct_vertex_positions"] = len(distinct)
        repeated = [{"point": [k[0], k[1], k[2]], "cells": n}
                    for k, n in distinct.items() if n > 1]
        if repeated:
            result["vertices_sharing_a_position"] = repeated[:20]
            result["vertices_sharing_a_position_note"] = (
                f"{len(repeated)} position(s) carry more than one vertex cell "
                "(rounded to 0.001 mm). That is the difference between counting "
                "CELLS and counting PLACES, and it is invisible in a total.")
        if truncated:
            result["vertex_points_truncated"] = truncated
        if excluded:
            listed = {}
            for reason, refs in sorted(excluded.items()):
                points = read(refs)
                if points:                      # a group can be all-unbounded
                    listed[reason] = points
            if listed:
                result["construction_vertex_points"] = listed
            if omitted["unbounded"]:
                result["construction_points_omitted"] = (
                    f"{omitted['unbounded']} point(s) omitted: their coordinates "
                    "read at or beyond 1e6 mm, which is how this build reports the "
                    "border of an infinite datum plane, not a vertex")
        return result

    def _topology_target(self, document: str | None) -> tuple[Any, Any]:
        """The part and body to count: the named open document, or the active one."""
        if not document:
            return self.conn.get_active_part(), self.conn.get_active_part_body()
        doc, matches = self.conn.resolve_document(document)
        if doc is not None:
            try:
                part = self.conn.part_of(doc)
                return part, part.MainBody
            except Exception as exc:  # noqa: BLE001 - a product, most likely
                raise RuntimeError(
                    f"'{doc.Name}' is open but is not a Part document, so there is "
                    f"no solid to count ({str(exc).splitlines()[0][:80]}). Use "
                    "catia_measure_topology without 'document' for an assembly."
                ) from exc
        if matches:
            # Same refusal as the measurement route, from the same resolver: this
            # used to be a second copy of the "first hit wins" loop (reported
            # 2026-10-28, P1).
            rows = self.conn.describe_matches(matches)
            raise CodedError(
                f"'{document}' matches {len(rows)} open documents: "
                # The same formatter catia_get_inertia uses: dropping the
                # "never saved" clause here left the caller hunting for a path
                # that does not exist (reported 2026-10-29, §5.2).
                + self.conn.format_matches(rows)
                + ". Nothing was counted - pass the full path of the one you mean.",
                code="DOCUMENT_NAME_AMBIGUOUS",
                modified=False,
                data={"candidates": rows}, stage="validate",
            )
        docs = self.conn.documents
        names = []
        for i in range(1, docs.Count + 1):
            try:
                names.append(str(docs.Item(i).Name))
            except Exception:  # noqa: BLE001
                continue
        raise CodedError(
            f"No open document matches '{document}'. Open documents: "
            f"{', '.join(names) or 'none'}. A part that exists only as a component "
            "of an open assembly is not in this list - open it with "
            "catia_open_document first.",
            # Same reasoning as the measurement route: a name that is not open is
            # not a CATIA failure (reported 2026-10-28, §5.3).
            code="DOCUMENT_NOT_FOUND",
            modified=False, stage="validate",
        )

    # Published in every topology answer: the counting rule changed twice, and a
    # stored expectation that is not re-baselined then reads as "the model is
    # wrong" (reported 2026-10-25).
    _COUNTING_RULE = (
        "These counts cover the SOLID only. Since 0.3.11 sketch wires and "
        "datum-plane borders are excluded, and since 0.3.15 sketch-wire vertex "
        "corners are too, which changed the numbers reported for an unchanged "
        "part (measured 0.3.10 -> 0.3.14: vertices 72 -> 96, faces 48 -> 46, "
        "edges 109 -> 101). Any expect.vertices / expect.faces / expect.edges "
        "stored before that has to be re-baselined before it is used as an "
        "acceptance criterion."
    )

    @staticmethod
    def _warning_text(text: str) -> list[str]:
        """The warning part of a reply, untrimmed enough to stay actionable.

        The actionable half of a warning is its END ("sample both sections the
        same way ... and rebuild"), which is exactly what a plain truncation
        removes: the 2026-11-08 report got "and this tool answered ok:t... (735
        chars)" and could not read the advice. Capped at 1500 characters so a
        pathological reply cannot flood the plan summary.
        """
        marker = text.upper().find("WARNING")
        try:
            payload = json.loads(text)
        except Exception:  # noqa: BLE001 - a plain-text reply
            payload = None
        if isinstance(payload, dict):
            # A structured reply answers this question itself, and an EMPTY
            # warnings list must not be mistaken for a warning: the key spells
            # the word, which is exactly the false positive 0.3.x fixed once
            # already on the text side.
            return [str(item) for item in payload.get("warnings") or []][:5]
        if marker < 0:
            return []
        segment = text[marker:].strip()
        return [segment[:1500] + ("..." if len(segment) > 1500 else "")]

    #: Characters kept from the END of a result that has to be cut.
    KEEP_TAIL_CHARS = 320

    @classmethod
    def _trim(cls, value: Any) -> str:
        """Shorten one step's reply, keeping its END as well as its start.

        Cutting only from the end lost the wrong half twice: 0.3.76 found a gap
        list whose coordinates were the part that disappeared, and the 2026-11-18
        report (R2) found the two error numbers the new control-point spline
        exists to report cut off at "they are the spline's definiti... (975
        chars)". A reply's conclusion - the numbers, the verdict, the advice -
        sits at the end, so both ends are kept and only the middle is dropped.
        """
        text = value if isinstance(value, str) else str(value)
        limit = MAX_RESULT_CHARS + cls.KEEP_TAIL_CHARS
        if len(text) <= limit:
            return text
        head = text[:MAX_RESULT_CHARS]
        tail = text[-cls.KEEP_TAIL_CHARS:]
        dropped = len(text) - limit
        return (f"{head} ... [{dropped} char(s) dropped from the middle of a "
                f"{len(text)}-char reply; the last {cls.KEEP_TAIL_CHARS} follow] "
                f"... {tail}")

    @staticmethod
    def _step_has_warning(result: Any) -> bool:
        """Did this step's reply carry a warning, in text or in a field?

        The test used to be ``"WARNING" in result.upper()``, which answers yes
        for a reply whose only warning-shaped thing is the KEY of an empty list:
        ``"warnings": []`` contains the word, so any tool that always emits that
        key would put every one of its steps into step_warnings and drown the
        real one. Measured 2026-11-03 against a step that succeeded with no
        warning: the text matched on the key alone.

        The paragraph form matters too - tools write " WARNING: nothing was
        removed" in the MIDDLE of a reply, so a line-start match would miss
        them; the substring test stays, with empty structured lists removed
        first. A non-empty ``warnings`` field counts even when no tool spelled
        the word out.
        """
        text = result if isinstance(result, str) else str(result or "")
        upper = text.upper()
        if "WARNING" not in upper:
            return False
        try:
            payload = json.loads(text)
        except Exception:  # noqa: BLE001 - a plain-text reply is the common case
            payload = None
        if isinstance(payload, dict) and payload.get("warnings"):
            return True
        # Strip empty structured lists before believing the substring: they are
        # the shape that made this test lie.
        stripped = re.sub(r'"WARNINGS"\s*:\s*\[\s*\]', "", upper)
        return "WARNING" in stripped

    # ---- measurement --------------------------------------------------------
    def _is_wireframe(self, selection_item: Any) -> bool:
        """True for sketch geometry that a topology search also returns.

        ``Topology.Edge`` on a body matches both solid edges (``Selection_REdge``)
        and the consumed sketch's lines (``Selection_WireREdge``); vertices are
        ``Selection_FVertex`` vs ``Selection_WireFVertex``. Counting ``sel.Count``
        blindly reports a 40x20x10 box as 16 edges / 12 vertices instead of 12 / 8,
        which silently defeats the whole point of comparing counts.
        """
        try:
            name = self.conn._dynamic(selection_item.Value).Name
        except Exception:
            return False
        return isinstance(name, str) and name.startswith("Selection_Wire")

    #: Faces whose RADIUS the census reads. One `GetMeasurable` per curved face
    #: (measured 2026-12-02: the 36-face part answered its whole census, radii
    #: included, in 625 ms) - so past this many the TYPES are still counted and
    #: the radii say why they are missing, instead of turning a fingerprint into
    #: a 10-second call.
    _FACE_RADIUS_LIMIT = 400

    #: `Face.Type` on this build answers "PlanarFace" / "CylindricalFace" /
    #: "ToroidalFace" / "SphericalFace" / "ConicalFace", and plain "Face" for at
    #: least one transition face on the 2026-12-02 reporter's part (measured on
    #: their P01 and P06, 36 and 15 faces). Stripping the suffix is what makes
    #: the census readable; an unrecognised string is kept AS IT CAME rather
    #: than folded into "other", because that is the vocabulary next time.
    _FACE_WORDS = {"planar": "planar", "cylindrical": "cylindrical",
                   "toroidal": "toroidal", "spherical": "spherical",
                   "conical": "conical"}

    def _faces_by_type(self, part: Any, cells: list[Any]) -> dict[str, Any]:
        """The report's cross-kernel fingerprint: how many faces of each kind.

        The 2026-12-02 report (§6) is right that a raw face COUNT cannot be
        compared between kernels - CATIA merges tangent faces, so its 36 faces
        against a source model's 62 was not a defect anybody could read. Grouped
        by analytic type it is comparable, and on their part it is decisive: the
        12 remaining R3 faces are 12 of the 14 fillets the model asks for, which
        is the missing-fillet answer the volume already showed.

        Costs nothing for the TYPE (`Face.Type` on a cell already enumerated);
        the RADIUS needs a measurable, which is where the limit applies.
        """
        census: dict[str, Any] = {}
        curved = 0
        unreadable = 0
        inferred_buckets: set[str] = set()
        try:
            spa = part.Parent.GetWorkbench("SPAWorkbench")
        except Exception:                       # noqa: BLE001
            spa = None
        for cell in cells:
            try:
                raw = str(cell.Type)
            except Exception:                   # noqa: BLE001
                raw = "unreadable"
            word = self._FACE_WORDS.get(
                raw[:-4].lower() if raw.lower().endswith("face") else raw.lower())
            # FACE.TYPE IS ONLY HONEST FOR TWO KINDS (2026-12-13 report, P1-5).
            # A chamfer's cone answers plain "Face", so this census put 5
            # chamfer faces under other:"Face":5 while catia_list_faces
            # (group_by=radius) correctly read them as conical in the same
            # document. The cross-kernel comparison the census exists for then
            # could not be made without a second call. Same rule, same evidence
            # as PartDesignTools._face_kind: a "Face" that answers Angle is
            # conical, one that answers Radius is spherical, neither is the
            # torus a rim fillet leaves. Measured on B30 2026-12-11 across one
            # document per kind.
            evidence = "Face.Type"
            if word is None and raw in ("Face", "face"):
                inferred = self._infer_curved_kind(spa, cell)
                if inferred is not None:
                    word, evidence = inferred, "Measurable (Face.Type said 'Face')"
            if word is None:
                bucket = census.setdefault("other", {})
                bucket[raw] = bucket.get(raw, 0) + 1
                continue
            if word == "planar":
                census["planar"] = census.get("planar", 0) + 1
                continue
            curved += 1
            bucket = census.setdefault(word, {})
            if evidence != "Face.Type":
                inferred_buckets.add(word)
            key = "radius unreadable"
            if spa is not None and curved <= self._FACE_RADIUS_LIMIT:
                try:
                    # Radius comes back in MILLIMETRES, like Length (measured
                    # 2026-12-02: 9.5 on a Ø19 face, 17.0 on the report's R17
                    # arcs). Area is the one SPA property in metres.
                    radius = float(spa.GetMeasurable(cell.Reference).Radius)
                    key = f"r={round(radius, 3):g}"
                except Exception:               # noqa: BLE001 - per face
                    unreadable += 1
            elif curved > self._FACE_RADIUS_LIMIT:
                key = "not read (face limit)"
            bucket[key] = bucket.get(key, 0) + 1
        census["total"] = len(cells)
        if curved:
            census["note"] = (
                "grouped by Face.Type, with each curved face's own radius. This is "
                "the fingerprint that survives a kernel change: CATIA MERGES "
                "tangent faces into one, so a raw count is not comparable across "
                "kernels - measured on the 2026-12-02 reporter's part, 36 faces "
                "here against 62 in the source model, and the 12 faces at r=3 are "
                "the 12 of its 14 R3 fillets that actually built. 'other' keeps "
                "the raw type string when it is not one of the five analytic "
                "kinds."
                + (f" Radii were read for the first {self._FACE_RADIUS_LIMIT} "
                   "curved faces only." if curved > self._FACE_RADIUS_LIMIT else ""))
        if inferred_buckets:
            census["inferred_kinds"] = sorted(inferred_buckets)
            census["note"] = census.get("note", "") + (
                " " + ", ".join(sorted(inferred_buckets)) + " came from a face "
                "whose Face.Type said only 'Face': Measurable.Angle answered for "
                "a cone, Measurable.Radius for a sphere, neither for the torus a "
                "rim fillet leaves (measured B30 2026-12-11). Before 0.3.193 "
                "these were all counted as other:\"Face\", which is why a "
                "chamfer's cone looked like an unclassified face here while "
                "catia_list_faces called it conical in the same document "
                "(2026-12-13 report, P1-5).")
        if unreadable:
            census["unreadable_radii"] = unreadable
        return census

    def _infer_curved_kind(self, spa: Any, cell: Any) -> str | None:
        """Cone / sphere / torus for a face whose ``Type`` is a bare 'Face'.

        Same evidence as ``PartDesignTools._face_kind``, measured on B30
        2026-12-11 one document per kind: a cone answers ``Measurable.Angle``
        (360 for a full revolve), a sphere answers ``Measurable.Radius``, and a
        torus answers neither. Returns None when there is no workbench to ask,
        so the caller keeps its ``other`` bucket rather than guessing.
        """
        if spa is None:
            return None
        try:
            measurable = spa.GetMeasurable(cell.Reference)
        except Exception:                       # noqa: BLE001 - leave it as other
            return None
        try:
            value = measurable.Angle
            if value is not None:
                return "conical"
        except Exception:                       # noqa: BLE001 - not a cone
            pass
        try:
            value = measurable.Radius
            if value is not None:
                return "spherical"
        except Exception:                       # noqa: BLE001 - not a sphere
            pass
        return "toroidal"

    def _count_topology(self, document: str | None = None,
                        include_vertex_points: bool = False) -> dict[str, Any]:
        part, body = self._topology_target(document)
        counts: dict[str, Any] = {}
        try:
            empty = body.Shapes.Count == 0
        except Exception:  # noqa: BLE001 - assume not empty, the counts will say
            empty = False
        if empty:
            # Nothing to search: an empty body answers "0 0 0", and the answer
            # needs to say why (reported 2026-10-25 - "0 faces" and "this part
            # holds no solid" are different verdicts, and only the second means
            # the counts cannot be used at all).
            counts.update({"faces": 0, "edges": 0, "vertices": 0, "part": part.Name})
            if document:
                counts["document"] = document
            counts["solid"] = False
            counts["note_empty"] = (
                f"Body '{body.Name}' holds no solid at all, so these zeroes mean "
                "'nothing to count', not 'counted and found empty'. The part may "
                "hold GSD surfaces, curves or sketches - measure those by name, and "
                "check catia_list_features for the tree."
            )
            counts["counting_rule"] = self._COUNTING_RULE
            return counts
        sel = self.conn.hso
        face_cells: list[Any] = []
        try:
            for kind, key in (("Face", "faces"), ("Edge", "edges"),
                              ("Vertex", "vertices")):
                # Same enumeration as catia_list_faces / catia_list_edges, which is
                # what Face.N / Edge.N address - now literally the same function,
                # because this counter used to apply its own filter and the two
                # drifted apart (reported three releases running, 2026-10-24).
                # It also handles the two failure modes reported on 2026-10-26: a
                # selection CATIA refuses to hand over, and a transient state in
                # which nearly every solid cell looks like construction (the same
                # untouched part answered "edges 1" and then "edges 12").
                stats: dict[str, Any] = {}
                cells = topology_cells(self.conn, body, kind, stats=stats)
                counts[key] = len(cells)
                if kind == "Face":
                    # Held for the census below, which needs the cells rather
                    # than the count. They stay valid: topology_cells keeps its
                    # selection alive for exactly this reason.
                    face_cells = list(cells)
                if stats.get("raw", len(cells)) != len(cells):
                    by_reason = dict(stats.get("excluded") or {})
                    counts[f"{key}_excluded"] = {
                        "total": stats["raw"] - len(cells),
                        "sketch_wire": sum(v for reason, v in by_reason.items()
                                           if "wire" in reason),
                        "datum_plane_borders": sum(v for reason, v in by_reason.items()
                                                   if "border" in reason
                                                   or "corner" in reason),
                        "raw_total": stats["raw"],
                        "by_reason": by_reason,
                    }
                if stats.get("retried"):
                    counts[f"{key}_retried"] = (
                        "the first enumeration of this part made almost every cell "
                        "look like construction geometry, so it was repeated and "
                        "the larger answer kept. The number below is the second "
                        "one - if it disagrees with an earlier reading of the same "
                        "untouched part, treat the earlier one as the broken one.")
        finally:
            try:
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass
        if "edges_excluded" in counts:
            excluded = counts["edges_excluded"]
            counts["note"] = (
                f"{excluded['total']} of {excluded['raw_total']} cells the Edge "
                "search returns are not edges of the solid (consumed sketch wires "
                f"{excluded['sketch_wire']}, datum-plane borders "
                f"{excluded['datum_plane_borders']}), so they are excluded here "
                "exactly as in catia_list_edges - the count, Edge.N and the edge "
                "fingerprints all refer to the same set.")
        if face_cells:
            try:
                counts["faces_by_type"] = self._faces_by_type(part, face_cells)
            except Exception as exc:            # noqa: BLE001 - never the answer
                counts["faces_by_type_error"] = str(exc).splitlines()[0][:90]
        counts["part"] = part.Name
        if counts.get("vertices") == 0 and "vertices_excluded" in counts:
            # A revolved solid genuinely has no vertex (a cylinder, a sphere, a
            # cone), and the excluded cells are sketch corners and the datum
            # planes' own borders. Without this sentence the pair reads like a
            # broken measurement: "0 vertices, 20 excluded" (reported 2026-10-25).
            excluded = counts["vertices_excluded"]
            counts["vertices_note"] = (
                "0 vertices is a real answer for a revolved or fully curved solid "
                "- there is no corner to count. The "
                f"{excluded['total']} excluded cell(s) are not missing vertices: "
                f"{excluded['sketch_wire']} sketch corner(s) and "
                f"{excluded['datum_plane_borders']} datum-plane border corner(s) "
                "that the Vertex search also returns."
            )
        if document:
            counts["document"] = document
        if include_vertex_points:
            counts.update(self._vertex_point_lists(body))
        try:
            # "0 faces" and "this part holds no solid" are different answers, and
            # only the second one means the counts cannot be used at all. Empty
            # parts came back as three zeroes with no word of warning (reported
            # 2026-10-25); catia_get_inertia already says "holds no solid".
            if body.Shapes.Count == 0:
                counts["solid"] = False
                counts["note_empty"] = (
                    f"Body '{body.Name}' holds no solid at all, so these zeroes mean "
                    "'nothing to count', not 'counted and found empty'. The part may "
                    "hold GSD surfaces, curves or sketches - measure those by name, "
                    "and check catia_list_features for the tree."
                )
            else:
                counts["solid"] = True
        except Exception:  # noqa: BLE001 - the flag is informative only
            pass
        # The counting rule is part of the answer, not a footnote: it changed
        # twice (0.3.11 excluded construction geometry, 0.3.15 excluded
        # sketch-wire vertex corners too), and each time an unchanged part
        # reported different numbers. A stored expectation that is not
        # re-baselined then reads as "the model is wrong" (reported 2026-10-25).
        counts["counting_rule"] = self._COUNTING_RULE
        return counts

    def _saved_sentence(self, report: dict[str, Any] | None) -> str:
        """One sentence about the disk, for the message a caller reads first."""
        if not report:
            return ""
        status = report.get("status")
        rows = report.get("documents") or []
        if status == "nothing_open":
            return ""
        if status == "skipped_plan_failed":
            return (" Nothing was saved (the plan failed), so the disk copy is older "
                    "and the model in memory holds a half-built one.")
        saved = [row for row in rows if row.get("state") == "saved"]
        already = [row for row in rows if row.get("state") == "already_saved"]
        bad = [row for row in rows
               if row.get("state") in ("failed", "no_path", "left_unsaved", "unknown")]
        if bad:
            listed = "; ".join(
                f"{row.get('document')} ({row.get('state')}"
                + (f": {str(row.get('error'))[:90]}" if row.get("error") else "")
                + ")" for row in bad[:3])
            return (f" WARNING: {len(bad)} of {len(rows)} document(s) are NOT on "
                    f"disk as they are in memory: {listed}. Every assertion above "
                    "measured the MODEL, so it says nothing about the file.")
        parts = []
        if saved:
            parts.append(f"{len(saved)} saved")
        if already:
            parts.append(f"{len(already)} already up to date")
        return f" {' and '.join(parts)} to disk."

    def _saved_state(self, document: str | None = None
                     ) -> tuple[bool | None, str | None]:
        """Is the document on disk the same as the model? (``Document.Saved``)

        Measured on B30 2026-12-04 (probe 183): right after catia_new_part this is
        True - the empty part WAS saved - and one pad later it is False. Close
        without saving, reopen, and the part answers "holds no solid", which is
        exactly the 2026-12-04 report's 11 empty files.
        """
        try:
            doc = self._named_document(document)
        except Exception as error:  # noqa: BLE001 - reported, not raised
            return None, f"the document could not be resolved ({str(error)[:80]})"
        try:
            flag = bool(doc.Saved)
        except Exception as error:  # noqa: BLE001
            return None, (f"Document.Saved is not readable on this document "
                          f"({str(error)[:60]})")
        vis_pending = False
        try:
            vis_pending = str(doc.Name) in (getattr(
                self.conn, "visibility_dirty", None) or set())
        except Exception:  # noqa: BLE001 - bookkeeping only
            vis_pending = False
        if flag and vis_pending:
            return False, ("the model reads as saved, but visibility was changed "
                           "in this session after the last save (Document.Saved "
                           "stays True after catia_set_visibility on some builds) "
                           "- the file on disk still has the old visibility")
        if flag:
            return True, None
        try:
            path = str(doc.FullName or "")
        except Exception:  # noqa: BLE001 - a pathless document
            path = ""
        return False, (
            "the model has UNSAVED CHANGES, so the file on disk does NOT hold what "
            "this plan built"
            + (f" ('{path}')" if path else " (and it has no path at all)"))

    def _save_touched(self, touched: list[str], auto_save: bool,
                      failed: bool, completed: bool = False) -> dict[str, Any]:
        """Save the documents the plan touched, and report each one.

        ``auto_save`` is on by default because the alternative is silent: a plan
        whose every assertion passes can still leave 11 of 16 files empty (the
        2026-12-04 report), and the failure only shows up when an assembly tries
        to use them. A FAILED plan is never saved - that would commit a
        half-built model - and the block says so.
        """
        report: dict[str, Any] = {
            "auto_save": bool(auto_save),
            "documents": [],
        }
        if not touched:
            report["status"] = "nothing_open"
            return report
        if failed:
            # 0.3.203 (2026-12-23 report A3): stop_on_error=false that ran ALL
            # steps is not 'plan aborted at step 2' - the status must not say
            # skipped_plan_failed for a plan whose last step ran. Still not
            # autosaved by default (partial model), but named accurately.
            if completed:
                report["status"] = "partial_success_unsaved"
                report["note"] = (
                    "the plan ran ALL its steps and some failed, so nothing was "
                    "saved on purpose: saving would put a partially built model "
                    "on disk. The documents are open with what the successful "
                    "steps built; call catia_save_document if that state is "
                    "what you want.")
            else:
                report["status"] = "skipped_plan_failed"
                report["note"] = (
                    "the plan failed, so nothing was saved on purpose: saving here "
                    "would put a half-built model on disk. The documents listed below "
                    "are open with whatever the steps before the failure built.")
            for name in touched:
                state, _note = self._saved_state(name)
                report["documents"].append({"document": name,
                                            "saved": state})
            return report

        for name in touched:
            row: dict[str, Any] = {"document": name}
            try:
                doc = self._named_document(name)
            except Exception as error:  # noqa: BLE001
                row.update(state="unknown", error=str(error)[:120])
                report["documents"].append(row)
                continue
            try:
                row["path"] = str(doc.FullName or "") or None
            except Exception:  # noqa: BLE001
                row["path"] = None
            vis_pending = False
            try:
                vis_pending = str(doc.Name) in (getattr(
                    self.conn, "visibility_dirty", None) or set())
            except Exception:  # noqa: BLE001 - bookkeeping only
                vis_pending = False
            if vis_pending:
                row["visibility_changed"] = True
            try:
                if not vis_pending and bool(doc.Saved):
                    row["state"] = "already_saved"
                    report["documents"].append(row)
                    continue
            except Exception:  # noqa: BLE001 - fall through and try to save
                pass
            if not row["path"]:
                row["state"] = "no_path"
                row["error"] = ("this document was created with defer_save (or has "
                                "never been saved), so it has no file to write to")
                report["documents"].append(row)
                continue
            if not auto_save:
                row["state"] = "left_unsaved"
                row["error"] = "auto_save=false, so the unsaved model was left alone"
                report["documents"].append(row)
                continue
            try:
                self._router["catia_save_document"].execute(
                    "catia_save_document", {"document": name})
                row["state"] = "saved"
                try:
                    row["bytes"] = os.path.getsize(str(row["path"]))
                except Exception:  # noqa: BLE001 - the size is a courtesy
                    row["bytes"] = None
            except Exception as error:  # noqa: BLE001
                row.update(state="failed", error=str(error)[:300])
            report["documents"].append(row)

        states = [row["state"] for row in report["documents"]]
        if "failed" in states:
            report["status"] = "partly_failed"
        elif "left_unsaved" in states or "no_path" in states:
            report["status"] = "partly_unsaved"
        elif all(state in ("saved", "already_saved") for state in states):
            report["status"] = "all_saved"
        else:
            report["status"] = "unknown"
        return report

    def _measure_part(self, document: str | None = None) -> dict[str, Any]:
        if self._router is None:
            return {}
        if document and not self._document_open(document):
            # A document that is not open cannot be measured, and the ANSWER is
            # the same for every assertion that names it. It used to come from
            # catia_get_inertia, whose "not open" error carries the whole open
            # list - twelve assertions copied nineteen paths twelve times (2026-
            # 12-04 report, P3-4). One short reason per document; the list of
            # open documents is appended ONCE to the plan's reply.
            return {"document": document,
                    "document_missing": True,
                    "inertia_error": f"'{document}' is not open"}
        if document:
            # A Product cannot be measured "by document": get_inertia needs a Part,
            # and the assembly's volume only comes from the aggregation route that
            # runs on the ACTIVE document. Activate, measure, restore (reported
            # 2026-10-26: `expect: {"document": "M113_asm", "volume_mm3": …}`
            # answered "exposes no 'Part'", so an assembly could not be asserted
            # at all in the per-document form).
            try:
                named = self._named_document(document)
            except Exception:  # noqa: BLE001 - let the named path report it
                named = None
            if named is not None and self._is_product_document(named):
                return self._measure_active_product(str(document))
        measurements: dict[str, Any] = {}
        target = {"document": document} if document else {}
        if document:
            measurements["document"] = document
        try:
            raw = self._router["catia_get_inertia"].execute("catia_get_inertia", target)
            if isinstance(raw, dict) and "ok" in raw and isinstance(raw.get("data"), dict):
                inertia = raw["data"]
            else:
                inertia = raw if isinstance(raw, dict) else json.loads(raw)
            measurements["volume_mm3"] = inertia.get("volume_mm3")
            measurements["area_mm2"] = inertia.get("area_mm2")
            # Carried through, not recomputed: on a part with two bodies these
            # numbers belong to the ACTIVE one (measured 2 000 vs 24 000 mm3 on
            # B30 2026-11-15), and a plan that built two bodies used to report one
            # body's volume under a key that looks like the part's (report C6).
            for key in ("scope", "body"):
                if inertia.get(key) is not None:
                    measurements[key] = inertia[key]
            if measurements.get("scope") == "active_body":
                measurements["scope_note"] = (
                    "volume / area / cog are the body that was IN WORK at the end "
                    f"of the plan ('{measurements.get('body', '?')}'), not the whole "
                    "part - catia_list_bodies reports every body's volume if you "
                    "need the total.")
            center = inertia.get("center_of_gravity_mm")
            if not isinstance(center, dict):
                # get_inertia reports an unavailable centroid as a string; treating
                # that as a dict raised "'str' object has no attribute 'get'".
                center = {}
            measurements["cog"] = [
                center.get("x"),
                center.get("y"),
                center.get("z"),
            ]
        except Exception as error:  # noqa: BLE001
            measurements["inertia_error"] = f"{type(error).__name__}: {error}"
        try:
            # A Product has no Part, so counting topology on it cannot work - but
            # that is not an error of this run, and reporting it as
            # "topology_error" next to a perfectly good volume read like a failed
            # measurement (reported 2026-10-24).
            #
            # The test is the DOCUMENT TYPE, not "does .Product resolve":
            # PartDocument carries a stub Product, so probing for the property
            # made every part report "n/a (Product document)" and threw away its
            # face/edge/vertex counts (found 2026-10-25 while adding per-document
            # assertions - the same trap that made add_component fail on a Part).
            if not self._is_product_document(self._named_document(document)):
                raise PreconditionRejected("not a Product document")
            measurements["topology"] = (
                "n/a (Product document: faces/edges/vertices belong to each part - "
                "run catia_measure_topology while a part is active)")
            # An assembly's surface area is not "missing data", it is not a
            # thing a Product has. A bare null read as "this assembly has no
            # area" (reported 2026-10-25).
            if measurements.get("area_mm2") is None:
                measurements["area_mm2"] = "n/a (Product document)"
        except Exception:  # noqa: BLE001 - not a Product, so count them
            try:
                counts = self._count_topology(document)
                measurements.update(
                    faces=counts.get("faces"),
                    edges=counts.get("edges"),
                    vertices=counts.get("vertices"),
                )
            except Exception as error:  # noqa: BLE001
                measurements["topology_error"] = f"{type(error).__name__}: {error}"
        # Whether the disk matches the model, so `expect: {"saved": true}` has
        # something to assert against (2026-12-04 report, A1).
        state, note = self._saved_state(document)
        measurements["saved"] = state
        if note:
            measurements["saved_note"] = note
        return measurements

    def _measure_active_product(self, document: str) -> dict[str, Any]:
        """Measure an assembly by making it active, then put the session back."""
        previous = None
        try:
            previous = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._router["catia_activate_document"].execute(
                "catia_activate_document", {"name": document})
            data = self._measure_part()
        finally:
            if previous and previous != document:
                try:
                    self._router["catia_activate_document"].execute(
                        "catia_activate_document", {"name": previous})
                except Exception:  # noqa: BLE001 - the numbers are the point
                    pass
        data["document"] = document
        return data

    @staticmethod
    def _is_product_document(doc: Any) -> bool:
        """Whether ``doc`` is an assembly, decided by its type - not by ``.Product``."""
        try:
            kind = str(doc.Type)
        except Exception:  # noqa: BLE001 - fall back to the file name
            kind = ""
        if kind:
            return "PRODUCT" in kind.upper()
        try:
            return str(doc.FullName).upper().endswith(".CATPRODUCT")
        except Exception:  # noqa: BLE001 - unsaved and untyped: assume no
            return False

    def _document_open(self, document: str) -> bool:
        """Whether ``document`` names an open document, by Name or stem."""
        try:
            docs = self.conn.documents
        except Exception:  # noqa: BLE001 - no session: let the router speak
            return True
        wanted = str(document).strip().casefold()
        for i in range(1, docs.Count + 1):
            try:
                name = str(docs.Item(i).Name).casefold()
            except Exception:  # noqa: BLE001
                continue
            if wanted in {name, name[:-8]}:
                return True
        return False

    def _open_documents_sentence(self) -> str:
        """One line naming what IS open, for a reply that already failed.

        The list is capped: a session with 19 documents (15 of them CATIA's own
        CATfct samples) does not need all 19 inside an assertion message, and the
        caller can always ask catia_list_documents (2026-12-04 report, P3-4).
        """
        try:
            docs = self.conn.documents
            names = [str(docs.Item(i).Name) for i in range(1, docs.Count + 1)]
        except Exception:  # noqa: BLE001 - a hint must never fail a plan
            return ""
        if not names:
            return " No document is open."
        shown = ", ".join(names[:8])
        more = f", and {len(names) - 8} more (catia_list_documents)" if len(names) > 8 else ""
        return (f" Open right now: {shown}{more}. The list is printed once here; "
                "every 'is not open' above refers to it.")

    def _named_document(self, document: str | None) -> Any:
        """The open document called ``document``, or the active one when None."""
        if not document:
            return self.conn.active_document
        docs = self.conn.documents
        key = document.strip().casefold()
        for i in range(1, docs.Count + 1):
            doc = docs.Item(i)
            try:
                names = {str(doc.Name).casefold(), str(doc.Name).casefold()[:-8]}
            except Exception:  # noqa: BLE001
                continue
            if key in names:
                return doc
        raise ArgumentRejected(
            f"'{document}' is not open. catia_list_documents names the "
            f"{docs.Count} document(s) that are."
        )

    # ---- assertions ---------------------------------------------------------
    def _check_all(self, expect: Any, active: dict[str, Any]
                   ) -> list[dict[str, Any]]:
        """Assertions for one expect object, or one per entry of a list of them.

        An entry may name a document, which is measured on its own instead of the
        active one - the difference between "one plan per part" and one plan that
        builds and verifies thirty parts in a single submission (reported
        2026-10-25).
        """
        if not expect:
            return []
        entries = expect if isinstance(expect, list) else [expect]
        checks: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            document = entry.get("document") or entry.get("doc")
            actual = active
            if document:
                actual = self._measure_part(str(document))
            for check in self._check(entry, actual):
                if document:
                    check["document"] = str(document)
                checks.append(check)
        return checks

    @staticmethod
    def _assertion_line(check: dict[str, Any]) -> str:
        """One failed assertion, in words that say what actually happened.

        "expected 1.0, got None" is literally true and useless: it does not say
        whether the model is wrong or the measurement never happened.
        """
        where = f"{check['document']}: " if check.get("document") else ""
        if check.get("unavailable"):
            return (f"{where}{check['name']}: expected {check['expected']}, but it "
                    f"could not be measured ({check['unavailable']})")
        return (f"{where}{check['name']}: expected {check['expected']}, "
                f"got {check['actual']}")

    def _check(self, expect: dict[str, Any], actual: dict[str, Any]) -> list[dict[str, Any]]:
        checks: list[dict[str, Any]] = []

        def tolerance(value: float, target: float, pct: float) -> bool:
            return abs(value - target) <= abs(target) * pct / 100.0

        def why_missing() -> str:
            return str(actual.get("inertia_error") or
                       actual.get("topology_error") or
                       "the measurement returned nothing for this key")

        def unavailable(name: str, expected: Any, reason: str) -> None:
            # An assertion that cannot be evaluated is a FAILED assertion, never a
            # skipped one. 0.3.20 dropped it instead: `expect: {"document": …,
            # "volume_mm3": 1.0}` on an assembly answered PLAN_OK with an empty
            # `assertions` list, so a wrong expectation of 1.0 against 76 million
            # mm3 was reported as a pass (reported 2026-10-26).
            checks.append({
                "name": name,
                "expected": expected,
                "actual": None,
                "pass": False,
                "unavailable": reason,
            })

        if "volume_mm3" in expect:
            if actual.get("volume_mm3") is None:
                unavailable("volume_mm3", expect["volume_mm3"], why_missing())
            else:
                target = float(expect["volume_mm3"])
                value = float(actual["volume_mm3"])
                pct = float(expect.get("volume_tolerance_pct", 1.0))
                checks.append(
                    {
                        "name": "volume_mm3",
                        "expected": target,
                        "actual": round(value, 4),
                        "delta_pct": round((value - target) / target * 100.0, 4) if target else None,
                        "tolerance_pct": pct,
                        "pass": tolerance(value, target, pct),
                    }
                )

        if "area_mm2" in expect:
            value = actual.get("area_mm2")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                # "n/a (Product document)" lands here - a Product has no area, so
                # an area assertion against one cannot pass.
                unavailable("area_mm2", expect["area_mm2"],
                            value if isinstance(value, str) else why_missing())
            else:
                target = float(expect["area_mm2"])
                pct = float(expect.get("area_tolerance_pct", 1.0))
                checks.append(
                    {
                        "name": "area_mm2",
                        "expected": target,
                        "actual": round(float(value), 4),
                        "delta_pct": round((float(value) - target) / target * 100.0, 4) if target else None,
                        "tolerance_pct": pct,
                        "pass": tolerance(float(value), target, pct),
                    }
                )

        for key in ("faces", "edges", "vertices"):
            if key in expect:
                value = actual.get(key)
                # Counts are exact: a partial feature or a missing fillet shows up here
                # even when the volume is within tolerance.
                check: dict[str, Any] = {
                    "name": key,
                    "expected": expect[key],
                    "actual": value,
                    "pass": value == expect[key],
                }
                if value is None:
                    check["unavailable"] = why_missing()
                checks.append(check)

        if "saved" in expect:
            value = actual.get("saved")
            if not isinstance(value, bool):
                unavailable("saved", expect["saved"],
                            str(actual.get("saved_note") or why_missing()))
            else:
                check = {"name": "saved", "expected": bool(expect["saved"]),
                         "actual": value, "pass": value == bool(expect["saved"])}
                if actual.get("saved_note"):
                    check["note"] = actual["saved_note"]
                checks.append(check)

        if "cog" in expect:
            value = actual.get("cog")
            if not isinstance(value, (list, tuple)) or None in list(value):
                unavailable("cog", expect["cog"], why_missing())
            else:
                target = [float(v) for v in expect["cog"]]
                vector = [float(v) for v in value]
                distance = sum((a - b) ** 2 for a, b in zip(vector, target)) ** 0.5
                limit = float(expect.get("cog_tolerance_mm", 0.5))
                checks.append(
                    {
                        "name": "cog",
                        "expected": target,
                        "actual": [round(v, 4) for v in vector],
                        "distance_mm": round(distance, 4),
                        "tolerance_mm": limit,
                        "pass": distance <= limit,
                    }
                )
        return checks
