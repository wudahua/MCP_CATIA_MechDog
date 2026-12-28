"""Revolution (shaft/groove), feature rollback/sketch recovery, and stiffener mixin."""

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
from catia_mcp.tools.measurement import read_measurable_array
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


class PartDesignRevolveStiffenerMixin:
    @staticmethod
    def _sketch_absolute_axis(sketch: Any) -> Any:
        """The sketch's absolute axis element.

        Always item 1 of GeometricElements. Never looked up by name: a Chinese
        build calls it '绝对轴' and Item("AbsoluteAxis") fails with E_FAIL there.
        """
        elements = sketch.GeometricElements
        try:
            return elements.Item(1)
        except Exception as exc:  # noqa: BLE001
            raise PreconditionRejected(
                "This sketch exposes no absolute axis, so it cannot be revolved. "
                "Re-create the sketch and try again."
            ) from exc

    def _revolution_axis_spec(self, part: Any, args: dict[str, Any]) -> str:
        """`axis` for a shaft/groove, or a line built from axis_point + axis_vector.

        2026-12-17 report, issue 2, suggestion 3: with a frame sketch the two
        sketch axes depend on the H/V the caller wrote, and which side of the
        axis the profile must sit on is trial and error (measured on B30: seven
        grooves at negative axial coordinates removed nothing; the same profiles
        at positive coordinates cut). An explicit point + direction takes the
        sketch frame out of the question: the line is built in the part (as
        circ_pattern builds its own axis) and returned as an element name, which
        `_revolve_axis_reference` already accepts.
        """
        point = args.get("axis_point")
        vector = args.get("axis_vector")
        if point is None and vector is None:
            return str(args.get("axis") or "horizontal")
        if point is None or vector is None:
            raise ArgumentRejected(
                "'axis_point' and 'axis_vector' go together - a point alone does "
                "not fix a line, and a direction alone has no place to stand. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        try:
            p = [float(v) for v in point]
            d = [float(v) for v in vector]
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "axis_point and axis_vector must be [x, y, z] / [dx, dy, dz] "
                "numbers. Nothing was created.", code="BAD_ARGUMENT",
                stage="validate") from None
        if len(p) != 3 or len(d) != 3:
            raise ArgumentRejected(
                "axis_point and axis_vector must each hold three numbers. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        length = math.sqrt(sum(c * c for c in d))
        if not length:
            raise ArgumentRejected(
                "axis_vector is (0, 0, 0), which is not a direction. Nothing was "
                "created.", code="BAD_ARGUMENT", stage="validate")
        scale = 60.0 / length
        hsf = part.HybridShapeFactory
        geoset = self._pattern_geoset(part)
        p1 = hsf.AddNewPointCoord(p[0] - d[0] * scale, p[1] - d[1] * scale,
                                  p[2] - d[2] * scale)
        p2 = hsf.AddNewPointCoord(p[0] + d[0] * scale, p[1] + d[1] * scale,
                                  p[2] + d[2] * scale)
        geoset.AppendHybridShape(p1)
        geoset.AppendHybridShape(p2)
        line = hsf.AddNewLinePtPt(part.CreateReferenceFromObject(p1),
                                  part.CreateReferenceFromObject(p2))
        name = "RevolveAxis"
        try:
            suffix = 2
            while part.FindObjectByName(name) is not None:
                name = f"RevolveAxis_{suffix}"
                suffix += 1
        except Exception:                       # noqa: BLE001 - name is a courtesy
            pass
        try:
            line.Name = name
        except Exception:                       # noqa: BLE001 - default name is fine
            pass
        geoset.AppendHybridShape(line)
        part.Update()
        # creating the geoset left InWorkObject on it (field-confirmed on B30
        # 2026-12-17: AddNewGrooveFromRef answered "method failed" until the
        # solid body was put back in work) - the factory call that follows
        # needs the body in work.
        self._prepare_body(part)
        return str(getattr(line, "Name", "") or name)

    @staticmethod
    def _plane_normal_text(axes: Any) -> str:
        """'the sketch's plane normal is (nx, ny, nz)' from (origin, H, V)."""
        try:
            h = [float(v) for v in axes[1]]
            v = [float(v) for v in axes[2]]
        except (TypeError, ValueError, IndexError):
            return ""
        n = [h[1] * v[2] - h[2] * v[1],
             h[2] * v[0] - h[0] * v[2],
             h[0] * v[1] - h[1] * v[0]]
        length = math.sqrt(sum(c * c for c in n))
        if not length:
            return ""
        n = [c / length for c in n]
        return (f"the sketch's plane normal is "
                f"({n[0]:+.4f}, {n[1]:+.4f}, {n[2]:+.4f})")

    def _profile_side_note(self, sketch: Any, axis_mode: str) -> str:
        """Which side of the revolve axis the profile's coordinates sit on.

        2026-12-17 report, issue 2, suggestion 2: the reply should publish which
        side of the axis the profile is, so the caller does not have to guess by
        sign. Only for the two sketch-axis forms (with an element axis there is
        no frame relation known here); "" when there is no record.
        """
        mode = str(axis_mode or "").strip().lower()
        if mode not in ("horizontal", "vertical"):
            return ""
        try:
            name = str(sketch.Name)
            document = str(self.conn.active_document.Name)
        except Exception:                       # noqa: BLE001 - a note, not a claim
            return ""
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{name}") or {}
        elements = record.get("elements") or []
        if not elements:
            return ""
        us: list[float] = []
        vs: list[float] = []
        for element in elements:
            kind = str(element.get("kind"))
            try:
                if kind == "line":
                    us += [float(element.get("x1", 0.0)), float(element.get("x2", 0.0))]
                    vs += [float(element.get("y1", 0.0)), float(element.get("y2", 0.0))]
                elif kind == "rectangle":
                    us += [float(element.get("x1", 0.0)), float(element.get("x2", 0.0))]
                    vs += [float(element.get("y1", 0.0)), float(element.get("y2", 0.0))]
                elif kind == "circle":
                    cx, cy = float(element.get("cx", 0.0)), float(element.get("cy", 0.0))
                    radius = float(element.get("radius", 0.0) or 0.0)
                    us += [cx - radius, cx + radius]
                    vs += [cy - radius, cy + radius]
                elif kind == "arc":
                    cx, cy = float(element.get("cx", 0.0)), float(element.get("cy", 0.0))
                    radius = float(element.get("radius", 0.0) or 0.0)
                    us += [cx - radius, cx + radius]
                    vs += [cy - radius, cy + radius]
                elif kind == "point":
                    us.append(float(element.get("x", 0.0)))
                    vs.append(float(element.get("y", 0.0)))
                elif kind == "spline":
                    for px, py in element.get("pts") or []:
                        us.append(float(px))
                        vs.append(float(py))
            except (TypeError, ValueError):
                continue
        if not us:
            return ""
        umin, umax, vmin, vmax = min(us), max(us), min(vs), max(vs)
        if mode == "horizontal":
            lo, hi, label = vmin, vmax, "v"
            axis_text = "the horizontal axis is the line v=0"
        else:
            lo, hi, label = umin, umax, "u"
            axis_text = "the vertical axis is the line u=0"
        note = (f" In the sketch's own frame the profile spans u {umin:.3f}..{umax:.3f}, "
                f"v {vmin:.3f}..{vmax:.3f}; {axis_text}.")
        if lo > 1e-9:
            note += f" The profile lies ENTIRELY ON THE POSITIVE SIDE ({label} > 0)."
        elif hi < -1e-9:
            note += f" The profile lies ENTIRELY ON THE NEGATIVE SIDE ({label} < 0)."
        else:
            note += (" The profile CROSSES the axis (coordinates span both signs) - "
                     "a revolve of a profile that crosses its axis is "
                     "self-intersecting and removes nothing.")
        return note

    def _revolve_axis_reference(self, part: Any, sketch: Any, mode: str) -> Any:
        """Resolve the revolution axis to the Reference CATIA wants.

        'horizontal' / 'vertical' are the sketch's own absolute axes. ANYTHING
        ELSE IS AN ELEMENT NAME - a gsd_line, an edge, the axis of an earlier
        feature - and that works, measured on B30 2026-11-14. The earlier text
        here said only the sketch's own axes work, quoting a construction line
        INSIDE the sketch being refused at update. That measurement was about a
        sketch child; an element in the tree is a different thing, and it was
        never tried until a report asked for a shaft about an arbitrary axis.

        The measurement, one fresh document per cell, profile = rectangle
        u 5..15 / v 0..30 on 'zx' (area 300, centroid 15 from H and 10 from V):

            sketch horizontal                  28274.33 mm3   (2*pi*15*300)
            sketch vertical                    18849.56 mm3   (2*pi*10*300)
            gsd_line along Z through origin    28274.33 mm3   (H IS Z here)
            gsd_line along X through origin    18849.56 mm3   (V IS X here)
            gsd_line along Z at x = 60         84823.00 mm3   (2*pi*45*300)

        The last one is the cell that proves the line is honoured rather than
        ignored: no sketch axis can produce 45 mm of centroid radius.
        """
        text = str(mode or "horizontal").strip()
        lowered = text.lower()
        axis = self._sketch_absolute_axis(sketch)
        if lowered == "horizontal":
            return axis.HorizontalReference
        if lowered == "vertical":
            return axis.VerticalReference
        # An element name. Resolved through the GSD resolver because that is the
        # one that reaches into geometrical sets and understands 'Face.N' /
        # 'Edge.N'; PartDesign has no equivalent and duplicating it here would be
        # a second copy of the topology rules.
        from catia_mcp.tools.gsd import GSDTools

        try:
            return GSDTools(self.conn)._ref(text)
        except Exception as error:  # noqa: BLE001 - reworded as an axis problem
            raise ArgumentRejected(
                f"axis must be 'horizontal', 'vertical', or the name of an "
                f"element to revolve about; '{text}' is not one this part can "
                f"find ({str(error).splitlines()[0][:100]}). Nothing was "
                "created.", code="BAD_AXIS", stage="validate") from error

    @staticmethod
    def _axis_label(axis_mode: str, sketch: Any, axes: Any = None) -> str:
        """What the reply calls the axis - and it must match what was used.

        Since 0.3.188 it also says which way that axis points in PART
        coordinates, read from the sketch's own axis system. "the vertical axis
        of '草图.1'" is only a fact about the sketch: on xy that is +Y, on yz +Z,
        on zx +X. The nail-clipper file of 2026-12-12 was drawn on zx and revolved
        about the vertical, so its bore came out along X while the drawing called
        for Y - the reply said "the vertical axis of '草图.1'" and the volume,
        area and centre of gravity all matched. Naming the direction is the whole
        fix; guessing it from the plane's name is not, so `axes` must be a real
        read (:meth:`_sketch_axes`) or the direction is left out.
        """
        text = str(axis_mode or "horizontal").strip()
        if text.lower() in ("horizontal", "vertical"):
            label = f"the {text.lower()} axis of '{sketch.Name}'"
            direction = PartDesignRevolveStiffenerMixin._axis_direction(text.lower(), axes)
            if direction:
                return f"{label}, {direction}"
            return label
        return f"'{text}' (an element of the tree, not a sketch axis)"

    @staticmethod
    def _axis_direction(which: str, axes: Any) -> str:
        """'in part coordinates the line through (…) along (…)', or ''."""
        try:
            origin = [float(value) for value in axes[0]]
            horizontal = [float(value) for value in axes[1]]
            vertical = [float(value) for value in axes[2]]
        except (TypeError, ValueError, IndexError, KeyError):
            return ""
        vector = vertical if which == "vertical" else horizontal
        length = math.sqrt(sum(component * component for component in vector))
        if not length:
            return ""
        vector = [component / length for component in vector]
        if len(origin) != 3 or len(vector) != 3:
            return ""
        return ("in part coordinates the line through "
                f"({origin[0]:.4f}, {origin[1]:.4f}, {origin[2]:.4f}) along "
                f"({vector[0]:+.4f}, {vector[1]:+.4f}, {vector[2]:+.4f})")



    @staticmethod
    def _revolution_angles(args: dict[str, Any]) -> tuple[float, float]:
        """``(first, second)`` sweep angles from `angle` or `angle1`/`angle2`.

        CATIA's Shaft/Groove have Angle 1 and Angle 2, and the 2026-11-19 report
        is right that a segment symmetric about the profile plane needs both.
        Measured on B30 2026-11-19: angle1=30 + angle2=30 swept 1570.7963 mm3 -
        exactly the single 60 - while the extent moved, so Angle 2 is the OTHER
        side and not a duplicate.
        """
        angle1 = args.get("angle1")
        angle2 = args.get("angle2")
        if angle1 is None:
            if angle2:
                raise ArgumentRejected(
                    f"angle2={angle2} sweeps the other side of the profile plane "
                    "and only means something with angle1. Pass angle1 as well "
                    "(the pair is CATIA's Angle 1 / Angle 2), or drop angle2 and "
                    "use 'angle' for a one-sided sweep. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            return float(args.get("angle", 360)), 0.0
        if "angle" in args:
            # NOT a blanket refusal: `angle` carries a schema default of 360, and
            # an MCP client that fills defaults in would then make angle1
            # unusable. A value that differs from that default is a real
            # conflict; 360 is what the caller would get by saying nothing.
            try:
                one_sided = float(args["angle"])
            except (TypeError, ValueError):
                one_sided = 360.0
            if one_sided != 360.0:
                raise ArgumentRejected(
                    "'angle' is the one-sided form; 'angle1'/'angle2' give both "
                    f"sides explicitly - got angle={args['angle']} with "
                    f"angle1={angle1}. Pass one form or the other. Nothing was "
                    "created.", code="BAD_ARGUMENT", stage="validate",
                    modified=False)
        try:
            first, second = float(angle1), float(angle2 or 0.0)
        except (TypeError, ValueError) as error:
            raise ArgumentRejected(
                f"angle1={angle1!r} / angle2={angle2!r} are not numbers; both are "
                "degrees. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate") from error
        for value in (first, second):
            if value < 0 or value > 360:
                raise ArgumentRejected(
                    f"angle1={first:g} / angle2={second:g}: each sweep is 0 to 360 "
                    "degrees, and each is measured from the profile plane toward "
                    "its own side. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
        if first + second <= 0:
            raise ArgumentRejected(
                "angle1 and angle2 are both 0, so the revolution would have no "
                "extent. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        return first, second

    def _build_revolution(self, part: Any, sketch: Any, angle: float, axis_mode: str,
                         from_ref: str, label: str,
                         second_angle: float = 0.0) -> Any:
        """Create a Shaft/Groove through the ...FromRef constructor.

        AddNewShaft(sketch) looks like the obvious call and always fails at
        UpdateObject: CATIA wants the profile and the axis set explicitly on a
        feature created empty, and FirstAngle is an object with a .Value, not a
        number. Verified against V5-6R2020 B30; see FORK.md.

        ``second_angle`` is Angle 2 - the sweep on the other side of the profile
        plane (2026-11-19 report, P1-2). Measured on B30 2026-11-19 on the same
        profile: 60/0 and 30/30 both gave 1570.7963 mm3, but the axial extent ran
        5.000..20.000 for the first and 8.660..17.320 for the second, which is
        what "symmetric about the profile plane" has to look like.
        """
        factory = part.ShapeFactory
        feature = getattr(factory, from_ref)(part.CreateReferenceFromName(""))
        feature.FirstAngle.Value = angle
        if second_angle:
            feature.SecondAngle.Value = second_angle
        feature.SetProfileElement(part.CreateReferenceFromObject(sketch))
        feature.RevoluteAxis = self._revolve_axis_reference(part, sketch, axis_mode)
        self._safe_update(part, feature)
        self.conn.refresh_display()
        return feature

    def _shaft(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        self._prepare_body(part)
        sketch = self._get_last_sketch(args.get("sketch_name"))
        angle, second = self._revolution_angles(args)
        axis_mode = str(args["axis_ref"]).strip() if args.get("axis_ref") else self._revolution_axis_spec(part, args)

        before = self._body_volume_mm3(part, self.conn.get_active_part_body())
        shaft = self._build_revolution(part, sketch, angle, axis_mode, "AddNewShaftFromRef", "Shaft",
                                       second_angle=second)
        after = self._body_volume_mm3(part, self.conn.get_active_part_body())

        detail = ""
        if before is not None and after is not None:
            detail = f" Volume {before:.1f} -> {after:.1f} mm3 (added {after - before:.1f})."
        swept = (f"{angle}deg on one side of the profile plane"
                 if not second else
                 f"{angle}deg + {second}deg the other side "
                 f"(total {angle + second}deg, centred on the profile plane)")
        msg = (
            f"Shaft created: {swept} about "
            f"{self._axis_label(axis_mode, sketch, self._sketch_axes(sketch))}."
            f"{detail} Feature: '{shaft.Name}'"
        )
        return success_result(
            "catia_shaft",
            msg,
            data={
                "feature_name": str(shaft.Name),
                "angle": angle,
                "second_angle": second,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "added_mm3": (after - before) if (before is not None and after is not None) else None,
                "delta_volume_mm3": (after - before) if (before is not None and after is not None) else None,
            },
            modified=True,
        )

    def _groove(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sketch = self._get_last_sketch(args.get("sketch_name"))
        angle, second = self._revolution_angles(args)
        axis_mode = str(args["axis_ref"]).strip() if args.get("axis_ref") else self._revolution_axis_spec(part, args)
        axes = self._sketch_axes(sketch)
        axis_text = self._axis_label(axis_mode, sketch, axes)
        normal_text = self._plane_normal_text(axes)
        side_note = self._profile_side_note(sketch, axis_mode)

        before = self._body_volume_mm3(part, body)
        groove = self._build_revolution(part, sketch, angle, axis_mode,
                                        "AddNewGrooveFromRef", "Groove",
                                        second_angle=second)
        after = self._body_volume_mm3(part, body)

        if before is not None and after is not None and abs(before - after) < 1e-6:
            # A GROOVE THAT REMOVED NOTHING IS A FAILURE, NOT A WARNING
            # (2026-12-17 report, issue 2). Seven grooves on a frame sketch
            # answered ok:true with the node in the tree while every one removed
            # 0 mm3, and only a WARNING deep in the sentence said so. Take the
            # node out and say what the caller needs to fix it: which axis (with
            # its direction), the sketch's plane normal, and which side of the
            # axis the profile's own coordinates sit on.
            gone = self._remove_feature(part, groove, body)
            raise FeatureRejected(
                f"Groove removed nothing: the volume stayed {before:.1f} mm3. "
                f"It was built about {axis_text}."
                + (f" {normal_text}." if normal_text else "")
                + side_note
                + " A revolve that removes nothing usually means the profile is "
                "on the axis, crosses it, or lies on the other side of the axis "
                "than the caller meant (2026-12-17 report: seven grooves at "
                "negative axial coordinates removed nothing; the same profile at "
                "positive coordinates cut). The feature was "
                + ("taken back out of the tree" if gone else
                   "left in the tree (it could NOT be deleted - close the document "
                   "without saving)") + ".",
                rolled_back=gone,
                code="GROOVE_NO_MATERIAL",
                next_actions=[
                    "Put the profile's coordinates on the other side of the axis "
                    "and retry - that is what the report's working cells did",
                    "Or fix the axis explicitly: axis_point=[x,y,z] plus "
                    "axis_vector=[dx,dy,dz] builds the line and revolves about it",
                    "Or pass the name of a catia_gsd_line as 'axis' - the sketch "
                    "frame is then out of the question",
                ],
                data={"volume_before_mm3": round(before, 1),
                      "volume_after_mm3": round(after, 1),
                      "axis": axis_text,
                      "rolled_back": bool(gone)},
            ) from None
        detail = ""
        if before is not None and after is not None:
            removed = before - after
            detail = f" Removed {removed:.1f} mm3 ({before:.1f} -> {after:.1f})."
        swept = (f"{angle}deg on one side of the profile plane"
                 if not second else
                 f"{angle}deg + {second}deg the other side "
                 f"(total {angle + second}deg, centred on the profile plane)")
        msg = (
            f"Groove created: {swept} about {axis_text}."
            f"{(' ' + normal_text + '.') if normal_text else ''}"
            f"{side_note}{detail} Feature: '{groove.Name}'"
        )
        return success_result(
            "catia_groove",
            msg,
            data={
                "feature_name": str(groove.Name),
                "angle": angle,
                "second_angle": second,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "removed_mm3": (before - after) if (before is not None and after is not None) else None,
                "delta_volume_mm3": (after - before) if (before is not None and after is not None) else None,
            },
            modified=True,
        )

    def _remove_feature(self, part: Any, feature: Any,
                        body: Any = None) -> bool:
        """Remove a feature from the tree; True if the call went through.

        A silent failure here is how a document ends up "dirty": the caller is
        told the feature was rolled back while the dead node stays in the tree
        and poisons every later update. Return the outcome so the message can
        stay honest.

        ``body`` is the body the feature was built in. Deleting a feature leaves
        ``InWorkObject`` on whatever CATIA happens to pick - on B32 the sketch's
        datum plane - and the tool then hands the caller a part whose in-work
        object is a geometrical set, which is the state its own error text warns
        about ("a Part Design factory called while in_work_object is a
        geometrical set fails exactly this way"). The pad path learned this on
        2026-10-26; the pocket path still left ``Datum_xy_45`` behind (reported
        2026-10-28, §7.2). Restoring here covers every rollback instead of one.
        """
        try:
            selection = self.conn.hso
            selection.Clear()
            selection.Add(feature)
            selection.Delete()
            return True
        except Exception:  # noqa: BLE001 - nothing better to do than carry on
            return False
        finally:
            try:
                self.conn.hso.Clear()
            except Exception:  # noqa: BLE001
                pass
            # The sentence above was true of the intent and not of the code:
            # the restore was missing, so every rollback left whatever CATIA
            # picked in work. Done here, where every rollback passes through.
            if body is not None:
                try:
                    current = str(part.InWorkObject.Name)
                except Exception:  # noqa: BLE001 - unreadable: assign anyway
                    current = None
                if current != str(getattr(body, "Name", body)):
                    try:
                        part.InWorkObject = body
                    except Exception:  # noqa: BLE001
                        pass
            if body is not None:
                try:
                    part.InWorkObject = body
                except Exception:  # noqa: BLE001 - the message is the payload
                    pass

    def _sketch_present(self, part: Any, sketch: Any) -> bool | None:
        """Whether a sketch is still in the tree - ``None`` when it cannot be told.

        A rollback that says "the feature was removed" has to be able to say what
        else went with it. Reported 2026-10-26: a failed pad removed the caller's
        input sketch, and the only evidence was the NEXT call answering "No sketch
        named '草图.5'. Available: 草图.1, 草图.4." - which reads like a typo in the
        caller's own naming.

        The check itself was broken until 0.3.30: it went through
        ``body.Parent.Bodies``, a Body has no ``Parent`` in the V5 automation
        model, the fallback then called ``.Count`` on a Python list, and the outer
        ``except`` returned True - "cannot tell, do not accuse". So it answered
        "still in the tree" for sketches CATIA had already deleted (measured on
        B30: 3 of 5 failed pads said exactly that while ``Body.Sketches`` read
        right after the message no longer held the sketch, and an explicit
        ``Part.Update()`` did not change it). Read ``Part.Bodies`` and answer
        honestly - including "I could not check".
        """
        try:
            name = str(sketch.Name)
        except Exception:  # noqa: BLE001 - a dead handle proves nothing
            name = None
        try:
            bodies = part.Bodies
        except Exception:  # noqa: BLE001
            return None
        try:
            for index in range(1, bodies.Count + 1):
                container = bodies.Item(index)
                try:
                    sketches = container.Sketches
                except Exception:  # noqa: BLE001 - a body without sketches
                    continue
                for position in range(1, sketches.Count + 1):
                    if name is not None and str(sketches.Item(position).Name) == name:
                        return True
        except Exception:  # noqa: BLE001 - cannot tell, so do not accuse
            return None
        return False

    def _sketch_alias(self, sketch_name: str) -> str | None:
        """The sketch re-created in place of ``sketch_name``, if there is one."""
        resolve = getattr(self.conn, "sketch_alias", None)
        if resolve is not None:
            return resolve(sketch_name)
        aliases = getattr(self.conn, "sketch_aliases", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            document = "?"
        return aliases.get(f"{document}::{sketch_name}")

    def _sketch_names_with_aliases(self, body: Any) -> str:
        """``Available:`` text that names every usable sketch, aliases included.

        A rebuilt sketch answers to its old name, so a list of live names alone
        tells the caller the opposite of the truth (reported 2026-10-27).
        """
        names: list[str] = []
        try:
            sketches = body.Sketches
            for i in range(1, sketches.Count + 1):
                live = str(sketches.Item(i).Name)
                finder = getattr(self.conn, "sketch_aliases_of", None)
                olds = finder(live) if finder is not None else []
                names.append(f"{live} (alias: {', '.join(olds)})" if olds else live)
        except Exception:  # noqa: BLE001 - a listing must not mask the error
            return ""
        return ", ".join(names)

    def _recover_lost_sketch(self, part: Any, body: Any,
                             sketch_name: str | None,
                             survived: bool | None,
                             requested: str | None = None) -> tuple[str, bool]:
        """The sentence about the input sketch after a rollback - and the repair.

        0.3.30 learned to READ whether the sketch survived, which ended the false
        "still in the tree". The 2026-10-27 acceptance run then showed the other
        half: the same call, on the same geometry, sometimes kept the sketch and
        sometimes lost it, so ``NO_MATERIAL`` had two different recoveries and a
        retry with the same name answered ``SKETCH_NOT_FOUND`` - a second error
        code from the same failure. Redrawing it from the record makes the state
        AFTER the error constant: the sketch is there, either because CATIA kept
        it or because this server put it back.

        Returns ``(sentence, a retry_can_work)``. The flag exists because the
        envelope's next_actions used to say "retry once with direction='normal'"
        after a rebuild had FAILED - telling the caller to retry against a sketch
        that no longer existed (reported 2026-11-08, M3).
        """
        if survived is not False or not sketch_name:
            return self._sketch_after_rollback(sketch_name, survived), True
        from catia_mcp.tools.sketcher import SketcherTools  # noqa: PLC0415 - cycle

        new_name, problem = SketcherTools(self.conn).rebuild_lost_sketch(
            part, body, sketch_name)
        # The caller never used the tree's name for this sketch: it asked for
        # 草图.2, an alias, and the sketch it has been working on is 草图.3. A
        # reply that only says 草图.3 -> 草图.4 leaves that caller unable to match
        # its own name to anything (reported 2026-10-28, §P4). Reserve the first
        # sentence for the name the caller used.
        asked = (str(requested).strip() if requested else "")
        if asked and asked != sketch_name:
            lead = (f" ('{asked}' resolves to '{sketch_name}', which CATIA just "
                    "removed.)")
        else:
            lead = ""
        if new_name:
            return (lead + (
                f" CATIA removed the sketch '{sketch_name}' with the rollback - a "
                "sketch is consumed by the feature built on it, and whether it goes "
                "with the node depends on the document's history, not on anything "
                f"this tool controls. It has been re-created from its recorded "
                f"definition as '{new_name}' (same plane, same drawing calls), and "
                f"'{sketch_name}' now resolves to it, so retrying the same call "
                "works and nothing else in the part changed."
                # The rebuilt sketch IS the answer to "what did I lose", and the
                # 0.3.31 rebuild path dropped the sentence that says what it holds
                # - so a rebuilt sketch, an alias no read tool resolved, and a
                # listing that only printed live names left the caller with no
                # way to see the profile (reported 2026-10-27).
                + self._sketch_rebuild_hint(
                    sketch_name, tail="the rebuilt sketch holds the same elements.")),
                True)
        # The rebuild failed. Do NOT go through _sketch_after_rollback here: its
        # closing advice is "catia_create_sketch + the same drawing calls rebuilds
        # it", and this reply is about to say the opposite - one message that
        # claimed both was the reported M3.
        return (lead
                + f" CATIA removed the sketch '{sketch_name}' with the rollback, and "
                "it could NOT be re-created: " + problem + "."
                + self._sketch_rebuild_hint(
                    sketch_name,
                    tail="that record is not enough to redraw it, so the sketch has "
                         "to be drawn again by hand before this feature can be "
                         "retried."),
                False)

    def _sketch_after_rollback(self, sketch_name: str | None,
                               survived: bool | None) -> str:
        """One sentence about the input sketch, read AFTER the rollback.

        Three states, because there are three: still in the tree, taken by CATIA
        together with the feature that consumed it, or unreadable. The third used
        to be reported as "still in the tree" - see ``_sketch_present`` - and that
        sentence sent the caller to "change the offset", on a sketch that no
        longer existed (reported 2026-10-27).
        """
        label = sketch_name or "the sketch"
        if survived is True:
            return (f" Your sketch '{label}' is still in the tree - only the "
                    "feature node was removed.")
        if survived is None:
            return (f" Whether '{label}' survived the rollback could not be read back "
                    "- check the tree before retrying."
                    + self._sketch_rebuild_hint(sketch_name))
        return (f" CATIA removed the sketch '{label}' with the rollback: a sketch is "
                "consumed by the feature built on it, so it went with the node."
                + self._sketch_rebuild_hint(sketch_name))

    def _sketch_rebuild_hint(self, sketch_name: str | None,
                             tail: str | None = None) -> str:
        """What the lost sketch held, from this session's own drawing record.

        A rollback that takes the sketch has to leave the caller something to act
        on: "recreate it" with no coordinates is the same dead end as the false
        "still in the tree". The sketcher already records every element it draws
        (GSD uses it to place outlines in 3D), keyed by document and name, so the
        profile can be echoed verbatim - and that record outlives the sketch
        precisely because it is not read back from CATIA.

        ``tail`` replaces the closing advice: when the sketch has ALREADY been
        rebuilt, "catia_create_sketch + the same drawing calls rebuilds it" tells
        the caller to redo work this server just did.
        """
        if not sketch_name:
            return ""
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            document = "?"
        record = outlines.get(f"{document}::{sketch_name}") or {}
        elements = record.get("elements") or []
        placement = record.get("placement") or {}
        parts: list[str] = []
        for element in elements[:4]:
            kind = str(element.get("kind"))
            if kind == "rectangle":
                parts.append("rectangle (%g, %g) .. (%g, %g)"
                             % (element.get("x1", 0.0), element.get("y1", 0.0),
                                element.get("x2", 0.0), element.get("y2", 0.0)))
            elif kind == "circle":
                parts.append("circle centre (%g, %g) r %g"
                             % (element.get("cx", 0.0), element.get("cy", 0.0),
                                element.get("radius", 0.0)))
            elif kind == "line":
                parts.append("line (%g, %g) -> (%g, %g)"
                             % (element.get("x1", 0.0), element.get("y1", 0.0),
                                element.get("x2", 0.0), element.get("y2", 0.0)))
            elif kind == "arc":
                parts.append("arc centre (%g, %g) r %g"
                             % (element.get("cx", 0.0), element.get("cy", 0.0),
                                element.get("radius", 0.0)))
            else:
                parts.append(kind)
        if len(elements) > 4:
            parts.append(f"… {len(elements) - 4} more element(s)")
        where = ""
        if placement.get("base"):
            if str(placement.get("base")).lower() == "frame":
                # A sketch on a rotated datum plane records vectors, not an
                # offset - and says where they came from (0.3.87).
                derived = placement.get("derived")
                where = (" on the plane it was drawn on (%s)" % derived
                         if derived else " on the plane it was drawn on")
            else:
                where = " on plane '%s'" % placement["base"]
                if placement.get("distance") is not None:
                    where += " at offset %g" % placement["distance"]
        if not parts and not where:
            return ""
        drawn = "; ".join(parts) if parts else "no element recorded"
        closing = tail or ("catia_create_sketch + the same drawing calls + "
                           "catia_close_sketch rebuilds it.")
        return f" It held: {drawn}{where} - {closing}"

    @staticmethod
    def _try_update(part: Any, feature: Any) -> Exception | None:
        """Call UpdateObject, returning the exception instead of raising it."""
        try:
            part.UpdateObject(feature)
            return None
        except Exception as exc:  # noqa: BLE001 - the caller measures instead
            return exc

    def _settle(self, part: Any, body: Any, before: float | None,
                expect: str = "subtract") -> tuple[float | None, bool | None]:
        """Measure what a feature actually did: ``(after_volume, took_effect)``.

        CATIA reports failures two ways that both lie: an update that raises
        after the geometry was already computed, and an update that "succeeds"
        while removing nothing. The volume delta is the only honest witness, so
        every additive/subtractive feature goes through here instead of
        trusting the COM result.
        """
        after = self._body_volume_mm3(part, body)
        if before is None or after is None:
            return after, None
        delta = after - before
        if expect == "add":
            return after, delta > 1e-6
        return after, delta < -1e-6

    def _safe_update(self, part: Any, feature: Any,
                     body: Any = None) -> None:
        """Update a feature; if CATIA rejects it, take the dead node back out.

        A failed Part Design feature left in the tree is not inert: **every**
        later Update of the part then fails at it, so one rejected fillet turns
        a 22-feature part into one that cannot be rebuilt at all. Reproduced on
        B30 2026-10-24: fillet R40 on a 40x20x10 block -> shape_count 1 -> 2,
        `update_part` fails, and the next pad fails too, until the dead
        `倒圆角.1` is deleted. The batch paths have rolled back since 0.3.7; the
        single-feature paths (fillet / chamfer / mirror / shell / thickness /
        boolean) called `UpdateObject` raw and did not.

        ``body`` is optional because it used to be *missing*: the rollback line
        read a free variable of that name, so the first rejected single feature
        raised ``NameError: name 'body' is not defined`` instead of the two
        sentences below - no rollback, and no word about the dead node. Reported
        2026-10-30 as "a rejected fillet reports a Python error".
        """
        try:
            part.UpdateObject(feature)
            return
        except Exception as error:  # noqa: BLE001 - reported with the rollback state
            name = str(getattr(feature, "Name", "the new feature"))
            if body is None:
                try:
                    body = self.conn.get_active_part_body()
                except Exception:  # noqa: BLE001 - the rollback below still counts
                    body = None
            gone = self._remove_feature(part, feature, body)
            if gone:
                raise FeatureRejected(
                    f"CATIA rejected the feature and it was removed from the tree "
                    f"again (rolled_back: true), so the rest of the part still "
                    f"updates. Feature was '{name}'. Original error: {error}",
                    rolled_back=True,
                ) from error
            raise FeatureRejected(
                f"CATIA rejected the feature '{name}' and it could NOT be removed "
                "from the tree (rolled_back: false). Every later Update of this "
                "part will now fail at that feature, so delete it before doing "
                f"anything else: catia_delete_feature(feature_name='{name}'). "
                f"Original error: {error}",
                rolled_back=False,
            ) from error



    def _body_vol_and_cog_mm(self, part: Any, body: Any) -> tuple[float | None, list[float] | None]:
        """Measure solid body volume (mm3) and center of gravity (mm) via SPAWorkbench."""
        try:
            doc = part.Parent
            try:
                spa = doc.GetWorkbench("SPAWorkbench")
            except AttributeError:
                spa = self.conn.app.GetWorkbench("SPAWorkbench")
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
            vol_mm3 = float(measurable.Volume) * 1e9
            cog_raw = read_measurable_array(self.conn.app, measurable, "GetCOG", 3)
            cog_mm = [float(cog_raw[0]), float(cog_raw[1]), float(cog_raw[2])]
            return vol_mm3, cog_mm
        except Exception:  # noqa: BLE001
            return self._body_volume_mm3(part, body), None

    @staticmethod
    def _added_cog_mm(
        v0: float | None,
        c0: list[float] | None,
        v1: float | None,
        c1: list[float] | None,
    ) -> list[float] | None:
        if v0 is None or v1 is None or c0 is None or c1 is None:
            return None
        dv = v1 - v0
        if abs(dv) <= 1e-6:
            return None
        return [(v1 * c1[i] - v0 * c0[i]) / dv for i in range(3)]

    def _stiffener(self, args: dict[str, Any]) -> str:
        """Create a Part Design stiffener (rib) from an open profile sketch."""
        try:
            thickness = float(args["thickness"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ArgumentRejected(
                "catia_stiffener requires a positive numeric 'thickness' (mm).",
                code="BAD_ARGUMENT",
                stage="validate",
            ) from exc
        if not (math.isfinite(thickness) and thickness > 0.0):
            raise ArgumentRejected(
                f"'thickness' must be > 0 mm; got {thickness!r}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        mode = str(args.get("mode") or "from_side").strip().lower()
        if mode not in ("from_side", "from_top"):
            raise ArgumentRejected(
                f"'mode' must be 'from_side' or 'from_top'; got {mode!r}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        symmetric = True if args.get("symmetric") is None else bool(args["symmetric"])
        reverse_dir = bool(args.get("reverse_direction", False))
        reverse_thk = bool(args.get("reverse_thickness", False))
        mat_dir = args.get("material_direction")
        thk_dir = args.get("thickness_direction")
        mid_mm = args.get("sketch_midpoint_mm")

        def _valid_vec3(v: Any) -> list[float] | None:
            if (
                isinstance(v, (list, tuple))
                and len(v) == 3
                and all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in v)
            ):
                return [float(c) for c in v]
            return None

        mat_vec = _valid_vec3(mat_dir)
        thk_vec = _valid_vec3(thk_dir)
        mid_vec = _valid_vec3(mid_mm)

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sketch = self._get_last_sketch(args.get("sketch_name"))
        before, cog_before = self._body_vol_and_cog_mm(part, body)
        stf = part.ShapeFactory.AddNewStiffener(sketch)
        depth_flipped = False
        thk_flipped = False
        try:
            stf.Thickness.Value = thickness
            stf.IsSymmetric = symmetric
            stf.IsFromTop = (mode == "from_top")
            if reverse_dir:
                stf.ReverseDepth()
                depth_flipped = True
            if not symmetric and reverse_thk:
                stf.ReverseThickness()
                thk_flipped = True
            if args.get("name"):
                try:
                    stf.Name = str(args["name"])
                except Exception:  # noqa: BLE001
                    pass
            upd_err = self._try_update(part, stf)
            if upd_err is not None and mat_vec is not None and not depth_flipped:
                stf.ReverseDepth()
                depth_flipped = True
                self._safe_update(part, stf)
            elif upd_err is not None:
                self._safe_update(part, stf)
        except Exception:
            self._remove_feature(part, stf, body)
            raise

        self.conn.refresh_display()
        after, cog_after = self._body_vol_and_cog_mm(part, body)
        if (before is not None and after is not None and abs(after - before) < 1e-6) and mat_vec is not None and not depth_flipped:
            try:
                stf.ReverseDepth()
                depth_flipped = True
                self._safe_update(part, stf)
                self.conn.refresh_display()
                after, cog_after = self._body_vol_and_cog_mm(part, body)
            except Exception:  # noqa: BLE001
                pass

        if before is not None and after is not None and abs(after - before) < 1e-6:
            self._remove_feature(part, stf, body)
            raise FeatureRejected(
                f"Stiffener removed/added no material (volume stayed {before:.2f} mm3). "
                "Check sketch plane, thickness, mode, or reverse_direction.",
                rolled_back=True,
            )

        # Closed-loop material_direction verification/flip against added COG.
        added_cog = self._added_cog_mm(before, cog_before, after, cog_after)
        if mat_vec is not None and mid_vec is not None and added_cog is not None:
            proj = sum((added_cog[i] - mid_vec[i]) * mat_vec[i] for i in range(3))
            if proj < -1e-4:
                try:
                    stf.ReverseDepth()
                    depth_flipped = not depth_flipped
                    self._safe_update(part, stf)
                    self.conn.refresh_display()
                    after, cog_after = self._body_vol_and_cog_mm(part, body)
                    added_cog = self._added_cog_mm(before, cog_before, after, cog_after)
                except Exception as exc:  # noqa: BLE001
                    self._remove_feature(part, stf, body)
                    raise FeatureRejected(
                        f"Stiffener added material opposite to material_direction and ReverseDepth failed: {exc}",
                        rolled_back=True,
                    ) from exc

        # Closed-loop thickness_direction verification/flip for single-sided ribs.
        if not symmetric and thk_vec is not None and mid_vec is not None and added_cog is not None:
            proj_t = sum((added_cog[i] - mid_vec[i]) * thk_vec[i] for i in range(3))
            if proj_t < -1e-4:
                try:
                    stf.ReverseThickness()
                    thk_flipped = not thk_flipped
                    self._safe_update(part, stf)
                    self.conn.refresh_display()
                    after, cog_after = self._body_vol_and_cog_mm(part, body)
                    added_cog = self._added_cog_mm(before, cog_before, after, cog_after)
                except Exception as exc:  # noqa: BLE001
                    self._remove_feature(part, stf, body)
                    raise FeatureRejected(
                        f"Stiffener thickness landed opposite to thickness_direction and ReverseThickness failed: {exc}",
                        rolled_back=True,
                    ) from exc
                if added_cog is not None:
                    proj_t2 = sum((added_cog[i] - mid_vec[i]) * thk_vec[i] for i in range(3))
                    if proj_t2 < 0.05:
                        self._remove_feature(part, stf, body)
                        raise FeatureRejected(
                            f"Stiffener ReverseThickness did not shift material onto thickness_direction "
                            f"(proj_before={proj_t:.4f} mm, proj_after={proj_t2:.4f} mm).",
                            rolled_back=True,
                        )
            elif abs(proj_t) < 0.05:
                try:
                    stf.ReverseThickness()
                    thk_flipped = not thk_flipped
                    self._safe_update(part, stf)
                    self.conn.refresh_display()
                    after2, cog_after2 = self._body_vol_and_cog_mm(part, body)
                    added_cog2 = self._added_cog_mm(before, cog_before, after2, cog_after2)
                    proj_t2 = (
                        sum((added_cog2[i] - mid_vec[i]) * thk_vec[i] for i in range(3))
                        if added_cog2 is not None
                        else 0.0
                    )
                    if proj_t2 >= 0.05:
                        after, cog_after, added_cog = after2, cog_after2, added_cog2
                    else:
                        self._remove_feature(part, stf, body)
                        raise FeatureRejected(
                            f"Single-sided stiffener showed no lateral thickness offset along "
                            f"thickness_direction (proj_before={proj_t:.4f} mm, proj_after={proj_t2:.4f} mm).",
                            rolled_back=True,
                        )
                except FeatureRejected:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._remove_feature(part, stf, body)
                    raise FeatureRejected(
                        f"Single-sided stiffener ReverseThickness probe failed: {exc}",
                        rolled_back=True,
                    ) from exc

        delta = (after - before) if (before is not None and after is not None) else None
        return success_result(
            "catia_stiffener",
            f"Stiffener created: thickness={thickness} mm, mode={mode}. Feature: '{stf.Name}'",
            data={
                "feature_name": str(stf.Name),
                "thickness_mm": thickness,
                "mode": mode,
                "symmetric": symmetric,
                "depth_flipped": depth_flipped,
                "thickness_flipped": thk_flipped,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "delta_volume_mm3": delta,
                "added_cog_mm": added_cog,
            },
            modified=True,
        )


def _pkg_pd_pkg():
    import catia_mcp.tools.part_design as _mod
    return _mod
