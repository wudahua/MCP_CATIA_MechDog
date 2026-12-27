"""Solid loft, body lifecycle, move_body, reorder, visibility, boolean, and split mixin."""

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


class PartDesignBodiesBooleansMixin:
    _BOOLEAN_METHODS = {
        "add": "AddNewAdd",
        "remove": "AddNewRemove",
        "intersect": "AddNewIntersect",
        "assemble": "AddNewAssemble",
    }

    def _closing_points(self, part: Any, spec: Any,
                        sections: list[str]) -> list[Any]:
        """Resolve ``closing_points`` into one reference (or None) per section.

        CATIA couples one section to the next from each section's parameter 0,
        and that point is chosen automatically unless it is given. Where the
        sections move sideways - an AirPods head whose ellipse centres travel
        5 mm - an automatic choice can put parameter 0 on a different side of one
        section than of the next, and the surface then twists on that side while
        the other side stays smooth. That is the 2026-11-15 report's C2, and the
        argument to change it has been in this call since 0.3.77, always None.
        """
        if not spec:
            return []
        if isinstance(spec, (str, dict)):
            raise ArgumentRejected(
                "'closing_points' takes a LIST, one entry per section, in the same "
                "order as 'sections' - a point name, or null to leave that section "
                "automatic. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        values = list(spec)
        if len(values) > len(sections):
            raise ArgumentRejected(
                f"'closing_points' has {len(values)} entries for "
                f"{len(sections)} section(s). One entry per section, in order; "
                "use null where a section should keep the automatic point. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        out: list[Any] = []
        for index, value in enumerate(values):
            if value in (None, ""):
                out.append(None)
                continue
            if not isinstance(value, str):
                raise ArgumentRejected(
                    f"closing_points[{index}] must be a point's tree name or null; "
                    f"got {value!r}. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate")
            element = None
            try:
                element = part.FindObjectByName(str(value))
            except Exception:  # noqa: BLE001 - reported as not found
                element = None
            if element is None:
                raise ArgumentRejected(
                    f"No element named '{value}' to use as the closing point of "
                    f"section '{sections[index] if index < len(sections) else '?'}'. "
                    "Build it first with catia_gsd_point - the point has to lie ON "
                    "that section. Nothing was created.",
                    code="CLOSING_POINT_NOT_FOUND", stage="validate",
                    data={"name": str(value), "index": index})
            out.append((part.CreateReferenceFromObject(element), str(value)))
        return out

    def _solid_loft(self, args: dict[str, Any]) -> str:
        """A Part Design solid loft: sections in, closed solid out.

        ``ShapeFactory.AddNewLoft()`` returns a Part Design feature whose
        ``.HybridShape`` is the GSM loft that feeds it - sections go into THAT,
        with the same three-argument form the surface loft uses. Measured on B30
        2026-10-25 (the reporter's recipe, independently reproduced): two circles
        r8 at z=0 and r16 at z=40 give a 18765.8 mm3 solid in one Update.

        This exists because the surface route cannot make a thin solid: offsetting
        a 2.30 mm section by 1.27+1.27 mm self-intersects, whichever side it goes.
        A solid loft has no thickness to add, so the limit does not apply.
        """
        sections = args["sections"]
        if len(sections) < 2:
            # Checked before touching CATIA: a bad argument should not depend on
            # a document being open.
            raise ArgumentRejected(
                "A loft needs at least two sections - one section is a face, not "
                "a solid. Nothing was created.",
                code="NOT_ENOUGH_SECTIONS", stage="validate")
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        refs = [self._section_reference(name) for name in sections]

        # What this session knows about each section, from the sketch record -
        # the only source: a sketch's points cannot be read back through
        # automation. Two facts matter before the build, and neither was
        # reported before 0.3.77:
        #   * a section that is several curves is why AddSectionToLoft/Update
        #     fails (reported 2026-11-07, P1: a 3-line + 4-arc deck outline was
        #     refused with a generic "not ONE curve" hint);
        #   * two closed splines with DIFFERENT point counts couple by parameter,
        #     and CATIA then twists the surface: 59 points against 60 gave a
        #     +49.8% bulge at the stern (min y -10335 mm against a nominal
        #     -6900) while answering ok:true, a volume that looked sane and no
        #     warning at all (P2, the worst item in that report). The counts are
        #     in the record, so the mismatch can be named instead of discovered.
        facts = [(name, self._section_facts(name)) for name in sections]
        facts_dict = {name: fact for name, fact in facts if fact}

        before, volume_note = self._volume_probe(part, body)
        if before is None and self._body_is_empty(body):
            # An empty body has no volume to measure, which is not a failure:
            # the loft's own volume is the whole of it, and saying "not verified"
            # there would hide the one number the caller wants.
            before, volume_note = 0.0, None
        part.InWorkObject = body
        feature = sf.AddNewLoft()
        inner = feature.HybridShape
        closing = self._closing_points(part, args.get("closing_points"), sections)
        used: list[str] = []
        for index, ref in enumerate(refs):
            entry = closing[index] if index < len(closing) else None
            point = entry[0] if entry else None
            if entry:
                used.append(f"'{entry[1]}' for '{sections[index]}'")
            # (section, orientation, closing point) - the closing point decides
            # where each section's parameter 0 sits, which is what couples one
            # section to the next. It was always None ("automatic") until 0.3.137;
            # measured on B30 2026-11-15, two eccentric ellipses coupled from a
            # point at their +Y extreme instead of CATIA's own choice change the
            # solid (4523.8263 mm3 against 4523.6938).
            try:
                inner.AddSectionToLoft(ref, 1, point)
            except Exception:
                inner.AddSectionToLoft(ref, 1)

        tangency = []
        for attribute, spec, end in (("SetStartSectionTangent", args.get("start_tangent"), "first"),
                                     ("SetEndSectionTangent", args.get("end_tangent"), "last")):
            if not spec:
                continue
            try:
                getattr(self.conn._dynamic(inner), attribute)(self._section_reference(spec))
            except Exception as exc:  # noqa: BLE001 - reported with the rule
                raise RuntimeError(
                    f"CATIA rejected '{spec}' as the {end} section's tangency support "
                    f"({str(exc).splitlines()[0][:120]}). The support has to be a "
                    "surface that actually touches that section."
                ) from exc
            tangency.append(f"{end} section tangent to '{spec}'")

        if args.get("name"):
            try:
                feature.Name = str(args["name"])
            except Exception:  # noqa: BLE001 - the default name is usable
                pass

        try:
            part.Update()
        except Exception as error:
            gone = self._remove_feature(part, feature, body)
            multi = [name for name, fact in facts
                     if fact and fact["curves"] > 1]
            raise FeatureRejected(
                f"CATIA rejected the solid loft"
                + (" and it was removed from the tree again (rolled_back: true)"
                   if gone else " and it could NOT be removed (rolled_back: false)")
                + ". Sections: " + ", ".join(sections)
                + (". THIS loft has the cause the generic hint describes: "
                   + ", ".join(f"'{name}' holds "
                               f"{facts_dict[name]['curves']} separate curve(s) "
                               f"({facts_dict[name]['curves']} from "
                               f"{facts_dict[name]['elements']} drawing call(s))"
                               for name in multi)
                   + " - several curves, and an Extract of several is still "
                   "several. THE CHEAPEST WAY OUT IS ONE CALL: "
                   + ", ".join(f"catia_gsd_spline(element='{name}', closed=true)"
                               for name in multi)
                   + " - it takes the corners of a sketch THIS SERVER drew in "
                   "this session (which is how an imported drawing arrives) and "
                   "returns ONE closed curve; pass that curve's name as the "
                   "section instead of the sketch. It is interpolating, so it "
                   "passes through every point and rounds every corner. If the "
                   "section came from catia_import_drawing, profile_mode='spline' "
                   "does the same thing during the import. Redrawing it by hand "
                   "as one closed catia_sketch_spline also works (measured "
                   "2026-11-07 on B30: a 4-line rectangle section is refused, the "
                   "same four points as a closed spline build)." if multi else
                   ". The usual cause is a section that is not ONE curve - a "
                   "polygon of separate sketch lines is several curves, and an "
                   "Extract of it is still several; use a closed "
                   "catia_sketch_spline or catia_gsd_spline. No section in this "
                   "call was recorded as multi-element, so look at the second "
                   "cause instead")
                # 0.3.203 (2026-12-23 report B1): two same-shaped CLOSED GSD
                # splines on parallel planes refused a solid loft while the same
                # sections lofted as a surface and padded from a sketch. A closed
                # periodic spline takes its seam where CATIA chooses, and on a
                # solid loft the two seams couple and can twist/self-intersect.
                # The fixed seam is a tree point per section: closing_points.
                + ("" if args.get("closing_points") or multi else
                   " If every section is already ONE CLOSED curve (a closed "
                   "catia_gsd_spline, not a sketch): two closed periodic splines "
                   "take their parameter 0 where CATIA chooses, and on a solid "
                   "loft two different seams couple the sides and can twist. Try "
                   "closing_points=[...] - one tree point per section, all at the "
                   "SAME angular station (make them with catia_gsd_point, e.g. "
                   "the +Y extreme of each section). Measured on the 2026-12-23 "
                   "report: 72-point closed GSD splines refused with the old "
                   "message that never named closing_points; a closed "
                   "catia_sketch_spline + catia_pad built the same cutter.")
                + ". Second cause, seen with the surface loft on the same build: "
                "the loft is session-sensitive, so retry once in a fresh session "
                "before rebuilding the sections."
                + (f" Recorded sections: {self._describe_facts(facts)}."
                   if any(fact for _name, fact in facts) else "")
                + f" Original error: {error}",
                rolled_back=gone,
                # Named, not inferred: this failure answered STEP_EXCEPTION
                # before 0.3.77 and COM_ERROR after it, purely because the
                # message was rewritten - a silent change for a caller that
                # branches on the code (reported 2026-11-08).
                code="LOFT_REJECTED",
            ) from error

        self.conn.refresh_display()
        after, after_note = self._volume_probe(part, body)
        detail = ""
        if before is not None and after is not None:
            detail = f" Volume {before:.1f} -> {after:.1f} mm3."
        elif after_note or volume_note:
            detail = f" Volume not verified ({after_note or volume_note})."
        section_note = (f" Sections: {self._describe_facts(facts)}."
                        if facts_dict else "")
        twist = self._coupling_warning(facts_dict)
        kept, kept_note = self._loft_sections_used(inner, sections)
        count = len(kept) if kept else len(sections)
        # Two semantics this feature has always had and never said out loud, both
        # reported as "undocumented" by the 0.3.120 acceptance reports - one of
        # them for the THIRD time (2026-11-13, twice in one day):
        #   * a solid loft in a body that already holds material is UNIONED with
        #     it, no catia_boolean involved, so the volume in this reply is the
        #     BODY's total and not the loft's own share;
        #   * a chain of sections that does not close back on itself ends at the
        #     first and last section's plane - those ARE the end faces. There is
        #     no open-shell result from this tool.
        merge = ""
        if before:
            merge = (f" THIS FEATURE JOINED '{body.Name}': a Part Design solid built "
                     f"into a body that already holds {before:.1f} mm3 is UNIONED "
                     "with it - no catia_boolean, no second body, and the volume "
                     "above is the body's total, not the loft's own share. Do not "
                     "add body volumes up.")
        caps = (" The ends: a section chain that does not close back on itself ends "
                "at the FIRST and LAST section's plane, and those planes are the "
                "end faces - the result is always a solid. For an open shell, sweep "
                "a surface instead (catia_gsd_sweep, or catia_solid_tube for a pipe).")
        closing_note = ""
        if used:
            closing_note = (" Closing points: " + "; ".join(used)
                            + " - where the sections move sideways this is what "
                              "stops one side of the surface twisting against the "
                              "other.")
        msg = (
            f"Solid loft created through {count} section(s)"
            + (f" ({'; '.join(tangency)})" if tangency else "")
            + f". Feature: '{feature.Name}' in '{body.Name}', a Part Design solid, "
            "not a surface - no thickening step is needed."
            + detail
            + merge
            + caps
            + kept_note
            + section_note
            + twist
            + closing_note
        )
        return success_result(
            "catia_solid_loft",
            msg,
            data={"feature_name": str(feature.Name), "body": str(body.Name), "sections": count},
            modified=True,
        )

    @staticmethod
    def _loft_sections_used(inner: Any,
                            requested: list[str]) -> tuple[list[str], str]:
        """The sections CATIA ITSELF holds, walked index by index.

        Why this exists: the 2026-11-12 report fed 45 sections into one solid
        loft and had no way to tell whether any had been dropped - it compared
        its own numeric integral (69976 mm3) with the volume the tool reported
        (70047.2, +0.1 %) and called that agreement. A number that agrees is not
        a section list, and the report asked for ``sections_used``.

        MEASURED on B30 2026-11-13 (scripts/b30_v0418_probe_loft_sections.py):
        ``HybridShapeLoft.GetSectionFromLoft(i)`` is **1-based**, returns
        ``(reference, orientation, closing point)``, and RAISES past the last
        section - 3 sections answered at 1, 2 and 3 and raised at 0, 4 and 5.
        ``reference.DisplayName`` is the section's own name ('草图.1'), so the
        list can be compared with what was asked for by name, not by count.

        CAVEAT, because it is the difference between a measurement and a guess:
        the count is only readable on the ``Loft`` this call created. Doing it
        later is not possible - ``Part.FindObject`` does not exist on this build
        and a shape read out of ``body.Shapes`` comes back as a bare base
        ``Item`` with no ``HybridShape`` (both measured in the same probe). That
        is why the readback lives inside the build and not in a separate call.
        """
        names: list[str] = []
        try:
            dynamic = CATIAConnection._dynamic(inner)
        except Exception:  # noqa: BLE001 - ask the object we have
            dynamic = inner
        for index in range(1, len(requested) + 3):
            try:
                got = dynamic.GetSectionFromLoft(index)
            except Exception:  # noqa: BLE001 - past the end, which is the answer
                break
            label = ""
            try:
                label = str(getattr(got[0], "DisplayName", "") or "")
            except Exception:  # noqa: BLE001
                label = ""
            names.append(label or f"section {index}")
        if not names:
            return [], (
                " How many sections CATIA kept could NOT be read back "
                "(GetSectionFromLoft refused index 1 on this object), so the "
                f"count above is the {len(requested)} that were SENT, not a count "
                "read back from the loft. Check the shape before trusting it."
            )
        listed = ", ".join(f"'{name}'" for name in names)
        if len(names) == len(requested):
            return names, (
                f" CATIA's own section list holds {len(names)}: {listed} - read "
                "back with GetSectionFromLoft, so none was silently dropped."
            )
        missing = [name for name in requested if name not in names]
        return names, (
            f" WARNING: {len(requested)} section(s) were sent but CATIA holds only "
            f"{len(names)}: {listed}"
            + (". Not in the loft: " + ", ".join(f"'{name}'" for name in missing)
               if missing else "")
            + ". The volume above is the volume of what it DID build, so do not "
            "take it as agreement with the sections you meant."
        )

    @staticmethod
    def _coupling_warning(facts: dict[str, dict[str, Any]]) -> str:
        """Name the one thing a caller cannot see: a right volume, a wrong shape.

        CATIA pairs loft sections by PARAMETER, so two closed splines sampled
        differently are lofted index-by-index, not geometry-by-geometry: 59
        points against 60 put min y at -10335 mm where the sections' own -6900
        was meant, and the call still answered ok:true with a plausible volume
        (reported 2026-11-07, P2). The point counts come from the sketch record,
        so the mismatch is knowable before anyone opens a screenshot.
        """
        counts = {name: fact["points"] for name, fact in facts.items()
                  if fact.get("points")}
        if len(counts) < 2 or len(set(counts.values())) == 1:
            return ""
        listed = ", ".join(f"'{name}' {count}" for name, count in counts.items())
        return (f" WARNING: the sections do not hold the same number of points "
                f"({listed}). CATIA pairs sections by PARAMETER, so the surface "
                "twists between them even when the volume looks plausible - "
                "measured on B30 2026-11-07: 59 against 60 points bulged the "
                "stern by +49.8% (min y -10335 mm against a nominal -6900) and "
                "this tool answered ok:true. Sample both sections the same way - "
                "same segment counts, same start point, same direction - and "
                "rebuild before trusting the shape.")

    # How many CURVES each recorded drawing call leaves in the sketch. A
    # rectangle is one entry in the record and four curves in the sketch, and
    # that difference is the whole question a loft section asks - counting
    # record entries called a 4-line rectangle "one element" and let the
    # generic error through on exactly the case the reporter hit (2026-11-07,
    # P1). A closed spline is ONE curve: it repeats its first point rather than
    # closing with a line.
    _CURVES_PER_KIND = {"line": 1, "rectangle": 4, "arc": 1, "circle": 1,
                        "ellipse": 1, "spline": 1, "point": 0}

    def _section_facts(self, name: str) -> dict[str, Any] | None:
        """What the sketch record says about one loft section, or None.

        Only sketches drawn in THIS session have a record, and only they can be
        described: ``Sketch`` gives no readable geometry back. ``None`` is
        therefore "not known", never "single curve".
        """
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - no record under a guessed key
            return None
        record = outlines.get(f"{document}::{name}")
        if not record:
            return None
        elements = record.get("elements") or []
        kinds: dict[str, int] = {}
        curves = 0
        points = 0
        for element in elements:
            kind = str(element.get("kind"))
            kinds[kind] = kinds.get(kind, 0) + 1
            curves += self._CURVES_PER_KIND.get(kind, 1)
            count = element.get("points")
            if isinstance(count, int) and not isinstance(count, bool):
                points += count
        return {"elements": len(elements), "curves": curves,
                "kinds": kinds, "points": points}

    @staticmethod
    def _describe_facts(facts: list[tuple[str, dict[str, Any] | None]]) -> str:
        """One line per section that has a record; unknown ones are left out."""
        parts = []
        for name, fact in facts:
            if not fact:
                continue
            kinds = ", ".join(f"{count} {kind}(s)"
                              for kind, count in sorted(fact["kinds"].items()))
            curves = fact["curves"]
            if curves == 1 and set(fact["kinds"]) == {"spline"}:
                curve = "one closed curve"
            elif curves == 1:
                curve = f"one curve ({kinds})"
            else:
                curve = f"{curves} curves ({kinds})"
            points = f", {fact['points']} points" if fact["points"] else ""
            parts.append(f"'{name}' {curve}{points}")
        return "; ".join(parts) if parts else "no drawing record for any section"

    def _section_reference(self, name: str) -> Any:
        """A Reference for a loft section: sketch, GSD curve, or Edge.N / Face.N."""
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()
        cleaned = (name or "").strip()
        if re.fullmatch(r"(Edge|Face|Vertex)\.\d+", cleaned, re.I):
            kind = cleaned.split(".")[0].capitalize()
            index = int(cleaned.split(".")[1])
            return topology_reference(self.conn, body, kind, index).reference
        # A rebuilt sketch is the same profile under a new name, so a section may
        # name it by either - the same rule catia_pad and the sketcher follow
        # (reported 2026-10-28: the resolver reached every tool except this one).
        wanted = [cleaned]
        alias = self._sketch_alias(cleaned)
        if alias and alias != cleaned:
            wanted.append(alias)
        for target in wanted:
            for i in range(1, part.Bodies.Count + 1):
                candidate = part.Bodies.Item(i)
                try:
                    return part.CreateReferenceFromObject(
                        candidate.Sketches.Item(target))
                except Exception:  # noqa: BLE001 - not this body
                    pass
            for i in range(1, part.HybridBodies.Count + 1):
                hb = part.HybridBodies.Item(i)
                for collection in ("HybridShapes", "HybridSketches"):
                    try:
                        element = getattr(hb, collection).Item(target)
                    except Exception:  # noqa: BLE001
                        continue
                    return part.CreateReferenceFromObject(element)
        # ASK THE PART WHAT IT HAS before refusing: a plan written before the run
        # cannot know that `catia_create_sketch` renamed its sketch to 草图.1#2
        # (2026-11-15 report, R3), and "go and query it yourself" turns a naming
        # detail into a round trip. The list is capped - a 200-sketch part does
        # not belong in an error message.
        available: list[str] = []
        for index in range(1, part.Bodies.Count + 1):
            try:
                sketches = part.Bodies.Item(index).Sketches
                for item in range(1, int(sketches.Count) + 1):
                    try:
                        available.append(str(sketches.Item(item).Name))
                    except Exception:  # noqa: BLE001 - one item, not the rest
                        continue
            except Exception:  # noqa: BLE001 - a body without a sketch list
                continue
        for index in range(1, part.HybridBodies.Count + 1):
            holder = part.HybridBodies.Item(index)
            for collection in ("HybridShapes", "HybridSketches"):
                try:
                    items = getattr(holder, collection)
                    for item in range(1, int(items.Count) + 1):
                        available.append(str(items.Item(item).Name))
                except Exception:  # noqa: BLE001 - not this collection
                    continue
        listed = ", ".join(available[:40]) + (
            f" ... and {len(available) - 40} more" if len(available) > 40 else "")
        raise ArgumentRejected(
            f"No sketch or geometrical element named '{name}' to use as a loft "
            "section. What this part actually holds: "
            + (listed if available else "nothing - no sketch and no element")
            + ". catia_list_features (its 'sketches' array) and "
              "catia_gsd_list_elements list the same names. Names are exact: "
              "catia_create_sketch renames a colliding default name to 草图.N#2, "
              "so a plan written before the run can name a sketch that does not "
              "exist - pass catia_create_sketch(name=...) to pin it down."
            + (f" '{cleaned}' was re-created as '{alias}', which is not in the "
               "tree either." if alias and alias != cleaned else "")
        )

    def _delete_body(self, name: str, force: bool = False) -> str:
        """Remove a body from the part, refusing to take features with it.

        ``catia_delete_feature`` cannot do this: it searches ``body.Shapes`` and
        ``body.Sketches``, and a body is not inside a body, so an experimental
        body could only be emptied, never removed (reported 2026-10-25). CATIA
        does allow the deletion through the selection.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        bodies = part.Bodies
        target = None
        names = []
        for i in range(1, bodies.Count + 1):
            body = bodies.Item(i)
            label = str(body.Name)
            names.append(label)
            if label == name:
                target = body
        if target is None:
            raise ArgumentRejected(
                f"No solid body named '{name}'. Bodies: {', '.join(names) or 'none'}."
            )
        if str(target.Name) == str(part.MainBody.Name):
            raise PreconditionRejected(
                f"'{name}' is the MainBody and cannot be deleted: every part needs "
                "one. Delete its features instead, or build the geometry in another "
                "body and leave this one empty."
            )
        try:
            count = target.Shapes.Count
        except Exception:  # noqa: BLE001 - unknown, so do not force
            count = None
        if count and not force:
            raise ArgumentRejected(
                f"Body '{name}' still holds {count} feature(s), and deleting the body "
                "deletes them too. Pass force=true if that is what you want, or "
                "remove the features first with catia_delete_feature."
            )
        before = bodies.Count
        sel = self.conn.hso
        try:
            sel.Clear()
            sel.Add(target)
            sel.Delete()
        finally:
            try:
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass
        self.conn.refresh_display()
        if self.conn.get_active_part_body() is target:  # the handle is gone
            self.conn.active_body = None
        after = part.Bodies.Count
        if after >= before:
            raise CodedError(
                f"CATIA accepted the deletion but '{name}' is still there "
                f"({before} -> {after} bodies). Close the document without saving "
                "and rebuild, or empty the body and leave it."
            , code="DELETE_NOT_CONFIRMED", stage="execute")
        return success_result(
            "catia_delete_body",
            f"Body '{name}' deleted ({before} -> {after} bodies)."
            + (f" Its {count} feature(s) went with it." if count else ""),
            data={"name": name, "bodies_before": before, "bodies_after": after,
                  "features_removed": count},
            modified=True,
        )

    # ────────────────────────────────────────────────────────────
    # Moving a solid body — boundary translate + CloseSurface
    # ────────────────────────────────────────────────────────────

    #: A rigid move changes neither volume nor area; these are the RELATIVE
    #: tolerances those two comparisons use. 1e-6 is a millionth of the body, far
    #: below any real change of shape and far above the double-precision noise of
    #: a measurable (measured 2026-11-23: 90000.0000 vs 90000.0000).
    MOVE_VOLUME_TOL = 1e-6
    #: ... and the centre of gravity has to move by the vector asked for, in mm.
    #: A translation moves it EXACTLY, so this is loose only for the measurable's
    #: own rounding.
    MOVE_COG_TOL = 5e-3

    def _solid_stats(self, part: Any, body: Any
                     ) -> tuple[float | None, float | None, list[float] | None,
                                str]:
        """``(volume_mm3, area_mm2, centre_mm, note)`` for one body's solid."""
        volume, cog, note = self._mass_probe(part, body)
        if volume is None:
            return None, None, None, note or "the body holds no solid to measure"
        area = None
        try:
            doc = part.Parent
            spa = doc.GetWorkbench("SPAWorkbench")
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
            area = float(measurable.Area) * 1e6            # m2 -> mm2
        except Exception:  # noqa: BLE001 - the volume still answers
            area = None
        return volume, area, cog, ""

    def _free_body_name(self, part: Any, wanted: str) -> str:
        """``wanted`` or ``wanted.2``/``.3``… - a name no body or set already has.

        Nothing in CATIA stops two tree nodes from sharing a name, and this
        server has produced duplicates before (see GSDTools._free_name). The
        moved body is meant to be ADDRESSABLE by the reply's own sentence, so the
        name is chosen against the live tree rather than assumed.
        """
        taken = set()
        for collection in (part.Bodies, part.HybridBodies):
            try:
                for index in range(1, collection.Count + 1):
                    taken.add(str(collection.Item(index).Name))
            except Exception:  # noqa: BLE001 - a collection that will not enumerate
                taken.add(str(wanted))
        candidate = str(wanted)
        for index in range(2, 52):
            if candidate not in taken:
                return candidate
            candidate = f"{wanted}.{index}"
        return candidate

    def _default_body(self, part: Any) -> Any:
        """The body a call acts on when no name was given: active, else MainBody.

        ``catia_new_body`` switches the active body, so "the one features are
        going into" is what a caller means by "the body" - but the connection
        remembers no body until something asks, and the MainBody is the only
        answer that always exists.
        """
        try:
            active = self.conn.get_active_part_body()
        except Exception:  # noqa: BLE001 - the MainBody still answers
            active = None
        return active if active is not None else part.MainBody

    def _activate_body_after_move(self, part: Any, moved: Any) -> str:
        """Point the session at the moved body, and say what a read-back proved.

        THE MEASUREMENT AFTER A MOVE WAS THE PRE-MOVE ONE. `catia_move_body` built
        the moved solid in a NEW body and left the session on the source (that is
        what `_hide_node`/`InWorkObject` restoration did), while
        `catia_get_inertia` measures `conn.get_active_part_body()` - so the next
        call answered the source body's centre of gravity, 50 mm away from where
        the caller had just put the solid, with no warning anywhere. Reproduced on
        B30 2026-11-23 (2026-11-23 report, P1-N1): a +50 mm move of a block whose
        centroid was x=10 still read x=10, and only `catia_set_active_body` on the
        new body made it read 60.

        The moved solid is the thing the caller asked for, so the session follows
        it. The assignment is READ BACK rather than assumed: on this build
        InWorkObject can report success while CATIA keeps pointing somewhere else
        (0.3.x, measured), and "the next measurement is the moved one" is a claim
        about state, not about a call returning.
        """
        name = str(getattr(moved, "Name", ""))
        try:
            self.conn.active_body = moved
        except Exception:  # noqa: BLE001 - the note below still has to be honest
            pass
        try:
            part.InWorkObject = moved
        except Exception:  # noqa: BLE001 - reported by the read-back
            pass
        try:
            active = self.conn.get_active_part_body()
            active_name = str(active.Name) if active is not None else ""
        except Exception:  # noqa: BLE001
            active_name = ""
        in_work = self._in_work_name(part)
        if active_name == name:
            return (
                f"The ACTIVE body is now '{name}' (read back: active='{name}'"
                + (f", in_work_object='{in_work}'" if in_work else "")
                + "), so catia_get_inertia measures the MOVED solid. That is the "
                "change that makes the next measurement honest: until 0.3.165 this "
                "call left the session on the source body, and the next "
                "catia_get_inertia answered the PRE-move centre of gravity.")
        return (
            f"The active body is STILL '{active_name or '?'}' - switching to "
            f"'{name}' did not take (read back: active='{active_name}', "
            f"in_work_object='{in_work or '?'}'). The moved solid is real; what is "
            f"wrong is which body the session points at. Call "
            f"catia_set_active_body(name='{name}') before measuring, or "
            "catia_get_inertia will answer the source body's numbers - and they "
            "are the numbers from BEFORE the move.")

    def _hide_node(self, node: Any) -> bool | None:
        """Hide one tree node; ``True``/``False`` from the read-back, None if it
        could not even be asked. SetShow(0) shows and SetShow(1) hides here."""
        sel = self.conn.hso
        try:
            sel.Clear()
            sel.Add(node)
            sel.VisProperties.SetShow(1)
            try:
                state = sel.VisProperties.GetShow()
            except Exception:  # noqa: BLE001 - hiding still happened
                return None
            if isinstance(state, (tuple, list)):
                return bool(state[1]) if len(state) > 1 else bool(state[0])
            return bool(state)
        except Exception:  # noqa: BLE001
            return None
        finally:
            try:
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass

    def _move_body(self, args: dict[str, Any]) -> str:
        """Move a whole solid body, and prove the shape came with it unchanged.

        The 2026-11-23 report (P1-4) lost two full rebuilds of a 15-feature part
        to a first pad being 5 mm out, and asked for exactly this call: "with
        only this, one call would have fixed it".

        There is no solid transform in V5's automation API, and the three routes
        tried on B30 2026-11-23 all failed in their own way:

        * ``Part``/``Body``/``Shape`` declare no move/translate/position member
          (TypeInfo, 29/41 members read out by name — the earlier "0 members"
          reading came from calling GetDocumentation, which raises here);
        * ``ShapeFactory.AddNewTranslate2(distance)`` and
          ``AddNewAxisToAxis2(ref, target)`` DO return a feature
          (``平移.1`` / ``定位变换.1`` appended to ``body.Shapes``), but that
          feature rebuilds nowhere: ``UpdateObject`` and ``part.Update`` both
          fail on the body, on the pad, and with the body in the selection, and
          the object exposes no ``Distance``/``Vector``/``ElemToTranslate`` to
          set, so the missing argument cannot be supplied;
        * GSD's ``AddNewTranslate(bodyRef, direction, distance)`` is accepted and
          produces the body's BOUNDARY - measured: Area 13450.0000 mm2 (the
          solid's own), Volume raises, part volume unchanged.

        So the boundary is what this tool moves, and ``CloseSurface`` turns it
        back into a solid. Measured on B30 2026-11-23: a 25 x 45 x 80 block moved
        5 mm in x gives V 90000.0000 / A 13450.0000 (both unchanged, to six
        decimals) with the centre of gravity at (17.5000, 22.5000, 40.0000) -
        exactly (12.5, 22.5, 40) + (5, 0, 0); a body with a through hole
        83716.8147 -> 83716.8147; two disjoint pads in one body 102000.0000 ->
        102000.0000 with the envelope x 0..110 -> 0..120; a filleted block
        44690.9734 -> 44690.9734. Three of those four are the cases where a
        careless version would have lost material silently, which is why the
        checks below are refusals and not warnings.

        The costs, in the reply as well as here: the moved body is a dead solid
        (one CloseSurface), it lands in a NEW body because a CloseSurface in the
        same body as the surface it closes is circular and fails to update, the
        source body keeps every feature (hidden by default so the picture and the
        mesh envelope show one solid), and a feature that referenced the old
        body's faces does not move.
        """
        self.conn.ensure_connected()
        delta = (float(args.get("dx") or 0.0), float(args.get("dy") or 0.0),
                 float(args.get("dz") or 0.0))
        distance = math.sqrt(sum(component * component for component in delta))
        if distance <= 1e-9:
            raise ArgumentRejected(
                "dx, dy and dz are all zero, so there is nothing to move. Pass at "
                "least one non-zero component in millimetres.",
                code="BAD_ARGUMENT", stage="validate", modified=False)

        part, target_note = self._target_part(args.get("document"), activate=True)
        body = (self._body_named(part, str(args["name"])) if args.get("name")
                else self._default_body(part))
        body_name = str(body.Name)
        volume_before, area_before, cog_before, why = self._solid_stats(part, body)
        if volume_before is None:
            raise PreconditionRejected(
                f"'{body_name}' has no solid to move: {why}. A body that only "
                "holds sketches or surfaces has nothing to translate - nothing "
                "was changed.",
                code="BODY_HAS_NO_SOLID", stage="validate", modified=False,
                next_actions=[
                    "catia_list_bodies shows each body's volume and feature count",
                    "if the geometry is in a geometrical set, it is a surface: "
                    "catia_gsd_translate moves that on its own",
                ])

        wanted_body = str(args.get("new_body_name") or f"{body_name}_MOVED")
        moved_name = self._free_body_name(part, wanted_body)
        geoset_name = self._free_body_name(part, f"{body_name}_MOVE")
        features_before = []
        try:
            features_before = [str(shape.Name) for shape in body.Shapes]
        except Exception:  # noqa: BLE001 - the count is a courtesy
            features_before = []

        factory = part.HybridShapeFactory
        saved_in_work = getattr(part, "InWorkObject", None)
        translate = None
        closed = None
        try:
            direction = factory.AddNewDirectionByCoord(
                *(component / distance for component in delta))
            geoset = part.HybridBodies.Add()
            geoset.Name = geoset_name
            geoset.AppendHybridShape(direction)
            direction.Name = f"{geoset_name}_dir"
            part.UpdateObject(direction)

            translate = factory.AddNewTranslate(
                part.CreateReferenceFromObject(body), direction, distance)
            geoset.AppendHybridShape(translate)
            translate.Name = f"{geoset_name}_TRANS"
            part.UpdateObject(translate)

            moved = part.Bodies.Add()
            moved.Name = moved_name
            part.InWorkObject = moved
            closed = part.ShapeFactory.AddNewCloseSurface(
                part.CreateReferenceFromObject(translate))
            part.UpdateObject(closed)
        except Exception as exc:  # noqa: BLE001 - the leftovers are named below
            reason = str(exc).splitlines()[0][:200]
            try:
                part.InWorkObject = saved_in_work
            except Exception:  # noqa: BLE001
                pass
            raise CodedError(
                f"CATIA refused to build the moved solid for '{body_name}': "
                f"{reason}. The translate step is the one that usually refuses, "
                "and it does so when the body's boundary cannot be built as a "
                "closed shell - a body with an open surface in it, or one whose "
                f"last feature is broken. Leftovers in the tree: geometrical set "
                f"'{geoset_name}'"
                + (f" and body '{moved_name}'" if closed is None and translate else "")
                + ". Nothing of the original geometry was changed.",
                code="MOVE_FAILED", stage="execute", modified=True,
                data={"body": body_name, "geoset": geoset_name,
                      "moved_body": moved_name if translate else None,
                      "volume_before_mm3": round(volume_before, 4)},
                next_actions=[
                    "catia_delete_feature(names=['" + geoset_name + "_TRANS', "
                    "'" + geoset_name + "_dir']) removes the leftovers",
                    "catia_diagnose reports a body whose last feature fails to "
                    "update",
                ])
        finally:
            try:
                part.InWorkObject = saved_in_work
            except Exception:  # noqa: BLE001
                pass

        volume_after, area_after, cog_after, after_why = self._solid_stats(
            part, part.Bodies.Item(moved_name))
        if volume_after is None:
            raise CodedError(
                f"The moved solid was built in body '{moved_name}' but cannot be "
                f"measured: {after_why}. Do not use it - the source body "
                f"'{body_name}' is untouched.",
                code="MOVE_UNVERIFIED", stage="execute", modified=True,
                data={"body": body_name, "moved_body": moved_name})

        problems = []
        if abs(volume_after - volume_before) > self.MOVE_VOLUME_TOL * max(
                1.0, volume_before):
            problems.append(
                f"volume {volume_before:.4f} -> {volume_after:.4f} mm3")
        if (area_before is not None and area_after is not None
                and abs(area_after - area_before) > self.MOVE_VOLUME_TOL * max(
                    1.0, area_before)):
            problems.append(f"area {area_before:.4f} -> {area_after:.4f} mm2")
        if cog_before and cog_after:
            moved_by = [cog_after[index] - cog_before[index] for index in range(3)]
            if any(abs(moved_by[index] - delta[index]) > self.MOVE_COG_TOL
                   for index in range(3)):
                problems.append(
                    "centre of gravity moved ("
                    + ", ".join(f"{value:.4f}" for value in moved_by)
                    + ") mm, not (" + ", ".join(f"{value:.4f}" for value in delta)
                    + ")")
        if problems:
            raise CodedError(
                f"The move was built but is NOT RIGID: "
                + "; ".join(problems)
                + ". A translate that changes the volume or the area has changed "
                f"the shape, so it is refused rather than reported as a move. The "
                f"result is in body '{moved_name}' and the source '{body_name}' is "
                "untouched - delete the moved body if you do not want it.",
                code="MOVE_NOT_RIGID", stage="execute", modified=True,
                data={"body": body_name, "moved_body": moved_name,
                      "delta": list(delta),
                      "volume_before_mm3": round(volume_before, 4),
                      "volume_after_mm3": round(volume_after, 4),
                      "area_before_mm2": None if area_before is None
                      else round(area_before, 4),
                      "area_after_mm2": None if area_after is None
                      else round(area_after, 4)})

        surface_hidden = self._hide_node(translate) if translate is not None else None
        hide_wanted = bool(args.get("hide_source", True))
        source_hidden = self._hide_node(body) if hide_wanted else None
        # THE SESSION FOLLOWS THE SOLID (0.3.165). See _activate_body_after_move:
        # without this the very next catia_get_inertia answered the source body,
        # i.e. the geometry as it was BEFORE the move.
        activate_note = self._activate_body_after_move(
            part, part.Bodies.Item(moved_name))
        self.conn.refresh_display()

        feature_names = []
        try:
            feature_names = [str(shape.Name)
                             for shape in part.Bodies.Item(moved_name).Shapes]
        except Exception:  # noqa: BLE001
            feature_names = []

        moved_by = ([cog_after[index] - cog_before[index] for index in range(3)]
                    if cog_before and cog_after else list(delta))
        reply = (
            f"Moved '{body_name}' by ("
            + ", ".join(f"{value:.4f}" for value in delta)
            + f") mm. The solid is now in body '{moved_name}'"
            + (f" (feature(s): {', '.join(feature_names)})" if feature_names else "")
            + ".\n"
            + activate_note + "\n"
            "WHY IT IS BUILT THIS WAY: CATIA V5 has no transform for a solid. "
            "Part, Body and Shape declare no move/translate/position member; "
            "ShapeFactory's AddNewTranslate2 and AddNewAxisToAxis2 return a feature "
            "that rebuilds nowhere and exposes nothing to set; and GSD's translate "
            "on a body gives its boundary (area equal to the solid's, volume "
            "absent). So the boundary was translated and closed back into a solid "
            "- which is a rigid motion, and is checked as one.\n"
            "CHECKED: volume "
            + f"{volume_before:.4f} -> {volume_after:.4f} mm3"
            + (f", area {area_before:.4f} -> {area_after:.4f} mm2"
               if area_before is not None and area_after is not None else "")
            + ", centre of gravity moved ("
            + ", ".join(f"{value:.4f}" for value in moved_by)
            + ") mm. A move that changed the volume or the area would have been "
            "refused as MOVE_NOT_RIGID.\n"
            "WHAT THIS COSTS: the result is a DEAD SOLID - geometry only, no "
            "sketch, pad or fillet history. The source body is still in the tree "
            "with its "
            f"{len(features_before)} feature(s)"
            + ("" if not hide_wanted else
               " and is now HIDDEN, so the view and the mesh envelope show one "
               "solid; pass hide_source=false to keep both visible"
               if source_hidden else
               " and the hide was REFUSED, so both solids are on screen"
               if source_hidden is False else
               " and whether it is hidden could not be read back")
            + ("" if hide_wanted else
               "; it is still VISIBLE, so the part currently holds both solids "
               "and any envelope you measure covers both")
            + f". Any feature that referenced '{body_name}'s faces did not move. "
            f"The translated surface stays in geometrical set '{geoset_name}' "
            "because the closed solid depends on it"
            + ("." if surface_hidden is not False else
               ", and it is still VISIBLE.")
            + (f" {target_note}." if target_note else "")
        )
        return success_result(
            "catia_move_body",
            reply,
            data={
                "body": str(body_name),
                "source_body": str(body_name),
                "geoset_name": str(geoset_name),
                "volume_before_mm3": volume_before,
                "volume_after_mm3": volume_after,
                "area_before_mm2": area_before,
                "area_after_mm2": area_after,
                "cog_delta_mm": list(moved_by),
                "source_hidden": source_hidden,
            },
            modified=True,
        )

    # ────────────────────────────────────────────────────────────
    # Reordering — the answer is "this build cannot", with the plan
    # ────────────────────────────────────────────────────────────

    #: Whole WORDS that would make a reorder possible: a member called
    #: MoveFeature or SetOrder counts, and a name that merely contains those
    #: letters does not. Substring matching was the first version and the real
    #: interfaces shot it down on the first run: Selection declares Remove and
    #: Remove2 (which contain "move") and Body declares OrderedGeometricalSets
    #: (which contains "order"), so the tool announced "an ordering member now
    #: exists" about a build that has none. A name is not a capability, and a
    #: substring is not even a name.
    ORDER_MEMBER_WORDS = ("reorder", "move", "insert", "sort", "swap", "order")

    #: ... minus the ones whose NAME matches but whose meaning does not.
    #: InsertHybridShape is the whole reason this exists: "insert" is in its
    #: name, but it inserts a geometrical (GSD) element into a body - it cannot
    #: put a solid feature at a position, and on this build it refuses one
    #: outright ("方法 InsertHybridShape 失败", measured 0.3.162). Counting it as
    #: an ordering member would have turned the force report into "an ordering
    #: member now exists", which is the opposite of what was measured.
    ORDER_MEMBER_EXEMPT = {
        "InsertHybridShape": ("inserts a GSD element into a body, not a feature "
                              "into its history - and it refuses a solid"),
    }

    @staticmethod
    def _member_words(member: str) -> set[str]:
        """The CamelCase words of a member name, lower-cased.

        ``Remove`` -> {remove}; ``OrderedGeometricalSets`` ->
        {ordered, geometrical, sets}; ``MoveFeature`` -> {move, feature}. That
        distinction is the whole point: only a WHOLE word is evidence.
        """
        return {word.lower()
                for word in re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+",
                                       member)}

    def _declared_members(self, obj: Any) -> tuple[list[str], str]:
        """Every member the interface declares; ``(names, note)``.

        ``GetFuncDesc(i).GetDocumentation(-1)`` raises for EVERY member on this
        build: an enumeration through it reports 0 members for an interface that
        declares 110 (found in 0.3.162 while looking for a solid translate, and
        only caught because the count looked impossible). The names come from
        ``GetNames(memid)``.
        """
        try:
            info = obj._oleobj_.GetTypeInfo()
            count = info.GetTypeAttr().cFuncs
        except Exception as exc:  # noqa: BLE001 - reported in the note
            return [], f"{type(exc).__name__}: {str(exc).splitlines()[0][:70]}"
        names: list[str] = []
        for index in range(count):
            try:
                desc = info.GetFuncDesc(index)
                found = info.GetNames(desc.memid)
            except Exception:  # noqa: BLE001 - some entries are not callable
                continue
            if found:
                names.append(found[0])
        return names, ""

    def _feature_position(self, part: Any, name: str
                          ) -> tuple[Any, list[str], int]:
        """``(body, feature names in tree order, 1-based index)`` for a feature.

        Raises ``FEATURE_NOT_FOUND`` listing the body's own features, because
        "not found" without the list is the report's "feature names drift" all
        over again.
        """
        seen: list[str] = []
        for body_index in range(1, part.Bodies.Count + 1):
            body = part.Bodies.Item(body_index)
            order: list[str] = []
            try:
                for index in range(1, body.Shapes.Count + 1):
                    order.append(str(body.Shapes.Item(index).Name))
            except Exception:  # noqa: BLE001 - an unreadable body is skipped
                continue
            for index, label in enumerate(order, start=1):
                if label == name:
                    return body, order, index
            if order:
                seen.append(f"{body.Name}: {', '.join(order)}")
        raise CodedError(
            f"No feature named '{name}' in '{part.Name}'. "
            + ("Features: " + " | ".join(seen) + ". " if seen else
               "The part holds no solid features. ")
            + "Nothing was reordered and nothing was changed.",
            code="FEATURE_NOT_FOUND", stage="validate", modified=False,
            next_actions=[
                "catia_list_features shows every feature in tree order, with "
                "the body it belongs to",
            ])

    def _reorder_feature(self, args: dict[str, Any]) -> str:
        """Refuse to move a feature, with the plan and with the measurement.

        The 2026-11-23 report (P1-4, third suggestion) asked for this tool after
        its 15-feature part had one feature in the wrong place. The tool exists
        now because the NAME is worked out if a caller needs it - but the honest
        answer on this build is that an existing feature cannot be moved, and the
        refusal says so in 0 ms with ``modified: false`` rather than sending
        something to CATIA that cannot work.

        What was measured on B30 2026-11-23 (11 probes, scripts/):
        ``b30_v0499_reorder_probe.py`` - the Shapes collection declares 25
        members (Item, Count, _NewEnum, GetBoundary, Parent: no Insert, Move or
        Remove), a Shape 41, a Body 29 (only InsertHybridShape, which refuses a
        solid - see 0.3.162), a Part 54, the Selection 46, the Application 82;
        ``probe2`` - Selection.Copy/Paste work but a pasted feature is APPENDED:
        with the in-work object on the pad, ``凹槽.2`` still landed at index 3
        with volume and area unchanged;
        ``probe4`` - ``Part.InWorkObject`` DOES place a NEW feature at a chosen
        position (``[凸台.1, 凹槽.2, 凹槽.1]``), and that feature stays inert
        until a full ``part.Update()`` (volume 87738.0533 after UpdateObject,
        85476.1066 after Update).

        So insertion is a create-time property, and moving an existing feature
        has no route at all. ``force: true`` re-reads the interfaces and reports
        what is there now, without touching anything.
        """
        self.conn.ensure_connected()
        part, note = self._target_part(args.get("document"), activate=False)
        name = str(args["feature"])
        body, order, current = self._feature_position(part, name)

        choices = [key for key in ("before", "after", "index")
                   if args.get(key) is not None]
        if args.get("last"):
            choices.append("last")
        if len(choices) != 1:
            raise ArgumentRejected(
                f"Say where '{name}' should go: exactly one of before=<feature>, "
                f"after=<feature>, index=<1..{len(order)}> or last=true. Got "
                f"{', '.join(choices) or 'none'}. Nothing was changed.",
                code="BAD_ARGUMENT", stage="validate", modified=False)

        rest = [label for label in order if label != name]
        if choices[0] == "last":
            position = len(rest)
        elif choices[0] == "index":
            wanted = int(args["index"])
            if not 1 <= wanted <= len(order):
                raise ArgumentOutOfRange(
                    f"index={wanted} is outside 1..{len(order)} - '{body.Name}' "
                    f"holds {len(order)} feature(s): {', '.join(order)}.",
                    code="INDEX_OUT_OF_RANGE", stage="validate", modified=False)
            position = wanted - 1
        else:
            anchor = str(args[choices[0]])
            if anchor == name:
                raise ArgumentRejected(
                    f"'{name}' cannot be put {choices[0]} itself.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            if anchor not in rest:
                # Either it does not exist, or it belongs to another body - and
                # those are different answers, so they are measured separately.
                other_body = None
                for body_index in range(1, part.Bodies.Count + 1):
                    candidate = part.Bodies.Item(body_index)
                    if str(candidate.Name) == str(body.Name):
                        continue
                    for index in range(1, candidate.Shapes.Count + 1):
                        if str(candidate.Shapes.Item(index).Name) == anchor:
                            other_body = str(candidate.Name)
                            break
                    if other_body:
                        break
                if other_body:
                    raise PreconditionRejected(
                        f"'{anchor}' is in body '{other_body}' and '{name}' is in "
                        f"'{body.Name}'. A feature can only be ordered inside its "
                        "own body's history; nothing was changed.",
                        code="TARGET_IN_OTHER_BODY", stage="validate",
                        modified=False)
                raise CodedError(
                    f"No feature named '{anchor}' in body '{body.Name}'. "
                    f"Features there: {', '.join(order)}. Nothing was changed.",
                    code="FEATURE_NOT_FOUND", stage="validate", modified=False)
            position = rest.index(anchor) + (1 if choices[0] == "after" else 0)

        resulting = rest[:position] + [name] + rest[position:]
        target = resulting.index(name) + 1

        if resulting == order:
            msg = (
                f"'{name}' is already at position {current} of {len(order)} in "
                f"'{body.Name}', and the order that was asked for is the order it "
                f"has: {', '.join(order)}. Nothing was changed."
                + (f" {note}." if note else ""))
            return success_result(
                "catia_reorder_feature",
                msg,
                data={"feature_name": str(name), "body": str(body.Name), "position": current, "changed": False},
                modified=False,
            )

        if args.get("force"):
            return self._wrap_ok(
                "catia_reorder_feature",
                self._reorder_capability_report(part, body, name, order, resulting),
                data={"feature_name": str(name), "body": str(body.Name), "changed": False},
                modified=False,
            )

        raise CodedError(
            f"'{name}' cannot be moved: THIS BUILD HAS NO REORDER, and this is a "
            "refusal before CATIA was asked, so nothing was changed. The plan "
            f"would have been position {current} -> {target} of {len(order)}: "
            f"{', '.join(order)} -> {', '.join(resulting)}. "
            "Measured on B30 2026-11-23: the Shapes collection declares 25 "
            "members (Item, Count, _NewEnum, GetBoundary, Parent - no Insert, "
            "Move or Remove), a Shape 41, a Body 29, a Part 54, the Selection 46 "
            "and the Application 82, and none of them has an ordering member. "
            "Selection.Copy/Paste DO work, but a pasted feature is APPENDED: with "
            "the in-work object set to the first feature, the copy still landed "
            "at the end of the tree, volume and area unchanged. "
            "Part.InWorkObject is the only ordering control that works and it "
            "places a NEW feature (measured: [凸台.1, 凹槽.2, 凹槽.1]) - and even "
            "then the feature stays inert until a full part.Update() (volume "
            "87738.0533 after UpdateObject, 85476.1066 after Update). Moving an "
            "existing feature has no route on this build.",
            code="UNSUPPORTED_CAPABILITY", stage="validate", modified=False,
            data={
                "feature": name,
                "body": str(body.Name),
                "current_index": current,
                "target_index": target,
                "order": order,
                "resulting_order": resulting,
                "moved": False,
            },
            next_actions=[
                "Rebuild the tail: catia_list_features shows the order, "
                "catia_delete_feature removes the features that must come after "
                "the insertion point, and they are re-created from their own "
                "sketches - that is the only way to change an order on this build",
                "A wrong DEPTH is not a reorder: catia_edit_pad changes it in "
                "place and the tree survives",
                "A wrong POSITION with features still built after it: delete it "
                "(catia_delete_feature), draw it again, and put it back where it "
                "belongs with insert_after - the tail is rebuilt but the history "
                "stays. catia_move_body is the OTHER answer: it moves the solid "
                "rigidly but returns a DEAD SOLID (one CloseSurface, no sketch, "
                "pad or fillet history) in a new body, so use it only when there "
                "is nothing downstream to lose",
                "Pass force: true to re-read this build's interfaces and see "
                "whether an ordering member has appeared since",
            ])

    def _reorder_capability_report(self, part: Any, body: Any, name: str,
                                   order: list[str],
                                   resulting: list[str]) -> str:
        """``force: true`` - what the interfaces declare NOW, nothing changed."""
        rows: list[str] = []
        hits: list[str] = []
        probes = (("Body.Shapes", body.Shapes),
                  ("Shape", body.Shapes.Item(1) if len(order) else None),
                  ("Body", body),
                  ("Part", part),
                  ("Selection", getattr(self.conn, "hso", None)))
        for label, obj in probes:
            if obj is None:
                continue
            names, error = self._declared_members(obj)
            if error:
                rows.append(f"{label}: could not be read ({error})")
                continue
            ordering = [member for member in names
                        if self._member_words(member)
                        & set(self.ORDER_MEMBER_WORDS)]
            exempt = [member for member in ordering
                      if member in self.ORDER_MEMBER_EXEMPT]
            ordering = [member for member in ordering
                        if member not in self.ORDER_MEMBER_EXEMPT]
            rows.append(f"{label}: {len(names)} member(s), ordering: "
                        + (", ".join(ordering) if ordering else "NONE")
                        + "".join(f" (not {member}: "
                                  f"{self.ORDER_MEMBER_EXEMPT[member]})"
                                  for member in exempt))
            hits.extend(f"{label}.{member}" for member in ordering)
        verdict = (
            f"An ordering member now exists ({', '.join(hits)}), so this build "
            "may have changed since 0.3.163 - but this tool has no code path for "
            "it, and nothing was attempted."
            if hits else
            "No ordering member is declared anywhere, so the verdict stands: an "
            "existing feature cannot be moved on this build."
        )
        return (
            f"REORDER CAPABILITY on '{part.Name}' (nothing was changed): "
            + "; ".join(rows) + f". {verdict} The plan for '{name}' would take it "
            f"from position {order.index(name) + 1} to "
            f"{resulting.index(name) + 1} of {len(order)}: "
            f"{', '.join(resulting)}. Rebuild the tail instead - "
            "catia_delete_feature then re-create, with catia_list_features giving "
            "the order."
        )

    def _new_body(self, name: str | None = None) -> str:
        """Create a solid body and route subsequent features into it."""
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        bodies = part.Bodies
        before = bodies.Count
        body = bodies.Add()
        if name:
            try:
                body.Name = name
            except Exception:
                # CATIA refuses some names; the default one is still usable.
                pass
        self.conn.active_body = body
        try:
            part.InWorkObject = body
        except Exception:
            pass
        self.conn.refresh_display()
        return success_result(
            "catia_new_body",
            f"Solid body '{body.Name}' created and made active "
            f"({before} -> {bodies.Count} bodies). Later features go into it.",
            data={"name": str(body.Name), "bodies_before": before,
                  "bodies_after": int(bodies.Count)},
            modified=True,
        )

    def _set_active_body(self, name: str) -> str:
        """Route later features into an existing body.

        catia_new_body only ever moves forward. A part with several solids -
        the drone body is 9 - needs to come back to a body it already left, and
        without that the second body is the last one you can build.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        bodies = part.Bodies
        body = None
        for i in range(1, bodies.Count + 1):
            candidate = bodies.Item(i)
            if str(candidate.Name) == name:
                body = candidate
                break
        if body is None and str(name).strip().lower() == "partbody":
            try:
                body = part.MainBody
            except Exception:  # noqa: BLE001
                body = None
        if body is None:
            names = ", ".join(str(bodies.Item(i).Name) for i in range(1, bodies.Count + 1))
            raise ArgumentRejected(
                f"No solid body named '{name}'. Bodies: {names or 'none'}."
            )
        self.conn.active_body = body
        try:
            part.InWorkObject = body
        except Exception:
            pass
        # Read the assignment back. Setting InWorkObject reports no error while
        # CATIA keeps pointing somewhere else (reported 2026-10-26: after a rolled
        # back pad the status line still said "in_work_object=Datum_xy_20" even
        # though this call had just claimed the body), and a Part Design factory
        # called with a datum plane in work fails with a bare "method failed" -
        # the exact shape the diagnostic reports blame on the sketch.
        in_work = self._in_work_name(part)
        self.conn.refresh_display()
        if in_work and in_work != str(body.Name):
            return success_result(
                "catia_set_active_body",
                f"Body '{body.Name}' is now active ({body.Shapes.Count} feature(s)) "
                f"and later features go into it, but CATIA still reports "
                f"in_work_object='{in_work}'. Re-run this call, or close the "
                "sketch that is still in edition (catia_close_sketch) - a Part "
                "Design factory called with anything but a body in work fails with "
                "a bare 'method failed'.",
                data={"name": str(body.Name), "features": int(body.Shapes.Count),
                      "in_work_object": in_work, "in_work_matches": False},
                modified=True,
            )
        return success_result(
            "catia_set_active_body",
            f"Body '{body.Name}' is now active ({body.Shapes.Count} feature(s)). "
            "Later pad / pocket / hole / fillet features go into it.",
            data={"name": str(body.Name), "features": int(body.Shapes.Count),
                  "in_work_object": in_work or str(body.Name),
                  "in_work_matches": True},
            modified=True,
        )

    @staticmethod
    def _in_work_name(part: Any) -> str:
        """Name of part.InWorkObject, or '' when it cannot be read."""
        try:
            return str(part.InWorkObject.Name)
        except Exception:  # noqa: BLE001
            return ""

    def _list_bodies(self) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        bodies = part.Bodies
        spa = self._topo_measure(part)
        sel = self.conn.hso
        try:
            active_name = str(self.conn.get_active_part_body().Name)
        except Exception:
            active_name = ""

        out = []
        total_volume = 0.0
        visible_volume = 0.0
        hidden_volume = 0.0
        total_faces = 0
        total_excluded = 0
        for i in range(1, bodies.Count + 1):
            body = bodies.Item(i)
            entry: dict[str, Any] = {
                "index": i,
                "name": body.Name,
                "features": body.Shapes.Count,
                "active": str(body.Name) == active_name,
            }
            # IS THIS BODY SHOWN? The member does not exist - measured on B30
            # 2026-11-23, Body.Visible / .Show / .IsVisible / .Hidden all raise
            # "Item.X" - so the reading is the one catia_set_visibility already
            # uses: select the body and ask VisProperties.GetShow, which answers
            # (0, 1) hidden and (0, 0) shown. The 2026-11-23 report (P1-N1) needed
            # it because a hidden body still holds volume: after catia_move_body
            # the source is hidden and the part holds 6000 + 6000, and a total
            # alone reads like "this part is 12 cm3".
            try:
                sel.Clear()
                sel.Add(body)
                state = sel.VisProperties.GetShow()
                entry["visible"] = not bool(state[1])
            except Exception:  # noqa: BLE001 - an unreadable state is not "shown"
                entry["visible"] = None
            finally:
                try:
                    sel.Clear()
                except Exception:  # noqa: BLE001
                    pass
            # An empty body has nothing to measure; that is normal for a freshly
            # created one, not an error.
            if body.Shapes.Count:
                if spa is not None:
                    try:
                        measurable = spa.GetMeasurable(
                            part.CreateReferenceFromObject(body))
                        volume = measurable.Volume * 1e9
                        entry["volume_mm3"] = round(volume, 1)
                        total_volume += volume
                        if entry.get("visible") is False:
                            hidden_volume += volume
                        elif entry.get("visible") is True:
                            visible_volume += volume
                    except Exception:
                        pass
                try:
                    # Same definition of "face of the solid" as
                    # catia_measure_topology: the Face search also returns the
                    # datum planes' own borders, so counting sel.Count reported
                    # 191 on a body where measure_topology said 186 - the same
                    # class of bug as the old edge-count split (reported
                    # 2026-10-24, third release of this family).
                    sel.Clear()
                    sel.Add(body)
                    search_topology(sel, "Face")
                    raw = sel.Count
                    faces = len(topology_cells(self.conn, body, "Face"))
                    entry["faces"] = faces
                    total_faces += faces
                    if raw != faces:
                        entry["faces_excluded"] = raw - faces
                        total_excluded += raw - faces
                except Exception:
                    pass
                finally:
                    try:
                        sel.Clear()
                    except Exception:
                        pass
            out.append(entry)

        if not out:
            return success_result(
                "catia_list_bodies",
                "No solid bodies in the active part",
                data={"bodies": [], "count": 0},
                modified=False,
            )
        # The part's volume is the sum of its bodies, which is what a spec means
        # by "several solids that interpenetrate, Merge = false".
        payload = {
            "bodies": out,
            "count": len(out),
            # total_volume_mm3 stays "every body", because that is what a part
            # with several solids MEANS (Merge = false) and a caller summing it
            # must keep working. What the 2026-11-23 report (P1-N1) ran into is
            # that a hidden body keeps its volume, so after catia_move_body the
            # total is the source PLUS the moved copy and reads like the part
            # doubled. Both halves are published now, and the note below fires
            # exactly in that case.
            "total_volume_mm3": round(total_volume, 1),
            "visible_volume_mm3": round(visible_volume, 1),
            "hidden_volume_mm3": round(hidden_volume, 1),
            "total_faces": total_faces,
        }
        if hidden_volume > 0:
            payload["volume_note"] = (
                f"{hidden_volume:.1f} mm3 of the total sits in body(ies) that are "
                "HIDDEN. Hiding a body does not suppress it: CATIA keeps it in the "
                "part's mass properties, and catia_get_inertia measures only the "
                "ACTIVE body - so total_volume_mm3 here and volume_mm3 there "
                "answer two different questions. This is what catia_move_body "
                "leaves behind (the source keeps its features and is hidden, the "
                "moved solid is a new body); delete the source body if you meant "
                "to replace it, and read visible_volume_mm3 for the solid you can "
                "see.")
        # A STALE HANDLE IS NOT A SILENT "NO ACTIVE BODY" (0.3.95). A boolean
        # consumes its tool body; with conn.active_body still pointing at the
        # consumed one, every entry above reads active:false and the caller is
        # left holding three bodies and no idea where the next feature lands
        # (reported 2026-11-10, P2-3: 「全部 active: false，且没有任何一个叫
        # 几何体.5 的 body 被列出」).
        payload["active_body"] = active_name or None
        if active_name and not any(entry["active"] for entry in out):
            payload["active_body_missing"] = True
            payload["active_body_note"] = (
                f"the session's active body is '{active_name}', which is NOT in "
                "this list - a boolean consumes its tool body, and the handle was "
                "left on the consumed one. Nothing here says which body the next "
                "feature would go into; pick one with "
                "catia_set_active_body(name=...).")
        # WHOSE NUMBERS THESE ARE (0.3.93). A part whose update failed keeps
        # answering with the last valid volume and face count - no error, no
        # stale flag, just numbers that describe the state BEFORE the change the
        # caller just made. The 2026-11-10 report trusted 168607.5 mm3 twice on a
        # part that could not update at all. Only this server knows its own update
        # results, so that is what it says; CATIA itself gives no hint.
        part_error = getattr(self.conn, "part_in_error", None)
        if part_error:
            payload = {
                "stale": True,
                "stale_because": ("the last full update of this part failed: "
                                 + str(part_error).splitlines()[0][:160]),
                **payload,
                "stale_note": (
                    "CATIA keeps answering with the last valid volume and face "
                    "count while the tree is in error, so the numbers above may "
                    "describe the state BEFORE the change that broke it. Run "
                    "catia_update_part to see what fails; if a boolean or feature "
                    "just answered success, do not trust that until it does."),
            }
        if total_excluded:
            payload["faces_note"] = (
                f"{total_excluded} face(s) the search also returns are datum-plane "
                "borders or sketch wires, and are excluded here exactly as in "
                "catia_measure_topology and catia_list_faces - the counts agree.")
        return success_result(
            "catia_list_bodies",
            f"{len(payload.get('bodies') or [])} solid body(ies) in the active part.",
            data=payload,
            modified=False,
        )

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

    def _boolean(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        operation = args["operation"]
        method = self._BOOLEAN_METHODS[operation]
        bodies = part.Bodies

        try:
            tool = bodies.Item(args["tool_body"])
        except Exception:
            names = ", ".join(str(bodies.Item(i).Name)
                              for i in range(1, bodies.Count + 1))
            raise ArgumentRejected(
                f"No body named '{args['tool_body']}'. Bodies: {names or 'none'}."
            ) from None

        if args.get("target_body"):
            # ALIASES, because the body a part is born with is called whatever the
            # INSTALLATION calls it ('零件几何体' on a Chinese B30) and the 2026-11-19
            # report had to run catia_list_bodies purely to learn that string.
            # Only the two names a caller can mean without ambiguity are aliases;
            # anything else is still a name and is looked up as one.
            wanted = str(args["target_body"]).strip()
            alias = wanted.lower()
            if alias in ("active", "current"):
                target = self.conn.get_active_part_body()
            elif alias in ("first", "main", "mainbody", "partbody"):
                target = part.MainBody
            else:
                try:
                    target = bodies.Item(wanted)
                except Exception:
                    raise ArgumentRejected(
                        f"No body named '{wanted}'."
                    ) from None
        else:
            # Default target is "the other body". The active body is the usual
            # answer (you just built the tool body), but when the tool body IS
            # the active one, MainBody is the only sensible survivor.
            active = self.conn.get_active_part_body()
            if str(active.Name) != str(tool.Name):
                target = active
            elif str(part.MainBody.Name) != str(tool.Name):
                target = part.MainBody
            else:
                raise ArgumentRejected(
                    f"'{tool.Name}' is the only candidate; pass target_body "
                    f"explicitly to say which body should survive."
                )

        if str(tool.Name) == str(target.Name):
            raise ArgumentRejected(
                "tool_body and target_body are the same body - a boolean needs two."
            )

        # THE NAME THE CALLER USED, KEPT APART FROM CATIA'S (0.3.95). A tool body
        # consumed by the boolean answers with an internal name afterwards
        # ('TouchTool' read back as '几何体.5'), and a message that silently
        # swaps them reads like a different body was operated on (reported
        # 2026-11-10, P2-2).
        requested_tool = str(args["tool_body"])
        tool_names_note = ("" if requested_tool == str(tool.Name) else
                           f" (CATIA now calls it '{tool.Name}')")

        # These four take the Body itself, not a Reference: passing a Reference
        # is accepted for add/remove/assemble and then does nothing, and
        # AddNewIntersect rejects it outright with a type mismatch.
        volume_before = self._body_volume_mm3(part, target)

        # A CUT WHOSE TOOL BODY NEVER REACHES THE TARGET CANNOT CUT (0.3.94).
        #
        # 0.3.93 found this out AFTER the fact - it compared volumes and reported
        # NO_MATERIAL, which is honest but leaves the caller with a call that had
        # to fail to learn that. The distance is measurable BEFORE anything is
        # built, and the test is one-sided: a positive gap proves the
        # intersection is empty, while 0 proves nothing (two bodies can touch at
        # an edge or a face and still share no volume - the same reason "distance
        # 0" was not accepted as "fits" for the split cutter in 0.3.89). So only
        # the positive case refuses here; everything else goes on to be measured.
        if operation in ("remove", "intersect"):
            gap = self._body_gap_mm(part, target, tool)
            if gap is not None and gap > 1e-6:
                raise FeatureRejected(
                    f"Nothing to {operation}: '{requested_tool}'{tool_names_note} is "
                    f"{gap:.4f} mm away from '{target.Name}' at its closest point, "
                    "so the two do not touch and the result would be "
                    + ("an unchanged body" if operation == "remove"
                       else "an EMPTY body")
                    + ". No feature was created - this was measured before "
                    "anything was built. A cut that stops a fraction of a "
                    "millimetre short looks exactly like this.",
                    rolled_back=False, code="TOOL_DOES_NOT_TOUCH",
                    next_actions=[
                        "catia_list_bodies shows each body's own volume and feature "
                        "count: if the tool body holds what you built, the problem "
                        "is where it sits, not whether it exists",
                        "If the tool body was meant to cut into a face, check the "
                        "pad direction and height that built it "
                        "(catia_list_features reports its depth), not the boolean",
                    ],
                )

        part.InWorkObject = target
        feature = getattr(part.ShapeFactory, method)(tool)
        if args.get("name"):
            feature.Name = args["name"]
        self._safe_update(part, feature)
        # BEFORE the no-material judgement below, and independently of it: the
        # type is a fact about the feature, not about whether it moved volume.
        self._remember_boolean(feature, operation)
        volume_after = self._body_volume_mm3(part, target)

        # A 'remove' THAT REMOVED NOTHING IS NOT A SUCCESS (0.3.93).
        #
        # The 2026-11-10 report answered "Boolean 'remove': ... feature
        # '图案_刻蚀'" twice on a tool body that stopped 0.3 mm short of the
        # material: the volume never moved (168607.5 both times), and the reply
        # carried no warning at all. UpdateObject had accepted the feature - a
        # boolean with an empty intersection is a perfectly valid feature - so
        # only the measurement can tell. The feature is taken back out here, for
        # the same reason pad and pocket roll back: a caller who is told "no
        # material" must not be left with a node in the tree that did nothing.
        #
        # Only 'remove' is judged this way: a union with a body that lies inside
        # the target adds no volume either, and an intersection with a larger
        # tool leaves the volume unchanged - both are correct results.
        if (operation == "remove" and volume_before is not None
                and volume_after is not None
                and volume_before - volume_after <= 1e-6):
            gone = self._remove_feature(part, feature, target)
            # THE TOOL BODY IS GONE, SO THE HANDLE MUST MOVE (0.3.95). A boolean
            # consumes its tool body; leaving `active_body` pointing at the
            # consumed one made every later call route into a body CATIA no
            # longer lists, and `catia_list_bodies` then reported all bodies
            # `active: false` with no explanation (reported 2026-11-10, P2-3).
            self.conn.active_body = target
            try:
                part.InWorkObject = target
            except Exception:  # noqa: BLE001 - the next call reports it
                pass
            error = FeatureRejected(
                f"The boolean removed no material: '{target.Name}' still measures "
                f"{volume_after:.1f} mm3, the same as before the call "
                f"({volume_before:.1f} mm3), so '{requested_tool}'"
                f"{tool_names_note} shares no VOLUME with it. The feature was "
                + ("taken back out of the tree" if gone else
                   "left in the tree (it could NOT be deleted - close the document "
                   "without saving)")
                + ". CATIA accepted it because a boolean with an empty "
                "intersection is a valid feature; the volume is what disagrees. "
                "\"Shares no volume\" is not the same as \"does not touch\": two "
                "bodies that meet along a face measure 0.0000 mm apart and still "
                "remove nothing, which is exactly what the pre-flight distance "
                "check lets through. The tool body was consumed by the call.",
                rolled_back=bool(gone),
                code="NO_MATERIAL",
                next_actions=[
                    "catia_list_bodies lists the bodies that are left and each "
                    "one's volume; the tool body is NOT among them any more (a "
                    "boolean consumes it)",
                    "If the tool body was meant to cut into a face, check the pad "
                    "direction and height that built it (catia_list_features "
                    "reports its depth), not the boolean",
                ])
            error.modified = False
            error.data = {"operation": operation,
                          "tool_body_requested": requested_tool,
                          "tool_body_internal": str(tool.Name),
                          "target_body": str(target.Name),
                          "volume_before_mm3": round(volume_before, 1),
                          "volume_after_mm3": round(volume_after, 1),
                          "rolled_back": bool(gone),
                          "tool_body_consumed": True}
            raise error

        # UpdateObject checks the feature, NOT the tree. A boolean can be accepted
        # and still leave relations broken, and the failure then surfaces at the
        # NEXT call - which is how the report's part went bad while this tool kept
        # answering success. Ask for the whole update before claiming anything.
        try:
            part.Update()
        except Exception as error:  # noqa: BLE001 - named below
            culprits = _pkg_pd_pkg().failing_elements(part)
            self._note_part_error(str(error))
            raise FeatureRejected(
                f"The boolean '{feature.Name}' was accepted, but the part no longer "
                "updates: " + (describe(culprits) + " - every later update stops "
                               "there, so this is not the boolean alone. "
                               if culprits else
                               "no single element fails on its own, so the damage is "
                               "a relation between features. ")
                + "The feature was LEFT in the tree (deleting it would hide the "
                "evidence), and catia_list_bodies now reports its numbers as "
                f"stale. Original error: {error}",
                rolled_back=False,
                code="PART_UPDATE_FAILED",
                next_actions=[
                    "Run catia_update_part to see the list again, then delete the "
                    "named element(s) with catia_delete_feature",
                    "If the named element is the boolean you just made, delete it "
                    "and rebuild the tool body so it actually overlaps the target",
                ]) from error

        self._note_part_error(None)
        # The tool body is consumed by CATIA, so it can no longer be the target
        # of new features.
        self.conn.active_body = target
        volume_note = ""
        if volume_before is not None and volume_after is not None:
            volume_note = (f" Volume of '{target.Name}': {volume_before:.1f} -> "
                           f"{volume_after:.1f} mm3.")
        msg = (
            f"Boolean '{operation}': '{tool.Name}' into '{target.Name}' "
            f"(feature '{feature.Name}').{volume_note} Active body is now "
            f"'{target.Name}'."
        )
        return success_result(
            "catia_boolean",
            msg,
            data={
                "operation": str(operation),
                "feature_name": str(feature.Name),
                "tool_body": str(tool.Name),
                "target_body": str(target.Name),
                "volume_before_mm3": volume_before,
                "volume_after_mm3": volume_after,
                "delta_volume_mm3": (
                    (volume_after - volume_before)
                    if (volume_before is not None and volume_after is not None) else None
                ),
            },
            modified=True,
        )

    def _split_solid(self, args: dict[str, Any]) -> str:
        """Cut a solid body in two with a surface and keep one half.

        Measured on B30 2026-11-10 before this was written, because the two
        things a caller cannot guess are exactly the two things that decide
        whether the call works:

        * the cutter must divide the body COMPLETELY. A wall 40 mm wide against a
          100 mm block failed at update, the same wall extended to 400 mm split
          it into 70000 / 30000 mm3. CATIA's message is the bare "method Update
          failed", so this tool has to say it instead.
        * `iSplitSide` is 0 or 1 and which half each one keeps depends on the
          cutter's own normal: a plane offset +Z with side 0 kept Z 0..3 of a
          0..10 block, an extruded wall with side 0 kept the side its normal
          faces. Hence 'front'/'back' rather than a number, and both volumes in
          the reply.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = (self._body_named(part, str(args["body"])) if args.get("body")
                else self._prepare_body(part))
        cutter_ref, cutter_note = self._cutter_reference(part, str(args["cutter"]))
        keep = str(args.get("keep") or "front").strip().lower()
        if keep not in ("front", "back"):
            raise ArgumentRejected(
                f"keep must be 'front' or 'back', not '{args.get('keep')}'. "
                "'front' is the side the cutter's own normal points to.",
                code="BAD_ARGUMENT", stage="validate",
            )
        side = 0 if keep == "front" else 1

        volume_before, why_not = self._volume_probe(part, body)
        try:
            part.InWorkObject = body
        except Exception:  # noqa: BLE001 - read back below via the outcome
            pass
        try:
            feature = part.ShapeFactory.AddNewSplit(cutter_ref, side)
        except Exception as error:  # noqa: BLE001 - reported with the facts
            raise FeatureRejected(
                f"CATIA refused to create a Split of '{body.Name}' with "
                f"'{args['cutter']}' ({cutter_note}). Nothing was changed. "
                f"Original error: {error}",
                rolled_back=False, code="SPLIT_FAILED",
                next_actions=[
                    "Confirm the cutter is a SURFACE or a PLANE, not a curve or a "
                    "solid: catia_gsd_list_elements lists what the geometrical "
                    "sets hold",
                    "A closed shape (CloseSurface) and a datum plane both cut; a "
                    "wire does not",
                ],
            ) from error
        if args.get("name"):
            try:
                feature.Name = str(args["name"])
            except Exception:  # noqa: BLE001 - the feature keeps its own name
                pass

        try:
            part.Update()
        except Exception as error:  # noqa: BLE001 - rolled back below
            removed = self._remove_feature(part, feature, body)
            culprits = _pkg_pd_pkg().failing_elements(part)
            self._note_part_error(str(error))
            others = [c for c in culprits if str(c) != str(feature.Name)]
            raise FeatureRejected(
                f"The Split with '{args['cutter']}' was created but the part does "
                "not update, so the split was NOT made. "
                + (f"The cutter does not divide '{body.Name}' completely - that is "
                   "the failure mode measured on this build: a patch covering part "
                   "of the cross-section leaves no valid second half. Extend the "
                   "surface past the body on every side of the cut. "
                   if not others else
                   f"{describe(others)} also fails on its own, so the part was "
                   "already broken before this call - fix that first. ")
                + ("The feature was taken back out."
                   if removed else
                   "The dead feature could NOT be deleted: the part is in error "
                   "until it is; close the document without saving.")
                + f" Original error: {error}",
                rolled_back=bool(removed), code="SPLIT_FAILED",
                next_actions=[
                    "Look at the cutter's extent against the body's: "
                    "catia_get_bounding_box on the body, then check the surface "
                    "reaches past it on every side",
                    "If only PART of the body should be cut away, this is not a "
                    "Split - build a solid tool body and use "
                    "catia_boolean(remove)",
                ],
            ) from error

        volume_after, _ = self._volume_probe(part, body)
        if (volume_before is not None and volume_after is not None
                and abs(volume_after - volume_before) < 1e-6):
            removed = self._remove_feature(part, feature, body)
            raise FeatureRejected(
                f"The Split changed nothing: '{body.Name}' still measures "
                f"{volume_after:.1f} mm3, exactly as before the call. A cutter "
                "that does not pass through the body at all produces a valid "
                "feature with nothing to cut (measured 2026-11-10), which is why "
                "this is checked by volume and not by the return value. The "
                "feature was "
                + ("taken back out." if removed else
                   "left in the tree (it could not be deleted)."),
                rolled_back=bool(removed), code="SPLIT_NO_EFFECT",
                next_actions=[
                    f"Measure it: catia_measure_distance('{args['cutter']}', "
                    f"'{body.Name}') - a surface that never meets the body reads "
                    "a positive gap",
                    "catia_get_bounding_box on both, and compare the extents",
                ],
            )
        if volume_before and volume_after is not None and volume_after <= 1e-9:
            removed = self._remove_feature(part, feature, body)
            raise FeatureRejected(
                f"The Split kept the wrong half: '{body.Name}' now measures "
                f"0.0 mm3 - everything was on the side keep='{keep}' discards. "
                "The feature was "
                + ("taken back out; run the same call with keep="
                   + ("'back'." if keep == "front" else "'front'.")
                   if removed else "left in the tree (it could not be deleted)."),
                rolled_back=bool(removed), code="SPLIT_KEPT_NOTHING",
                next_actions=[f"Retry with keep=" +
                              ("'back'" if keep == "front" else "'front'")],
            )

        self._note_part_error(None)
        self.conn.active_body = body
        volumes = ""
        if volume_before is not None and volume_after is not None:
            # BOTH SIDES, because the description promises both (0.3.95). 0.3.94
            # printed before -> after and a percentage, so the other half had to
            # be subtracted by the caller - the report asked for the number the
            # promise implies (2026-11-10, P3-4).
            share = (volume_after / volume_before * 100) if volume_before else 0.0
            kept = volume_after
            discarded = volume_before - volume_after
            volumes = (f" Volume of '{body.Name}': {volume_before:.1f} mm3 before; "
                       f"kept {kept:.1f} mm3, discarded {discarded:.1f} mm3 "
                       f"({share:.1f}% kept).")
        else:
            volumes = " Volume not measured (" + str(why_not) + ")."
        msg = (
            f"Split '{body.Name}' with '{args['cutter']}' ({cutter_note}), keeping "
            f"the '{keep}' side"
            + (" - the side the cutter's normal points to" if keep == "front"
               else " - the side the cutter's normal points away from")
            + f" (feature '{feature.Name}').{volumes} The cutter is still in its "
            "geometrical set. If that is the wrong half, "
            f"catia_delete_feature(feature_name='{feature.Name}') and run again "
            f"with keep='{'back' if keep == 'front' else 'front'}'."
        )
        return success_result(
            "catia_split_solid",
            msg,
            data={
                "feature_name": str(feature.Name),
                "body": str(body.Name),
                "cutter": str(args["cutter"]),
                "keep": keep,
                "volume_before_mm3": volume_before,
                "volume_after_mm3": volume_after,
                "kept_mm3": volume_after,
                "discarded_mm3": (
                    (volume_before - volume_after)
                    if (volume_before is not None and volume_after is not None) else None
                ),
                "delta_volume_mm3": (
                    (volume_after - volume_before)
                    if (volume_before is not None and volume_after is not None) else None
                ),
            },
            modified=True,
        )

    def _body_named(self, part: Any, name: str) -> Any:
        """An existing body by name, or a refusal that lists them."""
        bodies = part.Bodies
        for i in range(1, int(getattr(bodies, "Count", 0)) + 1):
            candidate = bodies.Item(i)
            if str(candidate.Name) == name:
                return candidate
        try:
            return bodies.Item(name)
        except Exception:  # noqa: BLE001 - the list is the useful part
            names = ", ".join(str(bodies.Item(i).Name)
                              for i in range(1, int(getattr(bodies, "Count", 0)) + 1))
            raise ArgumentRejected(
                f"No body named '{name}'. Bodies: {names or 'none'}.",
                code="BODY_NOT_FOUND", stage="validate",
            ) from None

    def _cutter_reference(self, part: Any, name: str) -> tuple[Any, str]:
        """A reference to a surface or plane, plus where it was found.

        Surfaces live in geometrical sets, not in bodies, and a Split with a
        body-shaped reference fails at the factory. The three origin planes are
        accepted by the same aliases the GSD tools use, because 'zx' is what a
        caller says and 'PlaneZX' is what CATIA calls it.
        """
        key = name.strip()
        alias = {"xy": "PlaneXY", "yz": "PlaneYZ", "zx": "PlaneZX",
                 "planexy": "PlaneXY", "planeyz": "PlaneYZ", "planezx": "PlaneZX",
                 "x": "PlaneYZ", "y": "PlaneZX", "z": "PlaneXY"}
        lowered = key.lower().replace(" ", "")
        if lowered in alias:
            plane = getattr(part.OriginElements, alias[lowered])
            return part.CreateReferenceFromObject(plane), \
                f"the origin plane {alias[lowered]}"

        found: list[tuple[Any, str]] = []
        seen: list[str] = []

        def walk(sets: Any, path: str) -> None:
            for i in range(1, int(getattr(sets, "Count", 0)) + 1):
                try:
                    geoset = sets.Item(i)
                except Exception:  # noqa: BLE001 - a nested set that will not open
                    continue
                where = f"{path}{getattr(geoset, 'Name', '?')}"
                try:
                    shapes = geoset.HybridShapes
                except Exception:  # noqa: BLE001 - empty set
                    shapes = None
                for j in range(1, int(getattr(shapes, "Count", 0)) + 1):
                    try:
                        element = shapes.Item(j)
                        element_name = str(element.Name)
                    except Exception:  # noqa: BLE001
                        continue
                    seen.append(element_name)
                    if element_name == key:
                        found.append((element, where))
                try:
                    walk(geoset.HybridBodies, where + "/")
                except Exception:  # noqa: BLE001 - leaf set
                    pass

        walk(part.HybridBodies, "")
        if found:
            element, where = found[0]
            return (part.CreateReferenceFromObject(element),
                    f"the element '{key}' in geometrical set '{where}'")
        raise ArgumentRejected(
            f"No surface or plane named '{key}' to cut with. A Split needs a "
            "GSD surface or a datum plane; geometrical sets in this part hold: "
            f"{', '.join(seen[:12]) if seen else 'nothing'}"
            + (" ..." if len(seen) > 12 else "")
            + ". The three origin planes answer to 'xy', 'yz' and 'zx'.",
            code="CUTTER_NOT_FOUND", stage="validate",
        )



def _pkg_pd_pkg():
    import catia_mcp.tools.part_design as _mod
    return _mod
