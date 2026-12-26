"""Assembly component insert, list, rename, copy, and link-repair tools."""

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
from catia_mcp.tools.assembly.helpers import assemblies_referencing, batch_positions, position_components


class AssemblyComponentsMixin:
    """Component tree management methods for AssemblyTools."""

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
