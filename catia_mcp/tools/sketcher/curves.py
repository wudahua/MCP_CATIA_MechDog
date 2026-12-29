"""Circle, ellipse, arc, spline, control-spline, point, and drive methods."""

from __future__ import annotations

import json
import math
from typing import Any, Sequence

from catia_mcp import interpolate, nurbs
from catia_mcp import offset as offset_geometry
from catia_mcp.connection import CATIAConnection
from catia_mcp.fonts import has_glyph, text_to_outlines, text_to_strokes
from catia_mcp.fonts import supported as font_charset
from catia_mcp.geometry2d import crossings, describe, segments_of
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    PreconditionRejected,
    envelope_message,
    operation_result,
    success_result,
)
from catia_mcp.sketch_frames import plane_angle_frame, point_world
from catia_mcp.topo_search import topology_reference
from catia_mcp.tools.sketcher.helpers import (
    DEFAULT_SAMPLING_TOLERANCE_MM,
    MAX_SAMPLES_PER_SPAN,
    _limited_by,
    _pair,
    _on_circle,
    _point_gap,
    CENTRE_MIRROR_TOL_MM,
    _centre_mirrors,
    _centre_mirror_hint,
    _seam_report,
    HALF_CIRCLE_TOL,
    DIRECTION_WINS_TOL,
    _sweep_choice,
    ARC_CENTRE_DRIFT_LIMIT,
    ARC_RADIUS_SPLIT_REL,
    ARC_RADIUS_SPLIT_ABS,
    CHORD_TOL,
    _circle_at_radius,
    _project_to_circle,
    _fmt_coord,
    _fmt_point,
    _fmt_gap,
    _fmt_gap_signed,
    _mm,
    _stroke_box,
    _stroke_data,
    _vector_text,
    PLANE_MAP,
)


