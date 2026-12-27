"""Document creation, opening, collision checks, and constraint notes."""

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


class DocumentLifecycleMixin:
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
        " Assembly constraints are AVAILABLE via catia_add_assembly_constraint "
        "(9 types: fix, offset, coincidence, concentric, tangent, angle, "
        "parallel, perpendicular, contact; verified on B30 SP0 & B32 SP6 "
        "including nested sub-assemblies via owner.ReferenceProduct.Connections). "
        "Use catia_probe_assembly_constraints to verify a new machine, or "
        "catia_set_component_transform / catia_solve_alignment for fast "
        "absolute pose placement."
    )

    _CONSTRAINT_DISABLED_NOTE = (
        " Assembly constraints are disabled in this process "
        "(CATIA_MCP_ASSEMBLY_CONSTRAINTS=off). Use catia_set_component_transform "
        "for absolute pose placement."
    )

    def _constraint_ceiling_note(self) -> str:
        from catia_mcp.assembly_refs import assembly_constraints_enabled

        return self._CONSTRAINT_CEILING if assembly_constraints_enabled() else self._CONSTRAINT_DISABLED_NOTE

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

