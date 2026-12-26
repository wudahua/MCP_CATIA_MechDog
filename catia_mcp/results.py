"""Structured failures without changing server-wide session availability."""

from __future__ import annotations

from typing import Any
from uuid import uuid4


class FeatureRejected(RuntimeError):
    """CATIA refused a feature, and the tool has already dealt with the corpse.

    ``rolled_back`` is the fact the caller needs and cannot get from the text: a
    rejected feature that could not be removed poisons the whole part (every
    later Update fails), while one that was removed leaves the model exactly as
    it was. Carrying it as an attribute lets the error envelope agree with the
    message instead of contradicting it - reported twice on 2026-10-25, because
    ``next_actions`` said "recovery is manual" even when the tool had just undone
    the change.

    ``next_actions`` is what the caller should do NEXT, and only the raise site
    knows it: "fix the argument and retry" is wrong for a pad that built no
    material in either direction, because the retry is the call that just
    failed. Reported 2026-10-28: the message said "rolled back, volume stayed
    96 750.0, both directions were measured" while the envelope said
    ``rolled_back: null`` and "model changes were not verified".
    """

    def __init__(self, message: str, rolled_back: bool,
                 next_actions: list[str] | None = None,
                 code: str | None = None,
                 modified: bool | None = None,
                 data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.rolled_back = bool(rolled_back)
        if next_actions:
            self.next_actions = list(next_actions)
        # ``rolled_back`` is the usual route to ``modified``, and it is the wrong
        # one the moment a rollback can FAIL: a feature that could not be taken
        # back out leaves the model changed, and an insert whose removal was not
        # followed by a successful rebuild leaves a part in error. 0.3.164's
        # insertion path is the first raise site that knows both, so it says it
        # here instead of letting the envelope infer the opposite (the 2026-10-25
        # lesson, applied to a new pair of facts).
        if modified is not None:
            self.modified = bool(modified)
        if data:
            self.data = dict(data)
        # A raise site that knows what CATIA refused can name the code, so the
        # envelope stops depending on the wording of the message. Without this,
        # one sentence edited in 0.3.77 turned the solid loft's failure from
        # STEP_EXCEPTION into COM_ERROR - a silent change for anyone branching on
        # the code (reported 2026-11-08). No default is set here on purpose: the
        # phrase table still classifies the failures nobody named.
        if code:
            self.code = code


class CodedError(RuntimeError):
    """A deliberate refusal that carries the code a caller should branch on.

    ``catia_run_plan`` used to classify a failed step by reading the message
    ("if 'no component matches' in text"), so a wording change silently
    downgraded the code to ``STEP_EXCEPTION`` - reported 2026-10-27, where
    ``catia_get_bounding_box`` answered ``COMPONENT_NOT_FOUND`` for a name while
    ``catia_get_component_transform`` answered ``STEP_EXCEPTION`` for the same
    name, because only the first phrase was in the table. The raise site knows
    what it is refusing; the code travels with the exception from now on, and the
    phrase table stays only for failures CATIA itself produces.

    ``modified`` and ``next_actions`` travel the same way. A refusal that happens
    before anything is written knows it wrote nothing - "No sketch named 'X'.
    Available: ..." is a lookup in a list - and leaving that as the envelope's
    "unknown" put "model changes were not verified, inspect the CATIA model" on
    a call that never touched the model (reported 2026-10-28, §5.2).

    ``data`` carries the structured detail a message cannot: an ambiguous
    document name publishes the candidates themselves, so the caller can pick one
    instead of parsing prose out of an error string (reported 2026-10-28, P1).
    """

    code = "STEP_EXCEPTION"
    modified: bool | None = None

    def __init__(self, message: str, code: str | None = None,
                 modified: bool | None = None,
                 next_actions: list[str] | None = None,
                 data: dict[str, Any] | None = None,
                 stage: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = str(code)
        if modified is not None:
            self.modified = bool(modified)
        if next_actions:
            self.next_actions = list(next_actions)
        if data:
            self.data = dict(data)
        if stage:
            # A refusal can know it never reached the model without being an
            # ArgumentRejected: "that path is already open" is a fact about the
            # session, checked before any write. `_execute_tool` reads this
            # before it picks a message, so the COM_ERROR paragraph stays off it.
            self.stage = stage


class ComponentNotFound(CodedError, ValueError):
    """No component with that name in the active assembly.

    A ``ValueError`` as well, so callers that already catch that keep working.
    """

    code = "COMPONENT_NOT_FOUND"


class ArgumentRejected(CodedError, ValueError):
    """The tool said no to its own arguments, before it called CATIA at all.

    A ``ValueError`` too, like ``ComponentNotFound``: tool code and tests have
    been catching that type for years, and a refusal that carries a code is
    still the same fact it always was. 0.3.68 needed the parent because the
    sites that were converted kept being caught as ``ValueError`` elsewhere.

    0.3.39 promised that every pre-execution rejection has one envelope -
    ``ok:false``, ``failure_stage:"validate"``, ``modified:false``, no
    ``recovery``, ``data.next_actions``. It covered three entry points (schema
    validation, unknown tool, plan validation) and missed the fourth: the
    lookups a TOOL does for itself after the schema passed - "Edge.99 is out of
    range: the final shape exposes 12 edge(s)", "called without 'feature_name'".
    Those answered a full ``COM_ERROR`` envelope: a communication failure for a
    call that never opened a socket, ``modified: null`` for a call that provably
    changed nothing, and the "check in_work_object" paragraph appended to a
    message that had just said the edge number was too high (reported
    2026-10-31, P1 - the reviewer's row T3 vs R2 is the case that makes it
    matter: a fixable argument and a rejected-and-rolled-back feature were
    indistinguishable to anything branching on fields).

    ``stage`` is carried on the exception because only the raise site knows
    whether CATIA was ever reached. ``server._execute_tool`` reads it before it
    reads anything else, and a ``validate`` stage suppresses both the COM_ERROR
    paragraph and the recovery block - which is exactly what
    ``reject_validation`` does for the three entry points it already covered.
    """

    code = "ARGUMENT_REJECTED"
    modified = False
    stage = "validate"
    next_actions = [
        "Fix the argument named in the message and retry - the tool rejected "
        "it from its own tables, before any CATIA call, so nothing was opened, "
        "measured or changed",
    ]


class ArgumentOutOfRange(ArgumentRejected):
    """An index or a name that is past the end of a list the tool just read.

    Split from the parent because the caller's fix differs: out of range means
    "enumerate first, the right number is in the reply", while a missing
    argument means "you left a key out". Both are validate-stage rejections.
    """

    code = "ARGUMENT_OUT_OF_RANGE"
    next_actions = [
        "Run catia_list_edges / catia_list_faces (or catia_list_features) and "
        "use one of the names or indices it returns - nothing was changed by "
        "this call",
    ]


class PreconditionRejected(CodedError, ValueError):
    """The model or the session is not in a state this call can act on.

    Split from ``ArgumentRejected`` on 0.3.69 because the two need different
    advice and the difference is real: "plane must be 'xy'" is a typo the caller
    fixes in the argument, while "the active body has no solid shape" is a fact
    about the document that changing the argument cannot mend - the caller has to
    build something first, or pass a body that already has geometry.

    Both are refusals that wrote nothing, so both carry ``stage="validate"`` (the
    field means "CATIA was not asked to change anything"; a lookup that read
    ``Shapes.Count`` did not modify the model) and ``modified=False``. Keeping one
    code for both would have made 81 conversions into one bucket and lost the
    only field a caller can branch on.

    A ``ValueError`` as well, like the two classes above: call sites and tests
    have been catching that type for years ("Nothing to export as stl" was a
    ``ValueError`` for five releases), and moving 80+ raises to a new class must
    not break the handlers that already work.
    """

    code = "PRECONDITION_FAILED"
    modified = False
    stage = "validate"
    next_actions = [
        "This is a state, not a typo: build or open what the message names, "
        "then retry - the call changed nothing",
    ]


class InternalError(CodedError, ValueError):
    """The server contradicted its own tables - a defect, not a bad argument.

    Added in 0.3.70 for the core layer, where the bare ``RuntimeError``s were
    things a CALLER cannot cause and cannot fix: "Duplicate tool: X" at start-up,
    "unknown guarded operation", "route= is not one of the routes this server
    publishes", the "unreachable" branch of the topology enumerator. Reported as
    ``COM_ERROR`` they read as "CATIA failed", which sends the caller looking at
    the model for a bug that lives in this package.

    ``stage="internal"`` - a fourth stage, because "validate" would claim the
    argument was wrong and "execute" would claim CATIA was asked to do something.
    Neither happened. ``server._execute_tool`` treats it like the other two: the
    model was not written, so ``modified`` is false and there is no recovery
    block to fill with model advice.

    A ``ValueError`` as well, for the same reason the two refusals are: an
    operation name or a route name that is not in the table IS a value problem,
    just one only this package can cause - and ``guard.run("format_hard_disk")``
    has been asserted with ``pytest.raises(ValueError)`` since 0.3.x.
    """

    code = "INTERNAL_ERROR"
    modified = False
    stage = "internal"
    next_actions = [
        "This is a defect in this server, not something to fix in the call: "
        "report the tool and this message. Nothing was changed",
    ]


class PathNotSupported(CodedError):
    r"""The target path cannot work on this CATIA build, whatever the model is.

    Measured on V5-6R2020 B30 SP0 (2026-10-31), same folder, same length, only
    the file name differing:

        C:\...\zh_probe\ascii_probe.CATPart   -> saved, file on disk
        C:\...\zh_probe\中文探针.CATPart      -> DISP_E_EXCEPTION, six attempts
        C:\...\zh_probe\中文目录\probe.CATPart -> saved (a non-ASCII DIRECTORY is fine)

    So the limit is the file NAME. Left unreported, it costs six retries, a modal
    dialog per attempt and a document that exists with no path - and the caller
    is told "could not be saved", which reads like a lock or a permission problem
    and invites a retry that cannot work. ``stage`` is validate: nothing was
    written, and CATIA was not asked to try.

    Re-measured on B30 2026-11-07 in all four combinations, because a 2026-11-06
    report concluded the opposite ("父目录含中文同样失败") and the message in
    ``tools/document.py`` had been changed to agree with it
    (``scripts/b30_v0374_paths.py``):

        ascii dir   / ascii name    -> saved
        ascii dir   / CHINESE name  -> REFUSED (DISP_E_EXCEPTION)
        CHINESE dir / ascii name    -> saved
        CHINESE dir / CHINESE name  -> REFUSED (DISP_E_EXCEPTION)

    The reporter's step "ASCII name in the Chinese folder also failed" does not
    reproduce through this package either (``scripts/b30_v0374_zh_save.py``: the
    same call answers "Document saved as: ...\\中文目录\\probe_ascii.CATPart").
    Two variables, one of them cleared - the folder is not one of the causes.

    And the name is refused in BOTH directions, which is why the advice below
    does not say "rename it afterwards" any more (measured 2026-11-07,
    ``scripts/b30_v0374_zh_copy.py``):

        copy of a saved part -> F:\\...\\副本.CATPart   file exists, 57 022 B
        Documents.Open(that file)                     REFUSED, DISP_E_EXCEPTION
        Documents.Open(ASCII control, same folder)    opened

    So a Chinese-named .CATPart is a file this build cannot open - renaming an
    ASCII save is not a workaround, it produces an unopenable file and every
    attempt to open it leaves a modal "突发事件报告" dialog on the automation
    thread. That is also why the "stage ASCII, copy back at the end" fallback a
    report proposed is not implemented: it would deliver exactly those files.
    """

    code = "PATH_NOT_ASCII"
    modified = False
    stage = "validate"
    next_actions = [
        "Save under an ASCII FILE NAME in the folder you want. Renaming it "
        "afterwards does NOT work: this build cannot open a non-ASCII name "
        "either, so the renamed file would be unusable (and opening it leaves "
        "a modal error dialog)",
        "Put the Chinese wording where CATIA stores text properly - the part "
        "number (catia_set_part_number) or a parameter/description - because "
        "the file name, the tree caption and the BOM are three different things",
    ]


def failure_code(message: str, error: BaseException | None = None,
                default: str = "STEP_EXCEPTION") -> str:
    """A code a script can branch on: the exception's own, else read the message.

    ONE table, used by both paths. Before 0.3.34 ``catia_run_plan`` classified a
    failed step by reading the message while a bare call classified it by the
    exception TYPE, so the same failed pad answered ``NO_MATERIAL`` inside a plan
    and ``COM_ERROR`` on its own - two semantics for one failure, in one server
    (reported 2026-10-28, as a P0 regression against 0.3.30).

    The order is deliberate: what the raise site declares wins, because a phrase
    table is only as good as the last person to edit the wording
    (``ComponentNotFound`` was added for exactly that reason on 2026-10-27).
    ``AttributeError`` means the automation API did not resolve, which no table
    entry can know better than the exception type.
    """
    carried = getattr(error, "code", None)
    if isinstance(carried, str) and carried and carried != "STEP_EXCEPTION":
        return carried
    if isinstance(error, AttributeError):
        return "UNSUPPORTED_CAPABILITY"
    text = (message or "").casefold()
    if "no sketch named" in text or "no sketch" in text and "available" in text:
        return "SKETCH_NOT_FOUND"
    if "built no material" in text or "removed no material" in text:
        return "NO_MATERIAL"
    if (message or "").startswith("UNSUPPORTED_CAPABILITY"):
        return "UNSUPPORTED_CAPABILITY"
    if "no component matches" in text or "no component '" in text:
        return "COMPONENT_NOT_FOUND"
    if ("no open document matches" in text or "no open document named" in text
            or "is not open" in text and "open:" in text):
        # "I typed the name wrong / it is not open" and "CATIA is broken" need
        # different next steps, and COM_ERROR said neither (reported 2026-10-28,
        # §5.3).
        return "DOCUMENT_NOT_FOUND"
    if "part not loaded" in text:
        return "PART_NOT_LOADED"
    return default


# A failure of a tool that cannot change the document must not carry recovery
# advice about repairing one: reported 2026-10-28, where
# catia_get_bounding_box{document: '<a document that is not open>'} answered "no
# document matches" (a lookup in the Documents collection, nothing written) and
# then told the caller to "inspect the CATIA model before retrying; model changes
# were not verified". Read by a caller that trusts the field over the prose, that
# sends a human to check a model nothing touched.
#
# The list is a rule plus named exceptions, not a table of 101 entries: a tool
# called catia_get_*/list_*/measure_* reads, and the extras below are the ones
# whose names do not say so (a sketch reader, a listing under another prefix, and
# the three that only move the camera or the active window). test_v0334 keeps the
# rule honest by checking that no tool in the package ships a writer under one of
# these prefixes without being listed here.
READ_ONLY_PREFIXES = ("catia_get_", "catia_list_", "catia_measure_",
                      "catia_diagnose", "catia_export")

READ_ONLY_EXTRAS = frozenset({
    "catia_sketch_get_geometry",   # reads a sketch's elements
    "catia_gsd_list_elements",     # lists a geometrical set
    "catia_screenshot",            # writes an image file, not the model
    "catia_fit_all",               # camera
    "catia_set_view",              # camera
    "catia_activate_document",     # changes which window is active
    "catia_assembly_audit",        # read-only BOM / mass / AABB clearance audit
    "catia_resolve_face",          # read-only cross-rebuild face resolver
    "catia_resolve_edge",          # read-only cross-rebuild edge resolver
})


def is_read_only(tool: str) -> bool:
    """Whether a failure of ``tool`` can leave a half-built model behind."""
    return tool in READ_ONLY_EXTRAS or tool.startswith(READ_ONLY_PREFIXES)


class _Omit:
    """Sentinel: the reply must not carry that key at all."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "NO_RECOVERY"


NO_RECOVERY = _Omit()


def reject_validation(*, tool: str, message: str, code: str,
                      details: list[dict[str, Any]] | None = None,
                      next_actions: list[str] | None = None,
                      data: dict[str, Any] | None = None) -> dict[str, Any]:
    """A rejection that happened BEFORE anything was opened, read or written.

    One shape, because two shapes were the defect: ``catia_run_plan`` answered a
    plan it rejected with a hand-built dict (``ok``, ``code``, ``tool``,
    ``message``, ``data``) that had no ``effects.modified`` and no
    ``failure_stage``, while a plan with NO steps raised a bare ``ValueError``
    that the server turned into ``COM_ERROR`` - complete with "inspect the CATIA
    model before retrying" for a plan that never touched a model (reported
    2026-10-29, report B §5.1).

    A validation failure has three facts and they are always the same three:
    nothing was modified, it failed at the ``validate`` stage, and what to fix is
    an ARGUMENT. Publishing them from one function is what stops the next
    rejection from being written with two of the three.
    """
    payload = operation_result(
        tool=tool,
        ok=False,
        code=code,
        message=message,
        data={"failure_stage": "validate", **(data or {})},
        # Not "unknown": this branch runs before the first COM call, so the
        # model is provably untouched. `None` here is what put "model changes
        # were not verified, inspect the CATIA model" on a rejected plan.
        modified=False,
        recovery=NO_RECOVERY,
        next_actions=next_actions,
    )
    if details:
        payload["data"] = {**payload["data"], "details": details}
    return payload


def envelope_message(result: Any) -> str:
    """Extract the human-readable message from an operation envelope or raw text."""
    if isinstance(result, dict) and "message" in result:
        return str(result["message"])
    return str(result)


def success_result(
    tool: str,
    message: str,
    *,
    data: dict[str, Any] | None = None,
    modified: bool | None = True,
    code: str = "OK",
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """The one shape for a tool that succeeded: the operation envelope.

    0.3.202. The 2026-12-23 acceptance report (P2, ten versions open)
    counted 29 tools that answered SUCCESS as bare text while every
    refusal came back as an envelope, so a caller had to special-case
    the two paths. Building the success envelope in one helper keeps
    ok/code/tool/message/data/effects in the same keys as a failure;
    the sentence stays in `message` unchanged.
    """
    return operation_result(
        tool=tool,
        ok=True,
        code=code,
        message=message,
        data=data or {},
        modified=modified,
        warnings=warnings,
    )


def operation_result(
    *,
    tool: str,
    ok: bool,
    code: str,
    message: str,
    data: dict[str, Any],
    modified: bool | None,
    operation_id: str | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
    warnings: list[str] | None = None,
    rolled_back: bool | None = None,
    recovery: dict[str, Any] | None | _Omit = None,
    next_actions: list[str] | None = None,
) -> dict[str, Any]:
    if rolled_back is True:
        # The tool removed the feature CATIA rejected, so there is nothing left
        # to repair and ``modified`` is not "unknown" - it is a known no.
        modified = False
        actions = [
            "Nothing to repair: the rejected feature was removed again, so the "
            "model is back to its previous state. Fix the argument and retry."
        ]
    elif rolled_back is False:
        actions = [
            "The rejected feature could NOT be removed. Inspect the tree "
            "(catia_list_features) and delete it by hand before anything else "
            "works - a failed feature stops the whole part from updating."
        ]
    elif modified is None:
        actions = ["Inspect the CATIA model before retrying; model changes were not verified"]
    elif not ok and modified:
        actions = ["Inspect partial model changes; recovery is manual"]
    else:
        actions = []
    if next_actions:
        # The raise site knows what to do next; a generic sentence does not. A pad
        # that built no material in either direction is not repaired by "retry
        # with a fixed argument" - retrying IS the failing call (2026-10-28).
        actions = list(next_actions)
    payload: dict[str, Any] = {
        "ok": ok,
        "code": code,
        "operation_id": operation_id or uuid4().hex,
        "tool": tool,
        "message": message,
        "data": data,
        "effects": {"modified": modified},
        "diagnostics": diagnostics or [],
        "warnings": warnings or [],
    }
    if recovery is not NO_RECOVERY:
        block: dict[str, Any] = {
            # What happened, in the order a caller reads it: did this failure
            # undo itself, and what is left to do.
            "rolled_back": rolled_back,
            "automatic_retry_allowed": False,
            "can_request_rollback": False,
            "next_actions": actions,
        }
        if rolled_back is not None:
            # The field that used to sit here was `rollback_supported`, always
            # false - a constant that carried no information and read as a
            # contradiction next to `rolled_back: true` ("不支持回滚" beside "回滚了").
            # Reported 2026-10-28 by both reviewers. A constant describing an
            # input that does not exist is not worth a key; the sentence is worth
            # more than the key was.
            block["rollback_note"] = (
                "no tool in this server takes a rollback argument, so no caller "
                "can ask for one ('can_request_rollback' is always false); "
                "'rolled_back' answers the different question of whether THIS "
                "failure already removed the feature it created")
        if isinstance(recovery, dict):
            block.update(recovery)
        payload["recovery"] = block
    elif actions:
        # A read-only tool has no model to repair, so it publishes no `recovery`
        # block - but some of its failures DO know what to do next, and they are
        # not model repairs: "pass the full path of the copy you mean" is about
        # the ARGUMENT, and DOCUMENT_NAME_AMBIGUOUS is raised almost only by
        # catia_get_* / catia_measure_*. Suppressing the block therefore dropped
        # the two next actions the CHANGELOG promised, on the one code a script
        # branching on fields can never reach (reported 2026-10-28, P2).
        #
        # They travel in `data.next_actions` instead - beside the `candidates`
        # they refer to - so the block keeps its meaning ("what to repair is
        # unknown because nothing was written") while the advice survives.
        payload["data"] = {
            **payload["data"],
            "next_actions": actions,
            # The subject of the advice has to match the reason, or the two
            # fields contradict each other in one reply: `PreconditionRejected`
            # ships "This is a state, not a typo" and this note called it "the
            # ARGUMENT this call used" (reported 2026-11-06, P3).
            "next_actions_note": (
                f"there is no 'recovery' block to carry these: they are about "
                f"{_topic(code)}, and nothing was written, so there is no model "
                f"state to repair"),
        }
    return payload


def _topic(code: str) -> str:
    """What the next actions are about, in the words the code itself uses."""
    if code == "INTERNAL_ERROR":
        return "a defect in this server (the call never reached CATIA)"
    if code == "PRECONDITION_FAILED":
        return "the STATE of the document, not a typo in an argument"
    if code == "ARGUMENT_OUT_OF_RANGE":
        return "an index that is not in the list this call just read"
    if code.startswith("ARGUMENT") or code == "INVALID_ARGUMENT":
        return "the ARGUMENT this call used"
    if code.endswith("_NOT_FOUND") or code.endswith("_AMBIGUOUS"):
        return "the NAME this call used"
    if code == "UNKNOWN_ARGUMENT":
        return "an argument this tool does not read"
    return "the CALL itself, which CATIA did not act on"
