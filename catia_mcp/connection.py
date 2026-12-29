"""CATIA V5 COM Connection Manager.

Manages the connection to CATIA V5 via Windows COM Automation API (win32com).
Supports connecting to a running instance or launching a new one.
"""

from __future__ import annotations

import logging
import time
from typing import Any
from catia_mcp.results import CodedError, PreconditionRejected

logger = logging.getLogger("catia_mcp")

# Explicit session-health states (never touch COM to read).
HEALTH_DISCONNECTED = "disconnected"
HEALTH_HEALTHY = "healthy"
HEALTH_DEGRADED = "degraded"
HEALTH_RECONNECTING = "reconnecting"

# Signed 32-bit HRESULTs indicating the CATIA COM server disconnected or died:
# 0x800706BA (RPC_S_SERVER_UNAVAILABLE), 0x80010108 (RPC_E_DISCONNECTED),
# 0x80010105 (RPC_E_SERVERFAULT), 0x800706BE (RPC_S_CALL_FAILED).
COM_DISCONNECT_CODES = frozenset({
    -2147023174,
    -2147417848,
    -2147417851,
    -2147023170,
})

_COM_DISCONNECT_PHRASES = (
    "rpc_e_disconnected",
    "0x800706ba",
    "0x80010108",
    "0x80010105",
    "0x800706be",
    "rpc server is unavailable",
    "rpc 服务器不可用",
    "object invoked has disconnected",
    "被调用的对象已与其客户端断开连接",
    "remote procedure call failed",
)


def is_com_disconnect_error(error: BaseException) -> bool:
    """Return True when ``error`` indicates a lost/dead CATIA COM connection."""
    hr = getattr(error, "hresult", None)
    if isinstance(hr, int) and hr in COM_DISCONNECT_CODES:
        return True
    for arg in getattr(error, "args", ()):
        if isinstance(arg, int) and arg in COM_DISCONNECT_CODES:
            return True
    lower = str(error).lower()
    return any(phrase in lower for phrase in _COM_DISCONNECT_PHRASES)

# COM imports are deferred to runtime (Windows only)
try:
    import pythoncom
    import win32com.client

    HAS_COM = True
except ImportError:
    HAS_COM = False


