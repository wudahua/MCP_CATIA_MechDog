"""GSD multi-sections surfaces, sweeps, helix, and surface-engrave mixin."""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any

from catia_mcp import dialogs, fidelity
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    PreconditionRejected,
    envelope_message,
    operation_result,
    success_result,
)
from catia_mcp.sketch_frames import ORIGIN_AXIS, plane_angle_frame, point_world
from catia_mcp.topo_search import search_topology, topology_cells
from catia_mcp.tools.gsd.helpers import (
    PLANE_MAP,
    POINT_OR_NAME,
    _ARGUMENT_ALIASES,
    _ENGRAVE_BURIED_RATIO,
    _ENGRAVE_FLOATING_RATIO,
    _MISSING_KEYS,
    _PROJECT_FRAGMENT_SHARE,
    _SPLIT_FAILURE_ACTIONS,
    _answered_boxes,
    _deviation_verdict,
    _engrave_outcome,
    _missing_key_error,
    _normalise_arguments,
    _probe_direction,
    _probe_points,
)


class GSDSweepsMixin:

    # ────────────────────────────────────────────────────────────
    # Surfaces
    # ────────────────────────────────────────────────────────────

    # What an element is, as far as a loft section is concerned, judged by its
    # automation type name rather than by measuring it: a circle answers Length
    # 62.83, a surface answers its boundary length, and a point answers nothing -
    # but every GetMeasurable round trip is expensive next to the type name, and
    # the type name is exact ('HybridShapePointCoord' against
    # 'HybridShapeCircleCtrRad', measured on B30 2026-11-03).
    _SECTION_POINT = "point"
    _SECTION_VERTEX = "vertex"

    def _section_kind(self, name: str, element: Any | None = None) -> str:
        """'vertex' / 'point' / 'curve' / 'unknown' - never raises.

        ``element`` is the tree node when the caller has it already, which is how
        the loft avoids looking every section up twice (the lookup is the cost:
        23 ms per name against 0.3 ms for the type name).

        'unknown' means nothing could be decided, and a caller must treat it as
        "carry on": refusing a valid section would be worse than the failure this
        tries to prevent.
        """
        text = str(name).strip()
        if self._TOPO_NAME.fullmatch(text) and text.lower().startswith("vertex"):
            return self._SECTION_VERTEX
        if element is None:
            try:
                element = self._find_element(text)
            except Exception:  # noqa: BLE001 - a missing element is _ref's problem
                return "unknown"
        type_name = self._com_type_name(element)
        if type_name:
            if "Point" in type_name and "Circle" not in type_name:
                return self._SECTION_POINT
            return "curve"
        # No type information on this build: fall back to the measurement.
        try:
            part = self.conn.get_active_part()
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(element))
            length = float(measurable.Length)
        except Exception:  # noqa: BLE001 - cannot judge, so do not judge
            return "unknown"
        return self._SECTION_POINT if length <= 1e-6 else "curve"

    @staticmethod
    def _com_type_name(element: Any) -> str | None:
        """The automation type behind a tree node, or None if it will not say.

        ``dir()`` on these objects raises inside GetTypeInfoCount on B30, but
        asking the type information for its name works, and it is the only cheap
        way to tell a datum point from a curve.
        """
        try:
            info = element._oleobj_.GetTypeInfo()
            return str(info.GetDocumentation(-1)[0])
        except Exception:  # noqa: BLE001 - not every node exposes type information
            return None

    def _resolve_sections(self, names: list[str]) -> list[tuple[Any, Any]]:
        """One tree lookup per section: ``(element or None, reference)``.

        The loft needs the reference and the point guard needs the element's
        automation type. Resolving each name once for both is the difference
        between 23 ms and 46 ms per section (measured on B30 2026-11-03: a
        ten-section loft spent 230 ms on the guard alone when it looked the tree
        up a second time).

        A ``Vertex.N`` / ``Edge.N`` spec resolves to a topology reference and no
        tree node, so its element is None - the guard handles that by name.
        """
        part = self.conn.get_active_part()
        resolved: list[tuple[Any, Any]] = []
        for name in names:
            topology = self._topology_reference(name)
            if topology is not None:
                resolved.append((None, topology))
                continue
            element = self._find_element(name)
            resolved.append((element, part.CreateReferenceFromObject(element)))
        return resolved

    def _refuse_point_sections(self, sections: list[str],
                               resolved: list[tuple[Any, Any]] | None = None) -> None:
        """Reject a point/vertex section BEFORE the loft is built.

        Both forms fail, one stage apart, and neither failure says why (measured
        on B30 2026-11-03):

            datum point   AddSectionToLoft ACCEPTS it, then UpdateObject fails
                          with the generic "CATIA rejected the feature" text
            Vertex.N      AddSectionToLoft fails at once with "invalid number
                          of arguments", which reads like a wrong argument count

        The CATIA UI does offer a vertex as an end section; this automation
        object does not. Refusing here keeps the tree clean and, more to the
        point, stops the caller from rewriting a section that was never
        consumable (reported 2026-11-03, P1-2).
        """
        if resolved is None:
            kinds = [self._section_kind(name) for name in sections]
        else:
            kinds = [self._section_kind(name, element)
                     for name, (element, _ref) in zip(sections, resolved)]
        bad = [(name, kind) for name, kind in zip(sections, kinds)
               if kind in (self._SECTION_POINT, self._SECTION_VERTEX)]
        if not bad:
            return
        listing = ", ".join(f"'{name}' ({kind})" for name, kind in bad)
        raise ArgumentRejected(
            f"a loft section must be a CURVE, and {listing} is not one. "
            "A datum point is accepted by AddSectionToLoft and then fails the "
            "update; a solid Vertex.N is refused by the same call with 'invalid "
            "number of arguments'. The CATIA UI lets you pick a vertex as an end "
            "section - the automation object behind catia_gsd_multi_section_surface "
            "does not (measured on B30 2026-11-03, both orders, both kinds). "
            "Workaround that does build: end the loft on a small closed section "
            "(a circle or closed spline of r = 0.05-0.5 mm) where the point would "
            "have been, then close that end with catia_gsd_fill, or run the "
            "neighbouring cross-section out to the apex and let a ruled loft "
            "carry it there."
        )

    def _answer_tutorial_parameters(self, args: dict[str, Any]) -> None:
        """Turn the tutorial's three loft parameters into the answer they need.

        The 2026-11-10 report called exactly this call:

            {"sections": [...], "normal_to_profile": true, "tangent_factor": 1.5,
             "guide_influence": "To Next Guide", "guides": []}

        and got ``root: must NOT have additional properties`` three times - before
        a single CATIA call, and with nothing said about what the API can do. The
        refusal is correct, so it stays; what changes is that it now names the
        measurement and the route that works. Every claim below was read off
        HybridShapeLoft's OWN type information on B30 2026-11-10, not off the
        factory method's parameter list - which is how the AddNewSpline/SetClosing
        mistake was made in 0.3.97.
        """
        factor = args.get("tangent_factor")
        if factor is not None:
            try:
                value = float(factor)
            except (TypeError, ValueError):
                raise ArgumentRejected(
                    f"tangent_factor must be a number, not {factor!r}.",
                    code="BAD_ARGUMENT", stage="validate") from None
            if abs(value - 1.0) > 1e-9:
                raise ArgumentRejected(
                    f"tangent_factor={value:g} cannot be applied: there is no "
                    "tension member to apply it to. HybridShapeLoft exposes 78 "
                    "members on B30 and not one of them takes a factor, a weight or "
                    "a strength (read from its type information 2026-11-10) - the "
                    "same answer for curvature. 1.0 is accepted because it is the "
                    "only value this API has. What DOES change the shape at a "
                    "section, both measured on B30 the same day: (1) an end tangency "
                    "support - start_tangent/end_tangent take a surface or a DATUM "
                    "PLANE the section lies on, and two circles r=10 and r=14 give "
                    "3030.971 mm2 open, 2869.025 with start_tangent='xy', 3202.807 "
                    "with end_tangent='xy'; (2) an extra SECTION where the bulge "
                    "belongs, which the tutorial itself does by sampling. Nothing "
                    "was created.",
                    code="NO_TANGENT_FACTOR", stage="validate",
                    next_actions=[
                        "Drop tangent_factor and add the section where the bulge "
                        "should be - a section is a control the loft must pass "
                        "through, and it is what 'strength' was standing in for",
                        "Or set the end condition the API does have: "
                        "start_tangent='<surface or datum plane the section lies "
                        "on>'",
                    ])
        if args.get("normal_to_profile") and not (args.get("start_tangent")
                                                  or args.get("end_tangent")):
            raise ArgumentRejected(
                "normal_to_profile was asked for, and there is no member with that "
                "name. The nearest one is an end tangency support: "
                "start_tangent / end_tangent take a surface - or a DATUM PLANE - "
                "that the section lies on, and a plane does work and does change "
                "the shape (measured on B30 2026-11-10: two circles r=10 at z=0 and "
                "r=14 at z=40 give 3030.971 mm2 with no condition, 2869.025 with "
                "start_tangent='xy', 3202.807 with end_tangent='xy'). Read that "
                "literally: the surface leaves TANGENT TO THE PLANE, i.e. flat along "
                "it. 'Normal to profile' in the tutorial means the opposite "
                "direction - perpendicular to the section's own plane - and no "
                "member here says that. Nothing was created.",
                code="NO_NORMAL_TO_PROFILE", stage="validate",
                next_actions=[
                    "Pass start_tangent='xy' (or the plane the section actually "
                    "lies on) if a FLAT departure is what the shape needs",
                    "If the surface has to leave perpendicular to the section, add "
                    "a section right next to it - one short segment leaving at 90 "
                    "degrees is what the loft then interpolates",
                ])
        influence = args.get("guide_influence")
        if influence:
            raise ArgumentRejected(
                f"guide_influence='{influence}' cannot be applied: there is no "
                "per-guide influence member. HybridShapeLoft has AddGuide, "
                "AddGuideWithTangent, GetGuide, GetNbOfGuides and RemoveGuide - and "
                "no influence, coupling or reach setting on any of them (78 members "
                "read from its type information on B30 2026-11-10). 'To Next Guide' "
                "decides how far a guide acts between two sections; the API here "
                "lets a guide act along the whole loft or not at all. Nothing was "
                "created.",
                code="NO_GUIDE_INFLUENCE", stage="validate",
                next_actions=[
                    "Put the effect where it belongs by adding a SECTION: with a "
                    "section at the place the guide should stop acting, the loft "
                    "run to that section is the same shape the influence would have "
                    "produced",
                    "Or move the guide's own control points - the guide pulls the "
                    "surface wherever it passes close to a section",
                ])

    def _multi_section_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        self._answer_tutorial_parameters(args)
        sections = args["sections"]
        guides = args.get("guides", [])
        orientations = args.get("orientations") or [1] * len(sections)
        if len(orientations) != len(sections):
            raise ArgumentRejected(
                f"'orientations' has {len(orientations)} entries but there are "
                f"{len(sections)} sections — lengths must match."
            )
        resolved = self._resolve_sections(sections)
        self._refuse_point_sections(sections, resolved)

        if args.get("ruled"):
            if args.get("start_tangent") or args.get("end_tangent"):
                raise ArgumentRejected(
                    "'ruled' and an end tangency condition cannot be combined: the "
                    "ruled path is built from one blend per section pair, so there is "
                    "no single loft feature to carry the condition. Drop 'ruled' if "
                    "you need tangency; drop the tangency if you need straight sides."
                )
            return self._ruled_loft(sections, args.get("name"),
                                    [reference for _element, reference in resolved])

        loft = self._factory().AddNewLoft()
        for (_element, ref), orientation in zip(resolved, orientations):
            # (section, orientation, closing point). Nothing/None = automatic.
            try:
                loft.AddSectionToLoft(ref, orientation, None)
            except Exception:
                loft.AddSectionToLoft(ref, orientation)
        for guide_name in guides:
            loft.AddGuide(self._ref(guide_name))

        tangency: list[str] = []
        tangency_error = ""
        for attribute, spec, end in (("SetStartSectionTangent", args.get("start_tangent"), "first"),
                                     ("SetEndSectionTangent", args.get("end_tangent"), "last")):
            if not spec:
                continue
            try:
                getattr(self.conn._dynamic(loft), attribute)(self._ref(spec))
            except Exception as exc:  # noqa: BLE001 - reported with the rule that matters
                raise RuntimeError(
                    f"CATIA rejected '{spec}' as the {end} section's tangency support "
                    f"({str(exc).splitlines()[0][:120]}). {attribute} takes ONE "
                    "geometry: a surface or face that the section actually lies on. "
                    "Measured on B30: a cylindrical surface through the first "
                    "section works; a sketch circle and a surface that does not reach "
                    "the section do not."
                ) from exc
            tangency.append(f"{end} section tangent to '{spec}'")
            tangency_error = (
                " A tangency support was set, and CATIA accepts the setter before it "
                "checks the geometry: the support has to TOUCH that section, or the "
                "update fails exactly like this (measured: a cylinder spanning the "
                "start section updates, the same surface attached to the far end "
                "does not).")

        guides_msg = f" with {len(guides)} guide(s)" if guides else ""
        tangent_msg = ("; " + ", ".join(tangency)) if tangency else ""
        try:
            return self._finish(
                loft, args.get("name"),
                f"Multi-sections surface created through {len(sections)} sections"
                f"{guides_msg}{tangent_msg}.",
            )
        except RuntimeError as e:
            # Which call failed, in its own numbers: the report of 2026-11-03
            # pointed out that the same six-line speech came back for every
            # failure and never said what had been attempted.
            kinds: dict[str, int] = {}
            for name, (element, _ref) in zip(sections, resolved):
                kind = self._section_kind(name, element)
                kinds[kind] = kinds.get(kind, 0) + 1
            context = (f"sections: {len(sections)} ("
                       + ", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items()))
                       + f"), guides: {len(guides)}, ruled: false"
                       + (", end tangency set" if tangency else ""))
            # A guide has to INTERSECT EVERY section, and that is measurable, so
            # it is measured instead of being one bullet in a list of guesses.
            # The 2026-11-09 report made five attempts and had to invent a
            # subtraction (2 guides fail, 1 builds) to find that the guides, not
            # the sections, were the problem - while this list led with "fold",
            # which was wrong every time.
            guide_note = ""
            if guides:
                rows: list[tuple[str, float | None]] = []
                for guide_name in guides:
                    try:
                        guide_ref = self._ref(str(guide_name))
                    except Exception:  # noqa: BLE001 - already resolved once
                        continue
                    worst: float | None = None
                    for _name, (_element, section_ref) in zip(sections, resolved):
                        gap = self._cutter_gap(section_ref, guide_ref)
                        if gap is None:
                            continue
                        if worst is None or gap > worst:
                            worst = gap
                    rows.append((str(guide_name), worst))
                measured = ", ".join(
                    f"'{name}' {('unknown' if gap is None else f'{gap:.4f} mm')}"
                    for name, gap in rows)
                missing = [name for name, gap in rows
                           if gap is not None and gap > 0.01]
                if missing:
                    guide_note = (
                        f"MEASURED BEFORE THIS MESSAGE - the farthest any section is "
                        f"from each guide: {measured}. "
                        f"'{missing[0]}' does not reach every section, and a guide "
                        "has to INTERSECT ALL OF THEM: a guide that misses one "
                        "leaves the loft with no correspondence to follow and the "
                        "update fails exactly like this. That is the first thing to "
                        "fix, before anything below. ")
                else:
                    guide_note = (
                        f"MEASURED BEFORE THIS MESSAGE - the farthest any section is "
                        f"from each guide: {measured}. Every guide REACHES every "
                        "section, so 'a guide that misses a section' is NOT what "
                        "this is - read the list below with that excluded. Touching "
                        "is necessary, not sufficient: a guide anchored to a "
                        "SPLINE's control point touches the hull of the section "
                        "while missing the interpolated curve the loft actually "
                        "follows (measured 2026-11-09: three guides anchored to "
                        "control points failed three times, while ONE guide through "
                        "the sections' shared start points built). So if the "
                        "sections alone build, the guide anchors are the problem - "
                        "put them on points the section curve really passes "
                        "through. ")
            raise RuntimeError(
                f"{e}{tangency_error} THIS CALL: {context}. " + guide_note + 
                f"FIRST, and the cause of nearly every failure on a real part: AN "
                f"ARRANGEMENT THAT MAKES THE INTERPOLATED SURFACE FOLD. This loft "
                f"passes THROUGH the sections and stays inside their hull; if one "
                f"section sits past the turn of its two neighbours - the radius "
                f"goes out, back in, then out again, or a section's plane crosses "
                f"another - the surface has to self-intersect and CATIA refuses to "
                f"update. Measured on B30 2026-11-03, three sections r 2.9 / 3.0 / 8 "
                f"with the middle one at z -17.58 and its neighbours at -19 and -25: "
                f"fails as circles, as 12-point CLOSED SPLINES and as 90-point closed "
                f"splines alike, while the SAME three radii in a monotone stack "
                f"build, and so does the outer pair alone. So swapping the curve "
                f"type is not a fix for this - the fix is to keep the sections "
                f"monotone along the lofting direction, to split the loft at the "
                f"turn and join the pieces, or to use ruled=true (which covers all "
                f"sections in one call: 10 sections measured at 1.39 s in the same "
                f"report). A section with NO feature beside one that carries a DEEP "
                f"one is the same fold in different clothes: measured on B32 SP6 "
                f"2026-11-04 on a five-petal base, r=8 was a plain circle (valley and "
                f"foot coincided there) and r=14 already carried an 8.6 mm valley, so "
                f"the loft had to create the whole feature inside one span and "
                f"self-intersected - while the same three sections split into two "
                f"lofts built. Move the first wavy section closer to the circle, or "
                f"split the loft there. Second: a section that is not ONE curve - a polygon "
                f"outline is four curves however you draw it (four catia_sketch_line "
                f"calls, and catia_sketch_rectangle too), and an Extract of it is "
                f"still four, so a polygon section has to become a closed catia_gsd_spline "
                f"through its corners (measured on B30 2026-10-25). "
                f"Third: a guide that does not intersect every section (check with "
                f"measurements). Fourth: a section whose curve direction opposes the "
                f"others - flip it with orientations=-1. A point or vertex section "
                f"is no longer in this list: it is refused before the loft is built "
                f"and says so. If none of the above applies, retry once in a fresh "
                f"session - one B32 SP6 session reported every loft failing while "
                f"catia_gsd_blend accepted the same curve pair (2026-10-23), and two "
                f"other B32 SP6 sessions then built both the smooth and the ruled "
                f"loft and matched B30 to 0.02 mm3 (2026-10-24) - and if it still "
                f"fails, build the transition with two blends."
            ) from e

    def _ruled_loft(self, sections: list[str], name: str | None,
                    refs: list[Any] | None = None) -> str:
        """Straight-sided loft: one blend per section pair, then joined.

        Measured on V5-6R2020 B30, 2026-10-24, three circles r=10/20/10 at
        z=0/50/100 closed into a solid:

            GSM loft (NURBS through the sections)   90059.0 mm3  (+22.86 %)
            two blends joined (this method)         73304.7 mm3  (ratio 1.0000)
            analytic, two frusta                    73303.8 mm3

        which is why the GSM loft cannot reproduce a "loft with no end tangency":
        it interpolates smoothly through the sections and bulges. The blend API
        is the ruled one, and joining the pieces gives exactly the straight-sided
        solid. ``SectionCoupling`` was tried first and has NO effect on volume
        (0/1/2/3 all measured 90059.0) - it changes the correspondence between
        sections, not the interpolation.
        """
        part = self.conn.get_active_part()
        factory = self._factory()
        if refs is None:
            refs = [self._ref(section) for section in sections]
        blends = []
        for i in range(len(refs) - 1):
            blend = factory.AddNewBlend()
            blend.SetCurve(1, refs[i])
            blend.SetCurve(2, refs[i + 1])
            self._get_geoset().AppendHybridShape(blend)
            part.UpdateObject(blend)
            blends.append(blend)
        if len(blends) == 1:
            # TWO sections: the single blend was appended inside the loop, so it
            # must NOT go through _finish - a second AppendHybridShape on an
            # element already in the body fails with "方法 AppendHybridShape 失败",
            # which is what `ruled=true` answered for every two-section loft
            # (reported 2026-10-29, §3: a fan blade from y=40 to y=540). Three or
            # more sections never hit it, because the Join is a new element -
            # that is why the 2026-10-24 smoke test (three circles) passed.
            return self._completed(
                blends[0], name,
                f"Ruled surface created between {len(sections)} sections "
                "(straight sides, not an interpolated loft).",
                self._get_geoset(),
            )
        joined = factory.AddNewJoin(part.CreateReferenceFromObject(blends[0]),
                                   part.CreateReferenceFromObject(blends[1]))
        for blend in blends[2:]:
            joined.AddElement(part.CreateReferenceFromObject(blend))
        return self._finish(
            joined, name,
            f"Ruled surface created through {len(sections)} sections as "
            f"{len(blends)} straight-sided pieces, joined. Measured on B30: "
            "73304.7 mm3 for r=10/20/10 at z=0/50/100 (analytic 73303.8), "
            "against 90059.0 for the smooth loft - +22.86 %.",
        )

    def _build_joined_wire_from_sketch(self, part: Any, geoset: Any, guide_name: str) -> tuple[Any | None, list[Any]]:
        """Rebuild a multi-segment 2D sketch guide as one joined 3D GSD wire.

        Returns ``(join_reference, created_objects)`` or ``(None, [])`` if the guide
        is not a sketch with at least 2 exportable non-construction curve segments.
        """
        from catia_mcp.crosscad.exporter import _vb_eval
        from catia_mcp.sketch_frames import read_absolute_axes

        try:
            guide_obj = part.FindObjectByName(guide_name)
        except Exception:  # noqa: BLE001
            return None, []
        if not hasattr(guide_obj, "GeometricElements"):
            return None, []
        app = self.conn.app
        axes = read_absolute_axes(app, [guide_obj])
        if not axes:
            return None, []
        origin, u_vec, v_vec = axes[0]

        def _to3d(x: float, y: float) -> list[float]:
            return [
                float(origin[0]) + x * float(u_vec[0]) + y * float(v_vec[0]),
                float(origin[1]) + x * float(u_vec[1]) + y * float(v_vec[1]),
                float(origin[2]) + x * float(u_vec[2]) + y * float(v_vec[2]),
            ]

        raw_curves: list[tuple[str, Any]] = []
        ge = guide_obj.GeometricElements
        for j in range(1, int(ge.Count) + 1):
            g = ge.Item(j)
            try:
                tn = str(_vb_eval(app, "cx_typename", [g]))
            except Exception:  # noqa: BLE001
                continue
            if tn in ("Axis2D", "Point2D"):
                continue
            try:
                if bool(g.Construction):
                    continue
            except Exception:  # noqa: BLE001
                pass
            if tn in ("Line2D", "Circle2D", "Spline2D"):
                raw_curves.append((tn, g))

        if len(raw_curves) < 2:
            return None, []

        hsf = part.HybridShapeFactory
        created: list[Any] = []
        segs: list[Any] = []

        def _mk_pt(p3: list[float]) -> Any:
            pt = hsf.AddNewPointCoord(p3[0], p3[1], p3[2])
            geoset.AppendHybridShape(pt)
            part.UpdateObject(pt)
            created.append(pt)
            return part.CreateReferenceFromObject(pt)

        try:
            for tn, g in raw_curves:
                if tn == "Line2D":
                    p0 = [float(x) for x in _vb_eval(app, "cx_pt2d", [g.StartPoint])]
                    p1 = [float(x) for x in _vb_eval(app, "cx_pt2d", [g.EndPoint])]
                    seg = hsf.AddNewLinePtPt(_mk_pt(_to3d(*p0)), _mk_pt(_to3d(*p1)))
                    geoset.AppendHybridShape(seg)
                    part.UpdateObject(seg)
                    created.append(seg)
                    segs.append(seg)
                elif tn == "Circle2D":
                    t0, t1 = [float(x) for x in _vb_eval(app, "cx_param_ext", [g])]
                    span = abs(t1 - t0)
                    if span >= 2.0 * math.pi - 1e-4 or span <= 1e-6:
                        continue
                    p0 = [float(x) for x in _vb_eval(app, "cx_pt_at", [g, t0])]
                    pm = [float(x) for x in _vb_eval(app, "cx_pt_at", [g, 0.5 * (t0 + t1)])]
                    p1 = [float(x) for x in _vb_eval(app, "cx_pt_at", [g, t1])]
                    seg = hsf.AddNewCircle3Points(
                        _mk_pt(_to3d(*p0)), _mk_pt(_to3d(*pm)), _mk_pt(_to3d(*p1))
                    )
                    seg.SetLimitation(2)
                    geoset.AppendHybridShape(seg)
                    part.UpdateObject(seg)
                    created.append(seg)
                    segs.append(seg)
                elif tn == "Spline2D":
                    t0, t1 = [float(x) for x in _vb_eval(app, "cx_param_ext", [g])]
                    spl = hsf.AddNewSpline()
                    for k in range(25):
                        tk = t0 + (t1 - t0) * (k / 24.0)
                        px, py = [float(x) for x in _vb_eval(app, "cx_pt_at", [g, tk])]
                        spl.AddPoint(_mk_pt(_to3d(px, py)))
                    geoset.AppendHybridShape(spl)
                    part.UpdateObject(spl)
                    created.append(spl)
                    segs.append(spl)

            if len(segs) < 2:
                self._cleanup_created_shapes(part, created)
                return None, []
            joined = hsf.AddNewJoin(
                part.CreateReferenceFromObject(segs[0]),
                part.CreateReferenceFromObject(segs[1]),
            )
            for seg in segs[2:]:
                joined.AddElement(part.CreateReferenceFromObject(seg))
            geoset.AppendHybridShape(joined)
            part.UpdateObject(joined)
            created.append(joined)
            return part.CreateReferenceFromObject(joined), created
        except Exception:  # noqa: BLE001
            self._cleanup_created_shapes(part, created)
            return None, []

    def _cleanup_created_shapes(self, part: Any, created: list[Any]) -> None:
        if not created:
            return
        try:
            sel = part.Parent.Selection
            for obj in reversed(created):
                try:
                    sel.Clear()
                    sel.Add(obj)
                    sel.Delete()
                except Exception:  # noqa: BLE001
                    continue
            sel.Clear()
        except Exception:  # noqa: BLE001
            pass

    def _extract_sketch_ref_if_needed(self, name: str, ref: Any, created: list[Any]) -> Any:
        ext = None
        part = None
        try:
            part = self.conn.get_active_part() if hasattr(self.conn, "get_active_part") else None
            factory = self._factory()
            if part is None or not hasattr(factory, "AddNewExtract"):
                return ref
            obj = part.FindObjectByName(str(name))
            if not hasattr(obj, "GeometricElements"):
                return ref
            ext = factory.AddNewExtract(ref)
            self._get_geoset().AppendHybridShape(ext)
            part.UpdateObject(ext)
            created.append(ext)
            return part.CreateReferenceFromObject(ext)
        except Exception:  # noqa: BLE001
            if ext is not None and part is not None:
                self._cleanup_created_shapes(part, [ext])
            return ref

    def _sweep(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        guide_ref = self._ref(args["guide"])
        if args.get("radius") is not None:
            r_mm = float(args["radius"])
            sweep = self._factory().AddNewSweepCircle(guide_ref)
            sweep.Mode = 6
            sweep.SetRadius(1, r_mm)
            return self._finish(
                sweep, args.get("name"),
                f"Circular swept surface created: radius {r_mm:g} mm along guide '{args['guide']}'.",
            )
        profile_ref = self._ref(args["profile"])
        extract_helpers: list[Any] = []
        eff_profile = self._extract_sketch_ref_if_needed(args["profile"], profile_ref, extract_helpers)
        eff_guide = self._extract_sketch_ref_if_needed(args["guide"], guide_ref, extract_helpers)
        sweep = self._factory().AddNewSweepExplicit(eff_profile, eff_guide)
        try:
            return self._finish(
                sweep, args.get("name"),
                f"Swept surface created: profile '{args['profile']}' along guide '{args['guide']}'.",
            )
        except RuntimeError as error:
            # Multi-segment sketch guide fallback (verified B30: 3D wire join rel=5.81e-9).
            joined_ref = None
            created_helpers: list[Any] = []
            part = None
            if hasattr(self.conn, "get_active_part"):
                try:
                    part = self.conn.get_active_part()
                    self._cleanup_created_shapes(part, extract_helpers)
                    geoset = self._get_geoset()
                    joined_ref, created_helpers = self._build_joined_wire_from_sketch(
                        part, geoset, str(args["guide"])
                    )
                except Exception:  # noqa: BLE001
                    joined_ref = None
            if joined_ref is not None and part is not None:
                try:
                    sweep2 = self._factory().AddNewSweepExplicit(profile_ref, joined_ref)
                    return self._finish(
                        sweep2, args.get("name"),
                        f"Swept surface created (multi-segment guide joined into 3D wire): "
                        f"profile '{args['profile']}' along guide '{args['guide']}'.",
                    )
                except RuntimeError:
                    self._cleanup_created_shapes(part, created_helpers)
            raise PreconditionRejected(
                f"CATIA rejected the explicit sweep of '{args['profile']}' along "
                f"'{args['guide']}' at update and the feature was removed again. "
                "Measured on B30 2026-12-23 (Sport_Glasses_v0161): AddNewSweepExplicit "
                "sweeps fine along a SINGLE curve and fails with this same bare "
                "'update failed' when the guide is a sketch holding SEVERAL curves - "
                "a sketch with two tangent arcs + one line failed, while (a) the same "
                "profile along its first arc alone and (b) the three curves placed in "
                "three single-curve sketches, extracted with catia_gsd_extract and "
                "joined with catia_gsd_join into ONE curve, both swept (area 5351.16 "
                "mm2 against the source's 5350.96). So check the guide first: it has "
                "to be one curve. Nothing this call created was left behind. "
                f"Original error: {error}",
                code="SWEEP_GUIDE_NOT_SINGLE_CURVE", stage="execute", modified=False,
                next_actions=[
                    "Make the guide ONE curve: draw each piece in its own single-curve "
                    "sketch, extract them with catia_gsd_extract and join them with "
                    "catia_gsd_join, then pass that joined curve as 'guide'",
                    "Or build a GSD spline through the guide's sampled points "
                    "(catia_gsd_spline) and sweep along that single curve",
                ]) from error

    #: start_angle (deg) -> unit offset around a helix axis (see catia_helix).
    _HELIX_START_DIRECTION = {
        "z": lambda a: (math.cos(a), math.sin(a), 0.0),
        "x": lambda a: (0.0, math.cos(a), math.sin(a)),
        "y": lambda a: (math.sin(a), 0.0, math.cos(a)),
    }

    @staticmethod
    def _cone_helix_length(radius: float, height: float, pitch: float,
                           taper_degree: float, outward: bool) -> float | None:
        """Length of a helix winding up a cone (measured on B30 2026-12-23).

        AddNewHelix takes iTaperAngle in DEGREES: with iTaperOutward=true a
        taper of 5 deg on R3/pitch0.75/height4.5 gave 120.6031 mm (the radius
        grows by height*tan 5 deg), with false 105.7729 mm (it shrinks by the
        same); iTaperOutward=false with a negative angle grows again. With
        r(z) = R + k z the curve long side is
        ds = sqrt(1 + k^2 + (2*pi*r/pitch)^2) dz, integrated in r:
        F(r) = r/2*sqrt(a + b r^2) + a/(2*sqrt(b)) * ln(sqrt(b) r + sqrt(a+b r^2)).
        Returns None when the shrinking cone would reach radius 0.
        """
        k = abs(math.tan(math.radians(taper_degree)))
        if k < 1e-15:
            return (height / pitch) * math.hypot(2 * math.pi * radius, pitch)
        r_end = (radius + height * math.tan(math.radians(taper_degree))
                 * (1.0 if outward else -1.0))
        if r_end <= 0:
            return None
        a = 1.0 + k * k
        b = (2.0 * math.pi / pitch) ** 2
        sb = math.sqrt(b)

        def F(r: float) -> float:
            root = math.sqrt(a + b * r * r)
            return 0.5 * r * root + (a / (2.0 * sb)) * math.log(sb * r + root)

        return abs(F(r_end) - F(radius)) / k

    def _helix(self, args: dict[str, Any]) -> dict[str, Any]:

        """A GSD helix - the path a thread is swept along (2026-12-16, P0-1).

        Signature read from CATGSMIDLItfTypeLib.tlb on B30, HybridShapeFactory:
        AddNewHelix(iAxis, iInvertAxis, iStartingPoint, iPitch, iHeight,
        iClockwiseRevolution, iStartingAngle, iTaperAngle, iTaperOutward).
        Measured on B30 2026-12-16: axis Z through the origin, start (3, 0, 0),
        pitch 0.75, height 4.5 (6 turns) -> length 113.1868 mm, which is
        sqrt((2*pi*3)^2 + 0.75^2) * 6.

        A GSD curve is a curve, not a solid. Part Design Rib/Slot do NOT take a
        GSD curve as their centre curve on this build (measured the same day:
        AddNewSlot/AddNewRib with a GSD line or helix -> 'type mismatch';
        AddNewSlotFromRef/AddNewRibFromRef -> 'method failed'), so cutting along
        this helix is catia_sweep_cut's job (GSD sweep -> CloseSurface -> boolean).
        """
        def _number(key: str, default: float | None = None) -> float | None:
            raw = args.get(key, default)
            if raw is None:
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                raise ArgumentRejected(
                    f"{key}={raw!r} is not a number. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate") from None

        radius = _number("radius")
        height = _number("height")
        if radius is None or radius <= 0:
            raise ArgumentRejected(
                "catia_helix needs 'radius' > 0 (the base circle's radius, mm). "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        if height is None or height <= 0:
            raise ArgumentRejected(
                "catia_helix needs 'height' > 0 (total height along the axis, mm). "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        pitch = _number("pitch")
        turns = _number("turns")
        if pitch is not None and turns is not None:
            raise ArgumentRejected(
                "Give 'pitch' (mm per turn) OR 'turns' - pitch would then be "
                "height/turns, and two answers to one question can disagree. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        if pitch is None and turns is None:
            raise ArgumentRejected(
                "Give 'pitch' (mm per turn) or 'turns': the height alone does not "
                "say how tightly the helix winds. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        if turns is not None:
            if turns <= 0:
                raise ArgumentRejected(
                    "turns must be > 0. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate")
            pitch = height / turns
        if pitch <= 0:
            raise ArgumentRejected(
                "pitch must be > 0 (mm per turn). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")

        axis = str(args.get("axis") or "z").lower()
        if axis not in ("x", "y", "z"):
            raise ArgumentRejected(
                "axis must be 'x', 'y' or 'z'. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        center_raw = args.get("center") or [0.0, 0.0, 0.0]
        try:
            center = [float(v) for v in center_raw]
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "center must be [x, y, z] in mm. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate") from None
        if len(center) != 3:
            raise ArgumentRejected(
                "center must be [x, y, z] in mm. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        cx, cy, cz = center
        angle = math.radians(_number("start_angle", 0.0) or 0.0)
        ux, uy, uz = self._HELIX_START_DIRECTION[axis](angle)
        # iTaperAngle is in DEGREES, like every other angle on this factory
        # (measured on B30 2026-12-23: 5.0 with iTaperOutward=true on
        # R3/pitch0.75/height4.5 gives the growing cone, 120.6031 mm,
        # while 5 radians-as-angle - what 0.3.195 passed - built a 0.0873
        # degree taper, 113.0577 mm, and the reply blamed the measurement).
        taper_degree = _number("taper_angle", 0.0) or 0.0
        clockwise = bool(args.get("clockwise", False))
        invert_axis = bool(args.get("invert_axis", False))
        taper_outward = bool(args.get("taper_outward", False))

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        hsf = self._factory()
        geoset = self._get_geoset()

        # The axis line and the start point are real tree elements, not
        # throwaway objects: the helix references them, so they are appended
        # first (same rule as _pattern_axis_reference in part_design).
        d = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}[axis]
        p1 = hsf.AddNewPointCoord(cx, cy, cz)
        p2 = hsf.AddNewPointCoord(cx + d[0], cy + d[1], cz + d[2])
        geoset.AppendHybridShape(p1)
        geoset.AppendHybridShape(p2)
        axis_line = hsf.AddNewLinePtPt(
            part.CreateReferenceFromObject(p1), part.CreateReferenceFromObject(p2))
        geoset.AppendHybridShape(axis_line)
        start_point = hsf.AddNewPointCoord(
            cx + radius * ux, cy + radius * uy, cz + radius * uz)
        geoset.AppendHybridShape(start_point)
        part.Update()

        helix = hsf.AddNewHelix(
            part.CreateReferenceFromObject(axis_line),
            invert_axis,
            part.CreateReferenceFromObject(start_point),
            pitch, height,
            clockwise,
            0.0,          # iStartingAngle: the starting point above already fixes it
            taper_degree,
            taper_outward,
        )
        geoset.AppendHybridShape(helix)
        self._safe_update(helix)
        if args.get("name"):
            try:
                helix.Name = str(args["name"])
            except Exception:                     # noqa: BLE001 - name is a courtesy
                pass
        self._safe_update(part)
        self.conn.refresh_display()

        helix_name = str(getattr(helix, "Name", "") or "helix")
        length = self._curve_length_mm(part.CreateReferenceFromObject(helix))
        expected_turns = height / pitch
        expected_length = self._cone_helix_length(
            radius, height, pitch, taper_degree, taper_outward)
        data: dict[str, Any] = {
            "name": helix_name,
            "radius_mm": round(radius, 6),
            "height_mm": round(height, 6),
            "pitch_mm": round(pitch, 6),
            "turns": round(expected_turns, 6),
            "axis": axis,
            "center": [round(v, 6) for v in center],
            "start_point": [round(cx + radius * ux, 6), round(cy + radius * uy, 6),
                            round(cz + radius * uz, 6)],
            "clockwise": clockwise,
            "invert_axis": invert_axis,
            "length_mm": round(length, 4) if length is not None else None,
            "expected_length_mm": (round(expected_length, 4)
                                     if expected_length is not None else None),
        }
        message = (
            f"Helix '{helix_name}' created: R{radius:g}, pitch {pitch:g} mm, height "
            f"{height:g} mm ({expected_turns:g} turns) around the {axis.upper()} "
            f"axis through ({cx:g}, {cy:g}, {cz:g})."
        )
        if length is not None:
            if expected_length is not None:
                message += f" Length {length:.4f} mm (analytic {expected_length:.4f})."
                if abs(length - expected_length) > 0.01 * expected_length:
                    message += (
                        " NOTE: the measured length disagrees with the analytic"
                        " one by more than 1 % - check pitch/turns/handedness.")
            else:
                message += (f" Length {length:.4f} mm (no analytic value: the "
                            "taper shrinks the radius to or below zero).")
        message += (" A curve, not a solid: cut along it with "
                    "catia_sweep_cut(profile=..., guide='" + helix_name + "').")
        return {
            "ok": True,
            "code": "OK",
            "tool": "catia_helix",
            "message": message,
            "modified": True,
            "data": data,
        }

    def _sweep_cut(self, args: dict[str, Any]) -> dict[str, Any]:
        """Sweep a closed profile along a guide and subtract the solid it makes.

        The route the 2026-12-16 report (P0-1, M6x0.25 thread) could not find:
        Part Design Rib/Slot refuse a GSD centre curve on this build, so the cut
        is GSD sweep -> CloseSurface -> boolean remove. Measured on B30
        2026-12-16: 20x20x8 block at 3200.0 mm3, R3 helix (pitch 0.75, height 6),
        a 3-line triangle profile as 3D lines joined into one curve ->
        3150.49 mm3 (-49.51).

        The profile must be ONE closed curve. A sketch made of SEVERAL separate
        lines is not one curve: the same triangle drawn as a 3-line sketch failed
        at UpdateObject, while the joined 3D lines swept. Hence
        'profile_points': the tool builds that polygon and joins it itself.
        """
        guide = args.get("guide")
        if not guide or not str(guide).strip():
            raise ArgumentRejected(
                "catia_sweep_cut needs 'guide' (the center curve to sweep "
                "along - normally the helix from catia_helix). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        guide = str(guide).strip()
        profile = args.get("profile")
        points = args.get("profile_points")
        if bool(profile) == bool(points):
            raise ArgumentRejected(
                "Give exactly ONE of 'profile' (name of an existing single "
                "closed curve) or 'profile_points' ([[x, y, z], ...] world mm "
                "corners of a closed polygon). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        # SHAPE-VALIDATED BEFORE THE CONNECTION IS TOUCHED: a malformed
        # profile_points must refuse the same way on a machine with no CATIA.
        corners: list[list[float]] = []
        if points is not None:
            if not isinstance(points, (list, tuple)) or len(points) < 3:
                raise ArgumentRejected(
                    "'profile_points' must list at least 3 [x, y, z] corners. "
                    "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
            for item in points:
                if not isinstance(item, (list, tuple)) or len(item) != 3:
                    raise ArgumentRejected(
                        f"every profile_points entry must be [x, y, z] in mm; "
                        f"got {item!r}. Nothing was created.",
                        code="BAD_ARGUMENT", stage="validate")
                try:
                    corners.append([float(v) for v in item])
                except (TypeError, ValueError):
                    raise ArgumentRejected(
                        f"every profile_points entry must be [x, y, z] in mm; "
                        f"got {item!r}. Nothing was created.",
                        code="BAD_ARGUMENT", stage="validate") from None

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        target_name = args.get("target_body")
        from catia_mcp.tools.part_design import PartDesignTools  # noqa: PLC0415
        pd = PartDesignTools(self.conn)
        if target_name:
            target = self._body_by_name(part, str(target_name))
        else:
            target = self.conn.get_active_part_body()
        target_name = str(target.Name)

        base = str(args.get("name") or "SweepCut")
        hb = self._get_geoset()
        created: list[Any] = []
        cutter_created = False
        try:
            if points is not None:
                hsf = self._factory()
                pt_objs = []
                for corner in corners:
                    pt = hsf.AddNewPointCoord(corner[0], corner[1], corner[2])
                    hb.AppendHybridShape(pt)
                    created.append(pt)
                    pt_objs.append(pt)
                line_objs = []
                for index in range(len(pt_objs)):
                    a = pt_objs[index]
                    b = pt_objs[(index + 1) % len(pt_objs)]
                    line = hsf.AddNewLinePtPt(
                        part.CreateReferenceFromObject(a),
                        part.CreateReferenceFromObject(b))
                    hb.AppendHybridShape(line)
                    created.append(line)
                    line_objs.append(line)
                part.Update()
                join = hsf.AddNewJoin(
                    part.CreateReferenceFromObject(line_objs[0]),
                    part.CreateReferenceFromObject(line_objs[1]))
                for line in line_objs[2:]:
                    join.AddElement(part.CreateReferenceFromObject(line))
                hb.AppendHybridShape(join)
                created.append(join)
                self._safe_update(part)
                profile_ref = part.CreateReferenceFromObject(join)
                profile_label = f"{len(corners)}-point closed polygon (joined)"
            else:
                profile_ref = self._ref(str(profile))
                profile_label = str(profile)

            guide_ref = self._ref(guide)
            sweep = self._factory().AddNewSweepExplicit(profile_ref, guide_ref)
            hb.AppendHybridShape(sweep)
            created.append(sweep)
            self._safe_update(sweep)
            if args.get("name"):
                try:
                    sweep.Name = base
                except Exception:                 # noqa: BLE001 - name is a courtesy
                    pass
            self._safe_update(part)
            surface_name = str(getattr(sweep, "Name", "") or base)

            # The cutter is a separate body; CloseSurface creates its solid in
            # the ACTIVE body, so make one first and close into it.
            cutter_name = f"{base}_Cutter"
            taken = {str(part.Bodies.Item(i).Name)
                     for i in range(1, int(part.Bodies.Count) + 1)}
            suffix = 2
            while cutter_name in taken:
                cutter_name = f"{base}_Cutter.{suffix}"
                suffix += 1
            pd.execute("catia_new_body", {"name": cutter_name})
            cutter_created = True
            self._close_surface({"surface": surface_name})

            before = pd._body_volume_mm3(part, target)
            boolean_reply = envelope_message(pd.execute("catia_boolean", {
                "operation": "remove", "tool_body": cutter_name,
                "target_body": target_name}))
            after = pd._body_volume_mm3(part, target)
            # Hide the helper GSD sweep/profile geometry so STL envelopes and
            # screenshots measure only the resulting solid (SetShow(1) = Hide).
            try:
                sel = part.Parent.Selection
                sel.Clear()
                for obj in created:
                    try:
                        sel.Add(obj)
                    except Exception:  # noqa: BLE001
                        continue
                if int(sel.Count) > 0:
                    sel.VisProperties.SetShow(1)
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass
            self.conn.refresh_display()
            delta = None
            if before is not None and after is not None:
                delta = after - before
            data = {
                "surface": surface_name,
                "profile": profile_label,
                "guide": guide,
                "target_body": target_name,
                "cutter_body": cutter_name,
                "volume_before_mm3": round(before, 4) if before is not None else None,
                "volume_after_mm3": round(after, 4) if after is not None else None,
                "removed_mm3": round(-delta, 4) if delta is not None else None,
            }
            message = (
                f"Swept cut along '{guide}': profile {profile_label} -> surface "
                f"'{surface_name}' -> body '{cutter_name}' -> removed from "
                f"'{target_name}'. Volume "
                + (f"{before:.4f} -> {after:.4f} mm3 (delta {delta:+.4f})."
                   if delta is not None else "(volume not read).")
            )
            if delta is not None and abs(delta) < 1e-9:
                message += (
                    " WARNING: the cut removed NOTHING - the swept solid does not "
                    "intersect the target body. Check that the guide runs through "
                    "the material and that the profile is positioned on it.")
            return {
                "ok": True,
                "code": "OK",
                "tool": "catia_sweep_cut",
                "message": message,
                "modified": True,
                "data": data,
            }
        except Exception as error:             # noqa: BLE001 - clean up, then re-raise
            for item in reversed(created):
                try:
                    self._drop_element(item)
                except Exception:              # noqa: BLE001 - best effort
                    pass
            if cutter_created:
                try:
                    body = self._body_by_name(part, f"{base}_Cutter")
                    self._drop_element(body)
                except Exception:              # noqa: BLE001 - best effort
                    pass
            raise

    def _curve_length_mm(self, reference: Any) -> float | None:
        """Length of a curve in mm, or None.

        ``Measurable.Length`` gives a curve's perimeter in mm (unlike Area and
        Volume, which are MKS) - the same reading ``_on_curve_note`` uses for a
        normal plane's position. None, never a zero.
        """
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            return float(spa.GetMeasurable(reference).Length)
        except Exception:  # noqa: BLE001 - an unreadable length is not 0 mm
            return None

    def _body_by_name(self, part: Any, name: str) -> Any:
        for index in range(1, int(part.Bodies.Count) + 1):
            body = part.Bodies.Item(index)
            if str(body.Name) == str(name):
                return body
        names = ", ".join(str(part.Bodies.Item(i).Name)
                          for i in range(1, int(part.Bodies.Count) + 1))
        raise ArgumentRejected(
            f"No body named '{name}'. Top-level bodies: {names or 'none'}.")

    def _engrave_cleanup(self, created: list[str], body_name: str | None,
                         body_was_created: bool = True) -> str:
        """Take back everything an engrave attempt made; say what is ACTUALLY left.

        Two defects of the 2026-11-10 bottle report are fixed here, and both were
        the reply talking about the model without looking at it:

        * it said "Cleanup could not remove body 'CurveEngrave_A' - the tree may
          still hold them" while `catia_list_bodies` showed ONE body: the boolean
          had already consumed the cutter (``tool_body_consumed: true``), so
          deleting it BY NAME failed and the failure was read as "still there".
          A body that is gone cannot be deleted - this now checks before it
          speaks, and reports the bodies that remain.
        * the deletion order took the point out before the plane that references
          it, which is what raises CATIA's modal 警告 (『已移除授权输入
          "参考点"』). `created` is ordered by dependency, so reversing it deletes
          dependents first: tube, profile, plane, point.

        The 2026-11-11 report found the other half of the same defect, and it is
        why this now checks three things instead of one: an engrave refused at
        ``ENGRAVE_CURVE_UNPARAMETRISABLE`` replied "Nothing this call created was
        left behind ... Bodies now: 零件几何体" while the point-on-curve element it
        had added ('OvalOnSkin3D_at0.5') was still in the tree, and
        ``catia_update_part`` named that element as what stops every later update
        - 2/2 reproducible. Only BODIES were checked. So: every name is looked up
        AGAIN after its delete, the body is looked up again too, and the part is
        asked to update - a tree that will not update cannot be called clean even
        when every name is gone.
        """
        from catia_mcp.tools.part_design import PartDesignTools

        pd = PartDesignTools(self.conn)
        part = self.conn.get_active_part()
        consumed = False

        def exists(name: str) -> bool | None:
            """Is it in the tree? None when the part cannot answer."""
            try:
                return part.FindObjectByName(name) is not None
            except Exception:  # noqa: BLE001 - a part that will not be asked
                return None

        if body_name and body_was_created:
            if not self._body_exists(part, body_name):
                # Already consumed by the boolean - nothing to delete, and
                # nothing to report as a failure either. Only a body this call
                # actually made can be described this way: when the refusal
                # happens BEFORE catia_new_body there is no cutter at all, and
                # saying "consumed by the boolean" would explain away an
                # element that is simply absent.
                consumed = True
            else:
                try:
                    pd.execute("catia_delete_body",
                               {"name": body_name, "force": True})
                except Exception:  # noqa: BLE001 - the check below is the answer
                    pass
        for name in reversed(created):
            if exists(name) is False:
                continue                      # it went with the body
            try:
                pd.execute("catia_delete_feature", {"feature_name": name})
            except Exception:  # noqa: BLE001 - the check below is the answer
                pass

        # "I CALLED DELETE" IS NOT "IT IS GONE". Ask again, in the same
        # dependents-first order, before this speaks about the tree at all.
        still: list[str] = []
        unchecked: list[str] = []
        for name in reversed(created):
            present = exists(name)
            if present is None:
                unchecked.append(f"'{name}'")
            elif present:
                still.append(f"'{name}'")
        body_still = bool(body_name) and self._body_exists(part, body_name)

        # AND THE TREE HAS TO STILL UPDATE. A leftover element that cannot update
        # is worse than one that can: CATIA stops every later update at it. The
        # 2026-11-11 report is exactly this pair - "Nothing this call created was
        # left behind" in the same reply that left 'OvalOnSkin3D_at0.5' in the
        # tree, and catia_update_part naming it as the blocker 2/2.
        culprits = self._tree_update_culprits(part)

        bodies = [str(part.Bodies.Item(i).Name)
                  for i in range(1, int(getattr(part.Bodies, "Count", 0)) + 1)]
        body_text = (" Bodies now: " + (", ".join(bodies) if bodies else "none")
                     + ".")

        if (not body_still and not still and not unchecked
                and culprits is None):
            return (" Nothing this call created was left behind"
                    + (" (the cutter body had already been consumed by the "
                       "boolean, so there was nothing to delete)" if consumed else "")
                    + ", and the part still updates." + body_text)

        parts: list[str] = []
        if body_still:
            parts.append(f"The cutter body '{body_name}' is still in the tree")
        if still:
            parts.append("The delete ran but these are STILL in the tree: "
                         + ", ".join(still))
        if unchecked:
            parts.append("These could not be checked - their delete failed and this "
                         "part cannot answer for a name: " + ", ".join(unchecked))
        if culprits:
            from catia_mcp.update_errors import describe

            parts.append("And the part no longer updates: " + describe(culprits)
                         + " - every later update stops there, so delete "
                         + ("it" if len(culprits) == 1 else "them")
                         + " with catia_delete_feature and update again")
        elif culprits == []:
            parts.append("And the part no longer updates, though no single element "
                         "reproduces it on its own, so the tree is not clean either "
                         "way")
        return " " + " ".join(part + "." for part in parts) + body_text

    def _tree_update_culprits(self, part: Any) -> list[str] | None:
        """None when the part updates, else the names that fail on their own.

        ``part.Update()`` is the only thing that can vouch for the tree, and the
        walk behind ``failing_elements`` costs one COM call per element (measured
        2026-11-03: 49.9 s over 91 elements), so it only runs when the update has
        already failed. An empty list means "it fails but no element does on its
        own" - a relation between features, which this cannot name.
        """
        try:
            part.Update()
            return None
        except Exception:  # noqa: BLE001 - the walk below is the answer
            pass
        from catia_mcp.update_errors import failing_elements

        try:
            return failing_elements(part)
        except Exception:  # noqa: BLE001 - unnameable is still "not clean"
            return []

    def _body_exists(self, part: Any, name: str) -> bool:
        try:
            for i in range(1, int(part.Bodies.Count) + 1):
                if str(part.Bodies.Item(i).Name) == str(name):
                    return True
        except Exception:  # noqa: BLE001 - unreadable is not "gone"
            return True
        return False

    def _surface_engrave(self, args: dict[str, Any]) -> str:
        """A constant-depth groove along a curve that lies ON a surface.

        THE ROUTE THREE 2026-11-10 REPORTS COULD NOT FIND. They needed "cut the
        letter into the curved face" and every path via the surface was refused
        (split of a projected curve, fill of it, Sew/Wrap never update), so 0.3.95
        declined to wrap an engrave tool at all. That was right about the SURFACE
        route and wrong about the capability: measured on B30 2026-11-10, this
        chain runs end to end with tools that already existed -

            plane normal to the curve -> circle of radius = depth on it
            -> sweep that circle along the curve (a tube) -> CloseSurface
            -> catia_boolean(remove)

        and the numbers say why it works: the tube is CENTRED on a curve that lies
        ON the surface, so exactly half of it is inside the material. A r=4 trace
        on a r=40 cylinder produced a 5.9657 mm3 tube (2*pi^2*R*r^2 = 5.97) and
        removed 2.974 mm3 - the half. The depth is therefore the RADIUS, measured
        along the surface normal everywhere, which is the thing a planar pocket
        cannot do (its depth follows an axis).
        """

        # ── batch: many curves, one cutter body, one boolean ────────────────
        # An explicit but EMPTY list is a different mistake from passing no
        # curve at all, and it gets its own refusal (CURVES_REQUIRED) instead of
        # falling through to "needs 'curve'".
        if args.get("curves") is not None:
            return self._surface_engrave_many(args)
        # Arguments are settled BEFORE CATIA is touched: an argument error must
        # not depend on a document being open, and 'helpers' has three legal
        # values, one of which is the default.
        curve = args.get("curve")
        if not curve:
            raise ArgumentRejected(
                "catia_surface_engrave needs 'curve' (or 'curves' for several): "
                "the element that lies ON the surface - normally the one "
                "catia_gsd_project produced. Nothing was created.",
                code="CURVE_REQUIRED", stage="validate")
        curve = str(curve)
        depth, position, helpers = self._engrave_common(args)

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        target_name = args.get("target_body")
        target = (self._body_by_name(part, str(target_name)) if target_name
                  else self.conn.get_active_part_body())
        curve_ref = self._ref(curve)
        length = self._curve_length_mm(curve_ref)

        base = str(args.get("name") or f"Engrave_{curve}")
        taken = {str(part.Bodies.Item(i).Name)
                 for i in range(1, int(part.Bodies.Count) + 1)}
        body_name = base
        suffix = 2
        while body_name in taken:
            body_name = f"{base}.{suffix}"
            suffix += 1

        created: list[str] = []
        # Whether a cutter body was ever made. The refusal can happen earlier (a
        # curve that cannot carry a point), and then there is nothing for the
        # boolean to have consumed - the cleanup must not say there was.
        body_created = False
        # The boolean's own reply names the feature CATIA actually created, and
        # this is the only chance to keep it: the caller needs it to undo a groove
        # that turned out to be a cavity (2026-11-11, §2.5).
        boolean_reply: str | None = None
        tube_facts = ""
        try:
            tube_name = self._engrave_cutter(curve, base, depth, position, created)

            from catia_mcp.tools.part_design import PartDesignTools

            pd = PartDesignTools(self.conn)
            pd.execute("catia_new_body", {"name": body_name})
            body_created = True
            self._close_tube(curve, tube_name)

            # MEASURE THE CUTTER BEFORE THE BOOLEAN EATS IT. catia_boolean
            # consumes the tool body, so once it reports NO_MATERIAL the tube is
            # gone and its numbers are unrecoverable - which is why the report got
            # "shares no VOLUME" and nothing else. Three numbers make the failure
            # actionable: how big the tube is, how far it is from the material,
            # and over what length it was swept.
            # The measurement must never become the failure: if any of it cannot
            # be read, the boolean's own code is what the caller needs to see.
            try:
                tube_body = self._body_by_name(part, body_name)
                tube_volume = pd._body_volume_mm3(part, tube_body)
                tube_gap = self._cutter_gap(
                    part.CreateReferenceFromObject(tube_body),
                    part.CreateReferenceFromObject(target))
            except Exception:  # noqa: BLE001 - diagnostics, not the operation
                tube_volume, tube_gap = None, None
            tube_facts = (
                " The cutter was measured before it was consumed:"
                + (f" a {tube_volume:.4f} mm3 tube" if tube_volume is not None
                   else " a tube whose volume could not be read")
                + (f" swept over {length:.3f} mm of curve" if length else "")
                + (f", its body {tube_gap:.4f} mm from '{target.Name}' at the "
                   "closest point" if tube_gap is not None else
                   ", and its distance to '" + str(target.Name) + "' could not be "
                   "measured")
                + (". A tube that touches at 0.0000 mm and still removes nothing is "
                   "GRAZING the body, not buried in it: the curve it swept along "
                   "meets the body at a point or two instead of running through "
                   "it. Compare the swept length above with the length of the "
                   "element you projected - a curve that is a small fraction of it "
                   "is a fragment that merely touches, which is what a projection "
                   "onto a curved face can produce (measured on a lofted bottle "
                   "face 2026-11-10: 4.000 mm of a 63.947 mm outline)"
                   if tube_gap is not None and tube_gap < 0.05 else "."))
            pd.execute("catia_set_active_body", {"name": str(target.Name)})
            before = pd._body_volume_mm3(part, target)
            boolean_reply = pd.execute(
                "catia_boolean", {"operation": "remove",
                                  "tool_body": body_name,
                                  "target_body": str(target.Name)})
            after = pd._body_volume_mm3(part, target)
        except Exception as error:
            note = self._engrave_cleanup(created, body_name, body_created)
            # Keep the specific code the boolean or a GSD step already chose -
            # TOOL_DOES_NOT_TOUCH ("'FarEngrave' is 200.0579 mm away") is a much
            # better answer than a wrapper's ENGRAVE_FAILED. FeatureRejected is
            # NOT a CodedError subclass (it carries .code without inheriting it),
            # so the test is on the attribute, not the class.
            if getattr(error, "code", None):
                error.args = (str(error) + tube_facts + note,)
                raise
            raise PreconditionRejected(
                f"Engraving along '{curve}' failed: "
                f"{str(error).splitlines()[0][:160]}.{tube_facts}{note}",
                code="ENGRAVE_FAILED", stage="execute", modified=False,
                next_actions=[
                    "Check that the curve really lies ON the target body - a "
                    "curve that floats above it removes nothing, and one that "
                    "misses it entirely cannot be swept into a cutter",
                    "Build the curve with catia_gsd_project onto the surface "
                    "first; it is what makes the depth follow the normal",
                ],
            ) from error

        removed = (before - after) if (before is not None and after is not None) else None
        # THE PREDICTION COMES FROM THE CUTTER, NOT FROM THE LENGTH. The cutter
        # body was measured before the boolean ate it, so its volume is what was
        # actually swept; length * pi * r^2 is only that estimate, and it is not
        # even available when the curve is a sketch whose length cannot be read
        # (measured 2026-11-11: a 60 mm sketch line left `length` None, the ratio
        # check silently skipped, and the reply still claimed "HALF of it is
        # inside the material" for a cut that removed the whole tube).
        if tube_volume is not None and tube_volume > 0:
            expected = tube_volume / 2.0
        elif length:
            expected = length * math.pi * depth * depth / 2.0
        else:
            expected = None

        # THE BOOLEAN'S OWN NAME FOR WHAT IT MADE. Until 0.3.104 the reply called
        # the groove "a 0.4 mm deep groove" and never said which feature held it,
        # so taking one back out meant guessing or running list_features: the
        # 2026-11-11 report asked to delete 'GlyphA_Engrave0' (the name it passed
        # as `name`), got "Deleted 0 element(s)", and found the real nodes were
        # 移除.2 .. 移除.7.
        boolean_feature = None
        found = re.search(r"\(feature '([^']+)'\)", str(boolean_reply or ""))
        if found:
            boolean_feature = found.group(1)
        undo = (f" The feature this call created is '{boolean_feature}': "
                f"catia_delete_feature('{boolean_feature}') takes it back out."
                if boolean_feature else
                " catia_list_features shows the feature this call created.")

        body_line = (f"Removed {removed:.3f} mm3" if removed is not None
                     else "Removed an amount that could not be measured")
        if removed is not None and expected:
            body_line += (f" against the {expected:.3f} mm3 a {depth:g} mm tube "
                          "lying half in the material predicts")

        # No "removed nothing" branch here: catia_boolean(remove) already measures
        # the body either side of itself and refuses with NO_MATERIAL, so anything
        # reaching this line took material off. A second check would be dead code
        # (0.3.96 removed one of those rather than keeping it as decoration).
        kind, verdict, tail = _engrave_outcome(removed, expected, depth)
        if kind in ("buried", "floating"):
            verdict += undo
        length_text = (f"{length:.3f} mm of it" if length is not None
                       else "it")
        return (
            f"Engraved along '{curve}' into '{target.Name}': a {depth:g} mm deep "
            f"groove over {length_text}. {body_line}.{verdict}{tail} This is a "
            "groove ALONG the curve, not a filled glyph: for a letter, pass its "
            "OUTLINE (catia_sketch_strokes draws one in a call) - not its middle."
            + self._engrave_helpers(created, helpers)
        )

    def _engrave_common(self, args: dict[str, Any]) -> tuple[float, float, str]:
        """depth, position and helpers - the arguments both engrave paths share.

        One copy for the single-curve call and the batch one, so a depth of 0 is
        refused with the same code whichever way the caller arrived. ``depth`` is
        read with .get on purpose: a missing key used to escape as a KeyError,
        which is neither a CodedError nor anything a caller can act on.
        """
        try:
            depth = float(args.get("depth"))
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "catia_surface_engrave needs 'depth': the groove depth in mm, "
                "which is also the sweep radius. Got "
                f"{args.get('depth')!r}")
        if depth <= 0:
            raise ArgumentOutOfRange(
                f"depth must be positive; got {depth}. A groove of depth 0 would "
                "remove nothing.", code="DEPTH_OUT_OF_RANGE", stage="validate")
        position = float(args.get("position", 0.5))
        if not 0.0 < position < 1.0:
            raise ArgumentOutOfRange(
                "position is a FRACTION of the curve's length (0.5 = its middle) "
                f"and must lie strictly between 0 and 1; got {position}. It only "
                "places the plane that orients the profile.",
                code="POSITION_OUT_OF_RANGE", stage="validate")
        helpers = str(args.get("helpers") or "hide")
        if helpers not in ("hide", "show", "keep"):
            raise ArgumentRejected(
                f"helpers must be 'hide', 'show' or 'keep'; got {helpers!r}. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        return depth, position, helpers

    def _engrave_cutter(self, curve: str, prefix: str, depth: float,
                        position: float, created: list[str]) -> str:
        """plane -> point-on-curve -> circle -> tube, for ONE curve.

        Returns the tube's name and appends every element it made to ``created``
        in DEPENDENCY order (point, plane, profile, tube), because
        ``_engrave_cleanup`` deletes that list backwards: taking the point out
        before the plane that references it raises CATIA's modal 警告
        ('已移除授权输入 "参考点"'), which is what the 2026-11-10 bottle
        report photographed.

        One function for both engrave paths on purpose: the POINT_ON_CURVE matrix
        below is a claim about which curves work, and a second copy of it is a
        second thing to forget to update.
        """
        plane_name = f"{prefix}_N"
        profile_name = f"{prefix}_P"
        tube_name = f"{prefix}_T"
        try:
            plane_reply = self._plane_normal_to_curve(
                {"curve": curve, "position": position, "name": plane_name})
        except CodedError as error:
            # WHICH CURVES CAN CARRY A POINT-ON-CURVE PARAMETER, measured on
            # B30 2026-11-11 one fresh document per case (a failed update is
            # document-wide, so eleven cases in one part measured the first
            # failure eleven times). WORK: gsd_line, extract of a gsd_line,
            # an OPEN gsd_spline, and a SKETCH outline projected onto a face.
            # REFUSE: gsd_circle, its extract, a CLOSED gsd_spline, and the
            # projection of any of those - including a closed spline's, so
            # "it came from catia_gsd_project" is NOT the test. The 0.3.100
            # message said the projection was what mattered; the 2026-11-11
            # report followed that advice and got refused, so it is written
            # as the matrix now.
            if getattr(error, "code", "") != "POINT_ON_CURVE_FAILED":
                raise
            modified = bool(getattr(error, "modified", False))
            stranded = re.search(r"already added \('([^']+)'\)", str(error))
            raise PreconditionRejected(
                f"'{curve}' cannot carry a point-on-curve parameter, which this "
                "route needs: the profile plane is built normal to the curve at "
                "that point. Which curves do, measured on B30 2026-11-11 one "
                "fresh document per case: a catia_gsd_line yes, the extract of "
                "one yes, an OPEN 3D spline yes, and a SKETCH outline projected "
                "onto the face yes. A catia_gsd_circle no, its extract no, a "
                "CLOSED spline no, and the projection of any of those onto a "
                "face no - including a closed spline's projection, so 'it came "
                "from catia_gsd_project' is not what decides. What the working "
                "ones share is an OPEN curve, or a sketch outline projected "
                "onto the surface."
                + (f" The point this call added ('{stranded.group(1)}') could "
                   "not be removed - delete it with catia_delete_feature "
                   "before updating the part." if modified and stranded else
                   "" if not modified else
                   " A point this call added may still be in the tree - check "
                   "before the next update."),
                code="ENGRAVE_CURVE_UNPARAMETRISABLE", stage="execute",
                modified=modified,
                next_actions=[
                    "Draw the outline in a SKETCH and project THAT onto the "
                    "face: a projected sketch outline carries the parameter "
                    "(measured 2026-11-11) and is the route this tool is built "
                    "for",
                    "Or engrave along a catia_gsd_line / an OPEN catia_gsd_spline: "
                    "both carry it. A CLOSED curve does not - that includes "
                    "catia_gsd_circle and catia_gsd_spline(closed=true), and "
                    "their projections",
                ]) from error
        # The point the plane tool made is named after the curve and the
        # position, and it is the only thing the profile can be centred on
        # that is guaranteed to lie ON the curve.
        origin = re.search(r"origin '([^']+)'", plane_reply or "")
        centre = origin.group(1) if origin else f"{curve}_at{position:g}"
        created.append(centre)
        created.append(plane_name)
        self._circle({"center": centre, "support_plane": plane_name,
                      "radius": depth, "name": profile_name})
        created.append(profile_name)
        self._sweep({"profile": profile_name, "guide": curve,
                     "name": tube_name})
        created.append(tube_name)
        return tube_name

    def _close_tube(self, curve: str, tube_name: str) -> None:
        """Turn one swept tube into a solid, or say why it would not close.

        Shared by both engrave paths for the same reason ``_engrave_cutter`` is:
        the sentence below is a measured claim (open guides are FINE - an earlier
        version of it blamed them and was wrong), and two copies of a correction
        are two chances to keep the wrong one.
        """
        try:
            self._close_surface({"surface": tube_name})
        except Exception as error:  # noqa: BLE001 - this is the usual break
            raise PreconditionRejected(
                f"The sweep along '{curve}' produced a surface that CloseSurface "
                f"will not close ({str(error).splitlines()[0][:120]}). OPEN "
                "guides are normally FINE - CloseSurface closes the two ends of "
                "the pipe by itself, measured on B30 2026-11-11 with a 50 mm "
                "segment (19.5829 mm3 removed) and a 65.682 mm open spline "
                "(25.6436 mm3) - so this is about the surface the sweep "
                "actually made, not about the curve being open. An earlier "
                "version of this message blamed open guides and was wrong. "
                "Check that the sweep produced a real pipe (its area, or its "
                "distance to the body) before retrying.",
                code="ENGRAVE_TUBE_NOT_CLOSED", stage="execute",
                modified=False) from error

    #: How many stations a variable sweep will build. Each station is a point, a
    #: plane and a circle, and the whole thing is ONE loft; 200 is far past any
    #: real transition and stops a typo from turning into a ten-minute build.
    _SWEEP_MAX_STATIONS = 200

    #: Points per elliptic station. 64 puts them 5.6 degrees apart, and a closed
    #: spline through points that sit ON the curve is that curve: measured on B30
    #: 2026-11-14, a 10 x 6 ellipse came back 51.0540 mm long against the exact
    #: 51.0543, and a two-section loft through two such splines held 1099.56 mm3
    #: against the analytic 1099.56 -0.000 %. This is the ONE shape where an
    #: interpolating spline is the right primitive. The caution in
    #: catia_gsd_spline's description is about POLYGONS, where the corners are a
    #: specification and the interpolation bulges across them (a 20 x 12 closed
    #: spline measured 24.04 x 21.46); an ellipse has nothing to bulge across.
    _ELLIPSE_POINTS = 64

    @classmethod
    def _sweep_stations(cls, raw: Any) -> list[tuple[float, float, float]]:
        """``[(t, rx, ry), ...]`` from ``[r, ...]``, ``[[t, r], ...]`` or
        ``[[t, rx, ry], ...]``.

        Kept pure so the accept/refuse line can be tested without CATIA: a station
        table is the one part of a variable sweep that cannot be inspected
        afterwards, and getting it wrong produces a solid that looks plausible.

        A CIRCLE IS AN ELLIPSE with equal semi-axes, so there is one shape here and
        not two. That is not tidiness: two shapes would mean two volume formulas
        and two sets of message numbers, and 0.3.124 already had to correct a
        volume comparison once. ``rx == ry`` still BUILDS a circle (a GSD circle
        is exact and one element), it is only the TABLE that is unified.
        """
        if not isinstance(raw, (list, tuple)):
            raise ArgumentRejected(
                "'sections' must be a list: [[t, radius], ...] with t a fraction of "
                "the spine's length in 0..1, [[t, rx, ry], ...] for elliptic "
                "stations, or [r0, r1, ...] spread evenly. "
                "Nothing was created.", code="BAD_SECTIONS", stage="validate")
        if len(raw) < 2:
            raise ArgumentRejected(
                f"'sections' has {len(raw)} station(s); a sweep needs at least two, "
                "because one station is a disc and not a solid. Nothing was "
                "created.", code="BAD_SECTIONS", stage="validate")
        if len(raw) > cls._SWEEP_MAX_STATIONS:
            raise ArgumentOutOfRange(
                f"'sections' has {len(raw)} stations; the limit is "
                f"{cls._SWEEP_MAX_STATIONS}. Nothing was created.",
                code="TOO_MANY_STATIONS", stage="validate")

        def is_number(value: Any) -> bool:
            return isinstance(value, (int, float)) and not isinstance(value, bool)

        uniform = all(is_number(item) for item in raw)
        partial = any(is_number(item) for item in raw)
        if not uniform and partial:
            raise ArgumentRejected(
                "'sections' mixes bare radii with [t, radius] pairs. Use one form: "
                "either [[t, radius], ...] throughout, or [r0, r1, ...] throughout "
                "- a mixed list has no single reading. Nothing was created.",
                code="BAD_SECTIONS", stage="validate")

        stations: list[tuple[float, float, float]] = []
        for index, item in enumerate(raw):
            if uniform:
                t, rx, ry = index / (len(raw) - 1), item, item
            else:
                if not isinstance(item, (list, tuple)) or len(item) not in (2, 3):
                    raise ArgumentRejected(
                        f"sections[{index}] is {item!r}; a station is "
                        "[t, radius], [t, rx, ry] or a bare radius. Nothing was "
                        "created.",
                        code="BAD_SECTIONS", stage="validate")
                if len(item) == 2:
                    t, rx = item
                    ry = rx
                else:
                    t, rx, ry = item
            try:
                t, rx, ry = float(t), float(rx), float(ry)
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"sections[{index}] is not numeric: {item!r}. Nothing was "
                    "created.", code="BAD_SECTIONS", stage="validate") from error
            if not 0.0 <= t <= 1.0:
                raise ArgumentOutOfRange(
                    f"sections[{index}] has t={t:g}; t is a FRACTION of the spine's "
                    "length, so it runs from 0 (start) to 1 (end). Nothing was "
                    "created.", code="T_OUT_OF_RANGE", stage="validate")
            for label, value in (("rx", rx), ("ry", ry)):
                if value <= 0:
                    raise ArgumentOutOfRange(
                        f"sections[{index}] has {label} {value:g}; a station needs "
                        "a positive semi-axis - zero would collapse the solid to a "
                        f"line. {'rx and ry are SEMI-axes, not full widths' if rx != ry else ''}"
                        " Nothing was created.".lstrip(),
                        code="RADIUS_OUT_OF_RANGE", stage="validate")
            if stations and t <= stations[-1][0]:
                raise ArgumentRejected(
                    f"sections[{index}] has t={t:g} after t={stations[-1][0]:g}; "
                    "stations must run strictly forward along the spine, or the "
                    "loft doubles back on itself. Nothing was created.",
                    code="T_NOT_INCREASING", stage="validate")
            stations.append((t, rx, ry))
        return stations

    @classmethod
    def _swept_volume(cls, stations: list[tuple[float, float, float]],
                      length: float) -> float:
        """Volume of the loft, as pi*h/6*(f0 + 4*fmid + f1) per segment, f = rx*ry.

        Simpson is EXACT here and not an approximation: rx and ry are linear along
        a segment, so their product is a quadratic, which Simpson integrates with
        no error. With rx == ry this collapses algebraically to the truncated-cone
        sum pi*h/3*(r0^2 + r0*r1 + r1^2) that 0.3.124 compared against - measured
        identity on B30 2026-11-14 for the documented case (r 8 -> 16 over 40 mm:
        18765.7 from both, CATIA 18765.8). So the circle case is not a branch
        here; it is the same formula with one fewer term.
        """
        total = 0.0
        for (t0, x0, y0), (t1, x1, y1) in zip(stations, stations[1:]):
            height = (t1 - t0) * length
            f0, f1 = x0 * y0, x1 * y1
            fmid = ((x0 + x1) / 2.0) * ((y0 + y1) / 2.0)
            total += math.pi * height / 6.0 * (f0 + 4.0 * fmid + f1)
        return total

    @classmethod
    def _carry_frame(cls, previous: list[float],
                     normal: list[float]) -> list[float] | None:
        """Rotate ``previous`` onto the plane with ``normal`` the short way.

        Stations do not share a plane on a curved spine, and the axes a station
        uses have to follow the spine or the loft twists between two sections that
        look right on their own. Measured on B30 2026-11-14: a datum plane normal
        to a TILTED straight line reports the same two unit axes at every station
        (u = (0.8086, -0.1427, -0.5708), dot products with the tangent 0.0000), so
        on a straight spine this is an identity operation - it only starts doing
        work where the spine bends.

        Returns None when the two directions are parallel within 1e-9, which is a
        90-degree bend: there the caller has to pick a new axis, because "the
        smallest rotation" has no unique answer.
        """
        dot = sum(a * b for a, b in zip(previous, normal))
        carried = [a - dot * b for a, b in zip(previous, normal)]
        size = math.sqrt(sum(value * value for value in carried))
        if size < 1e-9:
            return None
        return [value / size for value in carried]

    @classmethod
    def _ellipse_ring(cls, centre: list[float], u: list[float], v: list[float],
                      rx: float, ry: float,
                      count: int | None = None) -> list[list[float]]:
        """``count`` points on the ellipse ``centre + rx cos u + ry sin v``.

        The points sit ON the curve, which is what makes the spline through them an
        ellipse rather than an approximation of one.
        """
        n = cls._ELLIPSE_POINTS if count is None else count
        ring: list[list[float]] = []
        for index in range(n):
            angle = 2.0 * math.pi * index / n
            a, b = rx * math.cos(angle), ry * math.sin(angle)
            ring.append([centre[0] + a * u[0] + b * v[0],
                         centre[1] + a * u[1] + b * v[1],
                         centre[2] + a * u[2] + b * v[2]])
        return ring

    def _station_frame(self, spa: Any, part: Any, point: Any, plane: Any,
                       carry: list[float] | None,
                       requested_axis: list[float] | None, index: int, t: float
                       ) -> tuple[list[float], list[float], list[float]]:
        """``(centre, u, v)`` for an elliptic station - measured, never assumed.

        Two reads CATIA has to supply, and neither is a property:

          centre   GetMeasurable(point-on-curve).GetPoint()        -> 3 values
          u, v     GetMeasurable(normal plane).GetPlane()          -> 9 values
                   (origin[0:3], first axis[3:6], second axis[6:9])

        Measured on B30 2026-11-14 against a spine tilted 0,0,0 -> 30,10,40:
        GetPoint answered exactly (t=0.5 gave (15, 5, 20)); GetPlane answered the
        station's origin plus two ORTHONORMAL axes (|u| = |v| = 1, u.v = u.T =
        v.T = 0.0000) and the SAME two axes at all four stations of that straight
        line. Both work ONLY through SystemService.Evaluate: calling them directly
        raises 方法 GetPoint 失败 / 方法 GetPlane 失败, which is what the first
        version of this probe did.

        ``carry`` is the previous station's u. On a curved spine the stations do
        not share a plane, and re-using a fixed axis would rotate the section
        between them - so the previous axis is projected onto the new plane. None
        means "first station": CATIA's own axis is used unless the caller named
        one with ``major_axis``.
        """
        from catia_mcp.tools.measurement import read_measurable_array

        if spa is None:
            raise PreconditionRejected(
                f"station {index} (t={t:g}) is an ELLIPSE, so its two semi-axes "
                "have to be placed on the plane normal to the spine - and this "
                "document's SPAWorkbench could not be opened, which is the only "
                "way to read where that plane is. No station was built. Use "
                "circular sections (rx == ry) here, or build the sections with "
                "catia_sketch_ellipse and loft them with catia_solid_loft.",
                code="STATION_FRAME_UNAVAILABLE", stage="execute", modified=False)

        try:
            centre = read_measurable_array(
                self.conn.app, spa.GetMeasurable(
                    part.CreateReferenceFromObject(point)), "GetPoint", 3)
        except Exception as error:  # noqa: BLE001 - say which read failed
            raise PreconditionRejected(
                f"the centre of station {index} (t={t:g}) could not be read "
                f"({str(error).splitlines()[0][:100]}), so an elliptic section "
                "there would be placed on a guess. No station was built. The "
                "point itself exists in the tree; this is about reading it back.",
                code="STATION_CENTRE_UNREADABLE", stage="execute",
                modified=False) from error

        try:
            measured = read_measurable_array(
                self.conn.app, spa.GetMeasurable(
                    part.CreateReferenceFromObject(plane)), "GetPlane", 9)
        except Exception as error:  # noqa: BLE001 - say which read failed
            raise PreconditionRejected(
                f"the plane normal to the spine at station {index} (t={t:g}) "
                f"could not be measured ({str(error).splitlines()[0][:100]}), so "
                "there is no frame for the semi-axes. No station was built. Pass "
                "circular sections (rx == ry) if this spine is the problem.",
                code="STATION_PLANE_UNMEASURABLE", stage="execute",
                modified=False) from error

        u_raw = measured[3:6]
        v_raw = measured[6:9]
        normal = [u_raw[1] * v_raw[2] - u_raw[2] * v_raw[1],
                  u_raw[2] * v_raw[0] - u_raw[0] * v_raw[2],
                  u_raw[0] * v_raw[1] - u_raw[1] * v_raw[0]]
        size = math.sqrt(sum(value * value for value in normal))
        if size < 1e-9:
            raise PreconditionRejected(
                f"the plane at station {index} (t={t:g}) came back with a "
                "degenerate frame - its two axes are parallel, so there is no "
                "normal to place an ellipse on. No station was built.",
                code="STATION_PLANE_DEGENERATE", stage="execute", modified=False)
        normal = [value / size for value in normal]

        if carry is None:
            if requested_axis is None:
                axis = [value / math.sqrt(sum(v * v for v in u_raw))
                        for value in u_raw]
            else:
                dot = sum(a * b for a, b in zip(requested_axis, normal))
                projected = [a - dot * b for a, b in zip(requested_axis, normal)]
                length = math.sqrt(sum(value * value for value in projected))
                if length < 1e-9:
                    raise ArgumentRejected(
                        "'major_axis' is PARALLEL to the spine at the first "
                        "station, so it cannot point along a semi-axis in that "
                        "station's plane. Pass a direction across the spine. "
                        "Nothing was created.",
                        code="MAJOR_AXIS_ALONG_SPINE", stage="validate")
                axis = [value / length for value in projected]
        else:
            carried = self._carry_frame(carry, normal)
            if carried is None:
                raise PreconditionRejected(
                    f"station {index} (t={t:g}) is turned about 90 degrees from "
                    "station 1, so the section's own axes have no continuous "
                    "carry-over and the loft would twist there. No station was "
                    "built. Split the sweep into two calls at the bend, or use "
                    "circular sections (rx == ry), which have no orientation.",
                    code="STATION_FRAME_BROKEN", stage="execute", modified=False)
            axis = carried

        second = [normal[1] * axis[2] - normal[2] * axis[1],
                  normal[2] * axis[0] - normal[0] * axis[2],
                  normal[0] * axis[1] - normal[1] * axis[0]]
        size = math.sqrt(sum(value * value for value in second))
        second = [value / size for value in second]
        return centre, axis, second

    def _solid_sweep_variable(self, args: dict[str, Any]) -> str:
        """N stations along a spine, one loft through them.

        Not a new CATIA capability - it is the chain the 2026-11-13 report did by
        hand (17 sections, 380 coordinates, then 15 sections and 1 440 more for a
        flare body), with the stations generated instead of typed. The volume is
        compared with the ruled-cone sum, because that sum is what a loft through
        circles IS when it works, and a number that misses it is a station that
        did not take.

        A station may be an ELLIPSE since 0.3.126 (the 2026-11-14 report's P0-4:
        an earbud stem is 5.4 x 4.8 mm, and every station used to be a circle).
        GSD has no ellipse primitive, so an elliptic station is a CLOSED SPLINE
        through 64 points that lie on the ellipse - and points that lie on a curve
        make the spline that curve, measured at -0.001 % of the exact perimeter.
        A conic would have been the other candidate and cannot be used: a conic is
        an open curve, so a loft through it does not close into a solid.
        """
        self.conn.ensure_connected()
        spine = args.get("spine")
        if not isinstance(spine, str) or not spine.strip():
            raise ArgumentRejected(
                "'spine' must be the tree name of a curve - an open catia_gsd_line "
                "or an open catia_gsd_spline. Nothing was created.",
                code="SPINE_REQUIRED", stage="validate")
        spine = spine.strip()
        stations = self._sweep_stations(args.get("sections"))

        part = self.conn.get_active_part()
        base = str(args.get("name") or "Sweep")

        # WHICH BODY, RESOLVED BEFORE ANYTHING IS BUILT: a name that does not
        # exist has to cost nothing, and it is checked here rather than after
        # twenty helpers are in the tree.
        body = None
        wanted_body = args.get("body")
        if wanted_body:
            for index in range(1, int(part.Bodies.Count) + 1):
                candidate = part.Bodies.Item(index)
                if str(candidate.Name) == str(wanted_body):
                    body = candidate
                    break
            if body is None:
                raise ArgumentRejected(
                    f"no body named '{wanted_body}' in this part - use "
                    "catia_list_bodies for the names. Nothing was created.",
                    code="BODY_NOT_FOUND", stage="validate")
        else:
            body = part.Bodies.Add()
            try:
                body.Name = f"{base}.Body"
            except Exception:  # noqa: BLE001 - the auto name is good enough
                pass

        factory = self._factory()
        geoset = self._get_geoset()
        spine_ref = self._ref(spine)
        length = None
        spa = None
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            length = float(spa.GetMeasurable(spine_ref).Length)
        except Exception:  # noqa: BLE001 - the build still works without it
            length = None

        # The axis the FIRST elliptic station's rx runs along, projected onto that
        # station's plane. Absent, CATIA's own first axis is used - which is stable
        # on a straight spine but is CATIA's choice, not the caller's.
        requested_axis = args.get("major_axis")
        if requested_axis is not None:
            if (not isinstance(requested_axis, (list, tuple))
                    or len(requested_axis) != 3):
                raise ArgumentRejected(
                    "'major_axis' must be [x, y, z] - a direction in mm, not a "
                    "point. It is projected onto the first station's plane to "
                    "become that station's rx. Nothing was created.",
                    code="BAD_MAJOR_AXIS", stage="validate")
            try:
                requested_axis = [float(value) for value in requested_axis]
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"'major_axis' is not numeric: {requested_axis!r}. Nothing was "
                    "created.", code="BAD_MAJOR_AXIS", stage="validate") from error
            if math.sqrt(sum(value * value for value in requested_axis)) < 1e-9:
                raise ArgumentRejected(
                    "'major_axis' is the zero vector, which has no direction. "
                    "Nothing was created.", code="BAD_MAJOR_AXIS", stage="validate")

        helpers: list[str] = []
        section_names: list[str] = []
        rows: list[str] = []
        carry: list[float] | None = None
        for index, (t, rx, ry) in enumerate(stations, start=1):
            tag = f"{base}_{index:02d}"
            try:
                point = factory.AddNewPointOnCurveFromPercent(spine_ref, t, 0)
            except Exception as error:  # noqa: BLE001 - the spine is the blocker
                raise PreconditionRejected(
                    f"CATIA refused a point at t={t:g} along '{spine}' "
                    f"({str(error).splitlines()[0][:100]}), so no station was "
                    "built. A variable sweep places its profile plane NORMAL TO "
                    "THE SPINE at that point, so the spine has to carry a "
                    "point-on-curve parameter: an open catia_gsd_line or an open "
                    "catia_gsd_spline does, a circle and a CLOSED spline do not "
                    "(measured on B30 2026-11-11, one fresh document per case). "
                    + (f"{len(helpers)} helper element(s) were already built and are "
                       "still in the tree." if helpers else
                       "Nothing had been created yet."),
                    code="POINT_ON_CURVE_FAILED", stage="execute",
                    modified=bool(helpers)) from error
            point_name, _ = self._free_name(part, f"{tag}_P")
            point.Name = point_name
            geoset.AppendHybridShape(point)
            try:
                part.UpdateObject(point)
            except Exception as error:  # noqa: BLE001 - a closed spine lands here
                # THE POINT IS ALREADY IN THE TREE WHEN THIS RAISES. Measured on
                # B30 2026-11-14: a gsd circle as the spine left 'Bad_01_P' behind
                # and the caller got a raw COM error instead of a sentence. Take
                # it out, then say what a spine has to be.
                self._drop_element(point)
                gone = self._name_gone(part, point_name)
                raise PreconditionRejected(
                    f"CATIA could not place a point at t={t:g} along '{spine}' "
                    f"({str(error).splitlines()[0][:100]}), so the sweep stopped "
                    "before any station was complete. A variable sweep places its "
                    "profile plane NORMAL TO THE SPINE there, so the spine has to "
                    "carry a point-on-curve parameter: an open catia_gsd_line or an "
                    "open catia_gsd_spline does, a circle and a CLOSED spline do "
                    "not (measured on B30 2026-11-11, one fresh document per case). "
                    + (f"The point this call had already added ('{point_name}') was "
                       "removed again, so the tree is as it was." if gone else
                       f"THE POINT THIS CALL ADDED ('{point_name}') COULD NOT BE "
                       "REMOVED - if it is still in the tree it will stop every "
                       "later update; delete it with catia_delete_feature.")
                    + (f" {len(helpers)} earlier helper element(s) are still in the "
                       "tree." if helpers else ""),
                    code="POINT_ON_CURVE_FAILED", stage="execute",
                    modified=bool(helpers) or not gone) from error
            helpers.append(point_name)

            plane = factory.AddNewPlaneNormal(
                spine_ref, part.CreateReferenceFromObject(point))
            plane_name, _ = self._free_name(part, f"{tag}_N")
            plane.Name = plane_name
            geoset.AppendHybridShape(plane)
            try:
                part.UpdateObject(plane)
            except Exception as error:  # noqa: BLE001 - reported, not a stack trace
                self._drop_element(plane)
                gone = self._name_gone(part, plane_name)
                raise PreconditionRejected(
                    f"the plane normal to '{spine}' at t={t:g} could not be built "
                    f"({str(error).splitlines()[0][:100]}), so the sweep stopped at "
                    f"station {index}. "
                    + (f"That plane ('{plane_name}') was removed again; "
                       if gone else
                       f"THAT PLANE ('{plane_name}') MAY STILL BE IN THE TREE - "
                       "delete it with catia_delete_feature if it is. ")
                    + f"{len(helpers)} helper element(s) from this call remain.",
                    code="STATION_PLANE_FAILED", stage="execute",
                    modified=bool(helpers) or not gone) from error
            helpers.append(plane_name)

            if rx == ry:
                # THE EXACT PATH, UNCHANGED: a GSD circle is one element and
                # exactly a circle, so equal semi-axes still build one.
                profile = factory.AddNewCircleCtrRad(
                    part.CreateReferenceFromObject(point),
                    part.CreateReferenceFromObject(plane), False, rx)
                profile.SetLimitation(1)
                kind, shape_word = "circle", f"circle of radius {rx:g}"
            else:
                # AN ELLIPSE IS A CLOSED SPLINE THROUGH POINTS THAT LIE ON IT.
                # GSD has no ellipse primitive: measured on B30 2026-11-14, the
                # factory answers "no" to AddNewEllipse while AddNewConic and
                # AddNewSpline answer yes - and a conic is an OPEN curve, so it
                # cannot be a loft section that closes into a solid.
                centre, u_axis, v_axis = self._station_frame(
                    spa, part, point, plane, carry, requested_axis, index, t)
                carry = u_axis
                ring = self._ellipse_ring(centre, u_axis, v_axis, rx, ry)
                profile = factory.AddNewSpline()
                for ref in self._point_refs(ring, False):
                    profile.AddPoint(ref)
                profile.SetClosing(1)
                kind = "ellipse"
                shape_word = (f"ellipse rx={rx:g} ry={ry:g} through "
                              f"{len(ring)} points on it")

            profile_name, _ = self._free_name(part, f"{tag}_S")
            profile_name = str(profile_name)
            profile.Name = profile_name
            geoset.AppendHybridShape(profile)
            try:
                part.UpdateObject(profile)
            except Exception as error:  # noqa: BLE001 - reported, not a stack trace
                self._drop_element(profile)
                gone = self._name_gone(part, profile_name)
                raise PreconditionRejected(
                    f"the {shape_word} at station {index} could not be built "
                    f"({str(error).splitlines()[0][:100]}). The plane it sits on "
                    "and the point it is centred on are both valid, so the size or "
                    "the spine's local geometry is the suspect. "
                    + (f"That {kind} ('{profile_name}') was removed again; "
                       if gone else
                       f"THAT {kind.upper()} ('{profile_name}') MAY STILL BE IN "
                       "THE TREE - delete it with catia_delete_feature if it is. ")
                    + f"{len(helpers)} helper element(s) from this call remain.",
                    code="STATION_PROFILE_FAILED", stage="execute",
                    modified=bool(helpers) or not gone) from error
            helpers.append(profile_name)
            section_names.append(profile_name)
            rows.append(f"t={t:g} "
                        + (f"({t * length:.3f} mm) " if length else "")
                        + (f"r={rx:g}" if kind == "circle"
                           else f"rx={rx:g} ry={ry:g}"))

        # THE LOFT GOES INTO THE BODY CHOSEN ABOVE. _prepare_body reads
        # connection.active_body, so it has to be told, not just InWorkObject.
        self.conn.active_body = body
        try:
            part.InWorkObject = body
        except Exception:  # noqa: BLE001 - _prepare_body retries it
            pass
        from catia_mcp.tools.part_design import PartDesignTools

        pd = PartDesignTools(self.conn)
        # BEFORE the loft, or the "increment" is measured against itself.
        before_volume = pd._body_volume_mm3(part, body)
        before_volume = 0.0 if before_volume is None else before_volume
        loft_reply = envelope_message(pd.execute("catia_solid_loft",
                                {"sections": section_names,
                                 "name": args.get("name")}))

        # THE VOLUME IS JUDGED AS AN INCREMENT, not as the body's total: a body
        # that already held material unions with the new solid, and comparing the
        # SUM with the stations' own volume answers "+454 %" for a perfect sweep
        # (measured on B30 2026-11-14, 16000 + 3518.4 against a ruled 3518.6).
        volume = pd._body_volume_mm3(part, body)
        gained = None if volume is None else volume - before_volume
        expected = None
        if length is not None:
            expected = self._swept_volume(stations, length)
        # A SWEEP WITH ELLIPTIC STATIONS IS NOT JUDGED THE SAME WAY, and the
        # difference is not decoration: each station there is a spline through
        # 64 points ON the ellipse, and the closed spline interpolates them. The
        # measured agreement is -0.000 % (a 10 x 6 -> 5 x 3 loft: 1099.56 mm3
        # against the analytic 1099.56), so the tolerance stays at 2 %, but the
        # SENTENCE has to say what was compared, or "agreement means the loft IS
        # the chain of truncated cones" would describe a shape that is not round.
        elliptic = any(abs(rx - ry) > 1e-12 for _t, rx, ry in stations)
        shape_words = ("chain of truncated elliptic cones the stations describe"
                       if elliptic else
                       "chain of truncated cones the stations describe")

        verdict = ""
        if gained is None:
            verdict = (" The volume could not be measured, so whether the loft took "
                       "the stations is UNKNOWN - check it with catia_get_inertia.")
        elif expected is not None and expected > 0:
            off = (gained - expected) / expected * 100.0
            if abs(off) <= 2.0:
                verdict = (f" The solid added {gained:.1f} mm3 to "
                           f"'{getattr(body, 'Name', '?')}' (now {volume:.1f}); the "
                           f"ruled sum of these stations is {expected:.1f} mm3, "
                           f"{off:+.2f} % off. Agreement here means every station "
                           f"was TAKEN and the loft IS the {shape_words} - it does "
                           "NOT mean the surface cannot intersect itself: the "
                           "2026-11-15 report's collapsing sweep came out 1.4 % "
                           "from this sum while a whole side of the surface had "
                           "folded back. Volume is a check on the stations, not a "
                           "check on the shape."
                           + (f" Each station is a closed spline through "
                              f"{self._ELLIPSE_POINTS} points on the ellipse, "
                              "measured on B30 2026-11-14 at -0.001 % of the exact "
                              "perimeter, so the section IS an ellipse and not an "
                              "approximation of one that happens to match."
                              if elliptic else ""))
            else:
                # THE SUM ONLY MEANS SOMETHING ON A STRAIGHT SPINE. It is the sum
                # of truncated cones, which is what a loft between PARALLEL
                # sections is; on a curved spine consecutive sections are oblique
                # and the solid is legitimately bigger - measured on B30
                # 2026-11-14, a 55.642 mm bent spline with r 6 -> 9 -> 3 came out
                # +20.60 % above the sum. Saying "that is not a ruled loft" there
                # would be a false accusation, so the sentence carries both cases.
                verdict = (f" The solid added {gained:.1f} mm3 to "
                           f"'{getattr(body, 'Name', '?')}' (now {volume:.1f}); the "
                           f"ruled sum of these stations is {expected:.1f} mm3, "
                           f"{off:+.2f} % off. THAT SUM ONLY APPLIES TO A STRAIGHT "
                           "SPINE: it is the sum of truncated cones, which is what "
                           "this loft is when consecutive section planes are "
                           "parallel. On a curved spine the sections are oblique to "
                           "each other and the solid is legitimately larger "
                           "(measured 2026-11-14: a 55.642 mm bent spline, "
                           "r 6 -> 9 -> 3, came out +20.60 %). So if the spine is "
                           "straight, this gap means a station did not take; if it "
                           "is curved, do not read this as a verdict.")
                # A NEGATIVE gap is not the same evidence as a positive one, and
                # 0.3.136 answered both with "do not read this as a verdict". On a
                # curved spine the sections are oblique and can only ADD material,
                # so falling BELOW the ruled sum has no legitimate explanation -
                # the sections overlap, fold back or collapse. The 2026-11-15
                # report's own collapsing sweep came out at -18 % and the reply
                # said nothing about the shape (report C1).
                if off < -5.0:
                    verdict += (
                        f" A NEGATIVE gap of {off:+.2f} % IS a verdict: oblique "
                        "sections between stations can only make this solid BIGGER "
                        "than the sum, so material is missing where the stations say "
                        "it should be. The sections overlap, fold back, or one of "
                        "them collapsed - the solid can be perfectly valid to CATIA "
                        "and still not be the shape the stations describe. Check it "
                        "with catia_shape_audit (its circumference amplitude and "
                        "narrowest_bins show a collapse) or a screenshot before "
                        "building anything on it.")
        else:
            verdict = (f" Volume {volume:.1f} mm3; the spine's length could not be "
                       "measured, so there is no ruled sum to compare it with.")

        # THE GROWTH RATE, because it is the one shape signal the stations
        # themselves carry: a section that grows faster than it travels is what a
        # sweep folds back on (2026-11-15 report C1 - the collapsing case grew
        # 0.57 mm of radius per mm of spine, and nothing in the reply said so).
        growth = self._station_growth(stations, length)
        growth_note = ""
        if growth is not None:
            rate, at0, at1 = growth
            if rate >= 0.5:
                growth_note = (
                    f" WARNING: STEEP GROWTH between t={at0:.2f} and t={at1:.2f} - "
                    f"{rate:.2f} mm of section radius per mm along the spine. That "
                    "is the shape a sweep folds back on itself, and CATIA accepts "
                    "it without complaint. Look at the solid before building on it: "
                    "catia_shape_audit (the narrowest_bins list shows a folded "
                    "region) or catia_screenshot.")
        helper_note = self._engrave_helpers(
            helpers, str(args.get("helpers") or "hide"), owner="the loft")
        elliptic_count = sum(1 for _t, rx, ry in stations if abs(rx - ry) > 1e-12)
        return (
            f"Swept {len(stations)} stations along '{spine}'"
            + (f" ({length:.3f} mm)" if length else "")
            + (f", {elliptic_count} of them elliptic (rx along the first station's "
               f"axis, closed spline through {self._ELLIPSE_POINTS} points on the "
               "ellipse)" if elliptic_count else "")
            + ": " + ", ".join(rows) + ". "
            + " ".join(str(loft_reply).split())[:260]
            + " " + verdict + growth_note
            + f" Body '{getattr(body, 'Name', '?')}'."
            + helper_note)

    @classmethod
    def _station_growth(cls, stations: list[tuple[float, float, float]],
                        length: float | None) -> tuple[float, float, float] | None:
        """Biggest ``(mm of radius per mm of spine, t0, t1)`` between two stations.

        The stations are the only shape signal this call owns. A section that
        grows faster than it travels is where a swept surface folds back on
        itself, and CATIA builds that without an error - the 2026-11-15 report's
        collapsing sweep reached 0.57 mm/mm while the volume stayed within 1.4 %
        of the ruled sum, so this is the check the volume could not make.
        """
        if not length or len(stations) < 2:
            return None
        worst: tuple[float, float, float] | None = None
        for (t0, x0, y0), (t1, x1, y1) in zip(stations, stations[1:]):
            span = (t1 - t0) * length
            if span <= 1e-9:
                continue
            rate = max(abs(x1 - x0), abs(y1 - y0)) / span
            if worst is None or rate > worst[0]:
                worst = (rate, t0, t1)
        return worst

    def _solid_tube(self, args: dict[str, Any]) -> str:
        """A solid round tube along a curve - the six-step chain, once.

        Both 0.3.120 acceptance reports asked for this by name (one built a
        constant-radius bend by hand in six calls, the other assembled a handle
        dome from 17 lofts and 380 hand-fed coordinates). The chain itself is not
        new: it is the one catia_surface_engrave has used since 0.3.95, with the
        circle's radius no longer tied to a groove depth and the CloseSurface
        kept instead of being eaten by a boolean. Nothing here is a new CATIA
        capability, and the reply says so - it is the same primitives in one
        call, with the frame work done by the tool.

        Constant section only. A varying radius is
        catia_solid_sweep_variable's job (one circle per station, one loft); an
        ellipse section is a SKETCH ellipse - catia_sketch_ellipse wraps
        Factory2D.CreateClosedEllipse, which does exist - lofted with
        catia_solid_loft. What does not exist is a 3D GSD ellipse CURVE.
        """
        curve = str(args.get("curve") or "").strip()
        if not curve:
            raise ArgumentRejected(
                "catia_solid_tube needs 'curve': the spine to sweep along, by "
                "element name. Nothing was created.",
                code="CURVE_REQUIRED", stage="validate")
        try:
            radius = float(args.get("radius"))
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "catia_solid_tube needs 'radius' in mm (the tube's radius, not "
                f"its diameter). Got {args.get('radius')!r}. Nothing was created.",
                code="RADIUS_REQUIRED", stage="validate")
        if radius <= 0:
            raise ArgumentOutOfRange(
                f"radius must be positive; got {radius}. A tube of radius 0 is "
                "a line and creates no solid.",
                code="RADIUS_OUT_OF_RANGE", stage="validate")
        position = float(args.get("position", 0.5))
        if not 0.0 < position < 1.0:
            raise ArgumentOutOfRange(
                "position is a FRACTION of the spine's length (0.5 = its middle) "
                f"and must lie strictly between 0 and 1; got {position}. It only "
                "places the plane that orients the profile.",
                code="POSITION_OUT_OF_RANGE", stage="validate")
        helpers = str(args.get("helpers") or "hide")
        if helpers not in ("hide", "show", "keep"):
            raise ArgumentRejected(
                f"helpers must be 'hide', 'show' or 'keep'; got {helpers!r}. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        curve_ref = self._ref(curve)
        length = self._curve_length_mm(curve_ref)

        base = str(args.get("name") or f"Tube_{curve}")
        body_arg = args.get("body")
        created: list[str] = []
        tube_name = self._engrave_cutter(curve, base, radius, position, created)

        from catia_mcp.tools.part_design import PartDesignTools

        pd = PartDesignTools(self.conn)
        if body_arg:
            target = self._body_by_name(part, str(body_arg))
            before = pd._body_volume_mm3(part, target)
            body_note = (f"in the existing body '{target.Name}', where Part Design "
                         "unions it with what was already there")
        else:
            taken = {str(part.Bodies.Item(i).Name)
                     for i in range(1, int(part.Bodies.Count) + 1)}
            body_name = f"{base}.Body"
            suffix = 2
            while body_name in taken:
                body_name = f"{base}.Body.{suffix}"
                suffix += 1
            pd.execute("catia_new_body", {"name": body_name})
            target = self._body_by_name(part, body_name)
            before = 0.0
            body_note = (f"in a body of its own ('{body_name}'), so nothing was "
                         "merged into the model")

        # CloseSurface puts its solid in the IN-WORK object, and building the four
        # GSD helpers above moved that to the geometrical set. Left alone, the
        # tube's solid would land in the set instead of the body (the same trap
        # that made AddNewShaftFromRef fail in 0.3.120).
        part.InWorkObject = target
        self.conn.active_body = target
        self._close_tube(curve, tube_name)

        after = pd._body_volume_mm3(part, target)
        gained = (None if before is None or after is None else after - before)
        note = self._engrave_helpers(created, helpers, owner="the CloseSurface")

        expected = (math.pi * radius * radius * length) if length else None
        verdict = ""
        if gained is not None and expected:
            ratio = gained / expected
            verdict = (f" pi*r^2*length along the {length:.3f} mm spine predicts "
                       f"{expected:.4f} mm3, so the measured volume is {ratio:.3f}x")
            if ratio < 0.98:
                verdict += (" - SMALLER than a constant-radius tube, so the sweep "
                            "did not follow the whole spine (a kink, or a profile "
                            "plane the guide could not carry round)")
            elif ratio > 1.02:
                verdict += (" - LARGER than a constant-radius tube, so the profile "
                            "was not square to the spine and the sweep opened out")
            else:
                verdict += " - a constant-radius tube, which is what was asked for"
        elif gained is not None:
            verdict = (" the spine's length could not be read, so there is no "
                       "pi*r^2*length to judge the volume against")

        return (
            f"Solid tube '{tube_name}' made {body_note}. Volume "
            + (f"{gained:.4f} mm3." if gained is not None
               else "could not be measured.")
            + verdict + "."
            + f" Profile radius {radius:g} mm."
            + note
        )

    def _surface_engrave_many(self, args: dict[str, Any]) -> str:
        """N curves, ONE cutter body, ONE boolean.

        The 2026-11-12 report's ten-stroke word cost ten booleans and about
        nineteen elements per stroke, and asked for a batch route. Which route
        works was measured on B30 2026-11-13
        (scripts/b30_v0420_probe_batch_engrave.py), one fresh document per cell,
        three 50 mm traces 0.4 mm deep on a 60x40x10 block:

            catia_gsd_join on the three tubes     REFUSED - 'UpdateObject
                                                  failed', and CATIA removed the
                                                  feature from the tree
            three CloseSurfaces in ONE body        75.3982 mm3 cutter body, one
                                                  boolean removed 37.699 mm3
            three separate engraves (control)      removed 37.698 mm3

        So joining disjoint tubes is not the route; ONE tool body holding every
        tube is. The cut is the same to a hundredth, from one boolean instead of
        three - 24000.0 -> 23962.3 mm3 either way.

        What it saves is the cutter BODY and the BOOLEAN feature per curve, with
        the update each of those costs. It does NOT save the helpers: every curve
        still leaves its point, plane, circle and tube, because the sweep needs
        them. Overlapping strokes cost nothing extra here either - the body
        volume counts an overlap once, so the prediction stays exact where ten
        separate calls would each claim their own half.

        The price of one boolean is that only a TOTAL can be measured, so a
        single curve that cut shallower than its share cannot be pointed at from
        here. The reply says so instead of dividing the total by the count and
        calling that per-curve.
        """
        curves = args.get("curves")
        if not isinstance(curves, (list, tuple)) or not curves:
            raise ArgumentRejected(
                "'curves' must be a non-empty list of element names. Nothing was "
                "created.", code="CURVES_REQUIRED", stage="validate")
        curves = [str(item) for item in curves]
        repeated = sorted({name for name in curves if curves.count(name) > 1})
        if repeated:
            raise ArgumentRejected(
                "'curves' names the same element more than once: "
                + ", ".join(repeated)
                + ". Two identical tubes would sweep the same groove twice and "
                "the second would remove nothing. Nothing was created.",
                code="CURVES_REPEATED", stage="validate")
        depth, position, helpers = self._engrave_common(args)

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        target_name = args.get("target_body")
        target = (self._body_by_name(part, str(target_name)) if target_name
                  else self.conn.get_active_part_body())

        # EVERY CURVE IS RESOLVED BEFORE ANYTHING IS BUILT. A typo in the tenth
        # name would otherwise cost nine tubes and a cleanup sentence, when what
        # the caller needs to read is "no such element".
        lengths: list[float | None] = []
        for curve in curves:
            lengths.append(self._curve_length_mm(self._ref(curve)))

        base = str(args.get("name") or "Engrave")
        taken = {str(part.Bodies.Item(i).Name)
                 for i in range(1, int(part.Bodies.Count) + 1)}
        body_name = base
        suffix = 2
        while body_name in taken:
            body_name = f"{base}.{suffix}"
            suffix += 1

        created: list[str] = []
        body_created = False
        boolean_reply: str | None = None
        tube_facts = ""
        grazing = ""
        cutter_volume: float | None = None
        try:
            from catia_mcp.tools.part_design import PartDesignTools

            pd = PartDesignTools(self.conn)
            # Tubes first, body second: a sweep that fails then leaves no empty
            # cutter body behind for the cleanup to explain away.
            tubes: list[str] = []
            for index, curve in enumerate(curves, start=1):
                tubes.append(self._engrave_cutter(
                    curve, f"{base}{index}", depth, position, created))

            pd.execute("catia_new_body", {"name": body_name})
            body_created = True
            for curve, tube_name in zip(curves, tubes):
                self._close_tube(curve, tube_name)

            try:
                tube_body = self._body_by_name(part, body_name)
                cutter_volume = pd._body_volume_mm3(part, tube_body)
                cutter_gap = self._cutter_gap(
                    part.CreateReferenceFromObject(tube_body),
                    part.CreateReferenceFromObject(target))
            except Exception:  # noqa: BLE001 - diagnostics, not the operation
                cutter_volume, cutter_gap = None, None
            swept = (sum(lengths) if all(length is not None for length in lengths)
                     else None)
            cutters = ("1 tube" if len(tubes) == 1 else f"{len(tubes)} tubes")
            tube_facts = (
                " The cutter was measured before it was consumed:"
                + (f" one body holding {cutters}, "
                   f"{cutter_volume:.4f} mm3 in all" if cutter_volume is not None
                   else f" one body holding {cutters} whose volume "
                        "could not be read")
                + (f", swept over {swept:.3f} mm of curve" if swept else "")
                + (f", its body {cutter_gap:.4f} mm from '{target.Name}' at the "
                   "closest point" if cutter_gap is not None else
                   ", and its distance to '" + str(target.Name) + "' could not be "
                   "measured")
                + ".")
            # "TOUCHING AT 0.0000 AND REMOVING NOTHING" IS A CONCLUSION, not a
            # measurement: a curve lying ON the surface measures 0.0000 by
            # definition and cuts perfectly (measured on B30 2026-11-14: three
            # traces on the top face, gap 0.0000, removed 37.699 mm3). So the
            # sentence belongs to the FAILURE handler, which is where the
            # touching body really did remove nothing.
            grazing = (". The body touched the material and removed nothing: the "
                       "curves GRAZE it instead of running through it."
                       if cutter_gap is not None and cutter_gap < 0.05 else "")

            pd.execute("catia_set_active_body", {"name": str(target.Name)})
            before = pd._body_volume_mm3(part, target)
            boolean_reply = pd.execute(
                "catia_boolean", {"operation": "remove",
                                  "tool_body": body_name,
                                  "target_body": str(target.Name)})
            after = pd._body_volume_mm3(part, target)
        except Exception as error:
            note = self._engrave_cleanup(created, body_name, body_created)
            if getattr(error, "code", None):
                error.args = (str(error) + tube_facts + grazing + note,)
                raise
            raise PreconditionRejected(
                f"Engraving along {len(curves)} curves failed: "
                f"{str(error).splitlines()[0][:160]}.{tube_facts}{grazing}{note}",
                code="ENGRAVE_FAILED", stage="execute", modified=False,
                next_actions=[
                    "Check that every curve really lies ON the target body - one "
                    "that floats above it removes nothing, and one that misses it "
                    "cannot be swept into a cutter at all",
                    "Run the batch as single curves (curve=) to find the one that "
                    "misbehaves: one boolean over several reports only a total",
                ],
            ) from error

        removed = (before - after) if (before is not None and after is not None) else None
        if cutter_volume is not None and cutter_volume > 0:
            expected = cutter_volume / 2.0
        elif all(lengths):
            expected = sum(lengths) * math.pi * depth * depth / 2.0
        else:
            expected = None

        boolean_feature = None
        found = re.search(r"\(feature '([^']+)'\)", str(boolean_reply or ""))
        if found:
            boolean_feature = found.group(1)
        undo = (f" The feature this call created is '{boolean_feature}': "
                f"catia_delete_feature('{boolean_feature}') takes it all back out."
                if boolean_feature else
                " catia_list_features shows the feature this call created.")

        body_line = (f"Removed {removed:.3f} mm3" if removed is not None
                     else "Removed an amount that could not be measured")
        if removed is not None and expected:
            body_line += (f" against the {expected:.3f} mm3 the tubes lying half "
                          "in the material predict")

        kind, verdict, tail = _engrave_outcome(removed, expected, depth)
        if kind in ("buried", "floating"):
            verdict += undo
        names = ", ".join(f"'{curve}'" for curve in curves)
        grooves = ("1 groove" if len(curves) == 1 else f"{len(curves)} grooves")
        each = "it" if len(curves) == 1 else "each"
        return (
            f"Engraved {grooves} along {names} into "
            f"'{target.Name}' with ONE boolean, a {depth:g} mm deep groove along "
            f"{each}.{tube_facts} {body_line}.{verdict}{tail}"
            " One boolean for several curves cuts the same material as one call "
            "per curve - measured on B30 2026-11-13, 24000.0 -> 23962.3 mm3 "
            "either way. What it saves is a cutter body and a boolean feature per "
            "curve, not the helpers: every curve still needs its own point, "
            "plane, circle and tube."
            " THE NUMBER ABOVE IS A TOTAL. One boolean cannot say which curve cut "
            "less than its share, so engrave a curve on its own (curve=) when it "
            "has to be judged by itself."
            + self._engrave_helpers(created, helpers)
        )

    def _set_helper_visibility(self, name: str, show: bool) -> None:
        """One helper's display state, through the tool that already does this.

        Split out so the sentence ``_engrave_helpers`` builds can be tested
        without CATIA: every branch of that sentence (set, refused, keep) is a
        claim about what the caller will find in the tree.
        """
        from catia_mcp.tools.part_design import PartDesignTools

        PartDesignTools(self.conn).execute(
            "catia_set_visibility", {"name": name, "show": show})

    def _engrave_helpers(self, created: list[str], mode: str,
                         owner: str = "the boolean") -> str:
        """Show or hide what one stroke left behind - and never delete it.

        The 2026-11-12 report (P1-4) counted ~194 elements after 10 strokes and
        asked for ``cleanup=true`` or a prefix purge, on the reasoning that these
        elements "are only referenced by that boolean, so deleting them cannot
        break anything else". Measured on B30 2026-11-13
        (scripts/b30_v0419_probe_engrave_cleanup.py), that reasoning is exactly
        backwards: in four separate documents, deleting the swept tube, the normal
        plane, the point-on-curve or the profile circle each left a part whose
        update fails for good - ``Feature 'X' deleted, but the part update failed
        afterwards`` - and the volume only LOOKS right because the failed update
        keeps the last good state. They are the boolean's history: being referenced
        by that one feature is what makes them load-bearing.

        Hiding is a different thing, and it was measured before it was shipped:
        after hiding all four, the same part answered "Part updated successfully"
        and its volume was unchanged to the last digit (23987.4336290779 mm3 both
        sides), and the picture still showed the solid.

        So this reports what it did, names the elements, and says why they cannot
        go - a caller who deletes them anyway gets a broken part and no warning
        from CATIA.
        """
        names = [name for name in created if name]
        if mode == "keep" or not names:
            return ""
        done: list[str] = []
        refused: list[str] = []
        for name in names:
            try:
                self._set_helper_visibility(name, mode == "show")
                done.append(name)
            except Exception as error:  # noqa: BLE001 - reported, not raised
                refused.append(f"'{name}' ({str(error).splitlines()[0][:60]})")
        verb = "shown" if mode == "show" else "hidden"
        text = ""
        if done:
            text = (f" The {len(done)} helper element(s) this call created are now "
                    f"{verb} ("
                    + ", ".join(f"'{name}'" for name in done)
                    + ") - a display state, not a delete: hiding was measured on "
                    "B30 2026-11-13 to leave the part updating with the volume "
                    "unchanged. helpers='show' brings them back.")
        if refused:
            text += (" These could not be set: " + "; ".join(refused)
                     + " - they are still in the tree, whatever their visibility.")
        text += (" Do NOT delete them: measured on B30 2026-11-13, in four separate "
                 "documents, deleting any ONE of the four left a part whose update "
                 f"fails for good. They are {owner}'s history, so being "
                 "referenced by that one feature is exactly why they have to stay.")
        return text

    # ── putting an outline ON a curved face ───────────────────────────
    def _stroke_points_3d(self, args: dict[str, Any]
                          ) -> tuple[list[list[list[float]]], str]:
        """The polylines to snap, in world mm, and where they came from.

        Two entry shapes, because a caller has one or the other: coordinates that
        are already in world mm (``points``), or an outline in a sketch plane
        (``strokes`` + ``plane``/``offset``). The second one is the point of the
        whole tool: a glyph is 2D, and mapping it onto a surface by hand is what
        the 2026-11-11 report did with the surface's own equation.
        """
        strokes = args.get("strokes")
        points = args.get("points")
        if strokes and points:
            raise ArgumentRejected(
                "Pass either 'strokes' (2D, in the plane) or 'points' (3D, world "
                "mm), not both - one of the two decides the other's frame. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")

        if points:
            cleaned: list[list[float]] = []
            for entry in points:
                try:
                    xyz = [float(value) for value in entry]
                except (TypeError, ValueError):
                    raise ArgumentRejected(
                        f"'points' entries must be [x, y, z] in mm; got {entry!r}. "
                        "Nothing was created.", code="BAD_ARGUMENT",
                        stage="validate")
                if len(xyz) != 3:
                    raise ArgumentRejected(
                        f"'points' entries must be [x, y, z] in mm; got {entry!r}. "
                        "Nothing was created.", code="BAD_ARGUMENT",
                        stage="validate")
                cleaned.append(xyz)
            if len(cleaned) < 2:
                raise ArgumentRejected(
                    "A spline needs at least 2 points; got "
                    f"{len(cleaned)}. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate")
            return [cleaned], "coordinates taken as world mm"

        if not strokes:
            raise ArgumentRejected(
                "catia_curve_on_surface needs 'strokes' (2D outlines in a plane) or "
                "'points' (one 3D polyline). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")

        plane = str(args.get("plane") or "").strip().lower()
        try:
            offset = float(args.get("offset") or 0.0)
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"'offset' must be a number of mm; got {args.get('offset')!r}. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        placement = {"base": plane, "distance": offset}
        if point_world(placement, 0.0, 0.0) is None:
            raise ArgumentRejected(
                f"'plane' has to be one of xy, yz, zx when 'strokes' is used; got "
                f"{args.get('plane')!r}. That is the frame the 2D numbers are "
                "measured in, so it cannot be guessed. Nothing was created.",
                code="PLANE_REQUIRED", stage="validate")

        polylines: list[list[list[float]]] = []
        for number, stroke in enumerate(strokes, start=1):
            row: list[list[float]] = []
            for entry in stroke or []:
                try:
                    world = point_world(placement, float(entry[0]),
                                        float(entry[1]))
                except (TypeError, ValueError, IndexError, KeyError):
                    raise ArgumentRejected(
                        f"stroke {number} has a point that is not [u, v]: "
                        f"{entry!r}. Nothing was created.",
                        code="BAD_ARGUMENT", stage="validate")
                if world is None:
                    raise ArgumentRejected(
                        f"stroke {number} could not be placed in plane '{plane}'. "
                        "Nothing was created.", code="PLANE_REQUIRED",
                        stage="validate")
                row.append(world)
            if len(row) < 2:
                raise ArgumentRejected(
                    f"stroke {number} has {len(row)} point(s); a spline needs at "
                    "least 2. Nothing was created.", code="BAD_ARGUMENT",
                    stage="validate")
            polylines.append(row)
        return polylines, (f"2D points in plane '{plane}' at offset {offset:g} mm, "
                           "turned into world mm by the plane's own frame")

    def _surface_support_ref(self, part: Any, args: dict[str, Any]
                             ) -> tuple[Any, str]:
        """The reference to land points on, and what it is.

        A BODY REFERENCE IS REFUSED by CATIA here - measured 2026-11-11: every
        point against an active-body reference failed with ``方法 UpdateObject
        失败`` while the same points against any of that body's faces worked. So a
        body name is turned into one of its faces instead of being passed on.
        """
        wanted = args.get("support")
        if wanted:
            name = str(wanted)
            try:
                body_names = {str(part.Bodies.Item(i).Name)
                              for i in range(1, int(part.Bodies.Count) + 1)}
            except Exception:  # noqa: BLE001 - a part that will not be listed
                body_names = set()
            if name in body_names:
                cells = _pkg_gsd_pkg().topology_cells(self.conn, part.Bodies.Item(name), "Face")
                if cells:
                    # A cell object is not reference-able (CreateReferenceFromObject
                    # on it raises); Face.1 is the name every other tool resolves.
                    return (self._ref("Face.1"),
                            f"the first face of body '{name}' (a body reference "
                            "itself is refused)")
            try:
                return self._ref(name), f"'{name}'"
            except Exception as error:  # noqa: BLE001 - reported below
                raise ArgumentRejected(
                    f"'{name}' could not be resolved as a support ({error}). "
                    "Nothing was created.", code="SUPPORT_NOT_FOUND",
                    stage="execute") from error

        body = self._body_by_name(part, str(args["body"])) if args.get("body") \
            else self.conn.get_active_part_body()
        cells = _pkg_gsd_pkg().topology_cells(self.conn, body, "Face")
        if not cells:
            raise PreconditionRejected(
                f"Body '{body.Name}' has no faces to land on yet - build a solid "
                "first. Nothing was created.", stage="execute")
        return (self._ref("Face.1"),
                f"the first face of the active body '{body.Name}'")

    def _moved_mm(self, before: Any, after: Any) -> float | None:
        """How far a point travelled, or None when it cannot be measured."""
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            return float(spa.GetMeasurable(before).GetMinimumDistance(after))
        except Exception:  # noqa: BLE001 - an unmeasurable pair is not a zero
            return None

    def _curve_on_surface(self, args: dict[str, Any]) -> str:
        """Snap an outline onto a body's surface, one point at a time, and spline it.

        THE MEASUREMENT THIS RESTS ON (B30, 2026-11-11, re-measured 2026-11-13).
        ``AddNewPointOnSurfaceWithReference(face, point, direction, 0)`` moves the
        point to the NEAREST point of that surface: a point already on it moved
        0.0022 mm. What does NOT matter, measured six ways: the direction (+Y / -Y
        / +Z / +X all moved the same point 26.0052 mm) and which face of the body
        was named (Face.1, Face.2, Face.3 - same 26.0052).

        The 2026-11-13 cells, because a report contradicted the second half of
        that: a point 0.6 mm in front of one wall of a 40x20x10 block moved 0.6000
        mm with NO support and with ``support=`` an END face of the block - the
        same 0.6000, so naming a different wall did not send it there. On a block
        with a 0.6 mm recess, an outline drawn on the recess floor moved 0.0000
        with no support, with the floor named and with a side wall named. So this
        tool takes no direction, and the support selects the BODY; the reporter's
        own case (36 points moving 0.6000 with Face.1 and 0.0000 with Face.24 on a
        56-face lofted body) is NOT reproduced here, and the reply says which
        support it used so the two can be told apart in the field.

        Why the body is enough: a glyph sits on a plane in front of the body, so
        its nearest surface is the front skin, which is where the caller wants it.
        Where it is NOT enough, and the reply says so with the numbers: every
        point moving the same non-zero distance means the outline landed on a
        wall that is offset from the plane it was drawn on - a recess, a thin
        wall, or a body whose front skin is not the plane in front of the glyph.

        END TO END, same day: 18 points of a 'C' placed on a plane at y=-60 in
        front of a closed lofted bottle, snapped, threaded into one open spline,
        then catia_surface_engrave at 0.4 mm removed 3.026 mm3 against a 3.042 mm3
        prediction - ratio 0.99, with no offset tuning.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        polylines, where = self._stroke_points_3d(args)
        support_ref, support_note = self._surface_support_ref(part, args)
        factory = self._factory()
        geoset = self._get_geoset()
        closed = bool(args.get("closed", False))
        measure = bool(args.get("measure_moved", True))
        base = str(args.get("name") or "OnSurface")
        if closed and args.get("measure_moved") is None:
            measure = True

        created: list[Any] = []
        spline_names: list[str] = []
        moved: list[float] = []
        total_points = sum(len(line) for line in polylines)
        try:
            direction = factory.AddNewDirectionByCoord(0.0, 0.0, 1.0)
            geoset.AppendHybridShape(direction)
            part.UpdateObject(direction)
            for number, polyline in enumerate(polylines, start=1):
                refs = []
                for xyz in polyline:
                    point = factory.AddNewPointCoord(*xyz)
                    geoset.AppendHybridShape(point)
                    part.UpdateObject(point)
                    created.append(point)
                    point_ref = part.CreateReferenceFromObject(point)
                    on = factory.AddNewPointOnSurfaceWithReference(
                        support_ref, point_ref, direction, 0)
                    geoset.AppendHybridShape(on)
                    part.UpdateObject(on)
                    created.append(on)
                    on_ref = part.CreateReferenceFromObject(on)
                    refs.append(on_ref)
                    if measure:
                        gap = self._moved_mm(point_ref, on_ref)
                        if gap is not None:
                            moved.append(gap)
                spline = factory.AddNewSpline()
                for ref in refs:
                    spline.AddPoint(ref)
                if closed:
                    spline.SetClosing(1)
                wanted = base if len(polylines) == 1 else f"{base}.{number}"
                try:
                    spline.Name = wanted
                except Exception:  # noqa: BLE001 - the generated name still works
                    pass
                geoset.AppendHybridShape(spline)
                created.append(spline)
                part.UpdateObject(spline)
                spline_names.append(str(spline.Name))
        except Exception as error:  # noqa: BLE001 - nothing may survive a refusal
            dropped = 0
            for shape in reversed(created):
                try:
                    self._drop_element(shape)
                    dropped += 1
                except Exception:  # noqa: BLE001 - counted, not raised
                    pass
            raise CodedError(
                f"Putting the outline on the surface failed at "
                f"{len(spline_names)} spline(s) in ({error}). {dropped} element(s) "
                "this call created were removed again.",
                code="SNAP_FAILED", stage="execute",
            ) from error

        stats = ""
        if moved:
            low, high = min(moved), max(moved)
            mean = sum(moved) / len(moved)
            stats = (f" Each of the {len(moved)} point(s) travelled {low:.4f} to "
                     f"{high:.4f} mm (mean {mean:.4f}) to reach it")
            stats += (" - a spread this wide means the plane the outline came from "
                      "is not parallel to the skin, which is normal on a shaped "
                      "face." if high - low > 1.0 else ".")
            # The 2026-11-12 report's shape: 36 points, every one of them moved
            # exactly 0.6000 mm, which was the depth of the recess the text was
            # meant to sit in - so the outline had landed on the outer wall and
            # the engrave that followed removed nothing (NO_MATERIAL, 10 strokes
            # lost). The distribution is free: it is already in `moved`. Saying it
            # costs nothing and is the one fact that separates "it snapped where I
            # drew it" from "it snapped to another wall".
            if low > 0.02 and high - low <= max(0.01, 0.05 * mean):
                stats += (" All of them moved the SAME distance, which is what a "
                          "wall offset from the drawing plane looks like - before "
                          "cutting this, check that wall is the one you meant "
                          "(catia_list_faces names the faces and their areas, "
                          "catia_measure_distance reads the gap). If it is not, "
                          "move the plane offset onto that wall instead of relying "
                          "on the snap.")
        elif measure:
            stats = (" How far the points moved could not be measured, so how far "
                     "the outline was from the surface is unknown.")

        # WHERE IT LANDED, as a box. The 2026-11-13 report proved its own
        # 36-point outline landed correctly by matching an area (418.265 against
        # 18x24) and asked for the landing box instead of that inference. The
        # exact snapped coordinates are not readable through this API, but the
        # box they were drawn in IS known and so is the furthest any point
        # travelled - so this is the box grown by that distance: a bound that
        # contains every snapped point, labelled as a bound.
        box = ""
        if polylines:
            xs = [item[0] for line in polylines for item in line]
            ys = [item[1] for line in polylines for item in line]
            zs = [item[2] for line in polylines for item in line]
            box = (f" Drawn in x {min(xs):.3f}..{max(xs):.3f}, y {min(ys):.3f}.."
                   f"{max(ys):.3f}, z {min(zs):.3f}..{max(zs):.3f}")
            if moved:
                box += (f"; the furthest point travelled {max(moved):.4f} mm, so "
                        "every snapped point lies inside that box grown by that "
                        "much - a BOUND, not a reading: the snapped points are not "
                        "read back here.")
            else:
                box += ("; how far the points travelled could not be measured, so "
                        "this is where they were DRAWN and says nothing about "
                        "where they landed.")
            box += "."

        named = ", ".join(f"'{name}'" for name in spline_names)
        return (
            f"Snapped {total_points} point(s) from {where} onto {support_note}, "
            f"and built {len(spline_names)} open spline(s): {named}."
            f"{stats}{box} NEXT: catia_surface_engrave(curve=<one of those names>, "
            "depth=...) cuts it. Two facts worth knowing before you rely on it: "
            "each point landed on the NEAREST part of that surface, so a point "
            "inside a thin body can come back on the far wall; and the spline is "
            "only as faithful as the point spacing - a long straight run needs no "
            "extra points, a tight curve does."
        )


def _pkg_gsd_pkg():
    import catia_mcp.tools.gsd as _mod
    return _mod
