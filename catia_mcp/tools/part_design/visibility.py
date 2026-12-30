"""Visibility and specification-tree lookup mixin for Part Design tools."""

from __future__ import annotations

import fnmatch
from typing import Any

from catia_mcp.results import (
    ArgumentRejected,
    CodedError,
    PreconditionRejected,
    success_result,
)
from catia_mcp.topo_search import nls_features, search_topology
from catia_mcp.tools.part_design.helpers import _material_names


class PartDesignVisibilityMixin:
    _VISIBILITY_MAX_DEPTH = 6

    def _visibility_parts(self) -> list[tuple[str, Any, Any]]:
        """``(label, part, selection)`` for the document visibility applies to.

        A Part document answers for itself. A **Product** answers for every part
        under it, and that is not a convenience: hiding the construction geometry
        of a finished assembly is the job, and until 0.3.73 this tool refused it
        with "Active document 'ASM.CATProduct' exposes no 'Part'" - which left the
        reporter 33 calls (11 parts x activate / hide / save) to clean up a
        screenshot, and each of those calls moves the active document
        (reported 2026-11-06, P2-6).

        The parts are reached through the component tree, not through
        ``Documents``: a component that has no window of its own is still in
        ``Documents``, but a sub-assembly's parts only appear by walking. Each part
        is touched through ITS OWN Selection, so the active document never moves
        and the assembly stays in front.
        """
        doc = self.conn.active_document
        try:
            return [(str(doc.Name), self.conn.part_of(doc), doc.Selection)]
        except Exception:  # noqa: BLE001 - not a part; try the product tree
            pass
        try:
            product = self.conn.product_of(doc)
        except Exception as error:  # noqa: BLE001
            raise PreconditionRejected(
                f"'{getattr(doc, 'Name', '?')}' is neither a Part nor a Product, "
                "so there is no tree to walk for visibility. Open a part or an "
                "assembly first (the call changed nothing)."
            ) from error
        found: list[tuple[str, Any, Any]] = []
        self._collect_component_parts(product, 1, found, set())
        if not found:
            raise PreconditionRejected(
                f"'{getattr(doc, 'Name', '?')}' is a Product but no part under it "
                "could be read, so there is nothing to show or hide. An empty "
                "product has no geometry: insert a component first "
                "(catia_add_component) - nothing was changed."
            )
        return found

    def _collect_component_parts(self, product: Any, depth: int,
                                 out: list[tuple[str, Any, Any]],
                                 seen: set[str]) -> None:
        """One level of the component tree, recursing into sub-assemblies."""
        try:
            count = int(product.Products.Count)
        except Exception:  # noqa: BLE001 - an unreadable level is not fatal
            return
        for index in range(1, count + 1):
            try:
                child = product.Products.Item(index)
                child_doc = child.ReferenceProduct.Parent
            except Exception:  # noqa: BLE001 - a dead link
                continue
            try:
                child_part = self.conn.part_of(child_doc)
            except Exception:  # noqa: BLE001 - a sub-assembly, not a part
                child_part = None
            if child_part is not None:
                # One entry per PART, not per instance: hiding a part's sketches
                # twice is the same work, and the 70-instance assembly would
                # otherwise walk the same document 70 times.
                key = str(getattr(child_doc, "Name", "")).casefold()
                if key and key in seen:
                    continue
                seen.add(key)
                out.append((str(getattr(child_doc, "Name", key)),
                            child_part, child_doc.Selection))
                continue
            if depth >= self._VISIBILITY_MAX_DEPTH:
                continue
            try:
                nested = self.conn.product_of(child_doc)
            except Exception:  # noqa: BLE001 - neither part nor product
                continue
            self._collect_component_parts(nested, depth + 1, out, seen)

    def _find_component(self, product: Any, name: str,
                        prefix: str = "") -> tuple[str, Any] | None:
        """The instance whose name (or path) is ``name``, with its path.

        Recurses into sub-assemblies: a 15-instance product usually has two
        levels, and a name that only exists one level down is still the name the
        caller sees in the tree.
        """
        try:
            children = product.Products
        except Exception:  # noqa: BLE001 - a leaf component has no Products
            return None
        try:
            count = int(children.Count)
        except Exception:  # noqa: BLE001 - unreadable list, no claim
            return None
        for index in range(1, count + 1):
            try:
                child = children.Item(index)
                child_name = str(child.Name)
            except Exception:  # noqa: BLE001 - one unreadable instance
                continue
            path = f"{prefix}{child_name}"
            if name in (child_name, path):
                return path, child
            deeper = self._find_component(child, name, f"{path}/")
            if deeper is not None:
                return deeper
        return None

    def _set_component_visibility(self, name: str, show: bool) -> str | None:
        """Hide/show an assembly COMPONENT by instance name; None = not a component.

        The read-back is the point. ``Selection.VisProperties.SetShow`` needs
        something selected, and ``Product`` exposes no readable Visibility member
        on this build (measured 2026-11-23: ``Visibility``, ``IsFixed``,
        ``IsInactive``, ``IsRoot`` and ``IsReference`` all raise ``Item.X``), so
        the only honest way to answer is to select the instance again and ask
        ``GetShow()`` - which answers ``(0, 1)`` hidden, ``(0, 0)`` shown.
        """
        try:
            document = self.conn.active_document
            product = getattr(document, "Product", None)
        except Exception:  # noqa: BLE001 - no document, no components
            return None
        if product is None:
            return None
        found = self._find_component(product, name)
        if found is None:
            return None
        path, instance = found
        selection = self.conn.hso
        try:
            selection.Clear()
            selection.Add(instance)
            selection.VisProperties.SetShow(0 if show else 1)
            selection.Clear()
            selection.Add(instance)
            state = selection.VisProperties.GetShow()
        except Exception as error:  # noqa: BLE001 - the instance is not selectable
            raise CodedError(
                f"'{path}' is a component of this product, but CATIA refused to "
                f"change its visibility ({str(error).splitlines()[0][:120]}). "
                "Nothing was changed. Instance visibility needs the instance "
                "selectable in the product document; catia_set_visibility on the "
                "part under it still works for the part's own tree.",
                code="COMPONENT_VISIBILITY_FAILED", stage="execute",
                modified=False) from error
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001 - a selection left behind
                pass
        hidden = None
        try:
            hidden = bool(int(state[1]))
        except Exception:  # noqa: BLE001 - a build that answers a bare int
            hidden = None
        wanted_hidden = not show
        note = ""
        if hidden is not None and hidden != wanted_hidden:
            note = (f" THE READ-BACK DISAGREES: GetShow() answered {tuple(state)}, "
                    f"so it is {'hidden' if hidden else 'shown'}, not "
                    f"{'hidden' if wanted_hidden else 'shown'}.")
        others = 0
        try:
            others = int(product.Products.Count) - 1
        except Exception:  # noqa: BLE001 - a count is a courtesy
            pass
        self.conn.refresh_display()
        return (
            f"Component '{path}' is now {'shown' if show else 'hidden'}"
            + (f" (read back: VisProperties.GetShow() -> {tuple(state)})"
               if hidden is not None else "")
            + note
            + (f" The other {others} component(s) of the product are untouched."
               if others > 0 else "")
            + " Component visibility is session state in the PRODUCT document - "
            "save the product if it has to survive the session."
        )

    def _note_visibility_unsaved(self, labels: Any) -> None:
        """Remember documents whose visibility changed and is not saved yet.

        2026-12-22 report, issue 3: on B32 SP6 ``catia_set_visibility(
        kind='construction', show=false)`` was followed by a save that answered
        ``already_saved`` / ``all_saved`` and the sketches came back on reopen -
        ``Document.Saved`` stayed True across the visibility change there. On
        B30 the flag DOES flip (measured 2026-12-18: False right after hide,
        True after doc.Save(), hidden kept across close/reopen), so this set
        makes the save path independent of that difference: run_plan's save step
        and its .saved assertions read it.
        """
        try:
            store = getattr(self.conn, "visibility_dirty", None)
            if store is None:
                store = set()
                setattr(self.conn, "visibility_dirty", store)
            for label in labels:
                if label:
                    store.add(str(label))
        except Exception:  # noqa: BLE001 - bookkeeping only
            pass

    def _set_visibility(self, name: str, show: bool) -> str:
        """Show or hide a tree node BY NAME, in one part or in a whole assembly.

        Visibility is not cosmetic here: a GSD surface left visible after
        CloseSurface overlays the solid, and an STL export or the mesh bounding
        box then includes it - so both the picture and the measured envelope come
        out wrong. Field case: a two-blade propeller looked like one blade had an
        extra lobe, the envelope read 45.6 mm wide instead of 30.1, and nothing
        was actually wrong with the geometry.

        0.3.73: a Product walks every part under it instead of refusing. Each part
        is touched through its OWN Selection, so the active document never moves -
        which is the point, because the assembly is what the caller is looking at.

        0.3.161: an ASSEMBLY COMPONENT can be named too, which it could not
        before. `catia_set_visibility(name="Part1.1")` answered ARGUMENT_REJECTED
        ("No tree node named 'Part1.1' in any of the 4 part(s)") because the name
        was only ever looked for in a PART's tree, and a component instance is not
        a tree node of a part - so "hide that side plate and look inside the
        frame" was impossible (2026-11-23 report, P2-1). The instance is selected
        in the PRODUCT's own Selection and its VisProperties.SetShow is used,
        then READ BACK with GetShow: measured on B30 2026-11-23, GetShow answers
        (0, 1) when hidden and (0, 0) when shown, so the reply states a reading
        rather than a wish.
        """
        self.conn.ensure_connected()
        component = self._set_component_visibility(name, show)
        if component is not None:
            try:
                self._note_visibility_unsaved([str(self.conn.active_document.Name)])
            except Exception:  # noqa: BLE001 - bookkeeping only
                pass
            return success_result(
                "catia_set_visibility",
                component,
                data={"name": str(name), "show": bool(show), "scope": "component"},
                modified=True,
            )
        targets = self._visibility_parts()
        try:
            active = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - the label is a courtesy
            active = "<the active document>"

        hits: list[tuple[str, str, int, str]] = []
        for label, part, sel in targets:
            target, where, parent_set = self._find_tree_node(part, name)
            if target is None:
                continue

            def apply(node, sel=sel):
                sel.Clear()
                sel.Add(node)
                # Field-measured on V5-6R2020 B30, and not what the reference
                # suggests: 0 shows, 1 hides, 2 is accepted and does nothing.
                # Using 2 for "hide" is silently ignored, which is how a set of
                # GSD surfaces stayed on screen (and in every STL export) while
                # the tool reported it had hidden them.
                sel.VisProperties.SetShow(0 if show else 1)

            children = 0
            # EVERY node with this name, not the one Item() returns. P04 of the
            # 2026-11-06 build holds four features called 'Datum_frame' (this
            # server created all four before 0.3.74), and hiding one of them
            # answered "is now hidden" while three white diamonds stayed on the
            # solid - measured on B30 2026-11-07 with exactly that part.
            nodes = self._nodes_named(part, name) or [target]
            same_name = max(0, len(nodes) - 1)
            try:
                for node in nodes:
                    try:
                        apply(node)
                    except Exception:  # noqa: BLE001 - one node, not the rest
                        continue
                # Hiding a geometrical set does not hide what is inside it: each
                # element keeps its own visibility, so the surfaces stay on screen
                # and keep poisoning STL exports. One level of descent was not
                # enough - a set inside a set was skipped, and the bounding box
                # then still measured the wireframe while this tool answered
                # "hidden" (reported 2026-11-07, P8: the reply said 12 element(s)
                # and the export warning still counted the set as shown).
                if where in ("geometrical set", "hybrid body"):
                    children += self._hide_set_contents(target, apply, depth=0)
                # 0.3.115: showing a BODY also shows the features in it. Measured
                # on B30 2026-11-13: after a set-hide took a loft off screen,
                # set_visibility(name='零件几何体', show=true) answered "is now
                # shown" and changed nothing - the body node had never been hidden,
                # its FEATURE had. A caller who asks for the body back means the
                # geometry in it, and the report of 2026-11-12 said so ("实体消失；
                # set_visibility(零件几何体, show=true) 这次没能救回来").
                if show and where == "body":
                    try:
                        shapes = target.Shapes
                        for position in range(1, int(shapes.Count) + 1):
                            try:
                                apply(shapes.Item(position))
                                children += 1
                            except Exception:  # noqa: BLE001 - one feature
                                continue
                    except Exception:  # noqa: BLE001 - a body without Shapes
                        pass
            finally:
                try:
                    sel.Clear()
                except Exception:  # noqa: BLE001 - a selection left behind
                    pass
            # Whether this set CARRIES the solid. A GSD solid (ThickSurface,
            # CloseSurface) lives inside its geometrical set, not in the body, so
            # hiding the set hides the part - and showing the body back does
            # nothing, because the body is empty. The 2026-11-09 report hit
            # exactly that, followed this tool's own advice to hide the set
            # before a screenshot, and then had to guess feature names
            # ("加厚曲面.10", "凸台.1") to get the model back.
            solids = ([] if show else self._solid_carriers(target))
            hits.append((label, where, children, parent_set, same_name, solids))

        if not hits:
            where = ("in '" + active + "'" if len(targets) == 1
                     else f"in any of the {len(targets)} part(s) of '{active}'")
            raise ArgumentRejected(
                f"No tree node named '{name}' {where}. Use catia_list_bodies, "
                "catia_list_features or catia_gsd_list_elements to see names."
            )

        self.conn.refresh_display()
        state = "shown" if show else "hidden"
        if len(targets) == 1:
            _label, where, children, parent_set, same_name, solids = hits[0]
            extra = f" and {children} element(s) inside it" if children else ""
            if same_name:
                extra += (f", and {same_name} other tree node(s) that carry the "
                          "same name - all of them were set")
            # The one thing this reply has to say about hiding a SET: where the
            # model lives. Measured on B30 2026-11-09 (scripts/
            # b30_v0384_visibility.py): with a pad solid in the body and one
            # surface in the set, hiding the set left the solid alone - the
            # exported STL went 3778 B -> 3244 B (the surface's triangles out,
            # the solid's kept). So the failure mode the 2026-11-09 report hit is
            # NOT "a set hides the body"; it is "the element I was looking at was
            # inside that set", and the recovery is to show the SET, not the body.
            solid_note = ""
            if not show and where in ("geometrical set", "hybrid body"):
                if solids:
                    solid_note = (
                        " WARNING: this set holds what looks like the SOLID itself ("
                        + ", ".join(f"'{name}'" for name in solids[:4])
                        + (" ..." if len(solids) > 4 else "")
                        + "). If the view goes empty, show the SET again - a solid "
                        "kept inside a geometrical set is not reachable through "
                        "'零件几何体'.")
                else:
                    # 0.3.115 re-measured this on a LOFT, because the 2026-11-12
                    # report said the solid went with the set. It does not:
                    # measured on B30 2026-11-13 (scripts/b30_v0417_visibility_fix.py),
                    # a 2-section solid loft whose circles live in GSD_Set stayed
                    # on screen when the set was hidden, and the picture came back
                    # identical when it was shown again. What DOES take the solid
                    # is kind='construction' - those section curves are
                    # construction elements, and CATIA takes the feature's display
                    # with its input. That path warns for itself.
                    solid_note = (
                        " Note: a geometrical set is a separate branch from the body, "
                        "so this leaves a solid built in the body alone - "
                        "re-measured on B30 2026-11-13 on a solid LOFT whose section "
                        "curves live in this very set: the solid stayed on screen, "
                        "and showing the set again restored the picture byte for "
                        "byte. If the view DOES go empty, the geometry you were "
                        "looking at is an element INSIDE this set; "
                        "show the set again"
                        " with this same call and show=true, or name that one "
                        "element - measured 2026-11-09 on a thickened surface inside "
                        "a hidden set: set_visibility(name='加厚曲面.1', show=true) "
                        "brought the solid back without touching the rest of the "
                        "set. What is NOT safe is kind='construction': a Part "
                        "Design feature built on construction elements goes off "
                        "screen with them.")

            # An element inside a HIDDEN set stays invisible however it is set:
            # the UI greys the lightbulb and CATIA keeps the parent's visibility.
            # The reply used to say "is now shown" and leave it at that (reported
            # 2026-11-06, twice). The parent's own state cannot be read cheaply
            # (`HybridShape.Visible` raises), so the note names the parent instead
            # of guessing its state.
            parent_note = (
                f" Note: it lives in geometrical set '{parent_set}', and a hidden "
                f"set hides its contents - if it is still not on screen, show the "
                f"set first (catia_set_visibility(name='{parent_set}', "
                f"show=true))."
                if (show and parent_set) else "")
            self._note_visibility_unsaved([_label])
            msg = (f"'{name}' ({where}) is now {state}{extra}.{solid_note}"
                   f"{parent_note} Unsaved: visibility is a per-document session "
                   f"state - catia_save_document(document='{_label}') writes it "
                   "(Document.Saved may stay True after a visibility change on "
                   "some builds; this session records the change so the save "
                   "step still runs).")
            return success_result(
                "catia_set_visibility",
                msg,
                data={"name": str(name), "show": bool(show), "scope": "document", "document": str(_label)},
                modified=True,
            )

        where = hits[0][1]
        children = sum(hit[2] for hit in hits)
        same_name = sum(hit[4] for hit in hits)
        solids = [name for hit in hits for name in hit[5]]
        labels = ", ".join(hit[0] for hit in hits[:8])
        if len(hits) > 8:
            labels += f", ... ({len(hits) - 8} more)"
        extra = (f", plus {children} element(s) inside the set(s)" if children
                 else "")
        if same_name:
            extra += (f", plus {same_name} other tree node(s) carrying the same "
                      "name")
        parents = sorted({hit[3] for hit in hits if hit[3]})
        note = (
            f" Note: {len(parents)} geometrical set(s) hold them "
            f"({', '.join(parents[:4])}): a hidden set hides its contents, so show "
            "the set as well when you want them back."
            if (show and parents) else "")
        if solids:
            note += (" WARNING: the set(s) being hidden hold the SOLID itself ("
                     + ", ".join(f"'{name}'" for name in solids[:4])
                     + (" ..." if len(solids) > 4 else "")
                     + "): a surface-generated solid lives in the geometrical set, "
                     "not in the body, so the body has nothing to show back - "
                     "re-show the set instead.")
        self._note_visibility_unsaved([hit[0] for hit in hits])
        msg = (f"'{name}' ({where}) is now {state} in {len(hits)} of "
               f"{len(targets)} part(s) of '{active}': {labels}{extra}.{note}"
               " Unsaved: catia_save_document(document=...) writes the "
               "visibility of each part.")
        return success_result(
            "catia_set_visibility",
            msg,
            data={"name": str(name), "show": bool(show), "scope": "assembly", "matched_parts": len(hits)},
            modified=True,
        )

    # A solid made BY a surface operation is a GSD element, and it lives in the
    # geometrical set that owns it - not in the body. Hiding that set therefore
    # hides the part, which is what the 2026-11-09 report walked into while
    # following this tool's own advice. Neither the type name nor the localised
    # element name is reliable on its own (a typelib may answer "IDispatch"), so
    # both are consulted and a hit from either counts.
    _SOLID_TYPE_HINTS = ("ThickSurface", "CloseSurface", "Solid")
    _SOLID_NAME_HINTS = ("加厚曲面", "封闭曲面", "ThickSurface", "CloseSurface")

    @classmethod
    def _solid_carriers(cls, node: Any, depth: int = 0) -> list[str]:
        """Names of elements INSIDE ``node`` that are the solid, not decoration."""
        if depth > 4:
            return []
        found: list[str] = []
        for collection in ("HybridShapes", "HybridBodies"):
            try:
                items = getattr(node, collection)
            except Exception:  # noqa: BLE001 - the set does not hold this kind
                continue
            # A BODY commonly answers None for a GSD collection instead of
            # raising (measured on B30 2026-12-23: hiding the body 'Lens_R' of
            # the Sport_Glasses part raised AttributeError 'NoneType' object
            # has no attribute 'Count' right here, after the visibility had
            # already been applied - so the tool crashed while reporting it).
            if items is None:
                continue
            for index in range(1, items.Count + 1):
                try:
                    child = items.Item(index)
                except Exception:  # noqa: BLE001 - one item, not the rest
                    continue
                try:
                    name = str(getattr(child, "Name", "") or "")
                except Exception:  # noqa: BLE001 - a half-dead node
                    name = ""
                try:
                    kind = str(child._oleobj_.GetTypeInfo()
                               .GetDocumentation(-1)[0])
                except Exception:  # noqa: BLE001 - no type information
                    kind = ""
                if (any(hint in kind for hint in cls._SOLID_TYPE_HINTS)
                        or any(hint in name for hint in cls._SOLID_NAME_HINTS)):
                    found.append(name or kind or "<unnamed>")
                elif collection == "HybridBodies":
                    found.extend(cls._solid_carriers(child, depth + 1))
        return found

    @classmethod
    def _hide_set_contents(cls, node: Any, apply: Any, depth: int) -> int:
        """Set the visibility of everything inside a geometrical set, at any depth.

        A set's own visibility does not reach its contents: every element carries
        its own flag, so hiding the set leaves the surfaces on screen and in
        every STL export. Descending one level was the 0.3.73 fix and it was not
        enough - a set holding another set was skipped, which is the worst shape
        of bug for this tool: the reply says "hidden and N element(s) inside it"
        while the bounding box still measures the wireframe (reported 2026-11-07,
        P8). Recursion is bounded at four levels: deeper than that it is not a
        modelling tree, it is a cycle.
        """
        if depth > 4:
            return 0
        done = 0
        for collection in ("HybridShapes", "HybridSketches", "HybridBodies"):
            try:
                items = getattr(node, collection)
            except Exception:  # noqa: BLE001 - the set does not hold this kind
                continue
            # None is what a solid body answers for these GSD collections on
            # B30 (measured 2026-12-23 while hiding the Sport_Glasses bodies).
            if items is None:
                continue
            for i in range(1, items.Count + 1):
                try:
                    child = items.Item(i)
                except Exception:  # noqa: BLE001 - one item, not the rest
                    continue
                try:
                    apply(child)
                    done += 1
                except Exception:  # noqa: BLE001 - one item, not the rest
                    continue
                if collection == "HybridBodies":
                    done += cls._hide_set_contents(child, apply, depth + 1)
        return done

    @staticmethod
    def _find_tree_node(part: Any, name: str) -> tuple[Any, str, str]:
        """``(node, kind, parent_set)`` for a tree node called ``name``, or None.

        Shared by everything that takes a tree name - ``catia_set_visibility``
        and the colour tools - so the walk exists ONCE: the list of places a
        feature can live is exactly the kind of thing that goes stale in one copy
        and not the other, and 0.3.74 already paid for that (the walk did not
        cover ``body.HybridShapes``, so the tool could not hide the datum plane it
        had created itself).

        ``Item(name)`` returns the FIRST match and says nothing about the rest;
        callers that must reach all of them use :meth:`_nodes_named` as well.
        """
        target, where, parent_set = None, "", ""

        def try_get(collection, label):
            try:
                return collection.Item(name), label
            except Exception:
                return None, ""

        for i in range(1, part.Bodies.Count + 1):
            body = part.Bodies.Item(i)
            if str(body.Name) == name:
                target, where = body, "body"
                break
            got, lbl = try_get(body.Shapes, "feature")
            if got is not None:
                target, where = got, lbl
                break
            got, lbl = try_get(body.Sketches, "sketch")
            if got is not None:
                target, where = got, lbl
                break
            # Hybrid shapes INSERTED INTO A SOLID BODY. The frame sketch's datum
            # plane and its three points go in there on purpose (a plane in a
            # geometrical set poisons the fillet on the pad built on it), and
            # this walk only covered geometrical sets - so the tool that hides
            # things by name could not see the very features this server creates,
            # and answered "No tree node named" for a name it had picked itself
            # (reported 2026-11-07).
            try:
                hybrids = body.HybridShapes
            except Exception:      # noqa: BLE001 - body without hybrids
                hybrids = None
            if hybrids is not None:
                got, lbl = try_get(hybrids, "datum element")
                if got is not None:
                    target, where = got, lbl
                    break

        if target is None:
            for i in range(1, part.HybridBodies.Count + 1):
                hb = part.HybridBodies.Item(i)
                if str(hb.Name) == name:
                    target, where = hb, "geometrical set"
                    break
                got, lbl = try_get(hb.HybridShapes, "geometrical element")
                if got is not None:
                    target, where, parent_set = got, lbl, str(hb.Name)
                    break
                got, lbl = try_get(hb.HybridSketches, "sketch")
                if got is not None:
                    target, where, parent_set = got, lbl, str(hb.Name)
                    break
        return target, where, parent_set

    @staticmethod
    def _nodes_named(part: Any, name: str) -> list[Any]:
        """EVERY tree node in one part called ``name``, in tree order.

        Not what the by-name walk does, and the difference is the whole point:
        ``Collection.Item(name)`` hands back the first match and stays silent
        about the rest. A part can hold several nodes with one name - a body's
        features, the hybrid shapes a frame sketch puts in it, two sketches
        after a rebuild - and "hidden" while three others are still on screen is
        the kind of success report this server keeps having to withdraw.
        """
        found: list[Any] = []

        def scan(collection) -> None:
            try:
                count = int(getattr(collection, "Count", 0))
            except Exception:  # noqa: BLE001 - an unreadable collection
                return
            for index in range(1, count + 1):
                try:
                    node = collection.Item(index)
                    if str(node.Name) == name:
                        found.append(node)
                except Exception:  # noqa: BLE001 - one unreadable member
                    continue

        try:
            bodies = part.Bodies
        except Exception:  # noqa: BLE001 - no bodies at all
            bodies = None
        if bodies is not None:
            for index in range(1, int(getattr(bodies, "Count", 0)) + 1):
                try:
                    body = bodies.Item(index)
                except Exception:  # noqa: BLE001
                    continue
                try:
                    if str(body.Name) == name:
                        found.append(body)
                except Exception:  # noqa: BLE001
                    pass
                for collection in ("Shapes", "Sketches", "HybridShapes"):
                    try:
                        scan(getattr(body, collection))
                    except Exception:  # noqa: BLE001 - not on this build
                        continue
        try:
            sets = part.HybridBodies
        except Exception:  # noqa: BLE001
            sets = None
        if sets is not None:
            for index in range(1, int(getattr(sets, "Count", 0)) + 1):
                try:
                    group = sets.Item(index)
                except Exception:  # noqa: BLE001
                    continue
                try:
                    if str(group.Name) == name:
                        found.append(group)
                except Exception:  # noqa: BLE001
                    pass
                for collection in ("HybridShapes", "HybridSketches"):
                    try:
                        scan(getattr(group, collection))
                    except Exception:  # noqa: BLE001
                        continue
        return found

    def _set_visibility_kind(self, kind: str, show: bool) -> str:
        """Show or hide a whole class of tree bookkeeping at once.

        A screenshot of a finished part is covered in white frames that are not
        geometry: every sketch keeps its profile curves on screen, and the three
        reference planes keep their borders. They are drawn over the solid, so
        they read as surface defects rather than as the drawing bookkeeping they
        are - the drone assembly looked like it had comb-shaped artefacts at each
        motor until they were hidden.

        CATIA has no "hide all sketches" switch in the automation API, and the
        sketches are not selectable by name through the HSO, so this walks the
        tree the way the UI's Ctrl+F search would.

        0.3.73: a Product walks every part under it, through each part's own
        Selection. That is the case this was asked for - cleaning 11 parts took 33
        manual calls (activate / hide / save each), and the product-level call
        answered PRECONDITION_FAILED (reported 2026-11-06, P2-6).
        """
        self.conn.ensure_connected()
        targets = self._visibility_parts()
        try:
            active = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - the label is a courtesy
            active = "<the active document>"
        total = {"sketch": 0, "datum_plane": 0, "datum_element": 0}
        touched: list[str] = []
        kept_material: list[str] = []

        want_sketch = kind in ("sketch", "construction")
        want_plane = kind in ("datum_plane", "construction")

        for label, part, sel in targets:
            counts = {"sketch": 0, "datum_plane": 0, "datum_element": 0}

            def apply(node, sel=sel) -> None:
                sel.Clear()
                sel.Add(node)
                sel.VisProperties.SetShow(0 if show else 1)

            try:
                if want_sketch:
                    for i in range(1, part.Bodies.Count + 1):
                        sketches = part.Bodies.Item(i).Sketches
                        for j in range(1, sketches.Count + 1):
                            try:
                                apply(sketches.Item(j))
                                counts["sketch"] += 1
                            except Exception:      # noqa: BLE001 - per sketch
                                pass
                    for i in range(1, part.HybridBodies.Count + 1):
                        sketches = part.HybridBodies.Item(i).HybridSketches
                        for j in range(1, sketches.Count + 1):
                            try:
                                apply(sketches.Item(j))
                                counts["sketch"] += 1
                            except Exception:      # noqa: BLE001 - per sketch
                                pass
                if want_plane:
                    origin = part.OriginElements
                    for name in ("PlaneXY", "PlaneYZ", "PlaneZX"):
                        try:
                            apply(getattr(origin, name))
                            counts["datum_plane"] += 1
                        except Exception:          # noqa: BLE001 - per plane
                            pass
                    # ... and the datum elements that live INSIDE a solid body.
                    # A frame sketch puts its three points and its plane there
                    # (deliberately: a plane in a geometrical set poisons the fillet
                    # on the pad built on it), and this branch only ever counted the
                    # three origin planes - 33 for 11 parts, which is exactly what
                    # the 2026-11-08 report saw while a white frame stayed on screen
                    # (P2-3). Nothing in a BODY but the solid is construction, so the
                    # whole collection goes; geometrical sets are left alone, because
                    # there a surface is usually the design.
                    #
                    # 0.3.126: "nothing in a body but the solid is construction" was
                    # the wrong sentence in the right place - the SOLID IS IN THIS
                    # COLLECTION TOO. Measured on B30 2026-11-14 on a two-sketch
                    # solid loft: body.HybridShapes = ['Datum_xy_20', 'Body'], and
                    # hiding it left the window with nothing but the ground grid.
                    # That is the real cause of the effect 0.3.115 wrote down as
                    # "hiding the construction takes the solid with it" and blamed
                    # on the section curves being construction. They are not the
                    # cause: hiding the sketches ALONE leaves the solid fully
                    # visible (same measurement, picture compared by hash), and
                    # setting the loft's own flag back does not undo this, because
                    # it is the same node that was just switched off. So material
                    # features are skipped by name.
                    for i in range(1, part.Bodies.Count + 1):
                        try:
                            hybrids = part.Bodies.Item(i).HybridShapes
                        except Exception:      # noqa: BLE001 - body without any
                            continue
                        material = _material_names(part.Bodies.Item(i))
                        for j in range(1, hybrids.Count + 1):
                            try:
                                node = hybrids.Item(j)
                            except Exception:  # noqa: BLE001 - one element
                                continue
                            try:
                                label = str(node.Name)
                            except Exception:  # noqa: BLE001 - an unnamed node
                                label = ""
                            if label and label in material:
                                kept_material.append(label)
                                continue
                            try:
                                apply(node)
                                counts["datum_element"] += 1
                            except Exception:  # noqa: BLE001 - one element
                                pass
            finally:
                try:
                    sel.Clear()
                except Exception:  # noqa: BLE001 - a selection left behind
                    pass
            if counts["sketch"] or counts["datum_plane"] or counts["datum_element"]:
                touched.append(label)
                total["sketch"] += counts["sketch"]
                total["datum_plane"] += counts["datum_plane"]
                total["datum_element"] += counts["datum_element"]

        self.conn.refresh_display()

        if not total["sketch"] and not total["datum_plane"] \
                and not total["datum_element"]:
            where = ("the part has no sketches"
                     if len(targets) == 1 else
                     f"none of the {len(targets)} part(s) of '{active}' has any")
            raise PreconditionRejected(
                f"Nothing of kind '{kind}' found to {'show' if show else 'hide'}: "
                f"{where} (or no datum planes). Use catia_list_features to see "
                "what the tree holds."
            )
        counted = []
        if total["sketch"]:
            counted.append(f"{total['sketch']} sketch(es)")
        if total["datum_plane"]:
            counted.append(f"{total['datum_plane']} datum plane(s)")
        if total["datum_element"]:
            counted.append(f"{total['datum_element']} datum element(s) inside bodies")
        body = " and ".join(counted)
        # 0.3.115 WROTE A WARNING HERE THAT 0.3.126 MEASURED TO BE ABOUT THE WRONG
        # CAUSE. The old text said a solid loft "disappeared with" its construction
        # section curves, because CATIA stops displaying a feature whose input is
        # hidden. Measured on B30 2026-11-14, four captures of one document compared
        # by SHA-256:
        #   sketches hidden .................. solid VISIBLE, profiles gone
        #   3 origin planes hidden ........... picture identical to "all shown"
        #   body.HybridShapes hidden ......... SOLID GONE (grid only)
        #   SetShow(1) on the loft after ..... identical to "solid gone"
        # body.HybridShapes = ['Datum_xy_20', 'Body'] there - the loft itself is a
        # member of the collection the old loop emptied. So the solid was never
        # removed by a display dependency on its sections; it was switched off
        # directly, which is also why setting its flag back could not undo it.
        # That is fixed above (material names are skipped), so the warning is now
        # about what is still true: the sections' OWN curves go with them.
        skipped = (f" Kept {', '.join(repr(k) for k in kept_material[:3])}"
                   f"{f' and {len(kept_material) - 3} more' if len(kept_material) > 3 else ''}"
                   " visible on purpose: that name is also a feature in the body's"
                   " Shapes, i.e. it makes material. body.HybridShapes mixes the"
                   " two, and hiding the solid's own entry leaves the window empty"
                   " (measured on B30 2026-11-14)."
                   if kept_material else "")
        vanish = "" if show else (
            " The sketches and datum elements go with their profile curves; the"
            " SOLID stays exactly where it is - measured on B30 2026-11-14. (An"
            " earlier version of this sentence warned that the solid could vanish"
            " too. It could, and the cause was this call hiding the loft's own"
            " entry in body.HybridShapes - fixed, and the measurement is in the"
            " code comment.)" + skipped)
        self._note_visibility_unsaved(touched)
        if len(targets) == 1:
            return (f"{body} now {'shown' if show else 'hidden'}." + vanish
                    + f" Unsaved: visibility is a per-document session state - "
                    f"catia_save_document(document='{touched[0]}') writes it.")
        return (f"{body} now {'shown' if show else 'hidden'} in {len(touched)} of "
                f"{len(targets)} part(s) of '{active}': "
                + ", ".join(touched[:8])
                + (f", ... ({len(touched) - 8} more)" if len(touched) > 8 else "")
                + ". Nothing was saved: this is each part document's session "
                "state - save the parts (catia_save_document) if you need it "
                "persisted. Visibility pending save for: "
                + ", ".join(touched[:8])
                + (f", ... ({len(touched) - 8} more)" if len(touched) > 8 else "")
                + " - this session records that change, so catia_save_document("
                  "document=...) calls doc.Save() on them and run_plan's save "
                  "step will not skip them as already_saved even if "
                  "Document.Saved still reads True." + vanish)
