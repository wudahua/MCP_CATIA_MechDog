"""Document lookup, close, list, activate, and active document inspection."""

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


class DocumentSessionMixin:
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
