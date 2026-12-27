"""Document save, ASCII staging, SaveAs copy, sidecar, and PartNumber rewrite."""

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


class DocumentStorageMixin:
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