class SketcherCurvesMixin:
    """Circle, ellipse, arc, spline, control-spline, point, and drive methods."""

    _CST_DIM_RADIUS = 7

    _CST_DIM_SEMI_MAJOR = 7

    _CST_DIM_SEMI_MINOR = 19

    def _drive_curve(self, curve: Any, specs: list[tuple[int, str]]) -> str:
        """Make a freshly drawn curve DRIVEN, and name the parameter that drives it.

        The 2026-11-14 report (P0-3) is why this exists, and its evidence is exact:
        7 elliptical sections, a user parameter StemLength, and
        ``catia_set_parameter`` answering "changed: 23.8 -> 30" while
        ``catia_get_inertia`` stayed at 2621.886 mm3. Nothing in the sketch was a
        DIMENSION, so there was nothing for a parameter to drive - the whole
        knowledgeware layer was wired to planes and fillet radii, which do carry
        dimensions, and to nothing else.

        A dimensional constraint is the missing link. Measured on B30 2026-11-14:
        one radius constraint on a circle put
        ``<part>\\零件几何体\\草图.1\\半径.1\\半径`` into ``catia_get_parameters``;
        driving ``Dimension.Value`` from 6 to 11 moved the pad from 1131.0 to
        3801.3 mm3 (= pi*121*10); and a formula on that path made a user parameter
        drive it (BoreR 6 -> 12 gave pi*144*10 = 4523.9 exactly).

        A constraint that cannot be added is REPORTED, not raised: the curve is
        already drawn, so the loss is a parameter, not the geometry - and
        ``catia_sketch_constraint`` can still add one later.
        """
        sketch = self._active_sketch
        if sketch is None:
            return ""
        made: list[str] = []
        failed: list[str] = []
        paths: list[str] = []
        # TWO lookups, not one: with no connection the body lookup raises, and a
        # single try would then discard the part this session already knows -
        # silently turning every parameter path into None.
        part = getattr(self, "_sketch_part", None)
        if part is None:
            try:
                part = self.conn.get_active_part()
            except Exception:  # noqa: BLE001
                part = None
        for kind, label in specs:
            try:
                constraint = sketch.Constraints.AddMonoEltCst(kind, curve)
            except Exception as error:  # noqa: BLE001 - geometry is already drawn
                failed.append(f"{label}: {str(error).splitlines()[0][:70]}")
                continue
            name = str(getattr(constraint, "Name", "") or "?")
            # GIVE IT A NAME THAT SAYS WHAT IT DRIVES. CATIA's own name is
            # '半径.5' for the semi-major and '半径.6' for the semi-minor, so on a
            # 7-section loft the numbers say nothing and the report's author had to
            # read the VALUES back to tell which was which - "从名字看不出哪个是
            # major / minor，只能靠数值大小反推" (2026-11-14 report, N10). A
            # formula bound to the wrong one is silent.
            renamed = self._rename_constraint(constraint, label)
            if renamed:
                name = renamed
            self._remember_drive(name, label)
            try:
                value = float(constraint.Dimension.Value)
                made.append(f"'{name}' = {value:g} mm ({label})")
            except Exception:  # noqa: BLE001 - a non-dimensional constraint
                made.append(f"'{name}' ({label})")
            # READ the real parameter path rather than building it: the suffix is
            # CATIA's localised name ('半径'), and whether the sketch sits under
            # the body or under a feature depends on what consumes it.
            path = self._constraint_parameter_path(
                part, name, str(getattr(sketch, "Name", "") or "") or None)
            if path:
                paths.append(path)
        if not made:
            return (" The curve is drawn, but no dimensional constraint could be "
                    "added (" + "; ".join(failed) + "), so it has no parameter "
                    "yet - catia_sketch_constraint can still add one.")
        text = (" DRIVEN: " + " and ".join(made)
                + " are now dimensional constraints on this curve.")
        if paths:
            text += (" In catia_get_parameters they are "
                     + ", ".join(f"'{path}'" for path in paths[:2])
                     + " - RE-READ that name after a feature consumes the sketch, "
                     "because the sketch then moves under the feature "
                     "('凸台.1\\草图.1\\...').")
        text += (" Change one with catia_set_constraint_value, or attach a user "
                 "parameter to that path with catia_set_formula.")
        if failed:
            text += " Not added: " + "; ".join(failed) + "."
        return text

    _DRIVE_NAMES = {"radius": ("Radius", "radius"),
                    "semi-major": ("MajorRadius", "major_radius"),
                    "semi-minor": ("MinorRadius", "minor_radius")}

    def _rename_constraint(self, constraint: Any, label: str) -> str | None:
        """Try to rename it; return the name it ACTUALLY has afterwards.

        Whether a Constraint's Name is writable on V5 is not assumed here - it is
        written, read back, and the read-back value is what the reply quotes. If
        the assignment is refused or ignored, CATIA's localised name stays and the
        `drives` field in catia_sketch_get_geometry is what carries the meaning
        instead (it is recorded either way).
        """
        wanted = self._DRIVE_NAMES.get(label, (None, None))[0]
        if not wanted:
            return None
        try:
            index = int(constraint.Name.rsplit(".", 1)[-1])
        except Exception:  # noqa: BLE001 - no numeric suffix: let CATIA number it
            index = 1
        target = f"{wanted}.{index}"
        try:
            constraint.Name = target
        except Exception:  # noqa: BLE001 - read-only name: kept, reported by drives
            return None
        try:
            actual = str(constraint.Name or "")
        except Exception:  # noqa: BLE001
            return None
        return actual if actual.isascii() and actual else None

    @classmethod
    def _drive_from_name(cls, name: str) -> str | None:
        """Read the meaning out of a name this tool wrote (survives a reopen)."""
        for _label, (written, drive) in cls._DRIVE_NAMES.items():
            if name.startswith(written + "."):
                return drive
        return None

    def _remember_drive(self, constraint_name: str, label: str) -> None:
        """Record which meaning this constraint's name has, for this session."""
        drive = self._DRIVE_NAMES.get(label, (None, None))[1]
        if not drive or not constraint_name or constraint_name == "?":
            return
        sketch = self._active_sketch
        key = self._sketch_key(str(getattr(sketch, "Name", ""))) if sketch else "?"
        table = getattr(self, "_constraint_drives", None)
        if table is None:
            table = self._constraint_drives = {}
        table.setdefault(key, {})[constraint_name] = drive

    @staticmethod
    def _constraint_parameter_path(part: Any, constraint_name: str,
                                   sketch_name: str | None = None) -> str | None:
        """The full parameters path of one constraint's value, read not built.

        ``sketch_name`` is what makes this answer about the RIGHT sketch. Every
        sketch in a part names its radius constraint '半径.1', so a search that
        only looks at the constraint name returns the FIRST match in the
        collection - which on the 2026-12-11 report's part was the PREVIOUS
        sketch (`M05_bodyring`) while the circle had just been drawn in
        `M05_core`: the reply published a path that drives another sketch's
        radius, and following it silently changes the wrong sketch.

        So a path that names this sketch wins; with none, the LAST match is
        returned rather than the first, because CATIA appends parameters in
        creation order and the constraint that was just added is at the end. A
        name that is still ambiguous is better than one that is confidently
        wrong, and the caller can see the sketch in the path either way.
        """
        if part is None or not constraint_name or constraint_name == "?":
            return None
        try:
            params = part.Parameters
            count = int(params.Count)
        except Exception:  # noqa: BLE001 - no Parameter collection to ask
            return None
        matches: list[str] = []
        for index in range(1, count + 1):
            try:
                full = str(params.Item(index).Name)
            except Exception:  # noqa: BLE001
                continue
            if constraint_name in full and full.count("\\") >= 3:
                # '<part>\<body>\<sketch>\<constraint>\<dimension>' - the last
                # segment is the dimension itself ('半径'), the one before it the
                # constraint. Anything shorter is the constraint's own '活动' or
                # '模式' flag, which is not a length.
                tail = full.rsplit("\\", 1)[-1]
                if tail in ("活动", "模式", "Activated", "Mode"):
                    continue
                matches.append(full)
        if not matches:
            return None
        if sketch_name:
            marker = "\\" + str(sketch_name) + "\\"
            for full in matches:
                if marker in full:
                    return full
        return matches[-1]

    @classmethod
    def _check_ellipse_axes(cls, major: float, minor: float) -> None:
        """The two rules that make an ellipse an ellipse.

        Shared by catia_sketch_ellipse and by the planner's pre-run, because a
        dry run that answers PLAN_VALID for a plan the tool will refuse is worse
        than no dry run at all - that is exactly what the report hit.
        """
        if major <= 0 or minor <= 0:
            raise ArgumentOutOfRange(
                f"major and minor have to be positive radii in mm; got {major:g} "
                f"and {minor:g}. An ellipse with a zero radius is a line.",
                code="RADIUS_OUT_OF_RANGE", stage="validate")
        if major < minor:
            raise ArgumentRejected(
                f"major ({major:g}) is shorter than minor ({minor:g}); 'major' is "
                "the LONG semi-axis and it sets the direction of the ellipse. Pass "
                f"major={minor:g}, minor={major:g} if that is what you meant.",
                code="BAD_ARGUMENT", stage="validate")

    def _precheck_ellipse(self, args: dict[str, Any]) -> None:
        """Refuse what catia_sketch_ellipse would refuse, without drawing it.

        Returns None when the arguments are usable. Raises the tool's own
        CodedError otherwise, so the dry run reports the same code the real call
        would - a check that invents a new code is a check a caller cannot branch
        on. Missing or non-numeric axes are LEFT to the schema: those are already
        refused before a plan starts, and saying it twice reads as two faults.
        """
        try:
            major = float(args.get("major"))
            minor = float(args.get("minor"))
        except (TypeError, ValueError):
            return
        self._check_ellipse_axes(major, minor)
        if args.get("angle") is not None:
            try:
                float(args.get("angle"))
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"'angle' has to be a number of degrees; got "
                    f"{args.get('angle')!r}.", code="BAD_ARGUMENT",
                    stage="validate") from error

    def _draw_circle(self, cx: float, cy: float, radius: float,
                     driven: bool = True) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        curve = factory.CreateClosedCircle(cx, cy, radius)
        import math
        self._profile_closed_curves = getattr(
            self, "_profile_closed_curves", 0) + 1
        self._note_element("circle", cx=cx, cy=cy, radius=radius,
                           sweep_rad=2 * math.pi)
        note = (self._drive_curve(curve, [(self._CST_DIM_RADIUS, "radius")])
                if driven else "")
        msg = f"Circle created at ({cx}, {cy}) with radius {radius} mm{note}"
        return success_result(
            "catia_sketch_circle",
            msg,
            data={"center": [cx, cy], "radius": radius},
            modified=True,
        )

    def _draw_ellipse(self, cx: float, cy: float, major: float, minor: float,
                      angle: float, construction: bool,
                      driven: bool = True) -> str:
        """A full ellipse: ``CreateClosedEllipse`` with the major axis direction.

        Why it is worth a tool: the 2026-11-11 report approximated a slanted handle
        hole with 28 straight segments, so the hole wall was 28 flats and the
        screenshots showed the facets. ``Factory2D`` has both
        ``CreateClosedEllipse(iCenterX, iCenterY, iMajorX, iMajorY, iMajorRadius,
        iMinorRadius)`` and ``CreateEllipse`` with start/end parameters - the
        argument ``(iMajorX, iMajorY)`` is the DIRECTION of the major axis, which is
        why an angle becomes ``(cos, sin)`` rather than being ignored.
        """
        self._ensure_sketch_open()
        try:
            cx, cy = float(cx), float(cy)
            major, minor = float(major), float(minor)
            angle = float(angle or 0.0)
        except (TypeError, ValueError) as error:
            raise ArgumentRejected(
                f"cx, cy, major, minor and angle have to be numbers; got "
                f"{cx!r}, {cy!r}, {major!r}, {minor!r}, {angle!r}.",
                code="BAD_ARGUMENT", stage="validate") from error
        self._check_ellipse_axes(major, minor)

        import math

        factory = self._active_factory
        radians = math.radians(angle)
        ux, uy = math.cos(radians), math.sin(radians)
        curve = factory.CreateClosedEllipse(cx, cy, ux, uy, major, minor)
        if construction:
            try:
                curve.Construction = True
            except Exception:  # noqa: BLE001 - drawn solid is better than nothing
                pass
        self._profile_closed_curves = getattr(
            self, "_profile_closed_curves", 0) + (0 if construction else 1)
        # Arc length of an ellipse is not elementary; the note keeps the axes so a
        # later caller can re-derive it instead of trusting a rounded number.
        self._note_element("ellipse", cx=cx, cy=cy, major=major, minor=minor,
                           angle=angle, construction=construction)
        where = " as construction geometry" if construction else ""
        note = ""
        if driven and not construction:
            note = self._drive_curve(
                curve, [(self._CST_DIM_SEMI_MAJOR, "semi-major"),
                        (self._CST_DIM_SEMI_MINOR, "semi-minor")])
        elif driven:
            note = (" Construction geometry carries no dimension here, so this "
                    "ellipse is not driven.")
        msg = (f"Ellipse created at ({cx:g}, {cy:g}){where}: semi-major {major:g} mm "
               f"along {angle:g} deg from +X, semi-minor {minor:g} mm. One curve, "
               "not a polyline - a hole cut from it has one smooth wall."
               + note)
        return success_result(
            "catia_sketch_ellipse",
            msg,
            data={"center": [cx, cy], "major": major, "minor": minor, "angle_deg": angle},
            modified=True,
        )

    def _draw_arc(
        self, cx: float, cy: float, radius: float,
        start_angle: float | None = None, end_angle: float | None = None,
        p1: list[float] | None = None, p2: list[float] | None = None,
        direction: str = "ccw", major: bool = False,
        constrain_radius: bool = False,
    ) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        import math
        # Factory2D has no CreateArc in CATIA V5 (field-verified against the
        # R20 API reference). An arc is an open circle: CreateCircle takes
        # optional start/end parameters in radians that leave it open.
        notes: list[str] = []
        angle_form = False
        if p1 is not None or p2 is not None:
            if p1 is None or p2 is None:
                raise ArgumentRejected(
                    "catia_sketch_arc needs BOTH p1 and p2 (the two endpoints), "
                    "or start_angle and end_angle. Got only one endpoint."
                )
            a1 = math.atan2(float(p1[1]) - cy, float(p1[0]) - cx)
            a2 = math.atan2(float(p2[1]) - cy, float(p2[0]) - cx)
            # How far each given point is from the circle it is supposed to sit
            # on. A reverse-engineered point list rounds to 0.001 mm, so a
            # radius that does not match its endpoints by more than a few
            # microns is a data error, not noise - and it is invisible once the
            # arc is drawn, because the endpoints move onto the circle.
            off = max(
                abs(math.hypot(float(p1[0]) - cx, float(p1[1]) - cy) - radius),
                abs(math.hypot(float(p2[0]) - cx, float(p2[1]) - cy) - radius),
            )
            if off > 1e-3:
                notes.append(
                    f" WARNING: the endpoints are up to {off:.4f} mm off the "
                    f"R{radius} circle; the arc was drawn on the circle, so its "
                    "ends moved by that much. Check the centre/radius against the "
                    "point pair - this is how a profile ends up with a gap."
                )
            # How far it is to walk counter-clockwise from p1 to p2. Zero means
            # the two points are the same point on the circle, which is a
            # degenerate arc, not a full circle: CreateCircle is the tool for
            # that, and a shaft built on a 0-degree arc fails with "UpdateObject
            # 失败" three steps later (one of the three causes in the 2026-11-01
            # report, §补充 4).
            ccw = (a2 - a1) % (2 * math.pi)
            if ccw < 1e-9:
                raise ArgumentRejected(
                    f"catia_sketch_arc got two endpoints at the same angle "
                    f"({math.degrees(a1):.4f} deg) on the R{radius} circle around "
                    f"({cx}, {cy}), so the arc would sweep nothing. Use "
                    "catia_sketch_circle for a full circle, or move one endpoint.",
                    code="DEGENERATE_ARC")
            # `direction` picks which of the two ways round; `major` says whether
            # a sweep past half a circle is what the caller meant. It defaults to
            # no, because it almost never is: reported 2026-11-01, an arc whose
            # endpoints were 4.39 degrees apart answered "355.6117 degrees
            # counter-clockwise" (1608 mm) and the shaft built on it failed with
            # a bare "UpdateObject 失败" - the caller had said "ccw" without
            # meaning "the long way round", which is what ccw means when the two
            # points are 4 degrees apart.
            chosen_ccw = direction != "cw"
            raw_sweep = ccw if chosen_ccw else (2 * math.pi - ccw)
            # The rule itself lives in _sweep_choice: _plan_segment needs the
            # same answer to find an arc's MIDPOINT (its circle is rebuilt
            # through the two endpoints and that point), and two copies of a
            # short-way rule is exactly how the angle form and the point form
            # drifted apart in the first place.
            start_rad, sweep_rad, chosen_ccw = _sweep_choice(a1, a2, direction, major)
            end_rad = start_rad + sweep_rad
            flipped = ((not major)
                       and raw_sweep > math.pi + DIRECTION_WINS_TOL)
            start_angle = math.degrees(start_rad)
            end_angle = math.degrees(end_rad)
            if flipped:
                notes.append(
                    f" Took the SHORT way round ({math.degrees(sweep_rad):.4f} "
                    f"deg): going {direction} from p1 to p2 the long way is "
                    f"{360 - math.degrees(sweep_rad):.4f} deg. Pass major=true if "
                    "that arc really is more than half a circle.")
            elif abs(sweep_rad - math.pi) <= DIRECTION_WINS_TOL:
                # NEAR-HALF (2026-12-13 report, P0-2). The band is
                # DIRECTION_WINS_TOL, not HALF_CIRCLE_TOL: 6-decimal endpoints
                # put a "half circle" up to 0.006 deg off pi, and the reply has
                # to say which half was drawn for all of that band, or the
                # caller reads "179.9323 deg minor arc" and thinks it was
                # answered. The sweep printed here is the one drawn, not a
                # rounded pi - it ends on the other endpoint.
                notes.append(
                    f" HALF CIRCLE: the two ends are {math.degrees(sweep_rad):.4f} "
                    "deg apart, within half a degree of 180, so the short-arc "
                    "rule has nothing to choose and `direction` decided WHICH "
                    f"half: this is the "
                    f"{'counter-clockwise' if chosen_ccw else 'clockwise'} one "
                    f"from p1 to p2, bulging to "
                    f"{_fmt_point((cx + radius * math.cos(start_rad + sweep_rad / 2), cy + radius * math.sin(start_rad + sweep_rad / 2)))}"
                    ". Pass major=true for the other half.")
        elif start_angle is not None and end_angle is not None:
            start_rad = math.radians(start_angle)
            end_rad = math.radians(end_angle)
            # THE ANGLE FORM USED TO IGNORE direction AND major (0.3.93). The
            # points form has chosen the short way round since 0.3.45, but this
            # branch handed the pair straight to CreateCircle, whose only
            # requirement is start < end - so (90, 0) silently became the 270
            # degree arc instead of the 90 degree one, and `major` changed
            # nothing. Reported 2026-11-10: "I ask for 90 degrees and keep
            # getting 270". Same rule as the points form, and it says so.
            first_rad, second_rad = start_rad, end_rad
            span = (second_rad - first_rad) % (2 * math.pi)
            if span < 1e-9:
                raise ArgumentRejected(
                    f"catia_sketch_arc got start_angle {start_angle:g} and "
                    f"end_angle {end_angle:g}, which are the same point on the "
                    "circle, so the arc would sweep nothing. Use "
                    "catia_sketch_circle for a full circle.",
                    code="DEGENERATE_ARC")
            # ONE RULE, NOT TWO (2026-11-23). This branch carried its own copy of
            # the short-way rule, and the copy is where the 180-degree flip went
            # wrong on the point form - the same expression, one tolerance apart.
            # Both forms now call _sweep_choice, so a half circle is a half
            # circle from either way of naming it.
            raw_sweep = span if direction != "cw" else (2 * math.pi - span)
            start_rad, sweep, ccw_wanted = _sweep_choice(
                first_rad, second_rad, direction, major)
            end_rad = start_rad + sweep
            if not major and raw_sweep > math.pi + DIRECTION_WINS_TOL:
                notes.append(
                    f" Took the SHORT way round ({math.degrees(sweep):.4f} deg) "
                    f"between {start_angle:g} and {end_angle:g} deg: walking "
                    f"{direction} from the first angle to the second is "
                    f"{360 - math.degrees(sweep):.4f} deg. Pass major=true if that "
                    "arc really is more than half a circle.")
            elif abs(sweep - math.pi) <= DIRECTION_WINS_TOL:
                # Same near-half band as the points form: 6-decimal angles put a
                # "half circle" up to 0.006 deg off pi, and the reply must name
                # the half for the whole band (2026-12-13 report, P0-2).
                notes.append(
                    f" HALF CIRCLE: the two angles are {math.degrees(sweep):.4f} "
                    "deg apart, within half a degree of 180, so `direction` "
                    "decided WHICH half: this is the "
                    f"{'counter-clockwise' if ccw_wanted else 'clockwise'} one, "
                    "bulging to "
                    f"{_fmt_point((cx + radius * math.cos(start_rad + sweep / 2), cy + radius * math.sin(start_rad + sweep / 2)))}"
                    ". The other direction gives the other half.")
            # THE REPLY DESCRIBED A PAIR THAT IS NOT AN ARC (0.3.95). It said
            # "from 90 deg to 0 deg - swept 90 counter-clockwise", and 90 -> 0
            # is clockwise; the two clauses contradicted each other in the same
            # sentence, while the geometry was right (reported 2026-11-10, P2-1).
            # The direction now comes from the arc that was actually drawn.
            angle_form = True
            angle_direction = ("counter-clockwise" if ccw_wanted else "clockwise")
            angle_from, angle_to = start_angle, end_angle
        else:
            raise ArgumentRejected(
                "catia_sketch_arc needs either start_angle and end_angle, or p1 "
                "and p2."
            )

        # CreateCircle requires endParam strictly greater than startParam;
        # normalize sweeps that wrap past 0 degrees.
        while end_rad <= start_rad:
            end_rad += 2 * math.pi
        arc_obj = factory.CreateCircle(cx, cy, radius, start_rad, end_rad)
        if constrain_radius and arc_obj is not None:
            try:
                sketch = self._active_sketch
                part = self.conn.get_active_part()
                csts = sketch.Constraints
                abs_axis = sketch.AbsoluteAxis
                h_ref = part.CreateReferenceFromObject(abs_axis.HorizontalReference)
                v_ref = part.CreateReferenceFromObject(abs_axis.VerticalReference)
                r_cst = csts.AddMonoEltCst(14, part.CreateReferenceFromObject(arc_obj))
                r_cst.Dimension.Value = float(radius)
                try:
                    center_pt = factory.CreatePoint(cx, cy)
                    center_pt.Construction = True
                    arc_obj.CenterPoint = center_pt
                    center_ref = part.CreateReferenceFromObject(center_pt)
                    if abs(cx) <= 1e-4 and abs(cy) <= 1e-4:
                        csts.AddBiEltCst(2, center_ref, h_ref)
                        csts.AddBiEltCst(2, center_ref, v_ref)
                    else:
                        csts.AddMonoEltCst(0, center_ref)
                except Exception as c_exc:  # noqa: BLE001
                    notes.append(f" [center_pin warning: {c_exc}]")
                sx_pt = cx + radius * math.cos(start_rad)
                sy_pt = cy + radius * math.sin(start_rad)
                ex_pt = cx + radius * math.cos(end_rad)
                ey_pt = cy + radius * math.sin(end_rad)
                for pt_attr, px, py in (
                    ("StartPoint", sx_pt, sy_pt),
                    ("EndPoint", ex_pt, ey_pt),
                ):
                    try:
                        ep = getattr(arc_obj, pt_attr)
                        ep_ref = part.CreateReferenceFromObject(ep)
                        if abs(py) <= 1e-4 and abs(px) > 1e-4:
                            csts.AddBiEltCst(2, ep_ref, h_ref)
                        elif abs(px) <= 1e-4 and abs(py) > 1e-4:
                            csts.AddBiEltCst(2, ep_ref, v_ref)
                    except Exception as e_exc:  # noqa: BLE001
                        notes.append(f" [{pt_attr}_pin warning: {e_exc}]")
                notes.append(" [parametric radius constrained]")
            except Exception as exc:  # noqa: BLE001
                notes.append(f" [constrain_radius warning: {exc}]")
        sweep = math.degrees(end_rad - start_rad)
        swept = (f"{sweep:.0f}deg MAJOR arc (more than a half circle)"
                 if sweep > 180.5 else
                 "180deg half circle" if abs(sweep - 180) <= 0.5 else
                 "minor arc")
        # CATIA stores an arc as a start angle plus a counter-clockwise sweep, so
        # a clockwise request is written as the SAME points in the reverse order.
        # The reply used to describe the stored form only ("from -105.1 to -68.8,
        # swept 36.3 counter-clockwise") and then add a bracket apologising for
        # it, which reads as "the endpoints were swapped" to anything that
        # stitches a profile by order (reported 2026-11-06, P3-7). Say both.
        if angle_form:
            span = (f"from {angle_from:g}° {angle_direction} to {angle_to:g}°")
        elif direction == "cw" and p1 is not None:
            span = (f"from p1 ({p1[0]:g}, {p1[1]:g}) to p2 ({p2[0]:g}, {p2[1]:g}), "
                    f"which is clockwise from p1 to p2, {abs(sweep):.4f}° (stored "
                    f"as {end_angle:.4f}° -> {start_angle:.4f}°, swept "
                    f"{abs(sweep):.4f}° counter-clockwise - the same arc)")
        else:
            span = (f"from {start_angle:.4f}° to {end_angle:.4f}° - swept "
                    f"{sweep:.4f}° counter-clockwise")
        # Remember the arc's own ends, computed from the numbers we were given.
        # Automation cannot read a Point2D's coordinates back on this build
        # (GetCoordinates needs a by-ref array it never fills), so this is the
        # only place the exact endpoint survives - and it is the number that
        # explains a pad failure caused by a 3.5 um gap.
        #
        # BEFORE the return, and that is the fix: these two calls used to sit
        # AFTER it, so they had not run once since they were written. An arc
        # therefore entered no drawing record at all - its ends were missing from
        # the endpoint pairing (a six-arc outline paired only its lines), the
        # profile echo counted 0 arcs, and the rebuild path had nothing to
        # replay. Found while fixing the spline ends the 2026-11-08 report called
        # missing (P1-1); same class, one function away, and no test looked.
        self._note_ends(
            (cx + radius * math.cos(start_rad), cy + radius * math.sin(start_rad)),
            (cx + radius * math.cos(end_rad), cy + radius * math.sin(end_rad)),
        )
        self._note_element("arc", cx=cx, cy=cy, radius=radius,
                           start_rad=start_rad, sweep_rad=end_rad - start_rad)
        # THE MIDPOINT, ALWAYS (2026-11-23 report, P0-1 suggestion 3). A swept
        # angle of 180 says nothing about WHICH semicircle was drawn, and the
        # report's reader had no way to tell from the reply - it took a volume
        # comparison of the finished part to find three caps inside out. The
        # point halfway round is the one number that answers "which side does
        # this bulge to", and it is already computed here.
        middle = (cx + radius * math.cos(start_rad + (end_rad - start_rad) / 2),
                  cy + radius * math.sin(start_rad + (end_rad - start_rad) / 2))
        msg = (
            f"Arc created at ({cx}, {cy}), radius={radius} mm, "
            f"{span} ({swept}), arc length "
            f"{radius * math.radians(abs(sweep)):.4f} mm, bulge apex "
            f"{_fmt_point(middle)}"
            + "".join(notes)
        )
        return success_result(
            "catia_sketch_arc",
            msg,
            data={"center": [cx, cy], "radius": radius, "sweep_deg": sweep},
            modified=True,
        )

    def _draw_spline(self, points: list[list[float]] | None = None,
                     closed: bool = False, control_points: Any = None,
                     degree: Any = None, knots: Any = None,
                     weights: Any = None, samples: Any = None,
                     tolerance: Any = None,
                     echo_points: bool = True,
                     structured: bool = False,
                     max_segment_mm: Any = None) -> Any:
        if control_points is not None:
            if points:
                # THE MISTAKE THIS PARAMETER EXISTS TO PREVENT, and it is not
                # silent: 2026-11-17 report, P06 4 control points used as
                # interpolation points gave +0.9105 % volume and P05 +4.20 %,
                # against -0.00105 % / -0.00027 % for sampled points of the same
                # curves. Accepting both would leave the caller believing the
                # numbers he passed are the curve he asked for.
                raise ArgumentRejected(
                    "Both 'points' and 'control_points' were given. They are "
                    "different things: 'points' are interpolated THROUGH, "
                    "'control_points' define a B-spline that the curve only "
                    "approaches. Passing control points as 'points' is the "
                    "documented failure mode - measured 2026-11-17, a 3-point "
                    "quadratic Beziers' control point sat 7.37 mm off the curve, "
                    "and the two P05 lobes came out +4.20 % in volume. Pass "
                    "'control_points' (with 'degree' / 'knots') and let this "
                    "tool sample the curve, or pass 'points' alone. Nothing was "
                    "created.",
                    code="CONTROL_POINTS_AND_POINTS", stage="validate",
                    modified=False)
            return self._draw_control_spline(control_points, degree, knots,
                                             weights, samples, tolerance, closed,
                                             structured)
        if not points:
            raise ArgumentRejected(
                "catia_sketch_spline needs 'points' (interpolation points) or "
                "'control_points' (a B-spline definition). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        self._ensure_sketch_open()
        factory = self._active_factory

        # DENSIFY BEFORE DRAWING (2026-12-11 report, P1-3). CATIA interpolates
        # through the points it is given and decides everything BETWEEN them
        # itself: an 11-point section from a spec table came out at 99.796 mm2
        # against 91.60 mm2 for the same points under a natural cubic spline, a
        # +10.9 % volume error on the part - with 12 faces / 30 edges / 20
        # vertices all correct, so no topology check could see it. Sampling the
        # curve the caller means every max_segment_mm and drawing THAT took the
        # same part to -0.211 % / +0.091 % in the report's own run.
        densify_note = ""
        if max_segment_mm is not None:
            try:
                dense = interpolate.densify(points, float(max_segment_mm))
            except interpolate.InterpolationRefused as refusal:
                raise ArgumentRejected(
                    f"catia_sketch_spline(max_segment_mm=...) refused before "
                    f"drawing anything: {refusal}",
                    code=refusal.code, stage="validate", modified=False) from refusal
            points = [[float(x), float(y)] for x, y in dense["points"]]
            densify_note = (
                f" DENSIFIED: {dense['input_points']} interpolation point(s) -> "
                f"{dense['output_points']} along the natural cubic spline through "
                f"them, {dense['chord_mm']:.4f} mm of chord at "
                f"{dense['spacing_mm']:.4f} mm spacing, so CATIA is no longer free "
                "to choose the shape between your points.")

        # Closing the spline by appending a LINE back to the start produces two
        # entities, and a multi-entity outline cannot be used as a loft section
        # (CATIA accepts it in AddSectionToLoft and then fails at update). A
        # closed spline has to repeat its first point instead, so the result is
        # one continuous curve.
        control = [list(p) for p in points]
        if closed and len(control) >= 3:
            control.append(list(control[0]))
        # Factory2D.CreateSpline expects an array of 2D points.
        spline_pts = [factory.CreatePoint(p[0], p[1]) for p in control]
        spline = factory.CreateSpline(spline_pts)

        import math
        # Over the CONTROL list, so a closed spline includes its closing segment:
        # counting only the points that were passed in made a 4-sided closed
        # spline report three sides (18 mm instead of 24 mm, reported 2026-11-09).
        chord = sum(math.hypot(control[i + 1][0] - control[i][0],
                               control[i + 1][1] - control[i][1])
                    for i in range(len(control) - 1))
        # The control points themselves, not just how many there were. Without
        # them a spline is the ONE closed profile the rebuild path cannot replay -
        # and since 0.3.77 makes "one closed spline" the shape a loft section has
        # to be, the most common pad/pocket mistake (wrong direction) cost the
        # caller the whole section: CATIA takes the sketch with the rollback and
        # nothing could put it back (reported 2026-11-08, M3).
        self._note_element("spline", points=len(points), chord=chord,
                           pts=[[float(p[0]), float(p[1])] for p in points],
                           closed=bool(closed))
        # The two ends of the curve, for the endpoint pairing at close time. They
        # were never recorded, so a profile made of one spline plus lines was
        # paired only among the LINES: the spline's own ends stayed unmatched and
        # catia_close_sketch called a closed outline open, with a 29 mm "gap"
        # between two points that were the same numbers (reported 2026-11-08,
        # P1-1: "structured=true 的 breaks[] 恰恰是最可信的判据"). A closed
        # spline repeats its first point, so both ends are the same coordinate
        # and pair with each other - which is also correct: it has no free end.
        if closed and len(control) > len(points):
            self._profile_closed_curves = getattr(
                self, "_profile_closed_curves", 0) + 1
        self._note_ends((float(control[0][0]), float(control[0][1])),
                        (float(control[-1][0]), float(control[-1][1])))
        pts_str = (", ".join(f"({p[0]}, {p[1]})" for p in points)
                   if echo_points else "")
        closed_note = ""
        if densify_note:
            closed_note += densify_note
        if closed and len(control) > len(points):
            closed_note = (
                " (closed into a single curve by repeating the first point - this is "
                "NOT a periodic spline: the tangent does not match across the seam, "
                "so the curve can overshoot at the closure, and a project + split + "
                "thick_surface chain built on it can leave a zero-volume sliver that "
                "both bounding-box routes will then measure. Reported 2026-10-29, §8: "
                "an 81-point aerofoil closed this way left a 12.75 mm degenerate edge "
                "beyond every source surface, with the solid volume correct to "
                "+0.085 %. If the envelope is part of the specification, measure it "
                "after the solid exists, not before.)"
                " WHY THERE IS NO periodic OPTION HERE: the sketch spline object "
                "('Spline2D', 46 members on B30) exposes IsPeriodic / Period / "
                "Continuity as READ-ONLY and has no SetClosing, so a sketch spline "
                "cannot be closed any other way (measured 2026-11-10). "
                "catia_gsd_spline(closed=true) CAN: HybridShapeSpline.SetClosing(1) "
                "closes a 3D spline properly - 61.2161 mm open vs 77.8649 mm closed "
                "on four 20x15 rectangle corners - so use that when the curve has to "
                "be genuinely closed (a sweep guide, a loft section)."
            )
        # THE POINTS STAY, and nothing said so: CreateSpline takes point OBJECTS,
        # so every control point is also a sketch element. Measured on B30
        # 2026-11-15 - a 4-point closed spline leaves 5 point elements (the repeat
        # included) beside the spline, and GeometricElements has no Remove
        # ('<unknown>.Remove'), so they cannot be swept up afterwards. They are
        # not profile geometry: catia_sketch_get_geometry collapses them and pad /
        # loft read the one curve. A 110-point import therefore shows 113
        # elements, which looked like a bug in the first 0.3.135 acceptance run.
        self._last_spline_points = len(control)
        # The Spline2D itself, for callers that need to MEASURE the curve rather
        # than read its description: a point's distance to a Spline2D inside a
        # sketch is a real measurable (B30 2026-11-15), and it is the only way to
        # say how far a converted outline strayed from the polyline it replaced.
        self._last_drawn_spline = spline
        # The point-element paragraph is dropped when the caller is a tool that
        # will write its own summary: 0.3.146's control-point path puts its two
        # error numbers FIRST, because run_plan truncates a step's result and the
        # 2026-11-18 report found the numbers cut off exactly there (R2).
        note = "" if not echo_points else (
            f" The sketch also holds {len(control)} point element(s) "
            "(点.N): CATIA's 2D spline is DEFINED through point objects, so "
            "they are part of the sketch and the collection has no Remove "
            "(measured 2026-11-15). They are not profile geometry - "
            "catia_sketch_get_geometry collapses them, and pad / loft read "
            "the one curve.")
        return (f"Spline created through {len(points)} points"
                + (f": {pts_str}" if echo_points else "")
                + closed_note + note)

    def _draw_control_spline(self, control: Any, degree: Any, knots: Any,
                             weights: Any, samples: Any, tolerance: Any,
                             closed: bool, structured: bool = False) -> Any:
        """A control-point B-spline, drawn as the interpolating spline CATIA takes.

        WHY IT IS SAMPLED AND NOT HANDED OVER: measured on B30 2026-11-18 (probe
        v0454), the sketch spline object ('Spline2D', 46 members) answers nothing
        about degree, knots or control points, `Factory2D.CreateSpline` takes
        point objects to pass THROUGH, and no other sketch-spline constructor
        exists. So the exact curve is evaluated here and the sketch spline is
        drawn through its samples - and the reply carries BOTH errors, because
        they are not the same number:

          * the sampling error (exact curve to the sample polyline) - arithmetic,
          * the drawn error (exact curve to the curve CATIA actually drew) -
            measured in the session, point by point.

        A reply that printed the first as if it were the second would be the
        proxy-quantity mistake of 0.3.141.
        """
        try:
            points, degree = nurbs.check_control_points(control, degree)
        except ArgumentRejected as error:
            # nurbs refuses in the same envelope, but a caller has to be told
            # that nothing was created - the refusal happens before the sketch
            # is touched, and "invalid arguments" alone does not say that.
            raise ArgumentRejected(
                f"{error}. Nothing was created.", code=error.code,
                stage="validate", modified=False) from error
        except ValueError as error:
            raise ArgumentRejected(
                f"{error}. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False) from error
        if closed:
            # A B-spline closes by repeating its first control point as the last
            # one, which keeps the parameterisation honest. Repeating the first
            # SAMPLE would close a different curve: the seam tangent is then the
            # interpolation's, not the B-spline's.
            raise ArgumentRejected(
                "closed=true cannot be combined with 'control_points'. A closed "
                "B-spline is made by repeating the first control point as the "
                "last one (and using knots that keep the ends clamped), so the "
                "seam is part of the definition instead of being drawn across "
                "it afterwards. Draw it that way, or drop 'control_points' and "
                "pass an explicit closed outline. Nothing was created.",
                code="CLOSED_CONTROL_SPLINE", stage="validate", modified=False)
        try:
            knot_vector = (nurbs.check_knots(knots, len(points), degree) if knots
                           else nurbs.clamped_knots(len(points), degree))
        except ArgumentRejected as error:
            raise ArgumentRejected(
                f"{error}. Nothing was created.", code=error.code,
                stage="validate", modified=False) from error
        except (ValueError, TypeError) as error:
            raise ArgumentRejected(
                f"{error}. Nothing was created.",
                code="BAD_KNOTS", stage="validate", modified=False) from error
        weight_list = None
        if weights is not None:
            try:
                weight_list = [float(value) for value in weights]
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"'weights' is not a list of numbers: {weights!r}. Nothing "
                    "was created.", code="BAD_ARGUMENT", stage="validate",
                    modified=False) from error
            if len(weight_list) != len(points):
                raise ArgumentRejected(
                    f"'weights' has {len(weight_list)} value(s) for "
                    f"{len(points)} control point(s); one per control point is "
                    "required. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            if any(value <= 0 for value in weight_list):
                raise ArgumentRejected(
                    "'weights' must all be positive - a zero or negative weight "
                    f"is not a rational curve ({weight_list}). Nothing was "
                    "created.", code="BAD_ARGUMENT", stage="validate",
                    modified=False)

        goal = DEFAULT_SAMPLING_TOLERANCE_MM if tolerance is None else float(tolerance)
        if samples is not None:
            try:
                per_span = int(samples)
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"'samples' is {samples!r}, which is not an integer count of "
                    "intervals per span. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate",
                    modified=False) from error
            if per_span < 1:
                raise ArgumentRejected(
                    "'samples' is the number of intervals PER SPAN and must be at "
                    f"least 1, got {per_span}. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            deviation = nurbs.polyline_deviation(points, degree, knot_vector,
                                                 weight_list, per_span)
            # No cap was applied: the count is the caller's, so when the
            # tolerance is missed, that count is what missed it.
            fit = {"per_span": per_span, "deviation_mm": deviation,
                   "tolerance_mm": goal, "met": deviation <= goal,
                   "capped": False}
        else:
            fit = nurbs.fit_samples(points, degree, knot_vector, weight_list,
                                    tolerance=goal, limit=MAX_SAMPLES_PER_SPAN)

        sample_points = nurbs.sample(points, degree, knot_vector, weight_list,
                                     fit["per_span"])
        text = self._draw_spline([list(point) for point in sample_points], False,
                                 echo_points=False)

        # Check points BETWEEN the samples: on them the drawn curve and the exact
        # curve coincide by construction (the spline passes through every
        # sample), so a reading taken at a sample would be 0.0000 mm whatever the
        # shape of the drawn curve.
        check_curves: list[tuple[float, float]] = []
        segments = nurbs.spans(len(points), degree) * int(fit["per_span"])
        low, high = knot_vector[degree], knot_vector[len(points)]
        stride = max(1, segments // 16)
        for index in range(0, segments, stride):
            u = low + (high - low) * (index + 0.5) / segments
            check_curves.append(nurbs.evaluate(points, degree, u, knot_vector,
                                               weight_list))
        measured = self._measure_drawn_curve(check_curves)

        spans_count = nurbs.spans(len(points), degree)
        # THE NUMBERS COME FIRST. A plan truncates a step's result at 600 chars,
        # and the 2026-11-18 acceptance report found exactly the two new error
        # numbers cut off there (R2): the readout that makes this tool worth
        # using was the part nobody could see from a plan.
        if measured["max_mm"] is None:
            drawn_head = ("and the curve CATIA drew could not be measured here, "
                          "so no bound is claimed for it")
            drawn_tail = (f" THE DRAWN CURVE could not be measured ("
                          + (measured["why"] or "no reason given")
                          + "); the number above is the sampling error only.")
        else:
            drawn_head = (f"the curve CATIA drew stays within "
                          f"{measured['max_mm']:.4f} mm of it over "
                          f"{measured['checked']} check point(s)")
            drawn_tail = (f" MEASURED ON THE CURVE THAT WAS ACTUALLY DRAWN: "
                          f"{measured['checked']} point(s) between the samples, "
                          f"worst {measured['max_mm']:.4f} mm"
                          + (f" ({measured['failed']} reading(s) failed)" if
                             measured["failed"] else "") + ".")
        head = (f" {spans_count} span(s), degree {degree}, {len(points)} control "
                f"point(s); drawn as ONE spline through {len(sample_points)} "
                f"sample point(s), which stay in the sketch as point elements. "
                f"Sampling error {fit['deviation_mm']:.4f} mm; {drawn_head}.")
        detail = (f" Knots {','.join(f'{value:g}' for value in knot_vector)}"
                  + (" (rational: weights given)" if weight_list else "") + "."
                  + ("" if fit["met"] else
                     (f" The {fit['tolerance_mm']:g} mm tolerance was NOT met: the "
                      f"automatic count stops at {MAX_SAMPLES_PER_SPAN} per span, "
                      "so pass a larger 'samples' and read the reply again."
                      if fit["capped"] else
                      f" The {fit['tolerance_mm']:g} mm tolerance was NOT met by "
                      f"the {fit['per_span']} sample(s) per span this call was "
                      "given - nothing capped it, so ask for more if it "
                      "matters.")))
        # What a finer curve would cost, in the unit the caller pays in: point
        # elements that cannot be removed. Only when it would buy anything.
        finer = nurbs.fit_samples(points, degree, knot_vector, weight_list,
                                  tolerance=goal / 4, limit=256)
        cost = ""
        if finer["per_span"] > fit["per_span"]:
            cost = (f" A {goal / 4:g} mm target would need "
                    f"{spans_count * int(finer['per_span']) + 1} sample point(s) "
                    f"(reaches {finer['deviation_mm']:.4f} mm) - pass "
                    f"tolerance={goal / 4:g} or "
                    f"samples={int(finer['per_span'])} if that is worth the tree.")
        message = text + head + detail + drawn_tail + cost
        if not structured:
            return message
        # THE SAME SENTENCE, PLUS THE NUMBERS AS NUMBERS. The 2026-11-18 report
        # asked for this twice (R2, P3): a gate cannot read "0.0335 mm" out of a
        # sentence without parsing prose, and a number it cannot read is a number
        # it will re-derive - possibly from the wrong one of the two errors.
        return operation_result(
            tool="catia_sketch_spline",
            ok=True,
            code="SPLINE_CREATED",
            message=message,
            modified=True,
            data={
                "mode": "control_points",
                "control_points": len(points),
                "degree": degree,
                "spans": spans_count,
                "knots": [round(float(value), 6) for value in knot_vector],
                "rational": bool(weight_list),
                "sample_points_written": len(sample_points),
                "sampling_error_mm": round(float(fit["deviation_mm"]), 6),
                "sampling_tolerance_mm": goal,
                "sampling_tolerance_met": bool(fit["met"]),
                # WHY it was not met, when it was not. `false` above is a fact
                # about the polyline that was written; on its own it reads as
                # "this curve cannot be drawn to 0.03 mm", which is not what a
                # capped fit measured (2026-11-18 report, P4).
                "sampling_limited_by": _limited_by(fit),
                "drawn_error_mm": (None if measured["max_mm"] is None else
                                   round(float(measured["max_mm"]), 6)),
                "drawn_error_state": ("measured" if measured["max_mm"] is not None
                                      else "unverified"),
                "drawn_error_checked_points": measured["checked"],
                "drawn_error_rejected_mm": measured.get("rejected_mm"),
                "drawn_error_reason": measured["why"] or None,
            },
        )

    def _measure_drawn_curve(self, checks: list[tuple[float, float]]) -> dict[str, Any]:
        """How far the spline this session just drew is from the exact curve.

        ``checks`` are (x, y) in SKETCH coordinates. Each one becomes a real 3D
        point in the body, is measured against the sketch spline itself (not the
        sketch: a sketch's point elements are closer to any point than the curve
        is, and would answer instead), and is deleted again. ``InWorkObject`` is
        put back where it was - inserting a hybrid shape moves it, and the next
        Part Design feature then fails at construction (0.3.120).
        """
        out: dict[str, Any] = {"checked": 0, "max_mm": None, "failed": 0,
                               "why": ""}
        spline = getattr(self, "_last_drawn_spline", None)
        placement = getattr(self, "_last_placement", None)
        part = getattr(self, "_sketch_part", None)
        if spline is None or part is None:
            out["why"] = "the spline object is not reachable from this session"
            return out
        if placement is None:
            out["why"] = ("this sketch's frame is not known (a sketch on a face, "
                          "or on a plane built outside this session)")
            return out
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            spline_ref = part.CreateReferenceFromObject(spline)
        except Exception as error:  # noqa: BLE001 - reported, not raised
            out["why"] = str(error).splitlines()[0][:120]
            return out
        try:
            body = self.conn.get_active_part_body()
        except Exception as error:  # noqa: BLE001 - reported, not raised
            out["why"] = str(error).splitlines()[0][:120]
            return out
        factory = part.HybridShapeFactory
        previous = None
        try:
            previous = part.InWorkObject
        except Exception:  # noqa: BLE001 - no InWorkObject to restore
            previous = None
        made: list[Any] = []
        readings: list[float] = []
        places: list[list[float]] = []
        try:
            part.InWorkObject = body
            for x, y in checks:
                where = point_world(placement, x, y)
                if where is None:
                    continue
                point = factory.AddNewPointCoord(float(where[0]), float(where[1]),
                                                 float(where[2]))
                body.InsertHybridShape(point)
                part.UpdateObject(point)
                made.append(point)
                places.append([float(c) for c in where])
                readings.append(float(spa.GetMeasurable(
                    part.CreateReferenceFromObject(point)).GetMinimumDistance(spline_ref)))
        except Exception as error:  # noqa: BLE001 - reported, not raised
            out["why"] = str(error).splitlines()[0][:120]
        finally:
            failed = 0
            for point in made:
                try:
                    selection = self.conn.hso
                    selection.Clear()
                    selection.Add(point)
                    selection.Delete()
                except Exception:  # noqa: BLE001 - a probe left in the tree
                    failed += 1
            try:
                selection = self.conn.hso
                selection.Clear()
            except Exception:  # noqa: BLE001
                pass
            if previous is not None:
                try:
                    part.InWorkObject = previous
                except Exception:  # noqa: BLE001 - left on the body
                    pass
            out["failed"] = failed
        if readings:
            out["checked"] = len(readings)
            span = 0.0
            if len(places) > 1:
                span = max(
                    sum((b[i] - a[i]) ** 2 for i in range(3)) ** 0.5
                    for a in places for b in places)
            # NOT `if readings:` for the value: a perfect curve measures 0.0000,
            # and a truth test would report "not measured" for the best possible
            # answer (the `float(x or -1)` family).
            worst = max(readings)
            # A DEVIATION CANNOT BE BIGGER THAN THE CURVE. The check points span
            # ``span`` mm; a reading larger than that is not a distance from a
            # curve to a point on it, it is a distance to somewhere else - the
            # 2026-11-18 report (P0) got 99 900 mm for a 100 mm radius because the
            # probe points had been mapped with an unnormalised frame. Publishing
            # that as an error bound is worse than publishing nothing: a gate
            # built on it either rejects a correct curve or accepts a wrong one.
            # So the number is replaced by the reason, and the guard is a
            # measurement (the spread of the probes), not a threshold on trust.
            if worst > span > 0:
                out["max_mm"] = None
                out["rejected_mm"] = worst
                out["why"] = (
                    f"the worst reading was {worst:.4f} mm, but the {len(readings)} "
                    f"check point(s) themselves only span {span:.4f} mm - a point "
                    "on the curve cannot be farther away than that, so the probe "
                    "points are not in this sketch's frame and the number is not a "
                    "deviation")
            else:
                out["max_mm"] = worst
        elif not out["why"]:
            out["why"] = "the sketch's frame maps none of the check points"
        return out

    def _draw_point(self, x: float, y: float, construction: bool = False) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        point = factory.CreatePoint(x, y)
        self._note_element("point", x=x, y=y)
        # CreatePoint makes a CONSTRUCTION point, and user patterns
        # (AddFeatureToLocatePositions) ignore construction geometry - so the
        # default here is real geometry, field-validated on V5R20. The caller can
        # ask for construction, which is what a locator or axis aid usually wants.
        try:
            point.Construction = bool(construction)
        except Exception:
            pass
        kind = "Construction point" if construction else "Point"
        return success_result(
            "catia_sketch_point",
            f"{kind} created at ({x}, {y}) mm",
            data={"x": x, "y": y, "construction": bool(construction)},
            modified=True,
        )