class CATIAConnection:
    """Manages connection to CATIA V5 via COM Automation."""

    # CATIA V5 COM ProgID
    CATIA_PROGID = "CATIA.Application"

    def __init__(self) -> None:
        self.app: Any | None = None
        self._initialized_com = False
        # Last sketch this session created and closed. body.Sketches is ordered
        # by tree position, not creation order, so "the last sketch" cannot be
        # read back from the collection - see PartDesignTools._get_last_sketch.
        self.last_sketch: Any | None = None
        # The sketch this session is EDITING, if any: the name string, or None.
        # CATIA will not delete a sketch while it is open (measured 2026-11-12:
        # the same catia_delete_feature succeeded the moment the sketch was
        # closed) and offers no property to ask - Part.InWorkObject stays on the
        # body while a sketch is in edit mode. So the sketcher records it here
        # and PartDesignTools reads it, which is how a delete can say
        # "close it first" instead of guessing "dead reference".
        self.open_sketch: str | None = None
        # Solid body new features should go into. None = the part's MainBody.
        self.active_body: Any | None = None
        # Name of the last Part document this session created or opened. Drafting
        # needs it: `catia_drawing_add_view` has to name its source, and requiring
        # `part_name` on every call means the caller has to remember a document
        # name it never chose (CATIA names parts "Part1.CATPart"). Measured on B30
        # 2026-11-05: with two parts open the call refuses with "Pass 'part_name'"
        # even though the caller just built one of them.
        self.last_part_name: str | None = None
        # What this server drew inside each sketch, plus where the sketch sits:
        #   {sketch name: {"placement": {"base": "xy", "distance": 50.0} | None,
        #                  "elements": [{"kind": "line", "x1": .., ...}, ...]}}
        # The only way to get an outline's coordinates: a CATIA Point2D exposes
        # no readable X/Y through automation on this build, so the numbers have
        # to be remembered at drawing time. catia_gsd_spline(element=...) reads
        # this; a sketch drawn elsewhere (or a reopened file) has no record.
        self.sketch_outlines: dict[str, dict[str, Any]] = {}
        # Old sketch name -> the name of the sketch re-created in its place, per
        # document: {"<document>::<name>": "<new name>"}. A rollback sometimes
        # takes the sketch that built the feature with it, and the sketch this
        # server redraws from its record gets the next free name. Remembering the
        # mapping is what lets the caller retry with the name it already used
        # instead of getting SKETCH_NOT_FOUND for its own sketch.
        #
        # ONE definition of "what does this name mean" lives here (0.3.32): every
        # tool that takes a sketch name resolves it through ``sketch_alias``, and
        # every tool that lists sketches shows the aliases. Until then only Part
        # Design resolved them, so ``catia_pad`` knew 草图.2 was 草图.3 and
        # ``catia_sketch_get_geometry`` answered "No sketch named '草图.2'" for
        # the same live sketch (reported 2026-10-27).
        self.sketch_aliases: dict[str, str] = {}
        # Which tree elements a feature CREATED as construction, per document:
        # {"<document>::<owner>": ["点.1", ...]}. catia_gsd_spline with coordinates
        # leaves one Point feature per point behind, and deleting the spline does
        # not take them with it - six points stayed in the set after the spline
        # was deleted (measured on B30 2026-11-03, reported as a geometrical set
        # growing from 666 to 801 elements over one session). CATIA exposes no
        # reverse dependency query, so the creator is the only one who can record
        # it. Session-scoped: points created before this process started are not
        # in the table and are reported as such.
        self.owned_points: dict[str, list[str]] = {}
        self.face_aliases: dict[str, str] = {}
        self.audit_mesh_cache: dict[Any, Any] = {}
        # Explicit session-health state machine (read without touching COM).
        self.health_state: str = HEALTH_DISCONNECTED
        self.recovery_count: int = 0
        self.last_health_event: dict[str, Any] | None = None
        self._health_events: list[dict[str, Any]] = []

    def clear_session_handles(self) -> dict[str, int]:
        """Clear stale in-memory COM handles and session caches after disconnect."""
        handle_count = sum(
            1
            for attr in ("last_sketch", "open_sketch", "active_body", "last_part_name")
            if getattr(self, attr, None) is not None
        )
        self.last_sketch = None
        self.open_sketch = None
        self.active_body = None
        self.last_part_name = None
        cleared: dict[str, int] = {
            "handles": handle_count,
            "sketch_outlines": len(self.sketch_outlines),
            "sketch_aliases": len(self.sketch_aliases),
            "owned_points": len(self.owned_points),
            "face_aliases": len(getattr(self, "face_aliases", {})),
            "audit_mesh_cache": len(getattr(self, "audit_mesh_cache", {})),
            "visibility_dirty": 0,
            "gsd_shape_notes": 0,
        }
        self.sketch_outlines.clear()
        self.sketch_aliases.clear()
        self.owned_points.clear()
        for opt_attr in ("face_aliases", "audit_mesh_cache", "visibility_dirty", "gsd_shape_notes"):
            store = getattr(self, opt_attr, None)
            if isinstance(store, (dict, set, list)):
                if opt_attr in ("visibility_dirty", "gsd_shape_notes"):
                    cleared[opt_attr] = len(store)
                store.clear()
        return cleared

    def mark_health(
        self,
        state: str,
        *,
        reason: str = "",
        tool: str | None = None,
        cleared_handles: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Record a session-health transition in the bounded event ring."""
        event: dict[str, Any] = {
            "timestamp": round(time.time(), 3),
            "from_state": self.health_state,
            "to_state": state,
            "reason": reason,
            "tool": tool,
            "cleared_handles": cleared_handles,
        }
        self.health_state = state
        self.last_health_event = event
        self._health_events.append(event)
        if len(self._health_events) > 20:
            self._health_events = self._health_events[-20:]
        return event

    def handle_com_disconnect(
        self,
        error: BaseException,
        *,
        tool: str | None = None,
    ) -> dict[str, Any]:
        """Reset dead COM state and return the updated health report."""
        self.app = None
        cleared = self.clear_session_handles()
        self.recovery_count += 1
        self.mark_health(
            HEALTH_DEGRADED,
            reason=str(error)[:200],
            tool=tool,
            cleared_handles=cleared,
        )
        return self.health_report()

    def health_report(self) -> dict[str, Any]:
        """Read-only snapshot of session health (never touches COM)."""
        return {
            "state": self.health_state,
            "attached": self.app is not None,
            "recovery_count": self.recovery_count,
            "last_event": self.last_health_event,
            "recent_events": list(self._health_events[-5:]),
        }

    @property
    def is_connected(self) -> bool:
        """Check if we have an active CATIA connection."""
        if self.app is None:
            return False
        try:
            # Try accessing a property to verify the connection is alive
            _ = self.app.Caption
            return True
        except Exception:
            self.app = None
            cleared = self.clear_session_handles()
            self.recovery_count += 1
            self.mark_health(
                HEALTH_DEGRADED,
                reason="caption_probe_failed",
                cleared_handles=cleared,
            )
            return False

    def connect(self) -> str:
        """Connect to CATIA V5. Tries running instance first, then launches new one.

        Returns a status message string.
        """
        if not HAS_COM:
            raise CodedError(
                "pywin32 is not installed. Install it with: pip install pywin32\n"
                "Note: This MCP server requires Windows with CATIA V5 installed.",
                code="DEPENDENCY_MISSING",
                stage="connect",
                modified=False,
                next_actions=[
                    "pip install pywin32, then restart the server - no CATIA call "
                    "was attempted and nothing was changed",
                ],
            )

        if self.is_connected:
            version = self._get_version()
            return f"Already connected to CATIA V5 ({version})"

        # Initialize COM for this thread
        if self.health_state == HEALTH_DEGRADED:
            self.mark_health(HEALTH_RECONNECTING, reason="reconnect_attempt")
        prev_state = self.health_state
        if not self._initialized_com:
            pythoncom.CoInitialize()
            self._initialized_com = True

        # Phase 1: Try to attach to a running CATIA instance
        try:
            self.app = win32com.client.GetActiveObject(self.CATIA_PROGID)
            version = self._get_version()
            self.mark_health(HEALTH_HEALTHY, reason="attached_running")
            logger.info("Connected to running CATIA V5 instance (%s)", version)
            return f"Connected to running CATIA V5 instance ({version})"
        except Exception:
            logger.info("No running CATIA instance found, launching new one...")

        # Phase 2: Launch a new CATIA instance
        try:
            self.app = win32com.client.Dispatch(self.CATIA_PROGID)
            self.app.Visible = True
            version = self._get_version()
            self.mark_health(HEALTH_HEALTHY, reason="launched_new")
            logger.info("Launched new CATIA V5 instance (%s)", version)
            return f"Launched new CATIA V5 instance ({version})"
        except Exception as e:
            self.app = None
            self.mark_health(
                HEALTH_DEGRADED if prev_state in (HEALTH_DEGRADED, HEALTH_RECONNECTING) else HEALTH_DISCONNECTED,
                reason=str(e)[:200],
            )
            raise RuntimeError(
                f"Failed to connect to CATIA V5: {e}\n"
                "Make sure CATIA V5 is installed and licensed on this machine."
            ) from e

    def disconnect(self) -> str:
        """Disconnect from CATIA V5 (does not close CATIA)."""
        if self.app is not None:
            self.app = None
        cleared = self.clear_session_handles()
        self.mark_health(HEALTH_DISCONNECTED, reason="explicit_disconnect", cleared_handles=cleared)
        if self._initialized_com:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
            self._initialized_com = False
        return "Disconnected from CATIA V5"

    def ensure_connected(self) -> None:
        """Ensure we have an active CATIA connection, connecting if needed."""
        if not self.is_connected:
            self.connect()

    def _get_version(self) -> str:
        """Get CATIA version string."""
        try:
            # CATIA V5 exposes SystemService.Environ or Caption
            caption = self.app.Caption
            return caption if caption else "unknown version"
        except Exception:
            return "unknown version"

    # ── Helper properties for quick access to CATIA objects ──

    @property
    def documents(self) -> Any:
        """Get the CATIA Documents collection."""
        self.ensure_connected()
        return self.app.Documents

    @property
    def active_document(self) -> Any:
        """Get the active CATIA document."""
        self.ensure_connected()
        try:
            return self.app.ActiveDocument
        except Exception:
            # The first step of a cold session: CATIA is running and no document
            # is open. The message always said "create or open one first"; the
            # envelope said COM_ERROR / execute / modified:null, which sends the
            # caller looking for a model that does not exist (reported 2026-11-06,
            # P2-A - every tool call in a fresh session looked like this).
            raise PreconditionRejected(
                "No active document in CATIA. Create or open a document first.",
                next_actions=[
                    "Call catia_new_part / catia_new_drawing / catia_new_product, "
                    "or catia_open_document - no document was open, so nothing "
                    "could have been read or changed",
                ],
            ) from None

    @property
    def active_window(self) -> Any:
        """Get the active window (CATIA V5 has no ActiveEditor)."""
        self.ensure_connected()
        return self.app.ActiveWindow

    @property
    def hso(self) -> Any:
        """Get the Highlighted Set of Objects (selection)."""
        self.ensure_connected()
        return self.active_document.Selection

    def refresh_display(self) -> None:
        """Refresh the CATIA 3D view."""
        try:
            self.active_window.ActiveViewer.Reframe()
        except Exception:
            pass

    # ── Sketch names: one definition, used by every tool ──

    def sketch_scope(self) -> str:
        """The document key the sketch records and aliases are scoped by."""
        try:
            return str(self.active_document.Name)
        except Exception:  # noqa: BLE001 - record it anyway, under a catch-all
            return "?"

    # ── Element ownership: which points a feature created ──

    def note_owned(self, owner: str, names: list[str],
                   document: str | None = None) -> None:
        """Remember that ``owner`` created ``names`` as construction."""
        if not names:
            return
        key = f"{document or self.sketch_scope()}::{owner}"
        self.owned_points.setdefault(key, []).extend(names)

    def owned_by(self, owner: str, document: str | None = None) -> list[str]:
        """The construction elements ``owner`` created, in this session."""
        return list(self.owned_points.get(
            f"{document or self.sketch_scope()}::{owner}", []))

    def forget_owned(self, owner: str, document: str | None = None) -> list[str]:
        """Drop (and return) the record for ``owner`` - after deleting it."""
        return self.owned_points.pop(
            f"{document or self.sketch_scope()}::{owner}", [])

    def note_sketch_alias(self, lost: str, new: str,
                          document: str | None = None) -> None:
        """Record that ``lost`` was re-created as ``new`` - and re-point the rest.

        The first cut (0.3.31) wrote one hop: ``草图.2 -> 草图.3``. A second
        rollback then deleted 草图.3, rebuilt it as 草图.4 and wrote ``草图.3 ->
        草图.4``, so the name the caller actually held stopped resolving on the
        third retry - while the sketch it wanted was in the tree the whole time
        (reported 2026-10-27: retry 1 and 2 answered NO_MATERIAL, retry 3 answered
        SKETCH_NOT_FOUND). Re-pointing every entry that pointed at ``lost`` keeps
        the caller's original name valid for the rest of the session, and keeps
        the table one level deep so a lookup never has to walk.
        """
        scope = document or self.sketch_scope()
        aliases = self.sketch_aliases
        aliases[f"{scope}::{lost}"] = new
        for key, target in list(aliases.items()):
            if key != f"{scope}::{lost}" and target == lost:
                aliases[key] = new

    def sketch_alias(self, name: str, document: str | None = None) -> str | None:
        """What ``name`` was re-created as, or None. Follows a chain if one exists.

        ``note_sketch_alias`` keeps the table one level deep, so the loop is
        normally a single step; it is here because a chain can still appear (a
        mapping written by an older build, or a rebuild whose re-pointing lost a
        race), and a lookup that silently gives up on a chain would recreate the
        exact bug this method exists to close.
        """
        scope = document or self.sketch_scope()
        aliases = self.sketch_aliases
        current = name
        seen = {name}
        found = False
        while True:
            following = aliases.get(f"{scope}::{current}")
            if not following or following == current or following in seen:
                return current if found else None
            seen.add(following)
            current = following
            found = True

    def sketch_aliases_of(self, name: str,
                          document: str | None = None) -> list[str]:
        """Every old name that now resolves to ``name``, sorted.

        Used by the listings: a rebuilt sketch is usable under its old name, so a
        list that prints only the live names tells the caller its sketch is gone
        (reported 2026-10-27: 草图.4 was missing from both ``sketches[]`` and the
        error's ``Available:`` line, and yet worked).
        """
        scope = document or self.sketch_scope()
        found = [key.split("::", 1)[1] for key, target in self.sketch_aliases.items()
                 if key.startswith(f"{scope}::")
                 and (target == name or self.sketch_alias(key.split("::", 1)[1],
                                                          document=scope) == name)]
        return sorted(set(found))

    # ── Document names: one definition, used by every tool ──

    @staticmethod
    def same_document(left: Any, right: Any) -> bool:
        """Is this the same open document, given two handles to it?

        Measured on B30 and reported from B32, both 2026-10-28::

            Item(1) is Item(1)  ->  False     # a NEW Python wrapper every access
            Item(1) == Item(1)  ->  True      # COM identity inside pywin32

        ``Documents.Item(i)`` builds a fresh wrapper on every call, so ``is`` is
        never true even for two handles to one document - and any test written
        with it answers "no" for the document itself. That is not a subtle wrong
        answer: it turned every "is another open document called this?" into a
        yes, which is how 0.3.36 greeted every newly created part with a warning
        about its own name (reported 2026-10-28, new P1).

        ``==`` compares through COM and is the reliable test. When even that
        refuses (an older pywin32, a stub in a test), fall back to the plain data
        both rows carry - name plus the path the document reports. That fallback
        cannot tell two never-saved documents with one name apart (both report
        their name as their path), and it answers "same" for both; losing a
        warning is better than inventing one.
        """
        if left is None or right is None:
            return False
        if left is right:
            return True
        try:
            return bool(left == right)
        except Exception:  # noqa: BLE001 - not comparable on this build
            pass
        try:
            return (str(left.Name) == str(right.Name)
                    and str(left.FullName) == str(right.FullName))
        except Exception:  # noqa: BLE001 - no name, no claim
            return False

    @staticmethod
    def _same_path(left: str, right: str) -> bool:
        """Do two spellings name the same file? Separators and case do not matter."""
        if not left or not right:
            return False
        try:
            import os

            return os.path.normcase(os.path.abspath(left)) == \
                os.path.normcase(os.path.abspath(right))
        except Exception:  # noqa: BLE001 - an unparseable path is just a string
            return left.replace("/", "\\").casefold() == right.replace("/", "\\").casefold()

    def _document_rows(self, with_paths: bool = True) -> list[dict[str, Any]]:
        """Every open document, as plain data: name, stem, path, active flag.

        Plain dicts, not COM objects, because the interesting answer is "which
        ones matched" and it has to be publishable in an error reply.

        ``name`` and ``path`` are two different readings and both are needed:
        ``Document.Name`` is the FILE NAME (``DUP35.CATPart``) even for a saved
        document, while ``Document.FullName`` is the path - and an unsaved
        document reports its name as its FullName too. That is what makes a
        duplicate pair tellable apart (B32 acceptance, 2026-10-28: two entries
        printed the same name and only ``path=`` differed).

        Failures reach the caller: "I could not read the Documents collection" is
        not "no document matches", and folding the two together here would answer
        DOCUMENT_NOT_FOUND for an unreadable session. The advisory callers wrap
        this in their own try/except; the resolvers do not.

        ``with_paths=False`` reads only ``Name`` - and that is a cost decision, not
        a simplification. Each property read through pywin32's late binding costs
        ~1.3-1.9 ms on B30 (measured 2026-10-28: 8 open documents, ``Item(i)``
        0.82 ms, +1.27 ms for ``Name``, +1.94 ms more for ``FullName``; the full
        row set 28.5 ms against 16.7 ms for names alone). 0.3.36 made EVERY
        ``document=`` call pay the full set to detect a duplicate name, which is
        +28 ms on the same call that used to take 56 ms - a 40 % regression on
        the single-part route, found by A/B (2026-10-28). Names decide "is this
        name shared", which is the question the resolver asks first; paths are
        needed only for a key that looks like a path, or to describe a pair once
        it is known to be a pair. So the cheap pass comes first.
        """
        rows: list[dict[str, Any]] = []
        docs = self.documents
        count = docs.Count
        active = None
        active_doc = None
        if with_paths:
            try:
                active_doc = self.active_document
                active = str(active_doc.Name)
            except Exception:  # noqa: BLE001 - no active document is normal
                active = None
        for i in range(1, count + 1):
            doc = docs.Item(i)
            try:
                name = str(doc.Name)
            except Exception:  # noqa: BLE001 - a broken item is not a match
                continue
            if not with_paths:
                rows.append({"doc": doc, "name": name,
                             "stem": name.rsplit(".", 1)[0] if "." in name else name,
                             "path": "", "saved": False, "active": None})
                continue
            try:
                path = str(doc.FullName)
            except Exception:  # noqa: BLE001 - never saved
                path = ""
            # Identity first: two documents can share a name, and then a
            # name comparison marks BOTH as active - which is how the duplicate
            # listing ends up telling the caller nothing.
            is_active = None
            if active_doc is not None:
                try:
                    is_active = self.same_document(doc, active_doc)
                except Exception:  # noqa: BLE001 - not comparable on this build
                    is_active = None
            if is_active is None:
                is_active = active is not None and (
                    name == active or bool(path) and self._same_path(path, active))
            rows.append({
                "doc": doc,
                "name": name,
                "stem": name.rsplit(".", 1)[0] if "." in name else name,
                "path": path or "",
                # An UNSAVED document reports its name as its FullName, so "this
                # row has a path" and "this row was ever written to disk" are
                # different facts - and only the second one can disambiguate a
                # duplicate pair. Without this, a bare name matched the unsaved
                # copy "by path" and the ambiguity disappeared into a coin toss.
                "saved": bool(path) and path != name,
                "active": is_active,
            })
        return rows

    def document_matches(self, name: str) -> list[dict[str, Any]]:
        """Open documents that ``name`` could mean - ALL of them, not the first.

        The first version of every caller returned on the first hit and documented
        the reason: "a name is unambiguous". That premise was false, and this
        server is what breaks it - ``catia_new_part(name=...)`` sets the part
        number, CATIA uses it as the document name, so creating a part under a
        name that is already open leaves two documents with the SAME ``Name``.
        Then ``document='DUP35.CATPart'`` answered with the other model's mass
        properties and echoed the name back (reported 2026-10-28, P1): no error,
        no hint, a plausible wrong number. Collecting every match is the only way
        a caller can be told.
        """
        key = (name or "").strip().casefold()
        if not key:
            return []
        looks_like_path = any(mark in key for mark in ("\\", "/", ":"))
        # Cheap pass first: names only. One hit and a name-ish key answers the
        # question, and the caller gets a document without paying for eight (or
        # nineteen) FullName reads it will never look at. A key that IS a path
        # skips it: names cannot match a path, so the cheap pass would only be a
        # second enumeration before the same answer.
        if not looks_like_path:
            cheap = [row for row in self._document_rows(with_paths=False)
                     if row["name"].casefold() == key or row["stem"].casefold() == key]
            if len(cheap) == 1:
                return cheap
            if not cheap:
                return []
        # Either the name is shared (then the caller must see paths to choose,
        # and `saved` to know which copy can be named by one) or the key itself
        # may be a path (which only a FullName can match). Both need the full
        # rows, and both are the RARE answer - the common one is above.
        found = []
        for row in self._document_rows():
            if row["name"].casefold() == key or row["stem"].casefold() == key:
                found.append(row)
            elif row["saved"] and self._same_path(row["path"], key):
                found.append(row)
        return found

    def resolve_document(self, name: str) -> tuple[Any | None, list[dict[str, Any]]]:
        """``(document, matches)`` - the document is None when the name is ambiguous.

        Resolution order, and why each step exists:

        1. a PATH match beats a name match. ``document='DUP35'`` matches both
           copies of ``DUP35.CATPart``, but ``document='E:\\...\\DUP35.CATPart'``
           matches only the saved one, so the path is a real answer even when the
           names collide - and it is the answer ``catia_list_documents`` prints;
        2. one match is that match - no notes, no cost;
        3. anything else is ambiguous, and guessing is the behaviour being fixed.

        The caller decides what to say; this only refuses to choose.
        """
        matches = self.document_matches(name)
        key = (name or "").strip()
        by_path = [row for row in matches
                   if row["saved"] and self._same_path(row["path"], key)]
        if len(by_path) == 1:
            return by_path[0]["doc"], matches
        if len(matches) == 1:
            return matches[0]["doc"], matches
        return None, matches

    @staticmethod
    def describe_matches(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The publishable part of ``document_matches``: no COM handles.

        ``path`` is what makes a duplicate pair actionable, and ``saved`` says
        whether the copy has been written to disk - an unsaved document reports
        its name as its path, so it has no path of its own to name it by.
        """
        return [{"document": row["name"],
                 "path": row["path"] if row["saved"] else None,
                 "active": row["active"],
                 "saved": row["saved"]}
                for row in matches]

    @staticmethod
    def format_matches(rows: list[dict[str, Any]]) -> str:
        """One candidate per clause, for the sentence a refusal has to write.

        Shared so the same ambiguity reads the same way wherever it is raised.
        It did not: ``catia_get_inertia`` said "'X' (never saved - no path to name
        it by)" and ``catia_run_plan`` said "'X'", which drops the one fact that
        makes the advice ("pass the path instead") applicable - an unsaved copy
        HAS no path, and the caller needed to know that before hunting for one
        (reported 2026-10-29, §5.2).
        """
        return "; ".join(
            f"'{row['document']}'"
            + (f" at '{row['path']}'" if row.get("saved") and row.get("path")
               else " (never saved - no path to name it by)")
            + (" (active)" if row.get("active") else "")
            for row in rows)

    def component_usage(self, deep: bool = False,
                        max_depth: int = 4) -> dict[str, list[str]]:
        """Part document name -> the open assemblies whose components use it.

        The ONE reader of this fact, because two tools now publish it and a
        disagreement between them is worse than neither having it:
        ``catia_list_documents`` marks such a part with ``component_of``, and
        ``catia_get_inertia`` has to know whether a part it could not activate is
        nested in an assembly or merely not in front - the reply used to assert
        the first about a part that was in no assembly at all, against this very
        reading (reported 2026-10-28, §6.3).

        ``deep=False`` walks top-level children only, like the listing: the
        answer is used to LABEL a part, and naming the assembly the caller
        opened is more useful than naming a sub-assembly they may not know about.

        ``deep=True`` walks into open sub-products as well, and is what a
        "who holds this document" question needs: ``catia_close_document`` used
        the shallow reading to decide whether a refused Close() was the ordinary
        "an assembly holds it" case, and a part two levels down answered "NO open
        assembly references it" followed by "usual cause: a modal dialog"
        (reported 2026-11-22, P2-23). The walk stops at ``max_depth`` and never
        opens a document, so it cannot change the session.

        Every level is still only read where CATIA has it loaded; a component
        whose link is broken is skipped, exactly as before.
        """
        uses: dict[str, list[str]] = {}

        def record(part_doc: Any, owner: str) -> None:
            try:
                name = str(part_doc.Name)
            except Exception:  # noqa: BLE001 - a dead link
                return
            uses.setdefault(name, [])
            if owner not in uses[name]:
                uses[name].append(owner)

        def walk(product: Any, owner: str, depth: int) -> None:
            try:
                children = product.Products
                count = int(children.Count)
            except Exception:  # noqa: BLE001 - not a product
                return
            for j in range(1, count + 1):
                try:
                    child = children.Item(j)
                except Exception:  # noqa: BLE001 - a dead link
                    continue
                try:
                    part_doc = child.ReferenceProduct.Parent
                except Exception:  # noqa: BLE001 - a dead link
                    continue
                record(part_doc, owner)
                if deep and depth < max_depth:
                    # A child that is itself a product: recurse into it. The
                    # same object reached twice is stopped by the depth limit,
                    # which is the only cycle guard that costs nothing.
                    try:
                        walk(child, owner, depth + 1)
                    except Exception:  # noqa: BLE001 - one unreadable branch
                        continue

        docs = self.documents
        for i in range(1, docs.Count + 1):
            product_doc = docs.Item(i)
            try:
                product = self.product_of(product_doc)
            except Exception:  # noqa: BLE001 - not a product
                continue
            walk(product, str(product_doc.Name), 0)
        return uses

    # ── Document type detection ──

    @staticmethod
    def _dynamic(obj: Any) -> Any:
        """Re-wrap a COM object in a purely dynamic dispatcher.

        ``win32com.client.GetActiveObject`` resolves through the pywin32 gen_py
        cache, and a cached ``Document`` exposes only the base interface: reading
        ``doc.Part`` then fails with ``AttributeError: <unknown>.Part`` even
        though the live object implements it. Querying the same object
        dynamically hits the real IDispatch, where ``Part``/``Product`` resolve.
        Behaviour therefore depends on cache state, which is why this is done
        defensively rather than assumed.
        """
        try:
            return win32com.client.dynamic.Dispatch(obj._oleobj_)
        except Exception:
            return obj

    def get_active_part(self) -> Any:
        """Get the Part object from the active PartDocument."""
        return self.part_of(self.active_document)

    def get_active_product(self) -> Any:
        """Get the Product object from the active ProductDocument."""
        return self.product_of(self.active_document)

    def _interface(self, doc: Any, name: str) -> Any:
        for candidate in (doc, self._dynamic(doc)):
            try:
                return getattr(candidate, name)
            except Exception:
                continue
        noun = {"Part": "Part", "Product": "Assembly (Product)",
                "Sheets": "Drawing"}.get(name, name)
        doc_name = str(getattr(doc, "Name", "?"))
        message = (
            f"Active document '{doc_name}' exposes no '{name}'. "
            f"Open or create a {noun} document first."
        )
        # An assembly is not a Part, and the feature tools that land here act on
        # a Part only. The old message stated the fact and stopped, so a caller
        # who had just looked at an assembly had to work out the remedy
        # (2026-11-21 report, P1-17).
        if name == "Part" and doc_name.upper().endswith(".CATPRODUCT"):
            message += (
                " This document IS an assembly, and feature tools (pad, pocket, "
                "fillet, chamfer, delete_feature...) only act on a Part: call "
                "catia_activate_document(document='<part>.CATPart') first. The "
                "measurement tools that take document= (get_inertia, "
                "measure_topology, get_bounding_box) do not need that - they "
                "measure the part by name without moving your active document."
            )
        raise PreconditionRejected(message)

    def part_of(self, doc: Any) -> Any:
        """The Part behind a PartDocument, robust to the gen_py cache state."""
        return self._interface(doc, "Part")

    def product_of(self, doc: Any) -> Any:
        """The Product behind a ProductDocument, robust to the gen_py cache state."""
        return self._interface(doc, "Product")

    def drawing_of(self, doc: Any) -> Any:
        """``doc`` itself if it is a DrawingDocument, a refusal otherwise.

        The probe for "is this a drawing": a DrawingDocument exposes ``Sheets``
        and neither a PartDocument nor a ProductDocument does (a
        DrawingDocument is the one document type with no ``Part`` and no
        ``Product``, which is why ``catia_list_documents`` labelled every
        drawing "Other" - the same value it uses for a .CATfct catalogue - until
        0.3.74, reported 2026-11-07, 70-2).
        """
        self._interface(doc, "Sheets")
        return doc

    def body_in_part(self, part: Any, body: Any) -> bool | None:
        """Is ``body`` one of ``part``'s own bodies?

        ASKED OF THE CONTAINER, because a body has no reliable owner: ``.Parent``
        answers the collection on V5 for many elements, and ``Name`` is not an
        identity - two documents' main bodies are both called 零件几何体, which is
        exactly the case that produced the 2026-11-14 report's N11: a session that
        had built a part named StemElliptic left ``active_body`` pointing at that
        part's body, the caller then activated another document, and
        ``catia_list_features`` reported the OTHER document's body (features: [],
        while the active part held AirPods_Body).

        COM identity first and its own name nowhere: measured on B30 2026-11-14,
        ``part.Bodies.Item(1) == part.MainBody`` is True for the same body and
        False for another document's body even when both are called 零件几何体,
        so equality is the test that can tell them apart. ``None`` means the
        question could not be asked.
        """
        try:
            count = int(part.Bodies.Count)
        except Exception:  # noqa: BLE001 - not a part, or not readable
            return None
        for position in range(1, count + 1):
            try:
                candidate = part.Bodies.Item(position)
            except Exception:  # noqa: BLE001 - one unreadable member
                continue
            try:
                if candidate is body or candidate == body:
                    return True
            except Exception:  # noqa: BLE001 - equality not supported
                continue
        return False

    def get_active_part_body(self) -> Any:
        """Get the solid body new features should go into.

        Resolution order:
        1. ``self.active_body`` if remembered and still owned by the active part
           (preserves multi-document safety from ``catia_set_active_body``).
        2. The body owning ``part.InWorkObject`` (direct Body, ``.Parent`` walk
           up to 5 hops, or name scan across each body's ``Shapes`` / ``Sketches``;
           aligned with upstream #17).
        3. ``part.MainBody`` when ``InWorkObject`` is unset or a Geometrical Set.
        """
        part = self.get_active_part()
        remembered = getattr(self, "active_body", None)
        if remembered is not None:
            if self.body_in_part(part, remembered):
                return remembered
            # Not this part's - including "could not ask". MainBody/InWorkObject
            # is the honest answer then; catia_set_active_body re-points it when
            # the caller really did mean another body.
            self.active_body = None

        try:
            in_work = part.InWorkObject
        except Exception:  # noqa: BLE001
            return part.MainBody
        if in_work is None:
            return part.MainBody

        cur = in_work
        for _ in range(5):
            if cur is None or cur is part:
                break
            if _is_part_body(cur):
                return cur
            try:
                cur = cur.Parent
            except Exception:  # noqa: BLE001
                break

        try:
            name = in_work.Name
            bodies = part.Bodies
            for i in range(1, int(bodies.Count) + 1):
                body = bodies.Item(i)
                for attr in ("Shapes", "Sketches"):
                    if _collection_contains_name(getattr(body, attr, None), name):
                        return body
        except Exception:  # noqa: BLE001
            pass

        return part.MainBody

    def get_origin_elements(self) -> dict[str, Any]:
        """Get the origin planes (XY, YZ, ZX) from the active Part."""
        part = self.get_active_part()
        origin = part.OriginElements
        return {
            "xy": origin.PlaneXY,
            "yz": origin.PlaneYZ,
            "zx": origin.PlaneZX,
        }


# ── session state ────────────────────────────────────────────────────────
#
# CATIA answers most automation failures with a bare "method failed", and the
# cause is almost never the arguments - it is the document state: a factory
# called while InWorkObject sits on a geometrical set, a topology reference that
# a cleared selection invalidated, a body whose last feature has not rebuilt.
# Both the failure message and `catia_diagnose` need that state, and they used to
# read it differently: the message printed five readings while `catia_diagnose`
# returned none of them, so the message's "catia_diagnose reports both" pointed
# at an empty place (reported 2026-10-27). One reader, two presentations.


def _is_part_body(obj: Any) -> bool:
    """Return True if *obj* looks like a CATIA Part Design Body."""
    try:
        return hasattr(obj, "Shapes")
    except Exception:  # noqa: BLE001
        return False


def _collection_contains_name(collection: Any, name: str) -> bool:
    """Return True if a 1-based CATIA COM collection contains an item named *name*."""
    if collection is None:
        return False
    try:
        count = int(collection.Count)
    except Exception:  # noqa: BLE001
        return False
    for idx in range(1, count + 1):
        try:
            if collection.Item(idx).Name == name:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _geoset_total(count: int, owner: Any) -> int:
    """Every geometrical set under ``owner``, nested ones included.

    ``HybridBodies.Count`` counts one level only, so a part holding OUTER, INNER
    and a second root set answered 2 while the tree showed 3.
    """
    total = 0
    for index in range(1, max(0, int(count)) + 1):
        try:
            child = owner.HybridBodies.Item(index)
        except Exception:  # noqa: BLE001 - a missing index is not a failure
            continue
        total += 1
        try:
            total += _geoset_total(int(child.HybridBodies.Count), child)
        except Exception:  # noqa: BLE001 - a leaf has no collection
            continue
    return total


def session_snapshot(conn: Any) -> dict[str, Any]:
    """The document state that explains a bare "method failed", as fields.

    Never raises: a diagnosis that throws is worse than one that says "unknown".
    A field that cannot be read is ``None`` with the reason in ``note`` - the
    five readings only mean something together, and half of them are only
    meaningful when a Part is active.
    """
    snapshot: dict[str, Any] = {
        "document": None,
        "document_kind": None,
        "part": None,
        "in_work_object": None,
        "body": None,
        "shape_count": None,
        "selected": None,
        "geometrical_sets": None,
        "geometrical_sets_total": None,
        "note": None,
    }
    try:
        doc = conn.active_document
        snapshot["document"] = str(doc.Name)
    except Exception:  # noqa: BLE001 - reported as None
        snapshot["note"] = ("no active document in CATIA, so there is no state to "
                            "read - open or create one first")
        return snapshot
    try:
        kind = str(getattr(doc, "Type", "") or "")
    except Exception:  # noqa: BLE001
        kind = ""
    if kind:
        snapshot["document_kind"] = ("assembly" if "PRODUCT" in kind.upper()
                                     else "part" if "PART" in kind.upper()
                                     else kind)
    try:
        snapshot["selected"] = int(conn.hso.Count)
    except Exception:  # noqa: BLE001 - the selection may be unusable
        pass
    try:
        part = conn.get_active_part()
    except Exception:  # noqa: BLE001 - not a Part document
        if snapshot["document_kind"] is None:
            # `Document.Type` is empty or unreadable on some bindings, so fall
            # back to the question the tools themselves ask.
            try:
                conn.product_of(doc)
                snapshot["document_kind"] = "assembly"
            except Exception:  # noqa: BLE001
                pass
        snapshot["note"] = ("document is open but has no Part, so in_work_object / "
                            "body / geometrical_sets have nothing to report (an "
                            "assembly measures per component instead)")
        return snapshot
    for key, reader in (
        ("part", lambda: str(part.Name)),
        ("in_work_object", lambda: str(part.InWorkObject.Name)),
        ("body", lambda: str(conn.get_active_part_body().Name)),
        ("shape_count", lambda: int(conn.get_active_part_body().Shapes.Count)),
        ("geometrical_sets", lambda: int(part.HybridBodies.Count)),
        # Root count and total are DIFFERENT numbers once a set holds a set, and
        # reporting only the root one made a three-set part (two at the root, one
        # nested) say "geometrical_sets=2" - the reporter checked the tree and
        # counted three (reported 2026-11-08, M2). Both are published, labelled.
        ("geometrical_sets_total",
         lambda: _geoset_total(int(part.HybridBodies.Count), part)),
    ):
        try:
            snapshot[key] = reader()
        except Exception:  # noqa: BLE001 - a half-read state still helps
            pass
    if snapshot["document_kind"] is None:
        # Reaching `part` proves it IS a part, whatever `Type` said.
        snapshot["document_kind"] = "part"
    return snapshot


def session_line(conn: Any) -> str:
    """The same snapshot as one line: the form the failure message carries.

    Kept identical in shape to what it replaced, because a report quotes it
    verbatim and the fields are read left to right in a terminal.
    """
    snap = session_snapshot(conn)
    bits = ["document=%s" % (snap["document"] or "<none>")]
    if snap["part"] is None:
        bits.append("no part document")
        if snap["selected"] is not None:
            bits.append("selected=%d" % snap["selected"])
        return " | ".join(bits)
    bits.append("in_work_object=%s" % (snap["in_work_object"] or "<unknown>"))
    if snap["body"] is None:
        bits.append("body=<none>")
    else:
        bits.append("body=%s(shape_count=%s)" % (
            snap["body"], snap["shape_count"]
            if snap["shape_count"] is not None else "?"))
    if snap["selected"] is not None:
        bits.append("selected=%d" % snap["selected"])
    if snap["geometrical_sets"] is not None:
        total = snap.get("geometrical_sets_total")
        if total is not None and total != snap["geometrical_sets"]:
            bits.append("geometrical_sets=%d at the root, %d including nested"
                        % (snap["geometrical_sets"], total))
        else:
            bits.append("geometrical_sets=%d" % snap["geometrical_sets"])
    return " | ".join(bits)
