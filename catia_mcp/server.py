"""MCP transport with one shared CATIA connection and one serial STA worker."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from jsonschema import ValidationError, validate
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.types import (
    CallToolResult,
    GetPromptResult,
    Prompt,
    Resource,
    TextContent,
    Tool,
)
from pydantic import AnyUrl

from catia_mcp import __version__
from catia_mcp.connection import CATIAConnection, is_com_disconnect_error
from catia_mcp.results import (
    NO_RECOVERY,
    ArgumentRejected,
    InternalError,
    failure_code,
    is_read_only,
    operation_result,
    reject_validation,
)
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.blueprint import BlueprintTools
from catia_mcp.tools.appearance import AppearanceTools
from catia_mcp.tools.diagnostics import DiagnosticsTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.export import ExportTools
from catia_mcp.tools.gsd import GSDTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.knowledge import KnowledgeTools
from catia_mcp.tools.drawing import DraftingTools
from catia_mcp.tools.planner import PlannerTools
from catia_mcp.tools.sheetmetal import SheetMetalTools
from catia_mcp.tools.sketcher import SketcherTools

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    handlers=[
        logging.FileHandler(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "catia_mcp.log"),
            encoding="utf-8",
        ),
        logging.StreamHandler(sys.stderr),
    ],
)
logger = logging.getLogger("catia_mcp")


def structured_result(data: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[
            TextContent(
                type="text", text=json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
            )
        ],
        structuredContent=data,
        isError=data.get("ok") is not True,
    )


def failure(
    code: str,
    message: str,
    stage: str,
    modified: bool | None,
    tool: str,
    rolled_back: bool | None = None,
    recovery: Any = None,
    next_actions: list[str] | None = None,
    data_extra: dict[str, Any] | None = None,
) -> CallToolResult:
    data: dict[str, Any] = {"failure_stage": stage}
    if data_extra:
        # Structured detail the message can only spell out in prose: an ambiguous
        # document name publishes the candidates, so a caller can choose one
        # instead of parsing an error string (reported 2026-10-28, P1).
        data.update(data_extra)
    return structured_result(
        operation_result(
            tool=tool,
            ok=False,
            code=code,
            message=message,
            data=data,
            modified=modified,
            rolled_back=rolled_back,
            recovery=recovery,
            next_actions=next_actions,
        )
    )


#: Named toolset profiles to shrink the tool schema injected into an LLM.
#: ``"full"`` (the default) registers every module for full backward compat.
TOOL_PROFILES: dict[str, tuple[str, ...] | None] = {
    "full": None,
    "core": (
        "document_tools",
        "sketcher_tools",
        "part_design_tools",
        "measurement_tools",
        "diagnostics_tools",
        "planner_tools",
    ),
    "solid": (
        "document_tools",
        "sketcher_tools",
        "part_design_tools",
        "measurement_tools",
        "export_tools",
        "appearance_tools",
        "diagnostics_tools",
        "planner_tools",
    ),
    "surface": (
        "document_tools",
        "sketcher_tools",
        "part_design_tools",
        "gsd_tools",
        "measurement_tools",
        "export_tools",
        "appearance_tools",
        "diagnostics_tools",
        "planner_tools",
    ),
    "assembly": (
        "document_tools",
        "assembly_tools",
        "appearance_tools",
        "measurement_tools",
        "export_tools",
        "diagnostics_tools",
        "planner_tools",
    ),
    "drawing": (
        "document_tools",
        "drafting_tools",
        "blueprint_tools",
        "knowledge_tools",
        "export_tools",
        "diagnostics_tools",
        "planner_tools",
    ),
}


#: Tools explicitly permitted in ``--read-only`` mode in addition to pure
#: inspection/measurement prefixes (excludes disk-writing export/screenshot).
READ_ONLY_MODE_EXTRAS = frozenset(
    {
        "catia_connect",
        "catia_disconnect",
        "catia_open_document",
        "catia_inspect_editable_parameters",
        "catia_probe_assembly_dofs",
    }
)
READ_ONLY_MODE_BLOCKED = frozenset({"catia_screenshot"})


def _is_read_only_mode_tool(name: str) -> bool:
    """True if *name* is safe to expose when ``--read-only`` mode is enabled."""
    if name in READ_ONLY_MODE_BLOCKED or name.startswith("catia_export"):
        return False
    if name in READ_ONLY_MODE_EXTRAS:
        return True
    return is_read_only(name)


class CATIAMCPServer:
    def __init__(self, profile: str = "full", read_only: bool = False) -> None:
        normalized_profile = (profile or "full").strip().lower()
        if normalized_profile not in TOOL_PROFILES:
            raise ArgumentRejected(
                f"Unknown server profile: {profile!r}. Choose one of: "
                f"{', '.join(sorted(TOOL_PROFILES))}",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        self.profile = normalized_profile
        self.read_only = bool(read_only)
        # Pass the project version explicitly. Without it the mcp library fills
        # in ITS OWN version, so a client doing initialize saw
        # serverInfo.version = "1.30.0" - the version of the dependency - for a
        # 0.3.2 server. Reported by a user installing v0.3.2 on V5-6R2022.
        self.server = Server("catia-v5-mcp", version=__version__)
        self.connection = CATIAConnection()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="catia-sta")
        self.document_tools = DocumentTools(self.connection)
        self.sketcher_tools = SketcherTools(self.connection)
        self.part_design_tools = PartDesignTools(self.connection)
        self.gsd_tools = GSDTools(self.connection)
        self.diagnostics_tools = DiagnosticsTools(self.connection)
        self.assembly_tools = AssemblyTools(self.connection)
        self.appearance_tools = AppearanceTools(self.connection)
        self.measurement_tools = MeasurementTools(self.connection)
        self.export_tools = ExportTools(self.connection)
        self.knowledge_tools = KnowledgeTools(self.connection)
        self.drafting_tools = DraftingTools(self.connection)
        # The SAME sketcher instance: it owns the open-sketch state, so an import
        # drawn through a second instance would leave the server's copy believing
        # no sketch is open (and _ensure_sketch_open would refuse the next call).
        self.blueprint_tools = BlueprintTools(self.connection, self.sketcher_tools)
        # The document tools, because catia_new_sheetmetal is catia_new_part plus
        # the parameter set - the ASCII fallback and the overwrite refusal belong
        # in one place, not two.
        self.sheetmetal_tools = SheetMetalTools(self.connection,
                                                self.document_tools)
        self.planner_tools = PlannerTools(self.connection)
        all_modules = [
            self.document_tools,
            self.sketcher_tools,
            self.part_design_tools,
            self.gsd_tools,
            self.diagnostics_tools,
            self.assembly_tools,
            self.appearance_tools,
            self.measurement_tools,
            self.export_tools,
            self.knowledge_tools,
            self.drafting_tools,
            self.blueprint_tools,
            self.sheetmetal_tools,
            self.planner_tools,
        ]
        selected_attrs = TOOL_PROFILES[self.profile]
        self._tool_modules = (
            all_modules
            if selected_attrs is None
            else [getattr(self, attr) for attr in selected_attrs]
        )
        self._tool_router: dict[str, Any] = {}
        self._schemas: dict[str, dict] = {}
        for module in self._tool_modules:
            for definition in module.get_tool_definitions():
                name = definition["name"]
                if name in self._tool_router:
                    raise InternalError(f"Duplicate tool: {name}")
                if self.read_only and not _is_read_only_mode_tool(name):
                    continue
                self._tool_router[name] = module
                self._schemas[name] = definition["inputSchema"]
        # The planner dispatches sub-steps through this same router, so it can
        # only be bound once every module has registered its tools.
        self.planner_tools.bind(self._tool_router)
        # Let catia_diagnose report the count and profile it actually registered.
        self.diagnostics_tools.tool_count = len(self._tool_router)
        self.diagnostics_tools.profile = self.profile
        self._setup_handlers()

    def _setup_handlers(self) -> None:
        @self.server.list_tools()
        async def handle_list_tools() -> list[Tool]:
            return [
                Tool(**definition)
                for module in self._tool_modules
                for definition in module.get_tool_definitions()
                if definition["name"] in self._tool_router
            ]

        @self.server.call_tool(validate_input=False)
        async def handle_call_tool(name: str, arguments: dict[str, Any] | None) -> CallToolResult:
            return await self.call_tool(name, arguments or {})

        from catia_mcp.prompts_and_resources import (
            list_prompts_spec,
            list_resources_spec,
            read_resource_content,
            render_prompt,
        )

        @self.server.list_prompts()
        async def handle_list_prompts() -> list[Prompt]:
            return list_prompts_spec()

        @self.server.get_prompt()
        async def handle_get_prompt(
            name: str, arguments: dict[str, str] | None
        ) -> GetPromptResult:
            return render_prompt(name, arguments)

        @self.server.list_resources()
        async def handle_list_resources() -> list[Resource]:
            return list_resources_spec()

        @self.server.read_resource()
        async def handle_read_resource(uri: AnyUrl) -> list[ReadResourceContents]:
            profiles_summary = self._profiles_summary()
            text, mime = read_resource_content(
                str(uri),
                version=__version__,
                profile=self.profile,
                tool_count=len(self._tool_router),
                profiles_summary=profiles_summary,
            )
            return [ReadResourceContents(content=text, mime_type=mime)]

    def _profiles_summary(self) -> dict[str, Any]:
        """Static summary of tool counts per named profile without building extra servers."""
        module_counts = {
            attr: len(getattr(self, attr).get_tool_definitions())
            for attr in (
                "document_tools",
                "sketcher_tools",
                "part_design_tools",
                "gsd_tools",
                "diagnostics_tools",
                "assembly_tools",
                "appearance_tools",
                "measurement_tools",
                "export_tools",
                "knowledge_tools",
                "drafting_tools",
                "blueprint_tools",
                "sheetmetal_tools",
                "planner_tools",
            )
        }
        out: dict[str, Any] = {}
        for pname, attrs in TOOL_PROFILES.items():
            chosen = list(module_counts) if attrs is None else list(attrs)
            out[pname] = {
                "tool_count": sum(module_counts[a] for a in chosen),
                "modules": chosen,
            }
        return out

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        future = asyncio.get_running_loop().run_in_executor(
            self._executor, self._execute_tool, name, arguments
        )
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            future.add_done_callback(
                lambda completed: completed.exception() if not completed.cancelled() else None
            )
            raise

    def _declared_arguments(self, name: str) -> set[str] | None:
        """The top-level keys this tool's schema declares, or None if it declares none.

        None means "cannot tell an alias from a typo": a tool whose inputSchema
        has no ``properties`` block is left alone rather than having every
        argument it receives rejected as unknown.
        """
        schema = self._schemas.get(name) or {}
        props = schema.get("properties")
        if not isinstance(props, dict):
            return None
        return set(props)

    def _session_state(self) -> str:
        """A short snapshot of the document state, for failure messages.

        CATIA reports automation failures as a bare "method failed" - the
        actual cause is almost always the document state, not the arguments.
        Three of the bugs found on 2026-10-22 were invisible for exactly this
        reason: the in-work object sitting on a geometrical set, a topology
        reference that had been invalidated by clearing the selection, and a
        body whose last feature had not been rebuilt yet. None of them produced
        a message that pointed at the state.

        The readings live in ``connection.session_snapshot`` so that
        ``catia_diagnose`` publishes the SAME state this line quotes - the
        message used to say "catia_diagnose reports both" while diagnose
        reported neither (reported 2026-10-27).
        """
        from catia_mcp.connection import session_line

        try:
            return session_line(self.connection)
        except Exception:  # noqa: BLE001 - a message must never fail here
            return "document=<unknown>"

    @staticmethod
    def _invalid_argument_message(error: Any) -> str:
        """The schema's own sentence, with the ARGUMENT it is about in front.

        jsonschema answers "'iso' is not one of [...]" - true, and unusable when
        the call carried twelve arguments. The path is the field the sentence is
        about, so it leads. The 2026-12-02 report (§7.1) is the same property
        from the other side: a reply that names an argument the caller did not
        pass costs more than no reply at all.
        """
        text = str(getattr(error, "message", error))
        path = ".".join(str(part) for part in (getattr(error, "path", None) or ()))
        if path and path not in text:
            return f"{path}: {text}"
        return text

    def _execute_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        module = self._tool_router.get(name)
        # Computed ONCE, before the first failure path, because it is a fact about
        # the TOOL and not about where it failed. Only the `except` branch used to
        # ask, so a read-only tool that failed argument validation got the full
        # recovery block ("inspect the CATIA model before retrying") while the
        # same tool failing at execution got none - a contract with an exception,
        # and the exception was the wrong half (reported 2026-10-28, §P3).
        read_only = is_read_only(name)
        if module is None:
            if getattr(self, "read_only", False):
                return failure(
                    "READ_ONLY_MODE",
                    f"Tool '{name}' is not available: the server runs in read-only "
                    "mode and only exposes inspection and measurement tools.",
                    "validate",
                    False,
                    name,
                    recovery=NO_RECOVERY,
                )
            return structured_result(reject_validation(
                tool=name, code="UNKNOWN_TOOL",
                message=f"Unknown tool: {name}",
                next_actions=[
                    "Check the name against the catia_* tools this server "
                    "publishes - nothing was called"]))
        # BEFORE the schema check, deliberately. A caller who passed
        # `elem2_name` while also forgetting `element2` used to be told about the
        # missing one, because jsonchema ran first - and the missing one is the
        # symptom of the typo, not its cause. The unknown key is the diagnosis
        # (reported 2026-10-31, observation 2).
        # An argument this tool never reads is not harmless. The call succeeds,
        # measures something else, and returns a well-formed reply: on
        # 2026-10-31 catia_get_inertia answered the ACTIVE part's volume for
        # {"component": "NP42.1"} (5760.0 mm3 where the named part is 1536.0),
        # with isError=false and no warning - the failure class that is hardest
        # to notice, because nothing about the shape of the reply is wrong.
        # `component` is declared by catia_get_bounding_box and read by nobody
        # here, so a caller who learned the habit from the sister tool gets a
        # silent wrong number.
        #
        # Rejected rather than warned: a warning on a successful reply is read
        # by the same people who did not read the schema. This happens at the
        # validate stage, before ensure_connected, so nothing is opened and
        # `modified` is a known no.
        declared_arguments = self._declared_arguments(name)
        if declared_arguments is not None:
            unknown = [key for key in arguments if key not in declared_arguments]
            if unknown:
                return structured_result(reject_validation(
                    tool=name, code="UNKNOWN_ARGUMENT",
                    message=(
                        f"{name} does not read "
                        f"{', '.join(repr(k) for k in sorted(unknown))}. Its "
                        f"arguments are: "
                        f"{', '.join(sorted(declared_arguments)) or 'none'}. "
                        "Nothing was called, so no number in a reply could have "
                        "been about the argument you passed."),
                    # The hint has to be about THIS call. Until 0.3.166 it was a
                    # fixed sentence that always named 'component' - a parameter
                    # of catia_get_bounding_box and the assembly tools - so a
                    # caller whose unknown key was something else read a
                    # paragraph about an argument that was never in their call
                    # (reported 2026-12-02, §7.1). It now names the keys that were
                    # passed, and mentions 'component' only when it is one of
                    # them.
                    next_actions=[
                        "Drop " + ", ".join(repr(key) for key in sorted(unknown))
                        + ", or call the tool that declares it",
                    ] + ([
                        "'component' belongs to catia_get_bounding_box and the "
                        "assembly tools; the measurement tools take 'document' to "
                        "name a file",
                    ] if "component" in unknown else []),
                    data={"unknown_arguments": sorted(unknown),
                          "declared_arguments": sorted(declared_arguments)}))

        try:
            validate(arguments, self._schemas[name])
        except ValidationError as error:
            # Nothing was opened, read or written - for EVERY tool, not only the
            # read-only ones. `recovery=NO_RECOVERY if read_only else None` was
            # the same mistake as `run_plan(steps=[])`: a WRITER whose arguments
            # failed to validate was told "model changes were not verified,
            # inspect the CATIA model" before it had touched one (reported
            # 2026-10-29, report B §5.1, which reached the caller through
            # `catia_run_plan`). A rejection at the validate stage happens before
            # the first COM call, whoever the tool is.
            return structured_result(reject_validation(
                tool=name, code="INVALID_ARGUMENT",
                message=self._invalid_argument_message(error),
                next_actions=[
                    "Fix the argument named in the message and retry - this call "
                    "was rejected before it reached CATIA, so nothing was opened, "
                    "measured or changed"]))
        logger.info("Tool call: %s(%s)", name, arguments)
        stage = "connect"
        try:
            # A tool that declares NO_SESSION must not open one. Until 0.3.129
            # this connected for everything but connect/disconnect, so
            # catia_server_info - documented in 0.3.127 as "never connects, it
            # answers connected=false" - started CATIA to read a version, and
            # catia_read_drawing, which parses a file, could not run without a
            # session either. Found from CI: a machine with no CATIA failed two
            # envelope tests at the connect stage before their tool ever ran.
            session_free = getattr(module, "NO_SESSION", ())
            if (name not in {"catia_connect", "catia_disconnect"}
                    and name not in session_free):
                self.connection.ensure_connected()
            stage = "connect" if name == "catia_connect" else "execute"
            result = module.execute(name, arguments)
            if isinstance(result, dict):
                logger.info("Tool result: %s %s", name, result.get("code"))
                return structured_result(result)
            logger.info("Tool result: %s", result[:200])
            return CallToolResult(content=[TextContent(type="text", text=result)])
        except Exception as error:
            logger.exception("Tool failed: %s: %s", name, error)  # noqa: TRY401 -- log preview includes the error message
            # The code comes from the failure, not from its Python type. This line
            # used to be `"UNSUPPORTED_CAPABILITY" if isinstance(AttributeError)
            # else "COM_ERROR"`, which flattened NO_MATERIAL and SKETCH_NOT_FOUND
            # into COM_ERROR on the bare-call path while catia_run_plan kept them
            # - one failure, two semantics, reported 2026-10-28 as a P0.
            code = failure_code(str(error), error, default="COM_ERROR")
            message = str(error)
            declared = getattr(error, "code", None)
            extra_data = dict(getattr(error, "data", None) or {})
            next_actions = getattr(error, "next_actions", None)
            disconnected = is_com_disconnect_error(error)
            if disconnected:
                health = (
                    self.connection.handle_com_disconnect(error, tool=name)
                    if hasattr(self.connection, "handle_com_disconnect")
                    else None
                )
                if not declared:
                    code = "COM_DISCONNECTED"
                if health is not None:
                    extra_data["session_health"] = health
                if not next_actions:
                    next_actions = [
                        "CATIA COM session disconnected; stale in-memory handles "
                        "were cleared automatically. Verify CATIA is running and "
                        "call catia_connect or retry the operation."
                    ]
            # The raise site knows whether CATIA was ever reached. A tool that
            # refuses an argument from its own tables raises ArgumentRejected,
            # whose `stage` is "validate"; without this line that refusal was
            # reported as an execution failure - COM_ERROR for a call that made
            # no COM call, with "check the state above: in_work_object may be a
            # geometrical set" printed under a message that had just said
            # "Edge.99 is out of range: the final shape exposes 12 edge(s)"
            # (reported 2026-10-31, P1). Read before the message branches, so
            # both the paragraph and the recovery block below agree with it.
            #
            # 0.3.68 tried to INFER this from a bare ValueError and reverted the
            # same hour: `test_server_runtime` raises ValueError("Wrong sketch")
            # as its stand-in for an ordinary failure, and the inference turned
            # that into ARGUMENT_REJECTED / modified false - a claimed fact
            # about a model nobody had read. A type is not evidence that a tool
            # only looked at its arguments, so the envelope stays a thing the
            # raise site DECLARES (reported 2026-11-05, P1: the answer to "the
            # sites keep being missed" is a guard that fails CI, not a guess
            # made at the envelope layer - see tests/test_argument_envelopes.py).
            stage = getattr(error, "stage", stage)
            # ONLY when nobody declared it. This paragraph used to be written over
            # every UNSUPPORTED_CAPABILITY, including the four assembly-constraint
            # tools, which refuse at `validate` with a message that names three
            # measurement rounds and says plainly that no cause is established -
            # and then had "a stale pywin32 gen_py cache may be blocking
            # resolution ... a missing workbench licence can also lock methods"
            # appended underneath it. That is the text a reader acts on, and the
            # 2026-11-21 report was written from it: `catia_fix_constraint`
            # answered with two contradictory explanations of one refusal
            # (reported 2026-11-22, P8 - the schema had been corrected in 0.3.154
            # and the runtime constant was not).
            #
            # `declared` is the raise site's own code. When it is set, the site
            # knows what it refused and its message already says what to do, so
            # the envelope only adds the session state below.
            if disconnected:
                message = (
                    f"{error}\n\n"
                    "Session state: disconnected (stale in-memory handles were "
                    "cleared automatically; reconnect before retrying)."
                )
            elif code == "UNSUPPORTED_CAPABILITY" and not declared:
                message = (
                    f"UNSUPPORTED_CAPABILITY in {name}: the required CATIA automation "
                    f"method did not resolve ({error}). This is what CATIA reports when "
                    "the object exists and the MEMBER does not - either absent from this "
                    "release, or hidden from a stale pywin32 gen_py cache. Clearing a "
                    "cache cannot add an absent method, so the two are worth separating "
                    "before changing anything: catia_diagnose lists which members "
                    "resolved and which did not, on this machine, right now."
                )
            elif stage == "execute" and declared:
                message = f"{error}\n\nSession state: {self._session_state()}"
            elif stage == "execute":
                message = (
                    f"{error}\n\n"
                    f"Session state: {self._session_state()}\n"
                    "CATIA reports most automation failures as a bare 'method failed'. Before "
                    "reading that as a bad sketch, bad edge or bad argument, check the state "
                    "above: a Part Design factory called while in_work_object is a geometrical "
                    "set fails exactly this way, and so does a topology reference whose "
                    "selection has been cleared. catia_diagnose reports the same state in its "
                    "'session' block, with the reasons next to the readings that could not be "
                    "taken."
                )
            # A tool that cannot write has no model to repair, so the recovery block
            # (and its "inspect the model" advice) is left out instead of filled
            # with a sentence that is wrong. Modified is a known no, not unknown.
            # A tool that DOES write can still know it wrote nothing - a refusal
            # that happened at the name lookup carries `modified=False` with it.
            # `stage == "validate"` joins `read_only` here for the same reason
            # 0.3.39 gave `reject_validation` NO_RECOVERY: the failure is about
            # the ARGUMENT and there is no model state to repair, because none
            # was touched. Its next_actions still survive - operation_result
            # moves them into data when the block is suppressed.
            #
            # 0.3.70 adds "internal": a bug in this package ("Duplicate tool",
            # "unknown guarded operation", "unreachable") also wrote nothing, and
            # telling the caller to inspect the model for it is worse than
            # useless. Two names, one meaning: CATIA was not asked to change
            # anything, so `modified` is a known no.
            silent = stage in {"connect", "validate", "internal"}
            modified = False if (read_only or silent) else \
                getattr(error, "modified", None)
            return failure(code, message, stage, modified, name,
                           rolled_back=getattr(error, "rolled_back", None),
                           recovery=NO_RECOVERY if (read_only or silent) else None,
                           next_actions=next_actions,
                           data_extra=extra_data or None)

    async def close(self) -> None:
        try:
            await asyncio.get_running_loop().run_in_executor(
                self._executor, self.connection.disconnect
            )
        finally:
            self._executor.shutdown(wait=True)

    async def run(self) -> None:
        logger.info(
            "Starting CATIA V5 MCP Server: %d tools%s",
            len(self._tool_router),
            " (READ-ONLY mode)" if self.read_only else "",
        )
        try:
            async with stdio_server() as (read_stream, write_stream):
                await self.server.run(
                    read_stream, write_stream, self.server.create_initialization_options()
                )
        finally:
            await self.close()


    async def run_http(self, host: str, port: int, token: str | None) -> None:
        from catia_mcp.http_transport import serve

        logger.info("Starting CATIA V5 MCP Server (HTTP): %d tools", len(self._tool_router))
        try:
            await serve(self.server, host, port, token)
        finally:
            await self.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    from catia_mcp.http_transport import DEFAULT_HOST, DEFAULT_PORT

    parser = argparse.ArgumentParser(
        prog="catia-mcp",
        description="CATIA V5 MCP server. Uses stdio by default; --http serves remote agents.",
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help="Serve over Streamable HTTP at /mcp instead of stdio (remote agents, Mac clients)",
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port (default 8765)")
    parser.add_argument(
        "--token",
        default=os.environ.get("CATIA_MCP_TOKEN"),
        help="Bearer token required from clients (default: CATIA_MCP_TOKEN env var). "
        "Mandatory when --host is not a loopback address.",
    )
    parser.add_argument(
        "--new-token", action="store_true", help="Print a fresh random token and exit"
    )
    parser.add_argument(
        "--profile",
        choices=sorted(TOOL_PROFILES),
        default=os.environ.get("CATIA_MCP_PROFILE", "full"),
        help="Toolset profile to expose (default: full, or CATIA_MCP_PROFILE env var).",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        default=os.environ.get("CATIA_MCP_READ_ONLY", "").strip().lower()
        in {"1", "true", "yes", "on"},
        help="Expose only inspection and measurement tools; nothing can be created, "
        "modified, saved or exported (also: CATIA_MCP_READ_ONLY=1).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    # Delegate CLI subcommands and diagnostic flags even when an old venv's
    # `Scripts\catia-mcp.exe` (locked during in-place upgrade) still points at
    # `catia_mcp.server:main` instead of `catia_mcp.cli:main`.
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if (
        (raw_args and raw_args[0] in ("doctor", "init"))
        or "--doctor" in raw_args
        or "--version" in raw_args
    ):
        from catia_mcp.cli import main as cli_main

        cli_main(raw_args)
        return
    # Announced here as well as in catia_mcp.cli, and once per process: an
    # installed `Scripts\catia-mcp.exe` from before 0.3.166 still points at this
    # function, and the whole value of the line is that it appears even then
    # (2026-12-02 report, §1).
    try:
        from catia_mcp.cli import announce
        from catia_mcp import __version__

        announce(__version__)
    except Exception:                     # noqa: BLE001 - never block a start
        pass
    args = parse_args(raw_args)
    if args.new_token:
        from catia_mcp.http_transport import new_token

        print(new_token())
        return
    if args.http:
        from catia_mcp.http_transport import check_bind

        check_bind(args.host, args.token)
        asyncio.run(
            CATIAMCPServer(profile=args.profile, read_only=args.read_only).run_http(
                args.host, args.port, args.token
            )
        )
        return
    asyncio.run(CATIAMCPServer(profile=args.profile, read_only=args.read_only).run())


if __name__ == "__main__":
    main()
