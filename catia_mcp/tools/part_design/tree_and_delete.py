"""Feature-tree editing, deletion, scaffold cleanup, and feature listing mixin."""

from __future__ import annotations

import fnmatch
import json
import math
import re
import time
from typing import Any

from catia_mcp import sketch_frames
from catia_mcp.connection import CATIAConnection
from catia_mcp.geometry2d import JUNCTION_TOL, free_ends_with_gaps, segments_of
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    FeatureRejected,
    PreconditionRejected,
    operation_result,
    success_result,
)
from catia_mcp.sketch_frames import BASES, frame_of, point_world
from catia_mcp.topo_search import (
    edge_fingerprint,
    face_keys,
    nls_features,
    nls_of,
    search_topology,
    topology_cells,
    topology_reference,
    topology_references,
)
from catia_mcp.update_errors import describe, failing_elements
from catia_mcp.tools.part_design.helpers import (
    _EDGE_ANCHOR_PROPERTIES,
    _SKETCH_BASES,
    _ProbePoints,
    _describe_axes,
    _in_plane_distance,
    _material_names,
    _removed_centroid,
    _sketch_frame,
    _sketch_point_world,
)


class PartDesignTreeDeleteMixin:
    def _element_names(self, part: Any) -> list[str]:
        """Every name this tool could delete, in tree order.

        Bodies' features, their sketches, the hybrid shapes in each body and the
        geometrical sets (nested ones included) - the same four places
        ``_delete_one`` searches, so a pattern can never match something the
        delete then cannot reach. Names are NOT de-duplicated here: two elements
        may share one (that is the documented duplicate-name case), and the
        expansion has to see both or it would silently delete one.
        """
        names: list[str] = []

        def add(node: Any) -> None:
            try:
                name = str(getattr(node, "Name", "") or "")
            except Exception:  # noqa: BLE001 - an unreadable node has no name
                return
            if name:
                names.append(name)

        try:
            bodies = part.Bodies
            for index in range(1, int(bodies.Count) + 1):
                body = bodies.Item(index)
                add(body)
                for collection in ("Shapes", "Sketches", "HybridShapes"):
                    try:
                        items = getattr(body, collection)
                        for position in range(1, int(items.Count) + 1):
                            add(items.Item(position))
                    except Exception:  # noqa: BLE001 - that collection is absent
                        continue
        except Exception:  # noqa: BLE001 - no body list, no expansion
            return names

        def walk(holder: Any) -> None:
            add(holder)
            try:
                shapes = holder.HybridShapes
                for position in range(1, int(shapes.Count) + 1):
                    add(shapes.Item(position))
            except Exception:  # noqa: BLE001 - an empty set
                pass
            try:
                inner = holder.HybridBodies
                for position in range(1, int(inner.Count) + 1):
                    walk(inner.Item(position))
            except Exception:  # noqa: BLE001 - a set without children
                pass

        try:
            sets = part.HybridBodies
            for index in range(1, int(sets.Count) + 1):
                walk(sets.Item(index))
        except Exception:  # noqa: BLE001 - a part without geometrical sets
            pass
        return names

    def _expand_name_patterns(self, part: Any, names: list[str]
                              ) -> tuple[list[str], list[str]]:
        """``names`` with every ``*``/``?`` entry replaced by what it matches.

        Returns ``(expanded, notes)``; the notes are printed in the reply so the
        caller sees the expansion. A pattern that matches NOTHING is refused:
        deleting "nothing" successfully is how a caller comes to believe a
        cleanup happened (2026-11-23 report, P1-3 - the names it had written down
        were from before the rebuild, and three of four no longer existed).
        """
        if not any("*" in name or "?" in name for name in names):
            return list(names), []
        candidates = self._element_names(part)
        expanded: list[str] = []
        notes: list[str] = []
        for name in names:
            if "*" not in name and "?" not in name:
                expanded.append(name)
                continue
            hits = [candidate for candidate in dict.fromkeys(candidates)
                    if fnmatch.fnmatchcase(candidate, name)]
            if not hits:
                sample = ", ".join(dict.fromkeys(candidates))[:300]
                raise ArgumentRejected(
                    f"'{name}' matches no element in this part. A pattern is "
                    "expanded against the tree as it is NOW ('*' any run of "
                    "characters, '?' one), so a name written down before a "
                    "rebuild can match nothing - and deleting nothing "
                    "successfully would read as a cleanup that happened. Nothing "
                    f"was deleted. The part holds: {sample}",
                    code="PATTERN_MATCHED_NOTHING", stage="execute",
                    modified=False,
                    next_actions=[
                        "catia_list_features shows the names that exist now",
                    ])
            expanded.extend(hits)
            notes.append(f"'{name}' matched {len(hits)} element(s): "
                         + ", ".join(hits[:8])
                         + (f", ... ({len(hits) - 8} more)" if len(hits) > 8 else ""))
        # One name twice would delete twice; the batch already reports how many
        # OBJECTS went, so duplicates here would make that count a lie.
        return list(dict.fromkeys(expanded)), notes

    def _edit_pad(self, args: dict[str, Any]) -> str:
        """Change the depth of a feature that already exists.

        The gap the 2026-11-23 report (P1-4) hit hardest: a pad built 5 mm too
        deep, 15 features later, and no route but deleting it - which breaks
        everything after it - so the part was rebuilt twice.

        What this build allows, measured on B30 2026-11-23: ``FirstLimit`` and
        ``SecondLimit`` answer a ``Dimension`` whose ``Value`` reads AND writes
        (a 25x45 block padded to 80 and then set to 20 gave 22500 mm3, exactly
        25*45*20), ``IsSymmetric`` reads. What it does NOT allow:
        ``Pad.Direction``, ``Pad.Reversed``, ``Pad.Symmetric``, ``Pad.Offset``,
        ``FirstLimit.Type`` all raise ``Item.X``, so the direction of an existing
        pad cannot be read, let alone flipped - that is still a rebuild, and the
        reply says so instead of pretending otherwise.

        THE UNDO IS REAL. A value that CATIA accepts and then fails to rebuild
        leaves the feature in error, so the old numbers are written back and the
        part updated again before the refusal goes out; ``modified`` is false only
        when that restore succeeded (``_restore_limits``).
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        name = str(args.get("feature_name") or "").strip()
        if not name:
            raise ArgumentRejected(
                "catia_edit_pad needs 'feature_name' - the feature whose depth is "
                "wrong, e.g. '凸台.1' (catia_list_features lists them). Nothing "
                "was changed.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        wanted_first = args.get("height")
        wanted_second = args.get("second_height")
        wanted_symmetric = args.get("symmetric")
        if wanted_first is None and wanted_second is None and wanted_symmetric is None:
            raise ArgumentRejected(
                "catia_edit_pad was given nothing to change: pass 'height' "
                "(the first limit's depth), 'second_height' (a two-sided feature's "
                "other side) or 'symmetric'. Nothing was changed.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        for label, value in (("height", wanted_first), ("second_height", wanted_second)):
            if value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ArgumentRejected(
                    f"'{label}' has to be a number of millimetres; got {value!r}. "
                    "Nothing was changed.",
                    code="BAD_ARGUMENT", stage="validate") from exc
            if number <= 0:
                raise ArgumentOutOfRange(
                    f"'{label}' must be greater than 0; got {number:g}. A zero "
                    "depth is not a feature - delete it instead.",
                    code="DEPTH_OUT_OF_RANGE", stage="validate")
            if label == "height":
                wanted_first = number
            else:
                wanted_second = number

        feature = None
        try:
            shapes = body.Shapes
            for index in range(1, int(shapes.Count) + 1):
                candidate = shapes.Item(index)
                if str(getattr(candidate, "Name", "") or "") == name:
                    feature = candidate
                    break
        except Exception:  # noqa: BLE001 - unreadable body, no claim
            feature = None
        if feature is None:
            available = []
            try:
                shapes = body.Shapes
                for index in range(1, int(shapes.Count) + 1):
                    available.append(str(shapes.Item(index).Name))
            except Exception:  # noqa: BLE001 - a list is a courtesy
                available = []
            raise ArgumentRejected(
                f"No feature named '{name}' in '{body.Name}'. "
                f"catia_list_features shows what is there"
                + (f" ({', '.join(available[:12])}"
                   + (f", ... ({len(available) - 12} more)" if len(available) > 12 else "")
                   + ")" if available else "")
                + ". Nothing was changed.",
                code="FEATURE_NOT_FOUND", stage="execute", modified=False)

        first_value, first_dimension = self._limit_dimension(feature, "FirstLimit")
        second_value, second_dimension = self._limit_dimension(feature, "SecondLimit")
        if wanted_first is not None and first_dimension is None:
            raise ArgumentRejected(
                f"'{name}' has no FirstLimit dimension to change - it is not a "
                "depth-based feature (a fillet, a chamfer, a pattern or a boolean "
                "answers nothing here). Measured on B30 2026-11-23: pads, pockets, "
                "shafts and grooves do. Nothing was changed.",
                code="NOT_A_LIMIT_FEATURE", stage="execute", modified=False)
        if wanted_second is not None and second_dimension is None:
            raise ArgumentRejected(
                f"'{name}' has no SecondLimit dimension - it is a one-sided "
                "feature, so there is no second depth to set. Pass 'height' "
                "instead. Nothing was changed.",
                code="NOT_A_LIMIT_FEATURE", stage="execute", modified=False)

        before = self._mass_probe(part, body)[0]
        old_symmetric = None
        if wanted_symmetric is not None:
            try:
                old_symmetric = bool(feature.IsSymmetric)
            except Exception as error:  # noqa: BLE001 - no flag, no change
                raise ArgumentRejected(
                    f"'{name}' does not answer IsSymmetric "
                    f"({str(error).splitlines()[0][:80]}), so it cannot be set "
                    "here. Nothing was changed.",
                    code="NOT_A_LIMIT_FEATURE", stage="execute",
                    modified=False) from error

        changes: list[str] = []
        try:
            if wanted_first is not None:
                first_dimension.Value = wanted_first
                changes.append(f"first limit {self._mm_text(first_value)} -> "
                               f"{self._mm_text(wanted_first)} mm")
            if wanted_second is not None:
                second_dimension.Value = wanted_second
                changes.append(f"second limit {self._mm_text(second_value)} -> "
                               f"{self._mm_text(wanted_second)} mm")
            if wanted_symmetric is not None:
                feature.IsSymmetric = bool(wanted_symmetric)
                changes.append(f"IsSymmetric {old_symmetric} -> "
                               f"{bool(wanted_symmetric)}")
            part.UpdateObject(feature)
        except Exception as error:  # noqa: BLE001 - undo and report
            restored = self._restore_limits(part, feature, first_dimension,
                                            first_value, second_dimension,
                                            second_value, old_symmetric)
            raise CodedError(
                f"'{name}' refused the change ({str(error).splitlines()[0][:140]}). "
                + ("The old values were written back and the part rebuilt, so "
                   "nothing was changed."
                   if restored else
                   "The old values were written back but the part did NOT rebuild "
                   "cleanly - inspect it with catia_list_features before building "
                   "anything else.")
                + f" Tried: {'; '.join(changes)}.",
                code="EDIT_FEATURE_FAILED",
                modified=not restored, stage="execute",
                data={"feature": name,
                      "first_limit_before_mm": first_value,
                      "second_limit_before_mm": second_value,
                      "attempted": changes,
                      "restored": restored}) from error

        after = self._mass_probe(part, body)[0]
        new_first, _ = self._limit_dimension(feature, "FirstLimit")
        new_second, _ = self._limit_dimension(feature, "SecondLimit")
        read_back = (f"Feature now reads {self._mm_text(new_first)} mm on the first "
                     f"limit and {self._mm_text(new_second)} mm on the second")
        delta_note = ""
        if before is not None and after is not None:
            moved = after - before
            depths = [abs((wanted_first if wanted_first is not None else first_value)
                          - (first_value if first_value is not None else 0.0))]
            if wanted_second is not None and second_value is not None:
                depths.append(abs(wanted_second - second_value))
            depth_change = max(depths) if depths else 0.0
            delta_note = (f" Volume {before:.4f} -> {after:.4f} mm3 "
                          f"({moved:+.4f}).")
            if depth_change > 1e-9:
                # The MAGNITUDE is the area; the sign belongs to the volume and
                # would mislead here (shrinking a pad is a legitimate negative).
                delta_note += (f" That is {abs(moved) / depth_change:.4f} mm2 of "
                               "area per millimetre of depth changed - a pad's "
                               "sketch area answers the same number, and the sign "
                               "of the volume change is just which way it moved.")
        self.conn.refresh_display()
        msg = (f"'{name}' changed: {'; '.join(changes)}. {read_back}."
               + delta_note
               + " The DIRECTION of an existing feature cannot be read or "
               "changed on this build (measured 2026-11-23: Pad.Direction, "
               "Pad.Reversed, Pad.Symmetric and FirstLimit.Type all raise "
               "Item.X) - a feature that points the wrong way still has to be "
               "rebuilt, but its depth no longer does.")
        return success_result(
            "catia_edit_pad",
            msg,
            data={"feature_name": str(name), "changes": list(changes)},
            modified=True,
        )

    @staticmethod
    def _mm_text(value: float | None) -> str:
        return "?" if value is None else f"{value:g}"

    @staticmethod
    def _limit_dimension(feature: Any, limit: str
                         ) -> tuple[float | None, Any]:
        """``(value, Dimension)`` of a feature's limit, ``(None, None)`` if absent."""
        try:
            dimension = getattr(feature, limit).Dimension
            return float(dimension.Value), dimension
        except Exception:  # noqa: BLE001 - the feature has no such limit
            return None, None

    def _restore_limits(self, part: Any, feature: Any,
                        first_dimension: Any, first_value: float | None,
                        second_dimension: Any, second_value: float | None,
                        old_symmetric: bool | None) -> bool:
        """Put the old depths back and rebuild; True only if that worked."""
        try:
            if first_dimension is not None and first_value is not None:
                first_dimension.Value = first_value
            if second_dimension is not None and second_value is not None:
                second_dimension.Value = second_value
            if old_symmetric is not None:
                feature.IsSymmetric = old_symmetric
            part.UpdateObject(feature)
            return True
        except Exception:  # noqa: BLE001 - reported by the caller
            return False

    def _delete_feature(self, args: dict[str, Any]) -> str:
        """Delete one feature, or several when 'names' is given.

        The batch form exists because cleaning up after a rebuild took fifteen
        calls of 2.0-2.4 s each in the 2026-11-03 acceptance session - about 30 s
        of waiting for a job that is one request.
        """
        self.conn.ensure_connected()
        # A NAMED DOCUMENT IS SWITCHED TO, and that is a side effect on the
        # session (reported 2026-11-22, P1-17). It is switched rather than reached
        # around because every step below - dry run included - resolves names
        # through the ACTIVE part; a delete that silently resolved them in the
        # wrong tree would remove something the caller never named.
        _, switched = self._target_part(args.get("document"),
                                        activate=not args.get("dry_run"))
        if switched and not args.get("dry_run"):
            self._document_switched = switched
        if args.get("dry_run"):
            return self._delete_dry_run(args)
        # A SKETCH THIS CALL CASCADES IS REBUILT (2026-12-13 report, P1-3). The
        # report deleted a failed pad with catia_delete_feature, CATIA took the
        # sketch with it ("also removed 1 sketch(es)"), and the 9-segment outline
        # had to be redrawn by hand - about 9 calls for one small fix. The
        # drawing record is enough to put it back (arc included since 0.3.193),
        # and until now only the pad/pocket ROLLBACK path tried. Snapshot here,
        # compare after, rebuild what went.
        sketches_before = self._safe_sketch_names()
        many = args.get("names")
        if isinstance(many, list) and many:
            if args.get("feature_name") or args.get("index") is not None or args.get("last"):
                raise ArgumentRejected(
                    "'names' deletes several elements at once; do not also pass "
                    "'feature_name', 'index' or 'last'. Pass the list alone, e.g. "
                    '{"names": ["ZZ_sp90", "ZZ_pts"], "cascade": true}.'
                )
            many = [str(item) for item in many]
            part = self.conn.get_active_part()
            # A PATTERN IS EXPANDED AGAINST THE LIVE TREE, HERE AND ONLY HERE
            # (2026-11-23 report, P1-3). Feature names do not survive a rebuild:
            # the same four fillets came back as 倒圆角.13/.14/.18/.19, then
            # .37/.38/.42, then .61/.62/.66/.67 - so a list written before the
            # rebuild cannot be used after it, and the report had to spend a
            # round trip on catia_list_features before every cleanup. A name with
            # * or ? is now matched against the elements that ACTUALLY exist, and
            # what it matched is printed - the caller sees the expansion instead
            # of trusting it.
            many, pattern_notes = self._expand_name_patterns(part, many)
            # GSD elements go in ONE selection: on a 636-point clean-up the
            # per-name route took 49.9 s for 91 elements (0.3.50, measured on
            # B30 2026-11-03), because each name re-walked the whole tree and
            # then updated the part. Whatever is not in a geometrical set is a
            # Part Design feature and still goes through _delete_one, which
            # knows about bodies and indexes.
            # THE AXES OF EVERY SKETCH IN THE BATCH, READ BEFORE ANYTHING GOES.
            # 2026-11-23 report (P0-3): a failed plan rolled back with names that
            # included a sketch WHOSE FEATURE was also in the list, so CATIA
            # cascaded the sketch - and a cascaded sketch never reaches
            # _delete_one, which is the only place its axes were captured. The
            # frame cleanup then had no datum to compare, 'auto' refused by
            # design ("unknown must not delete"), and the _FRAME + 3 points
            # survived a rollback that was supposed to take everything back.
            # Reading them here costs one script call per sketch that actually
            # HAS a frame scaffold, and only on this path.
            self._capture_sketch_datums(part, many)
            found = self._map_geometrical_sets(part, set(many))
            gsd_names = [name for name in many if name in found]
            others = [name for name in many if name not in found]
            deleted, kept = self._delete_owned(gsd_names) if gsd_names else ([], [])
            done: list[str] = list(deleted)
            failed: list[str] = [f"'{name}' (could not be deleted)" for name in kept]
            failed_names: list[str] = list(kept)
            removed_features: list[str] = []
            # A SKETCH TAKEN BY A FEATURE EARLIER IN THE SAME CALL IS NOT A
            # FAILURE. The first B30 acceptance run of this batch form
            # (v0464, 2026-11-18) asked for ['凸台.2', 'SK_Q'], the pad went and
            # cascaded the sketch, and the reply read "Deleted 1 element(s) for 2
            # name(s) given. Failed (1): 'SK_Q' (No feature ... named 'SK_Q')" -
            # a complete success reported as a partial one, immediately after a
            # reply that had just recommended this exact call.
            sketches_alive = set(self._sketch_names())
            went_with: dict[str, str] = {}
            cascaded: list[str] = []
            for name in self._batch_order(others):
                try:
                    # NO UPDATE PER NAME. The 2026-11-13 report (P0-1) deleted a PAIR
                    # of one-sided pockets in one batch and got, after the first of
                    # the two, "Feature '凹槽.1' deleted, but the part update failed
                    # afterwards ... 8 elements fail on their own ... delete those
                    # too". The model was fine: 凹槽.2 was still there and referenced
                    # the feature that had just gone, so the update between the two
                    # deletes could not succeed - and the reply read a one-step
                    # in-between state as a verdict on the model, then told the
                    # caller to delete six healthy downstream features with it.
                    # Deleting the whole list and updating ONCE removes the state
                    # that produced that sentence.
                    done.append(self._delete_one(args, name, defer_update=True,
                                                 also=set(many)))
                    removed_features.append(name)
                    try:
                        after = set(self._sketch_names())
                    except Exception:  # noqa: BLE001 - no list, no bookkeeping
                        after = sketches_alive
                    for gone in sketches_alive - after:
                        went_with.setdefault(gone, name)
                    sketches_alive = after
                except Exception as error:  # noqa: BLE001 - reported per name
                    first = str(error).splitlines()[0]
                    if name in went_with and "No feature, sketch, GSD element" in first:
                        cascaded.append(f"'{name}' (taken with "
                                        f"'{went_with[name]}')")
                        continue
                    failed.append(f"'{name}' ({first[:120]})")
                    failed_names.append(name)
            # Kept OUT of `done`: that list is counted as elements removed, and a
            # sentence about the update is not one.
            scaffold_note = ""
            # A SKETCH TAKEN BY ITS OWN FEATURE NEEDS THE SAME CLEANUP. The first
            # version of this loop only walked `removed_features`, so the very
            # call the reply recommends for a consumed sketch - names=["凸台.1",
            # "SK"] - cascaded the sketch, left its `_FRAME` + 3 points in the
            # tree and said NOTHING: `quiet=True` swallowed the refusal and the
            # cascade meant no cleanup was even attempted (measured 2026-11-21
            # while writing the P2-15 acceptance cell). Cascaded sketches have no
            # captured axes (`_deleted_sketch_datums` only knows what THIS call
            # deleted directly), so 'auto' refuses on them by design - which is
            # exactly what the sentence below has to say.
            gone_sketches = list(removed_features) + [
                name for name in went_with if name not in removed_features]
            if gone_sketches:
                for name in gone_sketches:
                    scaffold_note += self._cleanup_after_sketch(
                        name, args.get("cleanup_frame_datum", "auto"),
                        update=False, quiet=True,
                        datum=self._deleted_sketch_datums.pop(name, None))
                # WHAT IS STILL THERE, said out loud (2026-11-21 report P2-15).
                # `quiet=True` above suppresses every refusal, so a batch that
                # deleted a frame sketch and left its datum+3 points said nothing
                # at all - the caller found out by looking at the tree. The
                # inventory is read AFTER the deletes, so it reports what actually
                # remained rather than what this code believes it decided.
                leftovers = self._frame_leftovers(gone_sketches)
                if leftovers:
                    listed = ", ".join(f"'{owner}' ({count} element(s))"
                                       for owner, count in sorted(leftovers.items()))
                    owner = sorted(leftovers)[0]
                    # The by-name route is the ONLY one left once the sketch is
                    # gone: its name no longer resolves, so a second call cannot
                    # pass it again with cleanup_frame_datum=true.
                    by_name = (f"catia_delete_feature(names=['{owner}_FRAME', "
                               f"'{owner}_FRAME.O', '{owner}_FRAME.U', "
                               f"'{owner}_FRAME.V'])")
                    scaffold_note += (
                        f" Frame scaffolding stayed in the tree for "
                        f"{len(leftovers)} of the deleted or cascaded sketch(es): "
                        f"{listed}. "
                        "'auto' will not take a datum that another sketch may be "
                        "standing on (measured on B30 2026-11-18: deleting it "
                        "leaves that sketch unsupported and the part's update "
                        "failing), and it will not take one whose axes were never "
                        "read - a sketch that went with its feature has no axes on "
                        "record. They are NAMED, so they can be removed without the "
                        f"sketch: {by_name}. cleanup_frame_datum=true on this call "
                        "would have forced it.")

            update_note = (self._final_update_note(removed_features)
                           if removed_features else "")
            # A NAME THAT IS GONE IS NOT A FAILURE (2026-11-23 report, P0-3 item
            # 3). The batch collects a refusal per name as it goes, and the frame
            # cleanup runs AFTERWARDS - so a call could delete the sketch, clean
            # up its `_FRAME` + 3 points, and still list all four as "could not
            # be deleted" in the same reply that said the sketch went. The tree
            # is the arbiter, and it has just been walked for the leftovers: a
            # name that is no longer there did not fail, it was taken by
            # something else this call did.
            #
            # BUT ONLY A NAME THAT WAS THERE BEFORE CAN HAVE BEEN TAKEN. Measured
            # on B30 2026-12-03: names=['NoSuchFeature'] on a part holding one pad
            # answered "Deleted 1 element(s) for 1 name(s) given" and the tree
            # still held 凸台.1 - a typo read as a successful cleanup, which is
            # the worst possible answer for the caller this list exists to serve.
            # One walk of the tree before anything goes settles it.
            before_names = set(self._element_names(part))
            quietly_gone = 0
            never_there: list[str] = []
            if failed:
                alive = set(self._element_names(part))
                # AN EMPTY WALK IS NOT AN EMPTY PART. If the tree cannot be read,
                # nothing is dropped from the failure list - "unknown" must not
                # turn a refusal into a success, which is the same rule the frame
                # cleanup applies to a datum it cannot compare.
                if alive:
                    failed, failed_names, quietly_gone, never_there = (
                        self._classify_delete_failures(
                            failed, failed_names, alive, before_names))
            # `deleted` counts OBJECTS, so a name that two elements carried
            # contributes two entries: saying "1 of 1" after removing two of them
            # would be the same kind of half-truth this batch exists to avoid.
            duplicates = [name for name in gsd_names if len(found.get(name, [])) > 1]
            summary = (f"Deleted {len(done) + len(cascaded) + quietly_gone} "
                       f"element(s) for {len(many)} name(s) given.")
            if quietly_gone:
                summary += (f" {quietly_gone} of them went with a feature this "
                            "call deleted rather than by name (the frame "
                            "scaffolding of a deleted sketch, or a sketch its own "
                            "feature cascaded) - they were refused when they were "
                            "asked for and are gone now, so they are not counted "
                            "as failures.")
            if cascaded:
                summary += (" Also gone, taken by a feature deleted above: "
                            + ", ".join(cascaded) + ".")
            if duplicates:
                summary += (" Duplicate names removed in full: " + ", ".join(
                    f"'{name}' x{len(found[name])}" for name in duplicates) + ".")
            if failed:
                summary += f" Failed ({len(failed)}): " + "; ".join(failed) + "."
            if never_there:
                summary += (f" {len(never_there)} of those name(s) were not in the "
                            "tree before this call either, so nothing was deleted "
                            "for them - check the spelling against "
                            "catia_list_features.")
            if pattern_notes:
                # The expansion is part of the answer: a caller who wrote
                # '倒圆角.*' has to see WHICH four features that meant, because
                # the names it would have guessed are not the ones in the tree.
                summary = ("Expanded " + "; ".join(pattern_notes) + ". "
                           + summary)
            text = (summary + " " + " ".join(done) + scaffold_note + update_note
                    + self._rebuild_cascaded_sketches(sketches_before))
            if failed:
                # 0.3.203 (2026-12-23 report B5): a batch that could not delete
                # some name used to be a plain ok:true string, so
                # catia_run_plan marked the step ok and summary:true hid it
                # entirely - three solid BODY names asked of
                # catia_delete_feature deleted nothing and the plan reported
                # success while new bodies with the same names were created
                # afterwards. Any undeleted name now refuses; a body name is
                # reported as BODY_NOT_FEATURE and points at catia_delete_body.
                code = ("BODY_NOT_FEATURE"
                        if any("is a solid BODY" in message for message in failed)
                        else "DELETE_INCOMPLETE")
                raise CodedError(
                    text, code=code, stage="execute",
                    modified=bool(done or cascaded or quietly_gone),
                    data={"deleted": list(done), "failed": list(failed_names),
                          "failed_messages": list(failed)},
                    next_actions=([
                        "catia_delete_body(name=..., force=true) removes a solid"
                        " BODY; catia_delete_feature only removes features,"
                        " sketches and GSD elements"
                    ] if code == "BODY_NOT_FEATURE" else None))
            return text
        return (self._delete_one(args, None)
                + self._rebuild_cascaded_sketches(sketches_before))

    def _safe_sketch_names(self) -> set[str]:
        """The sketch names, or an empty set - a snapshot, never a refusal."""
        try:
            return set(self._sketch_names())
        except Exception:                       # noqa: BLE001 - no list, no diff
            return set()

    def _rebuild_cascaded_sketches(self, before: set[str]) -> str:
        """Put back any sketch this delete took, from its drawing record.

        Returns a sentence, or "" when nothing went. Only sketches that HAD a
        record can come back; the rest are named with the reason so the caller
        knows which profile has to be redrawn rather than guessing.

        Empty set in, empty string out: a caller with no snapshot (a tree that
        could not be read before the delete) must not be told that every sketch
        in the part was just lost.
        """
        if not before:
            return ""
        after = self._safe_sketch_names()
        if not after:
            # The list could not be read now - saying "all gone" would be a
            # claim about the model made from a failed read.
            return ""
        gone = sorted(before - after)
        if not gone:
            return ""
        from catia_mcp.tools.sketcher import SketcherTools   # noqa: PLC0415 - cycle
        tools = SketcherTools(self.conn)
        try:
            part = self.conn.get_active_part()
            body = self.conn.get_active_part_body()
        except Exception:                       # noqa: BLE001 - reported as-is
            return (" A sketch also went with this delete (" + ", ".join(gone)
                    + "); it could not be rebuilt because the part is no longer "
                    "readable.")
        rebuilt: list[tuple[str, str]] = []
        failed: list[tuple[str, str]] = []
        for name in gone:
            try:
                new_name, problem = tools.rebuild_lost_sketch(part, body, name)
            except Exception as error:          # noqa: BLE001 - per sketch
                new_name, problem = None, str(error).splitlines()[0][:120]
            if new_name:
                rebuilt.append((name, new_name))
            else:
                failed.append((name, problem))
        if not rebuilt and not failed:
            return ""
        text = ""
        if rebuilt:
            text += (" A sketch went with this delete and was REBUILT from its "
                     "drawing record, so the profile is back and can be reused: "
                     + ", ".join(f"'{old}' -> '{new}'"
                                 for old, new in rebuilt) + ".")
        if failed:
            text += (" A sketch went with this delete and could NOT be rebuilt: "
                     + "; ".join(f"'{name}' ({problem})"
                                 for name, problem in failed)
                     + ". That profile has to be drawn again.")
        return text

    @staticmethod
    def _classify_delete_failures(
            failed: list[str], failed_names: list[str],
            alive: set[str], before: set[str],
    ) -> tuple[list[str], list[str], int, list[str]]:
        """Which refusals survive, which name a deletion, which never existed.

        Three outcomes, and they cannot be told apart from the tree AFTER the
        call alone:

        * the name is still there -> the refusal stands;
        * the name is gone but WAS there before -> this call took it as a side
          effect (a sketch cascaded by its own feature, a frame datum cleaned up
          afterwards), so it is a deletion, not a failure;
        * the name is gone and was NOT there before -> a typo. Nothing was
          deleted for it, and saying otherwise is a green light on a no-op.

        That last case is measured, not assumed: on B30 2026-12-03,
        ``names=['NoSuchFeature']`` on a part holding one pad answered "Deleted
        1 element(s) for 1 name(s) given" while the tree still held 凸台.1.
        """
        survivors: list[tuple[str, str]] = []
        quietly_gone = 0
        never_there: list[str] = []
        for text, name in zip(failed, failed_names):
            if name in alive:
                survivors.append((text, name))
            elif name in before:
                quietly_gone += 1
            else:
                survivors.append((text, name))
                never_there.append(name)
        return ([text for text, _name in survivors],
                [name for _text, name in survivors],
                quietly_gone, never_there)

    def _delete_dry_run(self, args: dict[str, Any]) -> str:
        """What a delete WOULD take with it, without deleting anything.

        The 2026-11-19 report deleted a middle feature and broke every feature
        after it, then worked around it by deleting in reverse order - a rule it
        had to discover. Two of those consequences can be named exactly before
        anything is touched:

        * a FEATURE whose profile is a sketch - the delete takes the sketch with
          it (measured on B30 2026-11-18: "CATIA also removed 1 sketch(es)");
        * a SKETCH that a feature consumes - deleting it is refused outright.

        What is NOT claimed: which downstream features will fail. This tool has
        no dependency graph, so it lists the features that come LATER in the tree
        and says they are candidates, not casualties. That is a superset, and it
        is labelled as one.
        """
        self.conn.ensure_connected()
        body = self.conn.get_active_part_body()
        many = args.get("names")
        if isinstance(many, list) and many:
            targets = [str(item) for item in many]
        elif args.get("feature_name"):
            targets = [str(args["feature_name"])]
        else:
            raise ArgumentRejected(
                "dry_run=true needs the names to plan for: pass 'feature_name' "
                "or 'names' (the index/last shortcuts resolve to whatever is "
                "last, which is the accident this preview exists to prevent). "
                "Nothing was deleted.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        # A PATTERN PREVIEWS WHAT IT WOULD TAKE, and the expansion is the point -
        # a dry run that answered for the literal string '*.*' would be worse
        # than no preview at all (2026-11-23 report, P1-3).
        targets, pattern_notes = self._expand_name_patterns(
            self.conn.get_active_part(), targets)
        shapes = body.Shapes
        order = {str(shapes.Item(i).Name): i
                 for i in range(1, int(shapes.Count) + 1)}
        sketches = set(self._sketch_names())
        lines: list[str] = []
        for target in targets:
            index = order.get(target)
            if target in sketches:
                consumers, _unasked = self._sketch_consumers(target)
                if consumers:
                    lines.append(
                        f"'{target}' is a SKETCH that is the profile of "
                        f"{', '.join(consumers)} - deleting it would be REFUSED "
                        "(SKETCH_CONSUMED_BY). Delete the feature instead and the "
                        "sketch goes with it.")
                else:
                    mine = [entry for entry in
                            self._frame_scaffold_inventory(body).get("sketches", [])
                            if entry["sketch"] == target]
                    extra = (f" Its {mine[0]['elements']} frame-datum element(s) go "
                             "too, subject to cleanup_frame_datum."
                             if mine else "")
                    lines.append(f"'{target}' is a SKETCH with no consuming "
                                 f"feature; it would be deleted.{extra}")
                continue
            if index is None:
                lines.append(f"'{target}' is not in this body's feature list - "
                             "nothing here can say what it would take with it "
                             "(a geometrical-set element is not walked).")
                continue
            try:
                profile = str(shapes.Item(index).Sketch.Name)
            except Exception:  # noqa: BLE001 - not a sketch-based feature
                profile = ""
            later = [name for name, position in sorted(order.items(),
                                                       key=lambda pair: pair[1])
                     if position > index]
            piece = f"'{target}' is a feature (#{index})."
            if profile:
                piece += (f" It would ALSO remove the sketch '{profile}', because "
                          "CATIA cascades a feature's profile with it.")
            if later:
                piece += (f" Later in the tree ({len(later)}): "
                          f"{', '.join(later[:8])}"
                          f"{', ...' if len(later) > 8 else ''} - CANDIDATES, not "
                          "casualties: this tool has no dependency graph, and a "
                          "feature that consumes this one fails its update.")
            lines.append(piece)
        return ("DRY RUN - nothing was deleted, created or updated. "
                + ("Expanded " + "; ".join(pattern_notes) + ". "
                   if pattern_notes else "")
                + " ".join(lines))

    def _delete_one(self, args: dict[str, Any], forced: str | None,
                    defer_update: bool = False,
                    also: set[str] | None = None) -> str:
        """Delete one named element. ``defer_update`` leaves Part.Update to a caller.

        The batch form deletes a whole list and updates ONCE at the end: an update
        between two halves of a pair (two one-sided pockets, a feature and the
        fillet on it) cannot succeed, and reading that in-between failure as a
        verdict on the model is what produced the destructive advice of 0.3.122
        (reported 2026-11-13, P0-1).

        ``also`` is the rest of that list. A sketch whose consuming feature is
        being deleted in the SAME call may go: the feature delete takes it, and
        refusing would make the one sensible batch ('delete the pad and the
        sketch') impossible.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        target = forced or args.get("feature_name")
        if not target and args.get("index") is None:
            # "Delete the last feature" is a convenience that turned into an
            # accident: on a long tree, the last feature is whatever was created
            # most recently, which is often the fillet you just added, not the
            # test sketch you meant (reported 2026-10-25, one tip fillet lost).
            # It is still available, but it has to be asked for by name.
            shapes = self.conn.get_active_part_body().Shapes
            if not args.get("last"):
                would = ("the body is empty" if shapes.Count == 0
                         else f"'{shapes.Item(shapes.Count).Name}' (feature "
                              f"{shapes.Count} of {shapes.Count})")
                raise ArgumentRejected(
                    "catia_delete_feature was called without 'feature_name' or "
                    f"'index', and the shortcut would delete {would}. That is the "
                    "LAST CREATED feature, which on a long tree is usually not the "
                    "one you meant. Pass 'feature_name', 'index', or "
                    "last=true to mean this one."
                )
            if shapes.Count == 0:
                raise PreconditionRejected("The active body has no features to delete.")
            target = str(shapes.Item(shapes.Count).Name)
        if not target:
            shapes = self.conn.get_active_part_body().Shapes
            index = int(args["index"])
            if index < 1 or index > shapes.Count:
                raise ArgumentOutOfRange(
                    f"index {index} is out of range: the active body has "
                    f"{shapes.Count} feature(s)."
                )
            target = str(shapes.Item(index).Name)
        feature = None
        kind = "feature"
        # (features asked, features that would not answer) - filled in only for a
        # sketch, and read by the delete-failure sentence below. Initialised so
        # that sentence can never depend on a branch having run.
        sketch_scan = (0, 0)
        bodies = part.Bodies
        for b in range(1, bodies.Count + 1):
            body = bodies.Item(b)
            shapes = body.Shapes
            for i in range(1, shapes.Count + 1):
                shape = shapes.Item(i)
                if str(shape.Name) == target:
                    feature = shape
                    break
            if feature is not None:
                break
            # Sketches live in body.Sketches, not in body.Shapes: the tool used
            # to answer "No feature named '草图.3'" for a sketch sitting right
            # there in the tree (reported 2026-10-23), so a wrong profile could
            # never be removed - only worked around by rebuilding the part.
            sketches = body.Sketches
            for i in range(1, sketches.Count + 1):
                sketch = sketches.Item(i)
                if str(sketch.Name) == target:
                    feature, kind = sketch, "sketch"
                    break
            if feature is not None:
                break
            # A BODY ALSO HOLDS GSD ELEMENTS AND SKETCHES OF ITS OWN, in
            # body.HybridShapes / body.HybridSketches - and this search never
            # entered them. So the frame scaffolding (<sketch>_FRAME and .O/.U/.V)
            # could be LISTED by catia_list_features, COUNTED by catia_list_bodies
            # and reported as still present by a plan's rollback, while deleting
            # it by name answered "No feature, sketch, GSD element or body named
            # ..." (reproduced on B30 2026-11-23; 2026-11-23 report P2-N2:
            # data.rollback.left listed the four names while data.rollback.reply
            # said they did not exist). The 0.3.146 frame cleanup only worked
            # because it deletes through its own selection instead of this lookup.
            feature, kind = self._find_in_body_hybrids(body, target)
            if feature is not None:
                break
        if feature is None:
            # GSD elements are not in a body's Shapes: they live in HybridBodies,
            # which this search never entered, so every failed loft / bridging /
            # extracted curve answered "No feature or sketch named ..." and stayed
            # in the tree - visible, and therefore measured by the STL envelope
            # (reported 2026-10-29, §4). Sets nest, so the walk recurses.
            feature, kind, same_named = self._find_in_geometrical_sets(part, target)
            if len(same_named) > 1:
                # Deleting "one of them" is not a delete the caller can reason
                # about: which one CATIA picks is not stated anywhere, and the
                # survivor keeps the name, so the next call by name still lands
                # on an element the caller believes is gone (measured on B30
                # 2026-11-03: two elements named C_P, one delete, one C_P left).
                raise ArgumentRejected(
                    f"{len(same_named)} elements in this part are named '{target}' "
                    f"({', '.join(kind for _obj, kind in same_named)}), so deleting "
                    f"'by name' would remove an arbitrary one of them and leave the "
                    f"rest under the same name - every later call by name would "
                    f"still find an element you believe was deleted. CATIA allows "
                    f"duplicate names and setting Name does not prevent them. "
                    f"THERE IS A ROUTE: catia_delete_feature with "
                    f"names=['{target}'] deletes EVERY element carrying that name "
                    f"and says how many it took, so use that to clear the "
                    f"duplicates, then build again with a name that is free."
                )
        if feature is None:
            # A BODY IS NOT INSIDE A BODY, so this search cannot see it - and the
            # reply used to say only "No feature ... named X" for an empty body
            # sitting right there in the tree. The 2026-11-16 report was blocked
            # by exactly that: a body left behind by a failed loft could be seen
            # with catia_list_bodies and not removed, and the answer read as if
            # the name did not exist. The tool for it has existed all along
            # (catia_delete_body); what was missing was the pointer to it.
            body = None
            try:
                for position in range(1, int(bodies.Count) + 1):
                    candidate = bodies.Item(position)
                    if str(candidate.Name) == target:
                        body = candidate
                        break
            except Exception:  # noqa: BLE001 - no readable body list, no claim
                body = None
            if body is not None:
                try:
                    held = int(body.Shapes.Count)
                except Exception:  # noqa: BLE001 - unknown, so do not claim a count
                    held = -1
                raise ArgumentRejected(
                    f"'{target}' is a solid BODY, not a feature - bodies are not "
                    "inside a body, so this tool's search cannot reach it, and that "
                    "is why every earlier call answered 'No feature named'. "
                    + (f"It holds {held} feature(s). " if held > 0 else
                       "It is empty. " if held == 0 else "")
                    + "Use catia_delete_body with the same name"
                    + ("" if held == 0 else " and force=true if those features are "
                                            "meant to go with it")
                    + ", or catia_set_active_body if you meant to build in it. "
                    "Nothing was deleted.",
                    code="BODY_NOT_FEATURE", stage="execute", modified=False,
                    data={"body": target, "features_held": None if held < 0 else held},
                    next_actions=[f"catia_delete_body(name='{target}'"
                                  + (")" if held <= 0 else ", force=true)")])
            raise ArgumentRejected(
                f"No feature, sketch, GSD element or body named '{target}' in the "
                "active part - searched every body's feature list, its sketches, "
                "every geometrical set (nested ones included), and the body list. "
                "Use catia_list_features to see feature names; 'sketches' and "
                "'geometrical_sets' list the rest."
            )
        # Deleting a solid feature takes its support sketch with it (CATIA
        # cascades), and the old reply said nothing about it - the reporter lost
        # 草图.3 with 凹槽.1 and only found out on the next pocket call.
        before = self._sketch_names()
        # THE MODAL DIALOG IS PREVENTED HERE, NOT EXPLAINED AFTERWARDS. Deleting
        # the sketch this session has open in the editor makes CATIA put up a
        # message box ("剪切数据时发生错误 / 无法删除正在编辑的草图") and the COM
        # call does not return until a human dismisses it - the session is frozen
        # for as long as nobody is at the keyboard (2026-11-23 report, P0-3: a
        # run_plan rollback hung there). This used to be diagnosed in the
        # `except` below, i.e. after the dialog. Asking first costs one attribute
        # read and the dialog never appears.
        closed_first = ""
        if kind == "sketch" and args.get("close_first"):
            # CLOSE AND DELETE IN ONE CALL (2026-12-11 report, Q8). The refusal
            # below is right - a delete on the sketch being edited puts up a
            # modal dialog - but "close it and call me again" is a round trip the
            # caller has to make mid-plan. close_first is that round trip done
            # here, and the reply says the editing session ended, because that is
            # the thing a caller cannot see from the outside.
            open_sketch = getattr(self.conn, "open_sketch", None)
            if open_sketch and str(open_sketch) == str(target):
                # `conn.open_sketch` is the NAME of the open sketch, not the
                # object (measured 2026-12-11: it is a str, and CloseEdition on
                # it raised 'str object has no attribute'). The object is found
                # by name in the body the delete is about to look in, which is
                # the same lookup _sketch_consumers uses.
                part_obj = self.conn.get_active_part()
                sketch_obj = None
                for index in range(1, int(part_obj.Bodies.Count) + 1):
                    body_candidate = part_obj.Bodies.Item(index)
                    try:
                        sketch_obj = body_candidate.Sketches.Item(str(target))
                        break
                    except Exception:              # noqa: BLE001 - not this body
                        continue
                if sketch_obj is None:
                    raise CodedError(
                        f"'{target}' is the sketch this session is editing (the "
                        "connection says so), but it could not be found in any "
                        "body to close it - its body may hold it under another "
                        "name after a rebuild. Nothing was deleted. Run "
                        "catia_close_sketch, then delete it by the name "
                        "catia_list_features prints.",
                        code="CLOSE_FIRST_NOT_FOUND", stage="execute",
                        modified=False)
                sketch_obj.CloseEdition()
                try:
                    part_obj.UpdateObject(sketch_obj)
                except Exception:                  # noqa: BLE001 - still closed
                    pass
                self.conn.open_sketch = None
                closed_first = (f" '{target}' was CLOSED first (it was the sketch "
                                "this session was editing, and CATIA will not "
                                "delete an open one) - anything drawn into it since "
                                "the last save is now closed into the model.")
        if kind == "sketch":
            open_sketch = getattr(self.conn, "open_sketch", None)
            if open_sketch and str(open_sketch) == str(target):
                raise CodedError(
                    f"SKETCH_IS_OPEN: '{target}' is the sketch this session is "
                    "editing, and CATIA will not delete a sketch while it is "
                    "open - it answers with a MODAL dialog that no automation can "
                    "dismiss, so the call would hang until someone clicks OK. "
                    "Nothing was deleted. Close it with catia_close_sketch and "
                    "send the same call again (measured on B30 2026-11-12: that is "
                    "all it takes). Do NOT close or re-open the document: that "
                    "loses the sketch and anything not saved.",
                    code="SKETCH_IS_OPEN", stage="execute", modified=False,
                    next_actions=[
                        "catia_close_sketch, then catia_delete_feature again with "
                        "the same name",
                    ],
                )
        # THE PLANE HAS TO BE READ NOW. After the delete there is nothing left to
        # ask, and the frame cleanup needs to know whether a surviving sketch was
        # standing on this datum or merely somewhere in the same body.
        self._deleted_sketch_datums.pop(target, None)
        if kind == "sketch":
            # A SKETCH A FEATURE CONSUMES IS NOT A SKETCH THIS TOOL MAY DELETE.
            # Measured both ways on B30 2026-11-18: CATIA sometimes refuses
            # (「方法 Delete 失败」, which the old reply read as a dead reference
            # and sent the reporter round an update-retry loop that could not
            # help), and sometimes accepts and leaves the consuming feature in
            # error (probe v0462: 凸台.1 then fails every later update). Both are
            # worse than not trying, and the Part Design features answer
            # ``.Sketch`` - 凸台.1 -> 'SK_A' - so this can be asked first.
            consumers, unasked = self._sketch_consumers(target)
            sketch_scan = (len(unasked) + len(consumers), len(unasked))
            still = [name for name in consumers
                     if not (also and name in also)]
            if still:
                raise ArgumentRejected(
                    f"SKETCH_CONSUMED_BY: '{target}' is the profile of "
                    f"{' and '.join(repr(name) for name in still)}. CATIA does "
                    "not let a consumed sketch go on its own - measured both "
                    "ways on B30 2026-11-18: it can refuse the delete outright, "
                    "and it can accept it and leave the feature in error so that "
                    "every later update stops there. Either way the sketch is "
                    f"not the thing to delete. Nothing was deleted. Delete "
                    f"{' or '.join(repr(name) for name in still)} instead - the "
                    "sketch goes with it - or pass both names in one call "
                    "('names'), which removes the feature and takes the sketch "
                    "with it.",
                    code="SKETCH_CONSUMED_BY", stage="execute", modified=False,
                    data={"sketch": target, "consumed_by": still,
                          "features_asked": len(unasked) + len(consumers)},
                    next_actions=[
                        f"catia_delete_feature(feature_name='{still[0]}')",
                    ],
                )
            self._deleted_sketch_datums[target] = self._sketch_axes(feature)
        # A FRAME PLANE THAT A LIVE SKETCH STANDS ON CANNOT GO. Measured on B30
        # 2026-11-23: deleting `<sketch>_FRAME` and its three points while the
        # sketch was still in the tree answered "THE FINAL UPDATE FAILED (方法
        # Update 失败)" - the sketch's support is the thing that just went, so the
        # part cannot rebuild. The name is the only handle CATIA gives for this
        # ownership (Sketch.Plane and Sketch.Support do not exist, 0.3.146), and
        # the convention is this server's own: a frame sketch's datum is
        # `<sketch>_FRAME`. Refusing here costs one name split and one sketch-list
        # read; the alternative is a part in error and a caller who has to work out
        # why.
        if self._frame_role(target) == "plane":
            owner = str(target).split("_FRAME", 1)[0]
            alive = self._sketch_names()
            if owner in alive and owner not in (also or set()):
                raise ArgumentRejected(
                    f"'{target}' is the datum '{owner}' stands on, and '{owner}' is "
                    "still in the tree - deleting its support leaves the part "
                    "unable to update (measured on B30 2026-11-23: the rebuild "
                    f"fails at '{owner}'). Delete the SKETCH instead: "
                    f"catia_delete_feature(feature_name='{owner}') takes the "
                    "profile and, with cleanup_frame_datum='auto', this scaffolding "
                    "with it. Nothing was deleted.",
                    code="FRAME_DATUM_IN_USE", stage="validate", modified=False,
                    data={"frame": target, "sketch": owner},
                    next_actions=[
                        f"catia_delete_feature(feature_name='{owner}', "
                        "cleanup_frame_datum='auto')",
                        "or pass both names in one call - names=['" + owner + "', '"
                        + str(target) + "'] - which deletes the sketch first",
                    ])

        sel = self.conn.hso

        def delete_by(handle: Any) -> None:
            sel.Clear()
            sel.Add(handle)
            sel.Delete()

        # TWO HANDLES, BECAUSE ONE IS NOT ALWAYS ACCEPTED (2026-12-11 report,
        # P2-2). The reporter's unconsumed sketch was refused by
        # `Selection.Add(<sketch object>)` / `Delete` while the sketch was NOT in
        # edit mode, and the same route failed again after an edit / close cycle.
        # A Reference is a different thing to hand the selection, so it is tried
        # before the call refuses - and if neither works, both COM errors go into
        # the reply verbatim, which is what the report asked for (it was given
        # 160 characters of the first line).
        try:
            try:
                delete_by(feature)
            except Exception as first:        # noqa: BLE001 - retried once below
                first_error = first
                try:
                    delete_by(part.CreateReferenceFromObject(feature))
                except Exception as second:   # noqa: BLE001 - reported below
                    raise second from first
        except Exception as error:  # noqa: BLE001 - the diagnostic is the point
            # THE ELEMENT WAS FOUND BUT CATIA WOULD NOT TAKE IT. Two different
            # things do this and the reply used to assert one of them:
            #
            #   * the sketch is OPEN in edit mode - CATIA refuses outright, and
            #     closing it makes the same delete work (measured 2026-11-12:
            #     DELETE_FAILED while editing 草图.1, "Deleted sketch '草图.1'"
            #     immediately after catia_close_sketch). This is the common one:
            #     the 2026-11-12 report hit it by drawing text and deleting the
            #     sketch without closing it, and was told it had a dead reference
            #     and should consider re-opening the document - advice that costs
            #     the caller their work.
            #   * a feature that failed its update leaves a dead reference the
            #     tree still lists and the selection cannot take (measured
            #     2026-11-12, three calls after a pad reported UNVERIFIED).
            #
            # Which one it is can be read when this session opened the sketch:
            # InWorkObject stays on the body while a sketch is in edit mode, so
            # the skim of the COM tree does not answer it - CATIAConnection
            # carries the name instead.
            self.conn.refresh_display()
            open_sketch = getattr(self.conn, "open_sketch", None)
            if open_sketch and str(open_sketch) == str(target):
                raise CodedError(
                    f"SKETCH_IS_OPEN: '{target}' is the sketch this session is "
                    "editing, and CATIA will not delete a sketch while it is "
                    f"open ({str(error).splitlines()[0][:120]}). Nothing was "
                    "deleted. Close it with catia_close_sketch and send the same "
                    "call again - measured on B30 2026-11-12, that is all it "
                    "takes. Do NOT close or re-open the document: that loses the "
                    "sketch and anything not saved.",
                    code="SKETCH_IS_OPEN", stage="execute", modified=False,
                    next_actions=[
                        "catia_close_sketch, then catia_delete_feature again with "
                        "the same name",
                    ],
                ) from error
            try:
                remaining = self._sketch_names()
            except Exception:                                 # noqa: BLE001
                remaining = []
            still_there = target in remaining
            # A CONSUMED SKETCH IS THE FIRST HYPOTHESIS WHEN THE ELEMENT IS A
            # SKETCH, because it is the one that needs a different NEXT action.
            # The 2026-11-18 report walked the old advice end to end - update
            # (succeeded), retry the same name (refused again), suspect the file
            # - while the answer was 凸台.1 all along. The features here were
            # asked before the delete (``_sketch_consumers``), so this sentence
            # can say how many of them answered and where the blind spot is.
            about_sketch = ""
            if kind == "sketch":
                seen, blind = sketch_scan
                about_sketch = (
                    "A SKETCH IS CONSUMED BY SOMETHING, USUALLY. This tool already "
                    f"asked the {seen} Part Design feature(s) in this part which "
                    "profile is theirs, and none named this one"
                    + (f" ({blind} of them do not answer .Sketch at all, so the "
                       "question is unanswered for those)" if blind else "")
                    + ". What that leaves is a consumer outside the body's "
                    "features: a GSD element (measured on B30 2026-11-18 - a "
                    "sketch fed to catia_gsd_extrude was deleted without a "
                    "refusal, and 拉伸.1 then failed every later update). ")
            both = ""
            try:
                first_text = str(first_error).splitlines()[0]
                both = (f" Two handles were tried and both were refused - "
                        f"Selection.Add(<sketch object>): {first_text[:220]} | "
                        f"Selection.Add(<reference>): "
                        f"{str(error).splitlines()[0][:220]}.")
            except Exception:                     # noqa: BLE001 - then just one
                both = ""
            raise CodedError(
                f"'{target}' is listed in the tree, but CATIA refused to delete "
                f"it ({str(error).splitlines()[0][:300]})." + both
                + " This call did NOT have "
                "that sketch open. "
                + about_sketch
                + "Otherwise the likeliest cause is what a failed update "
                "leaves behind: a dead reference, which the tree still lists and "
                "the selection cannot take. "
                + (f"It is still listed among the sketches after the attempt. "
                   if still_there else
                   "It is NOT listed among the sketches any more, so it may "
                   "already be gone - the delete failed on a stale handle. ")
                + "NEXT: catia_update_part names the element that fails on its "
                "own if there is one, and catia_list_features shows what is left. "
                "If a sketch of that name is open in CATIA's window, close it "
                "first - an open sketch cannot be deleted. Do not keep retrying "
                "the same name; re-open the document if the tree and the geometry "
                "disagree.",
                code="DELETE_FAILED", stage="execute", modified=False,
            ) from error
        finally:
            try:
                sel.Clear()
            except Exception:
                pass
        if defer_update:
            # The caller updates once, for the whole list. Saying anything about
            # the part's state here would be a verdict on a half-applied batch -
            # EXCEPT for one element. A frame PLANE is defined by the three points
            # that carry its name, and CATIA cannot rebuild the part while both are
            # gone in the same deferred batch: measured on B30 2026-11-23, deleting
            # the plane and then its points and updating ONCE answered "方法
            # Update 失败" on a part that had just been emptied. `_delete_frame_
            # scaffold` has updated between the two since 0.3.146 for this reason;
            # a batch that contains a plane now does the same and pays one extra
            # update.
            if self._frame_role(target) == "plane":
                try:
                    part.Update()
                except Exception:  # noqa: BLE001 - the caller's own update reports
                    pass
            message = self._deleted_message(kind, target, before, args)
            return (message + closed_first) if closed_first else message
        try:
            part.Update()
        except Exception as e:
            self.conn.refresh_display()
            # NAME the casualties. "features that depended on it are now in
            # error" sent the 2026-11-10 reporter hunting by hand - the culprit
            # was a projection in a geometrical set, which the old probe (bodies
            # only) could not see. It costs one walk, and only on this path.
            culprits = _pkg_pd_pkg().failing_elements(part)
            self._note_part_error(str(e))
            lost = [n for n in before
                    if n not in self._sketch_names() and n != target]
            return (
                f"Feature '{target}' deleted, and the part update after it failed "
                f"({e}). This is a TERMINAL state: the delete happened, this call is "
                "finished. "
                + (describe(culprits) + " IN THIS STATE - which is what a feature "
                   "looks like when what it referenced is the thing that just went, "
                   "not proof that it is broken. "
                   if culprits else
                   "No single element fails on its own, so this is a relation "
                   "between features rather than one broken node. ")
                # The imperative that used to be here ("delete those too") erased
                # six healthy downstream features for a 2026-11-13 reporter. Say
                # what each route costs instead of which button to press.
                + "Two ways out, and only one is reversible: rebuild the feature "
                "that was removed (or edit the downstream feature that lost its "
                "support), or delete the named elements - DESTRUCTIVE, and it "
                "removes model features. "
                + "The part is IN ERROR until this is cleared - catia_update_part "
                "says whether it is, and catia_list_bodies marks its numbers "
                "stale instead of reporting them as current."
                + (f" Sketches removed with it: {', '.join(lost)}." if lost else "")
            )
        self._note_part_error(None)
        self.conn.refresh_display()
        message = self._deleted_message(kind, target, before, args)
        if kind == "sketch":
            message += self._cleanup_after_sketch(
                target, args.get("cleanup_frame_datum", "auto"),
                datum=self._deleted_sketch_datums.pop(target, None))
        if closed_first:
            # Said LAST and in full: a caller that had more to draw has to learn
            # that the editing session ended, and that is not a footnote.
            message += closed_first
        return message

    def _cleanup_after_sketch(self, sketch_name: str, mode: Any,
                              update: bool = True, quiet: bool = False,
                              datum: Any = None) -> str:
        """Whether this sketch's frame scaffolding may go, and why.

        ``"auto"`` (the default) cleans up unless another sketch in the part
        stands on the SAME DATUM - the same absolute axis system, origin and
        directions both. That is the criterion since 0.3.149. Two earlier ones
        are recorded here because each was measured to be wrong:

        * "are there other sketches at all" was not about the datum, and the
          2026-11-18 report said so from its own project - 20+ frame sketches in
          one part, every one of them with its own ``_FRAME``, so ``auto`` never
          fired in exactly the parts that needed it;
        * "is another sketch on the same PLANE" (0.3.148) was a proxy that
          over-refused, and the same reporter measured it: two frame sketches on
          z = 0 with datum points 50 mm apart are two datums, and deleting the
          first one's frame left the part updating normally. A plane is an
          infinite set; a datum is one axis system.

        Comparing axis systems is safe in the direction that matters because the
        thing that breaks is measured: probe v0457 on B30 2026-11-18 built a
        second sketch ON ``A_FRAME`` by name, deleted the datum, and CATIA let it
        go - the survivor then reads 「需要修改绝对轴定义以解决这些问题」 and
        ``part.Update`` fails. Probe v0463 the same day measured that the two
        orientations report differently: a sketch built on the frame reports the
        identical ``(origin, H, V)`` triple (gap 0.000000 mm), while a sketch on
        a coplanar DIFFERENT datum reports the same H and V but an origin 50 mm
        away. ``Sketch.GetAbsoluteAxisData`` - through the CATScript route in
        ``sketch_frames.read_absolute_axes`` - is the only way this build answers
        where a sketch sits; ``Sketch.Reference`` / ``.Support`` / ``.Plane`` look
        like members to ``getattr`` and are not (they answer a placeholder whose
        ``.Name`` raises, probe v0462).

        ``datum`` is the deleted sketch's own ``(origin, H, V)``, captured BEFORE
        the delete - there is nothing to read afterwards. ``None`` means unknown,
        and unknown refuses rather than guesses.

        ``true`` forces the cleanup and says the risk out loud; ``false`` does
        nothing at all.
        """
        forced = mode is True
        if isinstance(mode, str):
            forced = mode.strip().lower() in ("true", "force", "yes")
            if mode.strip().lower() in ("false", "no", "keep", ""):
                return ""
        elif mode is False:
            return ""
        elsewhere: list[tuple[str, float | None]] = []
        if not forced:
            if not self._has_frame_scaffold(sketch_name):
                return ""
            try:
                others = [name for name in self._sketch_names()
                          if name != sketch_name]
            except Exception:  # noqa: BLE001 - unknown, so do not delete
                others = ["(the sketch list could not be read)"]
            if others:
                same, elsewhere, why = self._sketches_on_datum(others, datum)
                if same is None:
                    if quiet:
                        return ""
                    return (f" Its frame scaffolding was NOT removed: whether "
                            f"'{sketch_name}_FRAME' is still a support could not "
                            f"be decided ({why}). Deleting a datum under a live "
                            "sketch leaves that sketch unsupported and the update "
                            "failing (measured on B30 2026-11-18), so nothing was "
                            "deleted. Pass cleanup_frame_datum=true if you know "
                            "it is orphaned.")
                if same:
                    if quiet:
                        return ""
                    return (f" Its frame scaffolding was left alone: "
                            f"{len(same)} other sketch(es) share this datum - "
                            f"their absolute axis system is the same as this "
                            f"one's, origin and directions both "
                            f"({_describe_axes(datum)}): {', '.join(same[:4])}"
                            f"{', ...' if len(same) > 4 else ''}. A sketch built "
                            f"on '{sketch_name}_FRAME' reports exactly this "
                            "triple (measured on B30 2026-11-18), and deleting "
                            "the datum under it leaves it unsupported and the "
                            "update failing (需要修改绝对轴定义以解决这些问题). "
                            "Pass cleanup_frame_datum=true if you know that "
                            "datum is orphaned.")
        note = "" if not forced else (
            " Forced cleanup: a frame datum can be a shared support, so if a "
            "sketch built on it now fails, that is why.")
        return (self._delete_frame_scaffold(sketch_name, update=update,
                                            quiet=quiet)
                + note
                + self._coplanar_note(elsewhere))

    @staticmethod
    def _coplanar_note(elsewhere: list[tuple[str, float | None]]) -> str:
        """Why sketches on the same plane did not stop the cleanup.

        The 0.3.148 criterion refused on these, so saying which ones were
        considered and why they were let go is the difference between a decision
        and an omission - and the numbers are the evidence (2026-11-18 report,
        P2: two datums 50 mm apart on z = 0).
        """
        if not elsewhere:
            return ""
        gaps = [gap for _name, gap in elsewhere if gap is not None]
        worst = (f", {min(gaps):.4f} mm apart at the closest" if gaps else "")
        names = ", ".join(name for name, _gap in elsewhere[:4])
        return (f" {len(elsewhere)} other sketch(es) lie on the same plane but on "
                f"a different datum, so they do not stand on it ({names}"
                f"{', ...' if len(elsewhere) > 4 else ''}{worst}): a datum is an "
                "axis system, not a plane.")

    def _profile_map(self) -> tuple[dict[str, list[str]], list[str]]:
        """``{sketch name: [features whose profile it is]}``, and what would not
        answer.

        THE ONE BACK-REFERENCE B30 HAS. Measured on B30 2026-11-18 (probe v0463):
        ``凸台.1.Sketch.Name`` answers 'SK_P' and ``凹槽.1.Sketch.Name`` answers
        'SK_Q', while every non-sketch-based feature answers a placeholder whose
        ``.Name`` raises - so ``getattr`` alone would be a lie and every candidate
        has to be dismantled before it counts. Those placeholders are returned as
        "could not be asked" instead of being silently skipped: a caller that is
        told "no feature names it" deserves to know how many were asked.

        What this CANNOT see: a GSD element that consumed the sketch
        (``catia_gsd_extrude`` with profile='SK_G' built 拉伸.1, and the sketch
        was in that set, not in any body's feature list). That case is why the
        delete-failure reply still lists "consumed somewhere it cannot read"
        before it mentions a dead reference. It is also why this returns a map
        rather than a single answer - one walk serves a whole batch.
        """
        profiles: dict[str, list[str]] = {}
        unasked: list[str] = []
        try:
            bodies = self.conn.get_active_part().Bodies
            for index in range(1, int(bodies.Count) + 1):
                shapes = bodies.Item(index).Shapes
                for position in range(1, int(shapes.Count) + 1):
                    shape = shapes.Item(position)
                    name = str(getattr(shape, "Name", "") or "?")
                    try:
                        profile = str(shape.Sketch.Name)
                    except Exception:  # noqa: BLE001 - not a sketch-based shape
                        unasked.append(name)
                        continue
                    profiles.setdefault(profile, []).append(name)
        except Exception:  # noqa: BLE001 - unknown, and unknown must not refuse
            return profiles, unasked
        return profiles, unasked

    def _sketch_consumers(self, sketch_name: str
                          ) -> tuple[list[str], list[str]]:
        """Features naming ``sketch_name`` as their profile, and the rest."""
        profiles, unasked = self._profile_map()
        return list(profiles.get(sketch_name, ())), unasked

    def _batch_order(self, names: list[str]) -> list[str]:
        """The batch's names, every consumer before the sketch it consumes.

        ORDER MATTERS INSIDE ONE CALL. A caller who writes ``names=["SK_Q",
        "凸台.2"]`` wants both gone, and doing it in that order would delete the
        profile out from under a live pad - which CATIA either refuses or accepts
        and breaks the part with (measured both ways on B30 2026-11-18). So the
        pad goes first, whatever order the list arrived in, and the sketch is
        already gone when its turn comes; ``_delete_feature`` counts that as
        removed-with rather than as a failure.
        """
        profiles, _unasked = self._profile_map()
        ordered: list[str] = []
        remaining = list(names)
        while remaining:
            ready = [name for name in remaining
                     if not (set(profiles.get(name, ())) & set(remaining)
                             - {name})
                     # A FRAME PLANE BEFORE ITS OWN POINTS. `<sketch>_FRAME` is
                     # built from `_FRAME.O/.U/.V`; deleting the points first
                     # leaves the plane defining nothing, and the update at the
                     # end of the batch FAILS (measured on B30 2026-11-23: 4
                     # elements deleted in the order a tree listing gives them -
                     # .O, .U, .V, then the plane - and "THE FINAL UPDATE FAILED"
                     # on a part that had just been emptied). The plane goes
                     # first, which is the order `_delete_frame_scaffold` has
                     # documented since 0.3.146.
                     # -{name}, because the PLANE's own name has no dot:
                     # "T5_FRAME".rsplit(".", 1)[0] is "T5_FRAME", i.e. itself,
                     # and that read as "blocked by itself" - the first version
                     # fell through to the caller's order and reproduced exactly
                     # the failure it was written to prevent.
                     and str(name).rsplit(".", 1)[0] not in (set(remaining)
                                                            - {name})
                     # ... and the plane goes LAST of all when the sketch it
                     # supports is in the same batch: the sketch has to be gone
                     # first, or the rebuild has no support to build against.
                     and not (self._frame_role(name) == "plane"
                              and str(name).split("_FRAME", 1)[0]
                              in (set(remaining) - {name}))]
            if not ready:
                # A cycle cannot happen with a profile relation, but a name that
                # consumes itself would make this loop run forever - say nothing
                # and keep the caller's order instead.
                ordered.extend(remaining)
                break
            ordered.extend(ready)
            remaining = [name for name in remaining if name not in ready]
        return ordered

    def _capture_sketch_datums(self, part: Any, names: list[str]) -> None:
        """Record where each named sketch's own axes are, before anything goes.

        A sketch deleted BY ITS FEATURE never reaches ``_delete_one``, so its
        axes were never captured, and ``cleanup_frame_datum='auto'`` then has to
        refuse the frame scaffolding it left behind - "unknown must not delete",
        which is the right rule applied to a question this call could have
        answered a second earlier (2026-11-23 report, P0-3). One read here and
        the rollback takes the ``_FRAME`` with the sketch.

        Only sketches that HAVE a frame scaffold are read, because the read is a
        CATScript evaluation per sketch and there is nothing to decide about a
        sketch that leaves no scaffolding. Everything is best-effort: a read that
        fails leaves the datum unknown, which is the state this call found it in.
        """
        wanted = {str(name) for name in names}
        candidates: list[tuple[str, Any]] = []
        try:
            bodies = part.Bodies
            for index in range(1, int(bodies.Count) + 1):
                sketches = bodies.Item(index).Sketches
                for position in range(1, int(sketches.Count) + 1):
                    sketch = sketches.Item(position)
                    name = str(getattr(sketch, "Name", "") or "")
                    if (name in wanted and name not in self._deleted_sketch_datums
                            and self._has_frame_scaffold(name)):
                        candidates.append((name, sketch))
        except Exception:  # noqa: BLE001 - no list, no capture
            return
        if not candidates:
            return
        try:
            axes = sketch_frames.read_absolute_axes(
                self.conn.app, [sketch for _name, sketch in candidates])
        except Exception:  # noqa: BLE001 - unknown stays unknown
            return
        if not axes or len(axes) != len(candidates):
            return
        for (name, _sketch), one in zip(candidates, axes):
            if one:
                self._deleted_sketch_datums[name] = one

    def _sketch_axes(self, sketch: Any) -> Any:
        """``(origin, H, V)`` of a sketch's own axes, or None.

        ``Sketch.GetAbsoluteAxisData`` is the only handle on this build, and it
        needs a by-ref out array - so it goes through the CATScript route in
        ``sketch_frames.read_absolute_axes``. Measured on B30 2026-11-18: a
        sketch on a frame plane at (0, 0, 1000) answers
        ``[0, 0, 1000, 1, 0, 0, 0, 1, 0]``; the plain attribute/method call
        answers 「方法 GetAbsoluteAxisData 失败」.
        """
        try:
            axes = sketch_frames.read_absolute_axes(self.conn.app, [sketch])
        except Exception:  # noqa: BLE001 - unknown, and unknown must not delete
            return None
        if not axes:
            return None
        return axes[0]

    def _has_frame_scaffold(self, sketch_name: str) -> bool:
        """Whether ``<sketch>_FRAME`` (or a numbered variant) is in the tree."""
        base = f"{sketch_name}_FRAME"
        try:
            bodies = self.conn.get_active_part().Bodies
            for index in range(1, int(bodies.Count) + 1):
                try:
                    shapes = bodies.Item(index).HybridShapes
                except Exception:  # noqa: BLE001 - a body without hybrid shapes
                    continue
                for position in range(1, int(shapes.Count) + 1):
                    name = str(getattr(shapes.Item(position), "Name", "") or "")
                    if name == base or name.startswith(base + "."):
                        return True
        except Exception:  # noqa: BLE001 - unknown, so do not claim there is none
            return True
        return False

    def _sketches_on_datum(self, names: list[str], datum: Any
                           ) -> tuple[list[str] | None,
                                      list[tuple[str, float | None]], str]:
        """Which of ``names`` stand on ``datum``, which merely share its plane.

        Returns ``(same_datum, coplanar_different_datum, why)``. The first is
        ``None`` when the question could not be answered - an axis system that
        will not read - and every caller treats that as "do not delete", never as
        "none of them". The second is only used to explain a decision that was
        taken; it never stops a delete on its own (0.3.148 did stop on it, and
        the 2026-11-18 report measured that as a false refusal).
        """
        if datum is None:
            return (None, [], "this sketch's own axes could not be read before "
                              "it was deleted")
        sketches = []
        by_name: dict[str, Any] = {}
        try:
            bodies = self.conn.get_active_part().Bodies
            for index in range(1, int(bodies.Count) + 1):
                held = bodies.Item(index).Sketches
                for position in range(1, int(held.Count) + 1):
                    sketch = held.Item(position)
                    by_name[str(sketch.Name)] = sketch
        except Exception as error:  # noqa: BLE001 - reported, not raised
            return (None, [], "the sketches could not be listed "
                              f"({str(error).splitlines()[0][:80]})")
        for name in names:
            if name in by_name:
                sketches.append(by_name[name])
        if not sketches:
            return [], [], ""
        try:
            axes = sketch_frames.read_absolute_axes(self.conn.app, sketches)
        except Exception as error:  # noqa: BLE001 - reported, not raised
            return (None, [], "CATIA would not report where the remaining "
                              f"sketches sit ({str(error).splitlines()[0][:80]})")
        if axes is None:
            return (None, [], "CATIA would not report where the remaining "
                              "sketches sit (Sketch.GetAbsoluteAxisData through "
                              "the CATScript route)")
        same: list[str] = []
        elsewhere: list[tuple[str, float | None]] = []
        for sketch, system in zip(sketches, axes):
            verdict = sketch_frames.same_datum(datum, system)
            if verdict is None:
                return None, [], f"where '{sketch.Name}' sits could not be read"
            if verdict:
                same.append(str(sketch.Name))
                continue
            # Same plane, different axis system - worth saying only because the
            # previous criterion refused on it.
            try:
                signature = sketch_frames.plane_signature(system)
                mine = sketch_frames.plane_signature(datum)
                coplanar = (signature is not None and mine is not None
                            and sketch_frames.same_plane(mine, signature) is True)
            except Exception:  # noqa: BLE001 - a degenerate axis system
                coplanar = False
            if coplanar:
                elsewhere.append((str(sketch.Name),
                                  sketch_frames.origin_gap(datum, system)))
        return same, elsewhere, ""

    def _delete_frame_scaffold(self, sketch_name: str,
                               update: bool = True, quiet: bool = False) -> str:
        """Remove the datum plane and the 3 points a frame sketch left behind.

        NAMED, NOT GUESSED. Since 0.3.146 ``catia_create_sketch`` names them
        ``<sketch>_FRAME`` and ``<sketch>_FRAME.O`` / ``.U`` / ``.V``, so this
        can find them by name alone. It has to: on B30 2026-11-18 (probe v0454)
        the ownership cannot be asked of CATIA at all - ``Sketch.Plane`` and
        ``Sketch.Support`` do not exist ('Add.Plane'), ``AbsoluteAxis`` answers
        no GetAxisData / Origin, and the plane built by ``AddNewPlane3Points``
        has no FirstPoint / SecondPoint / ThirdPoint ('Item.FirstPoint'). The
        three points are anonymous 点.N.

        A sketch made before 0.3.146 therefore carries ``Datum_frame.N`` and
        three 点.N that cannot be tied to it. That case is REPORTED, with the
        candidates listed - deleting the nearest-looking plane would take
        another sketch's support with it.

        Order matters and was measured: the plane goes first, then the points.
        With the plane still there, the points are its definition and the update
        after deleting them fails.
        """
        part = self.conn.get_active_part()
        base = f"{sketch_name}_FRAME"
        planes: list[tuple[str, Any]] = []
        points: list[tuple[str, Any]] = []
        ignored: list[str] = []
        try:
            bodies = part.Bodies
            for index in range(1, int(bodies.Count) + 1):
                holder = bodies.Item(index)
                try:
                    shapes = holder.HybridShapes
                except Exception:  # noqa: BLE001 - a body without hybrid shapes
                    continue
                for position in range(1, int(shapes.Count) + 1):
                    node = shapes.Item(position)
                    name = str(getattr(node, "Name", ""))
                    if not name.startswith(base):
                        continue
                    # '<sketch>_FRAME', '<sketch>_FRAME.2' for a retried frame,
                    # and '<sketch>_FRAME[.2].O|U|V' for the points. Anything
                    # else that merely starts with the base is NOT touched: a
                    # name this call does not understand is not a licence to
                    # delete it.
                    rest = name[len(base):]
                    segments = [part for part in rest.split(".") if part]
                    numbers = all(part.isdigit() for part in segments[:-1])
                    if segments and segments[-1] in ("O", "U", "V") and numbers:
                        points.append((name, node))
                    elif not segments or (len(segments) == 1
                                          and segments[0].isdigit()):
                        planes.append((name, node))
                    else:
                        ignored.append(name)
        except Exception as error:  # noqa: BLE001 - reported, not raised
            return (f" Its frame scaffolding was NOT removed: the tree could not "
                    f"be walked ({str(error).splitlines()[0][:100]}).")
        if not planes and not points:
            if quiet:
                # A batch over skins that are mostly 'xy' sketches: saying "no
                # scaffolding found" once per name would bury the ones that did.
                return ""
            candidates: list[str] = []
            try:
                bodies = part.Bodies
                for index in range(1, int(bodies.Count) + 1):
                    shapes = bodies.Item(index).HybridShapes
                    for position in range(1, int(shapes.Count) + 1):
                        name = str(getattr(shapes.Item(position), "Name", ""))
                        if "FRAME" in name.upper() or name.startswith("Datum_frame"):
                            candidates.append(name)
            except Exception:  # noqa: BLE001 - the list is a courtesy
                candidates = []
            return (" Its frame scaffolding could not be identified: nothing named "
                    f"'{base}*' is in the tree. A frame sketch made before 0.3.146 "
                    "left 'Datum_frame.N' and three unnamed 点.N instead, and no "
                    "call can say which of them belongs to this sketch - deleting "
                    "the nearest-looking one would take another sketch's support "
                    "with it. "
                    + (f"Scaffolding-like names still in the tree: "
                       f"{', '.join(candidates[:8])}. " if candidates else "")
                    + "catia_list_features lists them; delete the ones you know "
                      "are orphaned with catia_delete_feature(names=[...]).")
        selection = self.conn.hso
        removed: list[str] = []
        failed: list[str] = []
        for name, node in planes:
            try:
                selection.Clear()
                selection.Add(node)
                selection.Delete()
                removed.append(name)
            except Exception:  # noqa: BLE001 - reported per element
                failed.append(name)
        if points:
            try:
                selection.Clear()
                for _name, node in points:
                    selection.Add(node)
                selection.Delete()
                removed.extend(name for name, _node in points)
            except Exception:  # noqa: BLE001 - fall back to one at a time
                for name, node in points:
                    try:
                        selection.Clear()
                        selection.Add(node)
                        selection.Delete()
                        removed.append(name)
                    except Exception:  # noqa: BLE001 - reported per element
                        failed.append(name)
        try:
            selection.Clear()
        except Exception:  # noqa: BLE001
            pass
        note = ""
        if update:
            try:
                part.Update()
            except Exception as error:  # noqa: BLE001 - reported, not raised
                note = (f" The part update after removing them failed "
                        f"({str(error).splitlines()[0][:120]}).")
        text = (f" Also removed the frame scaffolding it left behind: "
                f"{len(removed)} element(s) ({', '.join(removed[:6])}"
                f"{', ...' if len(removed) > 6 else ''}).")
        if failed:
            text += (f" {len(failed)} could NOT be removed and are still in the "
                     f"tree: {', '.join(failed[:6])}.")
        if ignored:
            text += (f" Left alone because they are neither this frame's datum nor "
                     f"its points: {', '.join(ignored[:6])}.")
        return text + note

    def _deleted_message(self, kind: str, target: str, before: list[str],
                         args: dict[str, Any]) -> str:
        """What one successful delete did, shared by both call shapes.

        Split out so a batch (which must not describe the part's state until its
        single final update) and a single delete report the same facts the same
        way: which sketch went with it, and which construction elements it left.
        """
        # A sketch deleted on purpose is not a casualty of the delete.
        lost = [n for n in before
                if n not in self._sketch_names() and n != target]
        message = f"Deleted {kind} '{target}'."
        if lost:
            message += (f" CATIA also removed {len(lost)} sketch(es) that belonged "
                        f"to it: {', '.join(lost)}. Re-create the profile before "
                        "cutting with it again.")
        # Construction elements this feature created - the datum points behind a
        # coordinate spline, above all. CATIA does NOT delete them with it: six
        # points stayed in the geometrical set after their spline was deleted
        # (measured on B30 2026-11-03, and a real session grew from 666 to 801
        # elements that way). Only what THIS session created can be named, which
        # is why the reply says so rather than claiming the tree is clean.
        owned = []
        try:
            owned = self.conn.owned_by(target)
        except Exception:  # noqa: BLE001 - bookkeeping only
            owned = []
        if owned and not args.get("cascade"):
            message += (f" It created {len(owned)} construction element(s) - "
                        f"{', '.join(owned[:6])}{', ...' if len(owned) > 6 else ''} - "
                        "which are still in the tree; pass cascade=true to remove "
                        "them too.")
        elif owned:
            removed, kept = self._delete_owned(owned)
            message += (f" Also removed {len(removed)} construction element(s) it "
                        "had created")
            if kept:
                message += (f"; {len(kept)} could not be removed: "
                            f"{', '.join(kept[:6])}{', ...' if len(kept) > 6 else ''}")
            message += "."
            try:
                self.conn.forget_owned(target)
            except Exception:  # noqa: BLE001 - bookkeeping only
                pass
        return message

    def _final_update_note(self, removed: list[str]) -> str:
        """Update the part ONCE after a batch, and judge only the FINAL state.

        The 2026-11-13 report (P0-1) is why this exists and why the wording is
        what it is. A batch of two paired one-sided pockets, updated after each
        name, answered:

            Feature '凹槽.1' deleted, but the part update failed afterwards ...
            8 elements fail on their own: '凹槽.2', '凹槽.3', '移除.1', ...
            - every later update stops there; delete those too

        and the model was healthy the whole time: 凹槽.2 still referenced the
        feature that had just gone, so the update BETWEEN the two deletes could
        not succeed. A caller who took that instruction deleted six healthy
        downstream features - an unrecoverable loss that was only survived
        because the reporter had copied the file first.

        So: one update, and if it fails, the reply says this is the terminal
        state, names what fails IN THAT STATE, and puts the destructive route
        last with the loss spelled out. It never says "delete those too".
        """
        part = self.conn.get_active_part()
        names = ", ".join(f"'{name}'" for name in removed[:6])
        if len(removed) > 6:
            names += f" and {len(removed) - 6} more"
        try:
            part.Update()
        except Exception as error:
            self.conn.refresh_display()
            self._note_part_error(str(error))
            culprits = _pkg_pd_pkg().failing_elements(part)
            return (
                f" THE FINAL UPDATE FAILED ({str(error).splitlines()[0][:140]}). This "
                f"is a TERMINAL state, not an in-between step: {len(removed)} "
                f"element(s) were removed ({names}) and this call is finished. "
                + (describe(culprits) + " IN THIS STATE - which is what a feature "
                   "looks like when the element it referenced is the one that just "
                   "went, not proof that it is broken. "
                   if culprits else
                   "No single element fails on its own, so this is a relation "
                   "between features rather than one broken node. ")
                + "Two ways out, and only one of them is reversible: (1) put back "
                "what was removed - rebuild that feature, or edit the downstream "
                "feature that lost its support; (2) delete the named elements with "
                "catia_delete_feature, which is DESTRUCTIVE and removes model "
                "features, and is what erased six healthy features for the "
                "2026-11-13 reporter who followed an earlier version of this "
                "sentence. catia_update_part says whether the part is still in "
                "error; catia_list_bodies marks its numbers stale while it is.")
        self._note_part_error(None)
        self.conn.refresh_display()
        return (f" ONE update at the end: the part updates, {len(removed)} "
                f"element(s) removed ({names}).")

    @staticmethod
    def _frame_role(name: str) -> str | None:
        """``"plane"`` / ``"point"`` for frame scaffolding, else ``None``.

        ``<sketch>_FRAME`` (and a retried ``<sketch>_FRAME.2``) is the plane built
        through three points; ``<sketch>_FRAME.O|U|V`` are those points. The plane
        is DEFINED by them, so it has to go before them - that ordering is what
        ``_delete_frame_scaffold`` has documented since 0.3.146 and what the batch
        delete now follows (measured on B30 2026-11-23: one selection with all
        four left the part unable to update).
        """
        text = str(name or "")
        if "_FRAME" not in text:
            return None
        rest = text.split("_FRAME", 1)[1]
        segments = [piece for piece in rest.split(".") if piece]
        if segments and segments[-1] in ("O", "U", "V"):
            return "point"
        if not segments or (len(segments) == 1 and segments[0].isdigit()):
            return "plane"
        return None

    def _delete_owned(self, names: list[str]) -> tuple[list[str], list[str]]:
        """Delete the construction elements a feature created, in ONE selection.

        Measured on B30 2026-11-03: 91 orphan points took **49.9 s** the old way,
        because each name meant a full depth-first walk of the tree to find it and
        then three COM round trips to select and delete it - and the tree walk got
        slower as the list shrank past hundreds of items. The names are all known
        before the first delete, so the tree is walked once into a name -> object
        map and the objects go into a single selection. Elements that are already
        gone count as removed: that is the outcome that was asked for.

        Returns ``(removed, kept)``. An object that something else still uses
        cannot be deleted and is reported rather than silently skipped, so a
        batch that half-succeeds still tells the truth.
        """
        part = self.conn.get_active_part()
        sel = self.conn.hso
        wanted = [name for name in dict.fromkeys(names)]
        found = self._map_geometrical_sets(part, set(wanted))

        removed = [name for name in wanted if name not in found]
        kept: list[str] = []
        # A name can appear more than once (CATIA allows it), so this is a list
        # of OBJECTS, not of names: a delete that took one and left the twin
        # would keep answering to a name the caller thinks is gone.
        targets = [(name, obj) for name in wanted
                   for obj in found.get(name, [])]

        # A FRAME PLANE AND ITS OWN POINTS CANNOT GO IN ONE SELECTION. Measured on
        # B30 2026-11-23: four scaffolding elements deleted together answered
        # "THE FINAL UPDATE FAILED (方法 Update 失败)" on a part that had just been
        # emptied - the plane is defined by those points, so the rebuild in
        # between sees a plane whose definition is gone. `_delete_frame_scaffold`
        # has deleted them plane-first since 0.3.146 for exactly this reason; the
        # batch does the same now, and pays the extra update only when scaffolding
        # is in the list.
        planes = [pair for pair in targets if self._frame_role(pair[0]) == "plane"]
        points = [pair for pair in targets if self._frame_role(pair[0]) == "point"]
        plain = [pair for pair in targets if self._frame_role(pair[0]) is None]
        passes = [plain] if plain else []
        if planes:
            passes.append(planes + points)
        elif points:
            passes.append(points)
        for pass_index, batch in enumerate(passes):
            if pass_index:
                # The update BETWEEN the plane and its points is the whole point
                # of splitting them; a failure here is reported by the caller's
                # own final update, which runs after this.
                try:
                    part.Update()
                except Exception:  # noqa: BLE001 - the caller reports the state
                    pass
            if not batch:
                continue
            try:
                sel.Clear()
                for _name, obj in batch:
                    sel.Add(obj)
                sel.Delete()
                removed.extend(name for name, _obj in batch)
            except Exception:  # noqa: BLE001 - fall back to one at a time
                try:
                    sel.Clear()
                except Exception:  # noqa: BLE001
                    pass
                for name, obj in batch:
                    try:
                        sel.Clear()
                        sel.Add(obj)
                        sel.Delete()
                        removed.append(name)
                    except Exception:  # noqa: BLE001 - reported, not fatal
                        kept.append(name)
            finally:
                try:
                    sel.Clear()
                except Exception:  # noqa: BLE001
                    pass
        try:
            part.Update()
        except Exception:  # noqa: BLE001 - the elements are gone either way
            pass
        self.conn.refresh_display()
        # Per OBJECT, not per name: two elements sharing a name are two removals.
        return removed, kept

    @staticmethod
    def _map_geometrical_sets(part: Any, wanted: set[str]) -> dict[str, list]:
        """One depth-first walk: every wanted name that is in the tree.

        The plural twin of ``_find_in_geometrical_sets``, for callers that have a
        whole list of names: looking each one up separately re-walked the tree per
        name, which is what made deleting 91 points take 50 s.

        The value is a LIST because CATIA allows duplicates: two elements can
        share a name, and a delete that silently picked one of them left the
        caller with an element they believed gone (2026-11-03 - the state that
        made a rebuild look ineffective).
        """
        found: dict[str, list] = {}

        def walk(sets: Any, depth: int = 0) -> None:
            for index in range(1, sets.Count + 1):
                hybrid_body = sets.Item(index)
                name = str(hybrid_body.Name)
                if name in wanted:
                    found.setdefault(name, []).append(hybrid_body)
                for collection in ("HybridShapes", "HybridSketches"):
                    try:
                        items = getattr(hybrid_body, collection)
                    except Exception:  # noqa: BLE001 - not every set has both
                        continue
                    for item_index in range(1, items.Count + 1):
                        item = items.Item(item_index)
                        name = str(item.Name)
                        if name in wanted:
                            found.setdefault(name, []).append(item)
                try:
                    nested = hybrid_body.HybridBodies
                except Exception:  # noqa: BLE001 - a plain set has no children
                    continue
                if nested is not None and nested.Count and depth < 8:
                    walk(nested, depth + 1)

        walk(part.HybridBodies)
        return found

    @staticmethod
    def _find_in_body_hybrids(body: Any, target: str) -> tuple[Any, str]:
        """A GSD element or a sketch living in a BODY; ``(node, kind)``.

        Both containers exist on every body (``body.HybridShapes`` holds GSD
        elements and, on this build, the frame datum scaffolding that
        ``catia_create_sketch(plane={type:'frame'})`` leaves behind; a sketch drawn
        inside a body's own set lands in ``body.HybridSketches``). Measured on B30
        2026-11-23: a frame sketch left ``T5_Empty_FRAME.O/.U/.V`` and
        ``T5_Empty_FRAME`` in ``body.HybridShapes``, while ``part.HybridBodies``
        stayed EMPTY - which is why the geometrical-set search never saw them.

        Kind is "sketch" for HybridSketches so the open-sketch guard and the
        consumed-sketch guard still apply to it; everything else is a GSD element.
        """
        for collection, label in (("HybridShapes", "GSD element"),
                                  ("HybridSketches", "sketch")):
            try:
                items = getattr(body, collection)
                count = int(items.Count)
            except Exception:  # noqa: BLE001 - not every body answers both
                continue
            for position in range(1, count + 1):
                try:
                    node = items.Item(position)
                except Exception:  # noqa: BLE001 - one unreadable element
                    continue
                if str(getattr(node, "Name", "")) == target:
                    return node, label
        return None, ""

    @staticmethod
    def _find_in_geometrical_sets(part: Any, target: str
                                  ) -> tuple[Any, str, list]:
        """Find a GSD element, a sketch inside a set, or the set itself.

        Depth-first, because CATIA nests geometrical sets freely and a failed
        loft often ends up one level below the set that was created for it.
        Returns ``(found, kind, every_match)`` - the third element is why this
        is a list and not a single object: CATIA lets two elements carry the SAME
        name, and this server used to create them (setting ``Name`` on a new
        element does not check that the name is free). A tree with two
        ``P_04_06`` makes every later call by name ambiguous - ``FindObjectByName``
        returns one of them, a delete removes one of them - which is exactly the
        state that looks like "deleted and rebuilt, but the join still fails"
        (measured on B30 2026-11-03: two elements named C_P, delete removed one,
        the other stayed). ``(None, "", [])`` when the name is not there.
        """
        hits: list[tuple[Any, str]] = []

        def walk(sets: Any, depth: int = 0) -> None:
            for index in range(1, sets.Count + 1):
                hybrid_body = sets.Item(index)
                if str(hybrid_body.Name) == target:
                    hits.append((hybrid_body, "geometrical set"))
                for collection, label in (("HybridShapes", "GSD element"),
                                          ("HybridSketches", "sketch in a set")):
                    try:
                        items = getattr(hybrid_body, collection)
                    except Exception:  # noqa: BLE001 - not every set has both
                        continue
                    for item_index in range(1, items.Count + 1):
                        item = items.Item(item_index)
                        if str(item.Name) == target:
                            hits.append((item, label))
                try:
                    nested = hybrid_body.HybridBodies
                except Exception:  # noqa: BLE001 - a plain set has no children
                    continue
                if nested is not None and nested.Count and depth < 8:
                    walk(nested, depth + 1)

        walk(part.HybridBodies)
        if not hits:
            return None, "", []
        return hits[0][0], hits[0][1], hits

    def _sketch_names(self) -> list[str]:
        """Every sketch name in the active part, for before/after comparisons."""
        names: list[str] = []
        try:
            bodies = self.conn.get_active_part().Bodies
            for b in range(1, bodies.Count + 1):
                sketches = bodies.Item(b).Sketches
                for i in range(1, sketches.Count + 1):
                    names.append(str(sketches.Item(i).Name))
        except Exception:  # noqa: BLE001 - diagnostics only
            pass
        return names

    # `Shape.Type` is not usable on this API: the late-bound object either has no
    # Type attribute at all ("unknown") or exposes a raw CATIA id (a hole came
    # back as 0). The NLS name prefix is reliable, so canonicalise from there.
    _FEATURE_PREFIXES = (
        ("凸台", "pad"), ("Pad", "pad"),
        ("凹槽", "pocket"), ("Pocket", "pocket"),
        ("旋转体", "shaft"), ("Shaft", "shaft"),
        ("沟槽", "groove"), ("Groove", "groove"),
        ("孔", "hole"), ("Hole", "hole"),
        ("倒圆角", "fillet"), ("EdgeFillet", "fillet"), ("Fillet", "fillet"),
        ("倒角", "chamfer"), ("Chamfer", "chamfer"),
        ("拔模", "draft"), ("Draft", "draft"),
        ("抽壳", "shell"), ("Shell", "shell"),
        # CATIA's Chinese name for Shell is 盒体, which was missing from this
        # table: a shell built by catia_shell listed as type "unknown" while the
        # pad above it said "pad" (reported 2026-10-28, section 5.4).
        ("盒体", "shell"),
        ("加厚", "thickness"), ("Thickness", "thickness"),
        ("矩形阵列", "rect_pattern"), ("RectPattern", "rect_pattern"),
        ("圆周阵列", "circ_pattern"), ("CircPattern", "circ_pattern"),
        # The NLS prefix is a translation, and translations differ by release:
        # the 2026-12-13 report (P1-4) read 圆形阵列.1 / 圆形阵列.2 as
        # type="unknown", catia_type=null - this build words the feature 圆形
        # rather than 圆周, so the line above matched neither. The aliases are
        # separate entries rather than a stem match so each says what it covers.
        ("圆形阵列", "circ_pattern"), ("环形阵列", "circ_pattern"),
        ("镜像", "mirror"), ("Mirror", "mirror"),
        ("多截面实体", "loft"), ("MultiSection", "loft"),
        ("接合", "join"), ("分割", "split"), ("修剪", "trim"),
    )

    @classmethod
    def _feature_kind(cls, name: str) -> str:
        """Canonical feature type from the NLS name prefix ('凸台.3' -> 'pad')."""
        for prefix, kind in cls._FEATURE_PREFIXES:
            if name.startswith(prefix):
                return kind
        return "unknown"

    #: The kinds that REMOVE material. A mirror of the whole body unions the
    #: image with the original, so on a body whose last feature is one of these
    #: the union can put the removed material back - measured, 2026-11-18.
    _CUT_KINDS = ("pocket", "groove", "hole", "split", "shell", "thickness")

    #: Which members a feature's FULL interface carries, for the case the name
    #: prefix cannot answer: a feature the caller renamed. `body.Shapes.Item(i)`
    #: hands back a bare Item (21 members, no `Type`), so nothing about it is
    #: readable there - but `part.FindObjectByName` returns the real interface
    #: (78 members for a loft, measured on B30 2026-11-14), and a solid loft is
    #: the one that answers `AddSectionToLoft`.
    _RICH_SIGNATURES = (
        ("loft", ("AddSectionToLoft", "GetSectionFromLoft")),
    )

    def _feature_kind_resolved(self, part: Any, shape: Any) -> str:
        """The feature's kind, from its name if possible and from the object if not.

        The 2026-11-14 report (P2-4) renamed its solid loft to 'AirPods_Body' and
        got `"type": "unknown", "catia_type": null`, so anything branching on the
        feature type silently skipped it. The prefix table cannot help with a
        name the caller chose - the OBJECT can.
        """
        name = str(getattr(shape, "Name", ""))
        kind = self._feature_kind(name)
        if kind != "unknown":
            return kind
        # A boolean named by the caller has no NLS prefix to read: AddNewAdd
        # produces a feature whose only name is the one the caller gave it, so
        # 'AirPods1_Unified' came out "unknown" while the pad above it said "pad"
        # (2026-11-15 report C6). The session that built it knows.
        remembered = self._remembered_boolean(name)
        if remembered:
            return remembered
        return self._kind_from_members(part, name) or "unknown"

    def _remembered_boolean(self, name: str) -> str | None:
        """The boolean operation this session built under ``name``, if any."""
        book = getattr(self.conn, "boolean_features", None)
        if not isinstance(book, dict):
            return None
        try:
            return book.get((str(self.conn.active_document.Name), str(name)))
        except Exception:  # noqa: BLE001 - no document, no record
            return None

    def _remember_boolean(self, feature: Any, operation: str) -> None:
        """Record what this call built, under the name the caller asked for.

        Document-keyed, like the sketch outline record: the same name in another
        part is a different feature.
        """
        try:
            key = (str(self.conn.active_document.Name), str(feature.Name))
        except Exception:  # noqa: BLE001 - a record is a courtesy
            return
        book = getattr(self.conn, "boolean_features", None)
        if not isinstance(book, dict):
            book = {}
            self.conn.boolean_features = book
        book[key] = "boolean"

    def _kind_from_members(self, part: Any, name: str) -> str | None:
        try:
            richer = part.FindObjectByName(name)
        except Exception:  # noqa: BLE001 - no lookup is not "no type"
            return None
        if richer is None:
            return None
        try:
            info = richer._oleobj_.GetTypeInfo()
            members = {str(info.GetNames(info.GetFuncDesc(i).memid)[0])
                       for i in range(info.GetTypeAttr().cFuncs)}
        except Exception:  # noqa: BLE001
            return None
        for kind, signatures in self._RICH_SIGNATURES:
            if all(signature in members for signature in signatures):
                return kind
        return None

    @classmethod
    def _feature_type_name(cls, name: str) -> str | None:
        """The prefix this build actually used ('凸台', 'Pocket'), or None.

        Published as ``catia_type``. That field used to read ``shape.Type``,
        which answers None on this API (no attribute) or a raw id (a hole came
        back as 0) - so it was null on every feature of every part, forever. A
        field that can never hold a value is the same defect as a constant that
        always holds the same one ("a constant that carries no information is
        worse than no field", 0.3.35, and reported again 2026-10-28, §5.5). The
        prefix IS the host's own word for the feature, and it is what the `type`
        mapping read, so a caller can audit that mapping instead of trusting it.
        """
        for prefix, _kind in cls._FEATURE_PREFIXES:
            if name.startswith(prefix):
                return prefix
        return None

    def _target_part(self, document: str | None,
                     activate: bool) -> tuple[Any, str]:
        """The Part to act on: the active one, or the one the caller named.

        Reported 2026-11-22 (P1-17): every feature tool works on the ACTIVE
        document, so after opening an assembly the next call either lands on the
        product or has to be preceded by ``catia_activate_document``. The two
        tools that only needed to READ a tree, and the one that deletes by name,
        now take the document instead - which also removes a silent-wrong-target
        failure mode, not just a round trip.

        ``activate=False`` is for readers: ``part_of(doc)`` gives the part and
        nothing the caller sees moves. ``activate=True`` switches first and
        CHECKS that it switched, because a part held by an open product accepts
        ``Activate()`` and stays in the background (measured 0.3.74) - a write
        tool that silently wrote to the previous document would be worse than
        refusing.

        The body is NOT chosen here: the callers differ (the active body may be a
        side body the caller set up; a named document gets its MainBody).
        """
        if not document:
            return self.conn.get_active_part(), ""
        doc, matches = self.conn.resolve_document(str(document))
        if doc is None:
            rows = self.conn.describe_matches(matches)
            detail = (" It matches " + str(len(rows)) + " open documents: "
                      + self.conn.format_matches(rows)
                      + " Pass the full path of the one you mean." if rows else
                      " catia_list_documents lists what is open.")
            raise CodedError(
                f"No open document matches '{document}', so nothing was measured "
                "or changed." + detail,
                code="DOCUMENT_NOT_FOUND", stage="validate", modified=False,
                next_actions=[
                    "Pass a name from catia_list_documents (with its extension), "
                    "or the full path when two documents share a name",
                ])
        try:
            part = self.conn.part_of(doc)
        except Exception as exc:  # noqa: BLE001 - a Product, most likely
            raise CodedError(
                f"'{doc.Name}' is not a Part document, so this tool has nothing to "
                f"act on ({str(exc).splitlines()[0][:90]}). Nothing was changed.",
                code="NOT_A_PART_DOCUMENT", stage="validate", modified=False,
                next_actions=[
                    "Point this tool at a .CATPart - catia_list_documents shows "
                    "which open documents are Parts",
                    "To work inside an assembly, open the part on its own with "
                    "catia_open_document(name=<its file>) and pass that name",
                ]) from exc
        name = str(doc.Name)
        if not activate:
            return part, name
        try:
            before = str(self.conn.app.ActiveDocument.Name)
        except Exception:  # noqa: BLE001 - nothing active at all
            before = ""
        if before != name:
            try:
                doc.Activate()
            except Exception as exc:  # noqa: BLE001 - reported below
                raise CodedError(
                    f"CATIA refused to activate '{name}' ({str(exc).splitlines()[0][:80]}), "
                    "so this call would have acted on the wrong document. Nothing "
                    "was changed.",
                    code="ACTIVATION_FAILED", stage="validate", modified=False,
                ) from exc
            try:
                after = str(self.conn.app.ActiveDocument.Name)
            except Exception:  # noqa: BLE001
                after = ""
            if after != name:
                holders = []
                try:
                    holders = self.conn.component_usage(deep=True).get(name) or []
                except Exception:  # noqa: BLE001 - the sentence survives
                    holders = []
                raise CodedError(
                    f"CATIA did not switch to '{name}': ActiveDocument is still "
                    f"'{after}', so this call would have acted on that document "
                    "instead. Nothing was changed. "
                    + (f"'{name}' is a component of "
                       + ", ".join(f"'{user}'" for user in holders)
                       + ", which keeps it in the background. "
                       if holders else
                       "'" + name + "' has no window of its own. ")
                    + "Close what holds it (or call catia_activate_document and "
                      "check the answer), then retry without 'document'.",
                    code="ACTIVATION_FAILED", stage="validate", modified=False,
                    data={"requested_document": name, "active_document": after,
                          "held_by": holders})
        return part, name

    def _list_features(self, document: str | None = None) -> str:
        self.conn.ensure_connected()
        part, named = self._target_part(document, activate=False)
        if named:
            # A READER does not need the session's remembered body: the caller
            # asked about a document, and its MainBody is the only body this call
            # can claim to know.
            body = part.MainBody
        else:
            body = self.conn.get_active_part_body()
        shapes = body.Shapes

        features = []
        for i in range(1, shapes.Count + 1):
            shape = shapes.Item(i)
            features.append({
                "index": i,
                "name": shape.Name,
                "type": self._feature_kind_resolved(part, shape),
                # The host's own name for it - not shape.Type, which is None or 0
                # on this API and made this field a permanent null (§5.5).
                "catia_type": self._feature_type_name(shape.Name),
            })

        # ALWAYS an object, even with count 0. This used to return the bare
        # string "No features in the active body", so the reply's SHAPE depended
        # on whether the part had been built yet - and the moment that happens is
        # exactly when a caller asks this tool, because the description says
        # "this is how to check whether a sketch still exists after a failed
        # pad/pocket/hole". A caller parsing resp["sketches"] got a string and an
        # IndexError instead of its own sketch (reported 2026-10-28, P1).
        notes: list[str] = []
        payload: dict[str, Any] = {
            # WHICH DOCUMENT this was read from. The 2026-11-14 report's N11 was
            # this tool answering with another part's body while
            # catia_get_active_document_info answered with the active one - two
            # tools, same moment, different documents, and nothing in either
            # reply said so. The name costs nothing and settles it.
            "document": named or str(
                getattr(getattr(self.conn, "active_document", None), "Name", "")
                or ""),
            "body": str(body.Name),
            "count": len(features),
            "bodies": part.Bodies.Count,
            "features": features,
        }
        if not features:
            notes.append(
                "the active body holds no Part Design feature yet, so 'features' "
                "is empty and 'count' is 0 - this is not an error, and the "
                "sketches in it are listed below")
        if named:
            notes.append(
                f"read from '{named}' by name, so the ACTIVE document was not "
                "changed and its own work body (which may be a side body) is not "
                "what this lists: these are the features of this part's MainBody.")
        # count == body.Shapes.Count, and it is published so a caller can tell
        # "my feature was created" from "a dead feature is still hanging around".
        # A failed fillet used to show up here as a normal-looking row and as a
        # shape_count one higher than expected in the failure state line
        # (reported 2026-10-24, which is how that report located the bug).
        #
        # Geometrical sets are NOT features and were not listed at all, so the
        # 'PatternAxis' set every circular pattern leaves behind (2 points + 1
        # line, never cleaned) was invisible here while being plain to see in
        # CATIA's tree - reported 2026-10-25 as residue nobody could account for.
        geosets = self._pattern_geoset_inventory(part)
        if geosets:
            payload["geometrical_sets"] = geosets
            notes.append(
                "geometrical_sets are wireframe containers, not Part Design "
                "features, and they are not counted in 'count'. Each circular "
                "pattern adds a line (plus its two points) to the 'PatternAxis' "
                "set and that geometry must stay: the pattern holds a reference "
                "to it, so deleting it deletes the pattern."
            )
        # Sketches were not listed at all, so "what is in the tree" could only be
        # read side-on, from the `Available:` list a failed pad prints - and that
        # channel was itself lying about survival until 0.3.30 (reported
        # 2026-10-27). They are not features and stay out of 'count'.
        try:
            finder = getattr(self.conn, "sketch_aliases_of", None)
            sketches = []
            for i in range(1, body.Sketches.Count + 1):
                live = str(body.Sketches.Item(i).Name)
                entry: dict[str, Any] = {"index": i, "name": live}
                # A rebuilt sketch answers to its old name, so the listing has to
                # show that name too - otherwise the caller reads "my sketch is
                # gone" from the one place that is supposed to be authoritative
                # (reported 2026-10-27: 草图.4 worked and was not listed).
                olds = finder(live) if finder is not None else []
                if olds:
                    entry["aliases"] = olds
                sketches.append(entry)
        except Exception:  # noqa: BLE001 - a listing must not fail over this
            sketches = []
        payload["sketches"] = sketches
        payload["sketch_count"] = len(sketches)
        # A name shared by two sketches makes every by-name tool ambiguous -
        # loft sections, pad's feature_name, delete_feature, sketch_edit all
        # resolve by name, and CATIA's own numbering does not check for
        # conflicts (reported 2026-11-08, N2: one part held two 草图.1 and two
        # 草图.2, and a section resolved to the other object mid-session).
        shared = self._shared_sketch_names(part)
        if shared:
            for entry in sketches:
                count = shared.get(entry["name"], 0)
                if count > 1:
                    entry["name_shared_by"] = count
            payload["sketch_name_conflicts"] = [
                {"name": name, "count": count}
                for name, count in sorted(shared.items()) if count > 1]
            payload["sketch_name_conflict_note"] = (
                "Two or more sketches in this part answer to the same name, so "
                "every by-name argument ('sections', 'feature_name', "
                "'sketch_name') may reach either of them. Rename one by hand, or "
                "address the feature by index. New sketches created by this "
                "server are given a free name from 0.3.78 on, so a conflict that "
                "is still here came from an older session or from CATIA's own "
                "numbering.")
        # THE FRAME SCAFFOLDING, COUNTED RATHER THAN HIDDEN (2026-11-19 report,
        # P2-5). Every sketch built on a frame leaves a datum plane and three
        # construction points in body.HybridShapes, and this listing never
        # mentioned them: the reporter's four frame sketches left 16 tree
        # elements that were visible in CATIA's tree and absent from every reply.
        # They are not features and stay out of 'count', but their number and
        # their owner are worth one paragraph - that is what "collapsed" can
        # honestly mean here, since this tool cannot hide anything in the tree.
        scaffold = self._frame_scaffold_inventory(body)
        if scaffold["element_count"]:
            payload["frame_scaffolding"] = scaffold
            payload["frame_scaffolding_note"] = (
                f"{scaffold['element_count']} element(s) belong to frame datums, "
                "not to the model: one plane and three construction points per "
                "sketch created with plane={type:'frame'}. They stay after the "
                "sketch is deleted, and catia_delete_feature("
                "cleanup_frame_datum='auto') removes them with it - 'auto' keeps "
                "them only while another sketch stands on the same datum. They "
                "are NOT counted in 'count' and they are not in 'features'."
            )
        if sketches:
            payload["sketches_note"] = (
                "sketches live in the body alongside the features (a sketch "
                "consumed by a pad is still here), and are not counted in 'count'. "
                "An entry gains an 'aliases' array only when it has one: after a "
                "rollback deleted a sketch, this server rebuilds it under a new "
                "name and the old name keeps resolving, so 'aliases' lists those "
                "older names. Absent means the sketch never had another name - not "
                "that the field could not be read")
        else:
            payload["sketches_note"] = (
                "the body holds no sketch either, so there is nothing drawn to "
                "build on yet")
        if notes:
            payload["note"] = " ".join(notes)
        count = len(payload.get("features") or [])
        return success_result(
            "catia_list_features",
            f"{count} feature(s) in '{payload.get('body', '?')}'.",
            data=payload,
            modified=False,
        )

    def _frame_leftovers(self, sketch_names: list[str]) -> dict[str, int]:
        """Scaffold elements still in the tree for ``sketch_names``, by owner.

        Read after the deletes, by name: ``<sketch>_FRAME`` and ``.O/.U/.V`` are
        the only handle CATIA gives (measured 2026-11-18 - ``Sketch.Plane`` and
        ``Sketch.Support`` do not exist), and it is also the question the caller
        asks - "is anything left of that sketch".
        """
        wanted = set(sketch_names)
        left: dict[str, int] = {}
        try:
            bodies = self.conn.get_active_part().Bodies
            count = int(bodies.Count)
        except Exception:  # noqa: BLE001 - nothing to report, nothing to claim
            return left
        for index in range(1, count + 1):
            try:
                inventory = self._frame_scaffold_inventory(bodies.Item(index))
            except Exception:  # noqa: BLE001 - one unreadable body
                continue
            for entry in inventory.get("sketches") or []:
                owner = entry.get("sketch")
                if owner in wanted:
                    left[owner] = left.get(owner, 0) + int(entry.get("elements") or 0)
        return left

    def _frame_scaffold_inventory(self, body: Any) -> dict[str, Any]:
        """How many frame-datum elements the body holds, grouped by owner.

        Named since 0.3.146 (``<sketch>_FRAME`` and ``.O/.U/.V``), so this is a
        name walk, not a guess - the same names ``_delete_frame_scaffold``
        deletes. Older parts carry ``Datum_frame.N`` and are counted separately
        rather than attributed to a sketch they cannot be tied to.
        """
        owners: dict[str, int] = {}
        legacy = 0
        total = 0
        # WHICH OWNERS STILL EXIST. The scaffolding outlives its sketch, so a
        # count alone lets a reader believe `T5_Empty` is still there when only
        # its frame is (2026-11-23 report, P2-N2: "12 elements, and one of the
        # three sketches no longer exists"). Read from the body's own Sketches,
        # not from this session's records: a sketch deleted by another client, or
        # by a rollback, is gone whether or not this process drew it.
        present: set[str] = set()
        readable = True
        try:
            for position in range(1, int(body.Sketches.Count) + 1):
                present.add(str(body.Sketches.Item(position).Name))
        except Exception:  # noqa: BLE001 - no sketch list, no claim either way
            readable = False
        try:
            shapes = body.HybridShapes
            for index in range(1, int(shapes.Count) + 1):
                name = str(getattr(shapes.Item(index), "Name", "") or "")
                if "_FRAME" in name:
                    owner = name.split("_FRAME", 1)[0]
                    owners[owner] = owners.get(owner, 0) + 1
                    total += 1
                elif name.startswith("Datum_frame"):
                    legacy += 1
                    total += 1
        except Exception:  # noqa: BLE001 - a listing must not fail over this
            return {"element_count": 0, "sketches": [], "legacy": 0}
        entries = []
        for owner, count in sorted(owners.items()):
            entry: dict[str, Any] = {"sketch": owner, "elements": count}
            if readable:
                # Only a readable sketch list can say "gone". A body whose
                # Sketches cannot be read says NOTHING rather than "absent".
                entry["sketch_present"] = owner in present
            entries.append(entry)
        orphans = [entry["sketch"] for entry in entries
                   if entry.get("sketch_present") is False]
        result: dict[str, Any] = {"element_count": total, "sketches": entries,
                                  "legacy": legacy}
        if orphans:
            result["orphans"] = orphans
            result["orphans_note"] = (
                f"{len(orphans)} of these owner sketches are GONE ("
                + ", ".join(orphans[:6])
                + "), so what is left is pure scaffolding: nothing stands on those "
                "datums and nothing will. Delete them by name - catia_delete_feature"
                "(names=['<sketch>_FRAME', '<sketch>_FRAME.O', '<sketch>_FRAME.U', "
                "'<sketch>_FRAME.V']) - which works since 0.3.165: the elements live "
                "in the body's own HybridShapes and the lookup used to miss them.")
        return result

    @staticmethod
    def _shared_sketch_names(part: Any) -> dict[str, int]:
        """How many sketches in the whole part answer to each name.

        All bodies, and geometrical sets nested up to four deep - the same tree
        ``_hide_set_contents`` walks. Used only for reporting: a duplicate is a
        fact about the document, and saying so is the difference between "my
        sketch is there" and "my sketch is there twice".
        """
        counts: dict[str, int] = {}

        def collect(holder: Any, depth: int = 0) -> None:
            if depth > 4:
                return
            for collection in ("Sketches", "HybridSketches"):
                try:
                    items = getattr(holder, collection)
                except Exception:  # noqa: BLE001 - no such list here
                    continue
                for i in range(1, items.Count + 1):
                    try:
                        name = str(items.Item(i).Name)
                    except Exception:  # noqa: BLE001 - one item
                        continue
                    counts[name] = counts.get(name, 0) + 1
            try:
                sets = holder.HybridBodies
            except Exception:  # noqa: BLE001 - nothing nested here
                return
            for i in range(1, sets.Count + 1):
                try:
                    collect(sets.Item(i), depth + 1)
                except Exception:  # noqa: BLE001 - one set
                    continue

        try:
            for i in range(1, part.Bodies.Count + 1):
                collect(part.Bodies.Item(i))
            for i in range(1, part.HybridBodies.Count + 1):
                collect(part.HybridBodies.Item(i))
        except Exception:  # noqa: BLE001 - an unreadable tree reports nothing
            return counts
        return counts

    def _pattern_geoset_inventory(self, part: Any) -> list[dict[str, Any]]:
        """Every geometrical set and how many elements it holds."""
        found: list[dict[str, Any]] = []
        try:
            bodies = part.HybridBodies
            for i in range(1, bodies.Count + 1):
                hb = bodies.Item(i)
                entry: dict[str, Any] = {"name": str(hb.Name)}
                try:
                    entry["elements"] = hb.HybridShapes.Count
                except Exception:  # noqa: BLE001 - not reported when unknown
                    pass
                found.append(entry)
        except Exception:  # noqa: BLE001 - the listing is informative only
            return found
        return found



def _pkg_pd_pkg():
    import catia_mcp.tools.part_design as _mod
    return _mod
