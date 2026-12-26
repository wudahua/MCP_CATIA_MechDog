"""Drawn-element tracking, profile validation, and sketch-close methods."""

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


class SketcherLifecycleMixin:
    """Drawn-element tracking, profile validation, and sketch-close methods."""

    _END_TOL = 1e-4

    _NEAR_TOL = 0.05

    def _note_ends(self, *points: tuple[float, float]) -> None:
        self._profile_ends.extend((float(x), float(y)) for x, y in points)

    def _note_element(self, kind: str, **params: Any) -> None:
        """Remember what was drawn, for the profile echo at close time.

        Each entry also carries ``_span``: the indices of the LIVE elements that
        this one draw created. Without it the record cannot follow a delete - and
        it did not (found 2026-11-09 re-probing a report): two lines, delete the
        second, and the record still held both, so ``catia_sketch_copy`` replayed
        a line the sketch no longer had and the copy's outline came out exactly
        twice the source's. That is the shape of the "2 spline(s)" report.
        """
        params.pop("_span", None)          # a replayed entry carries the source's
        try:
            name = str(self._active_sketch.Name)
        except Exception:  # noqa: BLE001 - the record is still useful
            name = "?"
        key = self._sketch_key(name)
        entry = {"kind": kind, **params}
        span = self._live_span()
        if span is not None:
            entry["_span"] = span
        self._drawn.setdefault(key, []).append(entry)
        # Same record on the connection, where catia_gsd_spline can reach it:
        # GSD needs the outline's coordinates to build a 3D spline through a
        # polygon's corners, and the sketch itself cannot hand them back (a
        # Point2D exposes no readable X/Y through automation on this build).
        record = self._outline_record(key)
        if record is not None:
            record["elements"].append(dict(entry))

    def _live_span(self) -> list[int] | None:
        """The live element indices one draw just added, or None if unknown."""
        try:
            count = int(self._active_sketch.GeometricElements.Count)
        except Exception:  # noqa: BLE001 - no sketch in hand
            return None
        previous = getattr(self, "_last_geom_count", None)
        self._last_geom_count = count
        if previous is None or count <= previous:
            return None
        return [previous + 1, count]

    def _forget_deleted_element(self, sketch_name: str, index: int) -> str:
        """Keep the drawing record in step with ``catia_sketch_delete_element``.

        Two answers, both honest: an entry that produced exactly one live element
        is dropped (the common case - a line, a circle, a spline) and the rest of
        the record still describes the sketch; anything else (a rectangle is ONE
        entry over four elements) cannot be redrawn faithfully, so the record is
        dropped whole rather than left lying about a sketch it no longer matches.
        """
        key = self._sketch_key(sketch_name)
        drawn = self._drawn.get(key) or []
        if not drawn:
            return ""
        spans = [entry.get("_span") for entry in drawn]
        if all(isinstance(span, list) and len(span) == 2 for span in spans):
            hits = [position for position, span in enumerate(spans)
                    if int(span[0]) <= index <= int(span[1])]
            if len(hits) == 1 and int(spans[hits[0]][1]) == int(spans[hits[0]][0]):
                dropped = drawn.pop(hits[0])
                spans.pop(hits[0])
                for span in spans:
                    if int(span[0]) > index:
                        span[0] = int(span[0]) - 1
                        span[1] = int(span[1]) - 1
                record = self._outline_record(key)
                if record is not None:
                    record["elements"] = [entry for entry
                                          in record.get("elements") or []
                                          if entry.get("_span") != dropped.get("_span")]
                return (f" The drawing record dropped that {dropped.get('kind')} "
                        "too, so a copy of this sketch now reproduces what is left.")
        self._drawn[key] = []
        record = self._outline_record(key)
        if record is not None:
            record["elements"] = []
        return (" The session's drawing record for this sketch no longer matched it "
                f"after removing element {index} (that shape is made of several "
                "elements, and CATIA cannot read the remaining coordinates back), "
                "so the record was dropped: catia_sketch_copy will refuse this "
                "sketch until it is drawn again, and the profile echo will be "
                "empty. The sketch itself is intact.")

    def _rekey_records(self, before: str, after: str) -> None:
        """Carry what was recorded under a sketch's old name to its new one.

        A rename splits one sketch's record in two, because every store here is
        keyed by name: the copy records its placement under the auto name
        ('草图.2'), is renamed a moment later, and then records its elements under
        the chosen name - so the GSD side was told about a sketch whose frame was
        under a different key and refused it ("has no recorded frame here").
        One fact, two records, same shape as the 0.3.82 duplicate-recorder bug.
        """
        if not before or not after or before == after:
            return
        stores = [self._drawn, getattr(self.conn, "sketch_outlines", None)]
        for store in stores:
            if not isinstance(store, dict):
                continue
            old_key, new_key = self._sketch_key(before), self._sketch_key(after)
            if old_key not in store:
                continue
            moved = store.pop(old_key)
            if new_key not in store:
                store[new_key] = moved
                continue
            target = store[new_key]
            if isinstance(target, dict) and isinstance(moved, dict):
                if not target.get("placement") and moved.get("placement"):
                    target["placement"] = moved["placement"]
                if moved.get("elements") and not target.get("elements"):
                    target["elements"] = moved["elements"]
            elif isinstance(target, list) and isinstance(moved, list):
                target.extend(moved)

    def _outline_record(self, key: str) -> dict[str, Any] | None:
        """The shared outline record for one sketch (None with no connection)."""
        outlines = getattr(self.conn, "sketch_outlines", None)
        if outlines is None:
            return None
        record = outlines.setdefault(key, {"placement": None, "elements": []})
        # WHICH FILE THIS RECORD WAS MADE IN (2026-12-04 report, P3-1). The key
        # is document Name + sketch name, and two open documents can share both -
        # the reporter's `build\P03.CATPart` and `build\v174\P03.CATPart` were
        # drawn in the same session, so the record described whichever was drawn
        # last and the reply could not say which. The path cannot fix the lookup
        # (that would move every key in the server), but it lets the reply say
        # which file the coordinates came from.
        if isinstance(record, dict) and "document_path" not in record:
            try:
                record["document_path"] = str(self.conn.active_document.FullName)
            except Exception:  # noqa: BLE001 - unsaved or no session
                pass
        return record

    def _sketch_key(self, name: str) -> str:
        """Document-scoped key for a sketch name.

        Every part names its first sketch '草图.1', so a bare name is not an
        identity: with one key per name, the profile echo of a fresh part listed
        the rectangle drawn in the PREVIOUS part, and the outline record handed
        GSD another document's corners (reported 2026-10-25, reproduced on B30 -
        a new part holding one circle echoed "1 circle(s), 1 rectangle(s)").
        Scoping by the document name fixes both, and a reopened file simply has
        no record instead of somebody else's.
        """
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - record it anyway, under a catch-all
            document = "?"
        return f"{document}::{name}"

    @classmethod
    def _placement_of(cls, plane: Any, offset: float | None) -> dict[str, Any] | None:
        """Where a new sketch sits, in terms GSD can turn into global XYZ.

        Only the datum-plane forms are answered, because only those have a frame
        this server knows: xy is (u, v, offset), yz is (offset, u, v) and zx is
        (v, offset, u) - measured on B30 2026-10-25 by padding a 20 x 6 rectangle
        on each plane and reading the box back. A sketch on a face, or on an
        element that is not a datum plane, gets None and the GSD side refuses
        rather than guessing a frame.
        """
        if isinstance(plane, str) and plane.lower() in cls._AXES:
            return {"base": plane.lower(), "distance": float(offset or 0.0)}
        if isinstance(plane, dict) and str(plane.get("type", "")).lower() == "frame":
            try:
                return {"base": "frame",
                        "origin": [float(v) for v in plane["origin"]],
                        "u": [float(v) for v in plane["u"]],
                        "v": [float(v) for v in plane["v"]]}
            except Exception:  # noqa: BLE001 - unreadable frame, no record
                return None
        if isinstance(plane, dict) and str(plane.get("type", "")).lower() == "offset":
            base = str(plane.get("base", "xy")).lower()
            if base in ("xy", "yz", "zx"):
                distance = plane.get("distance", plane.get("offset", 0))
                try:
                    return {"base": base, "distance": float(distance)}
                except (TypeError, ValueError):
                    return None
        return None

    def _angled_placement(self, plane: Any) -> dict[str, Any] | None:
        """The frame of a sketch on a datum plane this server built by rotation.

        ``catia_gsd_plane_angle`` records what its plane was made from, because
        the plane's own axes cannot be read back (``GetFirstAxis`` and friends
        take by-ref out-parameters - 44-member typeinfo dump, 2026-11-09). With
        that record the frame is reconstructible, and the 2026-11-09 report is
        explicit about why it matters: a sketch on a 36/72-degree plane is the
        whole point of the tutorial's Step 3-4, and until now nothing could turn
        its 2D coordinates back into XYZ to show it landed there.

        The record is a CLAIM, not a reading, so the ``derived`` note travels with
        it and the GSD side checks it against a measured distance before it
        publishes coordinates.
        """
        if not isinstance(plane, str):
            return None
        store = getattr(self.conn, "datum_plane_angles", None)
        if not isinstance(store, dict):
            return None
        spec = store.get(plane.strip())
        if not isinstance(spec, dict):
            return None
        try:
            frame = plane_angle_frame(str(spec["base"]), list(spec["axis"]),
                                      float(spec["angle"]))
        except (KeyError, TypeError, ValueError):
            return None
        if frame is None:
            return None
        u, v = frame
        axis_name = spec.get("axis_name") or "the axis"
        return {
            "base": "frame",
            # A plane built by rotation about an axis through the origin passes
            # through the origin, so the origin is exact rather than assumed.
            "origin": [0.0, 0.0, 0.0],
            "u": [round(c, 12) for c in u],
            "v": [round(c, 12) for c in v],
            "derived": (f"'{plane.strip()}' = the {spec['base']} plane rotated "
                        f"{float(spec['angle']):g} degrees about {axis_name}"),
        }

    @staticmethod
    def _element_points(item: dict[str, Any]) -> list[tuple[float, float]]:
        """Every point of one recorded element that bounds its extent.

        The bbox used to be computed from ``_profile_ends`` - the endpoints that
        are PAIRED at close time. For a single closed spline both of those are
        the same coordinate (it repeats its first point), so a 6 x 6 square came
        back as ``bbox (10,10) .. (10,10)``: a point (reported 2026-11-09, P2).
        The extent has to come from the geometry, not from the pairing table.
        """
        import math

        kind = str(item.get("kind"))
        if kind == "line":
            return [(float(item["x1"]), float(item["y1"])),
                    (float(item["x2"]), float(item["y2"]))]
        if kind == "rectangle":
            x1, y1 = float(item["x1"]), float(item["y1"])
            x2, y2 = float(item["x2"]), float(item["y2"])
            return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
        if kind == "circle":
            cx, cy, r = float(item["cx"]), float(item["cy"]), float(item["radius"])
            return [(cx - r, cy - r), (cx + r, cy + r)]
        if kind == "point":
            return [(float(item["x"]), float(item["y"]))]
        if kind == "spline":
            return [(float(x), float(y)) for x, y in item.get("pts") or []]
        if kind == "arc":
            # Endpoints alone can under-report: an arc that sweeps past 0, 90,
            # 180 or 270 degrees reaches further out than both of its ends.
            if "start_rad" not in item:
                return []
            cx, cy = float(item["cx"]), float(item["cy"])
            radius = float(item["radius"])
            start = float(item["start_rad"])
            sweep = float(item.get("sweep_rad") or 0.0)
            low, high = (start, start + sweep) if sweep >= 0 else (start + sweep, start)
            points = [
                (cx + radius * math.cos(start),
                 cy + radius * math.sin(start)),
                (cx + radius * math.cos(start + sweep),
                 cy + radius * math.sin(start + sweep)),
            ]
            for quarter in (0.0, math.pi / 2, math.pi, 3 * math.pi / 2):
                turned = quarter
                while turned < low:
                    turned += 2 * math.pi
                if turned <= high:
                    points.append((cx + radius * math.cos(quarter),
                                   cy + radius * math.sin(quarter)))
            # Rounded and de-duplicated: cos(pi/2) is 6.1e-16, not 0, so the
            # same corner arrived twice with two spellings and a caller comparing
            # coordinates saw a point that was "not there".
            rounded = [(round(x, 9) + 0.0, round(y, 9) + 0.0) for x, y in points]
            return list(dict.fromkeys(rounded))
        return []

    def _profile_summary(self, sketch_name: str | None = None) -> str:
        """Echo the drawn profile: element counts, size, total outline length.

        This is the counter to "the profile was wrong and nothing said so": the
        2026-10-24 report lost two segments of a revolved profile and saw it only
        as a 32 % volume error after 14 more features. The numbers come from the
        drawing calls, because CATIA's own coordinates cannot be read back.
        """
        import math

        ends = self._profile_ends
        if sketch_name is None:
            try:
                sketch_name = str(self._active_sketch.Name)
            except Exception:  # noqa: BLE001
                sketch_name = None
        drawn = (self._drawn.get(self._sketch_key(sketch_name), [])
                 if sketch_name else [])
        if not ends and not drawn:
            return ""
        counts: dict[str, int] = {}
        length = 0.0
        bounds: list[tuple[float, float]] = []
        straight_spline = False
        for item in drawn:
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
            bounds.extend(self._element_points(item))
            if item["kind"] == "line":
                length += math.hypot(item["x2"] - item["x1"], item["y2"] - item["y1"])
            elif item["kind"] in ("arc", "circle"):
                length += item["radius"] * abs(item["sweep_rad"])
            elif item["kind"] == "rectangle":
                length += 2 * (abs(item["x2"] - item["x1"])
                               + abs(item["y2"] - item["y1"]))
            elif item["kind"] == "spline":
                # Straight-line sum through the control points, and the closing
                # segment included: a closed 4-point spline has FOUR sides, and
                # leaving the last one out is what turned 24 mm into 18 mm
                # (reported 2026-11-09, P2 - 18.000 = 3 x 6).
                control = [[float(x), float(y)] for x, y in item.get("pts") or []]
                if item.get("closed") and len(control) >= 3:
                    control = control + [control[0]]
                length += sum(math.hypot(control[i + 1][0] - control[i][0],
                                         control[i + 1][1] - control[i][1])
                              for i in range(len(control) - 1))
                straight_spline = True
        parts = []
        if counts:
            parts.append(", ".join(f"{n} {kind}(s)"
                                   for kind, n in sorted(counts.items())))
        if bounds:
            xs = [p[0] for p in bounds]
            ys = [p[1] for p in bounds]
            parts.append("bbox (%.4f, %.4f) .. (%.4f, %.4f)"
                         % (min(xs), min(ys), max(xs), max(ys)))
        if length:
            parts.append("outline %.3f mm" % length)
        text = " Profile: " + "; ".join(parts) + "." if parts else ""
        if straight_spline and length:
            text += (" The outline counts a spline as the straight line through its "
                     "control points, so it is a LOWER BOUND - the curve bulges "
                     "outside it, and the bbox is the control polygon's, not the "
                     "curve's.")
        return text

    def _recorded_ends(self, key: str) -> list[tuple[str, tuple[float, float]]]:
        """The free ends of the elements this sketch ALREADY holds.

        Added for the 2026-12-04 report (P1-1). The seam check paired only the
        segments of the one call it was given, so a profile drawn as "lines and
        arcs here, eight splines next" named every end that meets a spline as
        loose - the report's three parts all answered "8 of 168 / 8 of 88 / 8 of
        24 segment end(s)" and then closed and padded at their analytic volume.
        A closed element has no free end (circle, rectangle, closed spline), a
        point is not one either, and the labels are printed verbatim in the
        warning, so a caller reads "an earlier spline" instead of a segment
        number that belongs to a different call.
        """
        outlines = getattr(self.conn, "sketch_outlines", None)
        record = (outlines or {}).get(key) or {}
        ends: list[tuple[str, tuple[float, float]]] = []
        for item in record.get("elements") or []:
            try:
                kind = str(item.get("kind"))
                if kind == "line":
                    ends.append(("an earlier line",
                                 (float(item["x1"]), float(item["y1"]))))
                    ends.append(("an earlier line",
                                 (float(item["x2"]), float(item["y2"]))))
                elif kind == "spline":
                    points = item.get("pts") or []
                    if len(points) >= 2 and not item.get("closed"):
                        ends.append(("an earlier spline",
                                     (float(points[0][0]), float(points[0][1]))))
                        ends.append(("an earlier spline",
                                     (float(points[-1][0]), float(points[-1][1]))))
                elif kind == "arc" and "start_rad" in item:
                    cx, cy = float(item["cx"]), float(item["cy"])
                    radius = float(item["radius"])
                    start = float(item["start_rad"])
                    sweep = float(item.get("sweep_rad") or 0.0)
                    ends.append(("an earlier arc",
                                 (cx + radius * math.cos(start),
                                  cy + radius * math.sin(start))))
                    ends.append(("an earlier arc",
                                 (cx + radius * math.cos(start + sweep),
                                  cy + radius * math.sin(start + sweep))))
            except (KeyError, TypeError, ValueError):
                continue
        return ends

    def _loop_warning(self, sketch_name: str | None = None) -> str:
        """Warn when one sketch holds several closed loops that overlap.

        Reported 2026-10-26: four ``catia_sketch_rectangle`` calls were used to
        draw ONE rectangular frame, which stacked four rectangles in one sketch.
        ``close_sketch`` reported "4 rectangle(s); outline 440.000 mm" and said
        nothing, and the pad failed at update - so the self-intersection was only
        discovered through a failed feature. Two separate rectangles are a
        legitimate profile (pad both); two that overlap are not, and that is what
        this checks, because the bounding boxes are known from the drawing calls.
        """
        import math

        if sketch_name is None:
            try:
                sketch_name = str(self._active_sketch.Name)
            except Exception:  # noqa: BLE001
                sketch_name = None
        drawn = self._drawn.get(self._sketch_key(sketch_name), [])
        loops: list[dict[str, Any]] = []
        for item in drawn:
            if item["kind"] == "rectangle":
                left, right = sorted((item["x1"], item["x2"]))
                bottom, top = sorted((item["y1"], item["y2"]))
                loops.append({
                    "kind": "rectangle",
                    "box": (left, bottom, right, top),
                    "area": abs((right - left) * (top - bottom)),
                })
            elif item["kind"] == "circle":
                r = item["radius"]
                loops.append({
                    "kind": "circle",
                    "box": (item["cx"] - r, item["cy"] - r, item["cx"] + r, item["cy"] + r),
                    "area": math.pi * r * r,
                })
        if len(loops) < 2:
            return ""

        def inside(inner: tuple[float, ...], outer: tuple[float, ...]) -> bool:
            return (inner[0] >= outer[0] and inner[2] <= outer[2]
                    and inner[1] >= outer[1] and inner[3] <= outer[3])

        overlapping: list[tuple[int, int]] = []
        nested: list[tuple[int, int]] = []
        for i in range(len(loops)):
            for j in range(i + 1, len(loops)):
                a, b = loops[i]["box"], loops[j]["box"]
                if not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]):
                    continue
                # One box inside the other is a HOLE (or a ring), which is the
                # most ordinary profile in CAD: a plate with a bore. It used to be
                # reported as "overlapping loops make a self-intersecting profile"
                # on a rectangle + inscribed circle whose pad then built exactly
                # the right solid - 30066.24 mm3, topology matching the drawing
                # (reported 2026-11-06, P1-2b). Only a partial intersection is a
                # self-intersection.
                if inside(a, b) or inside(b, a):
                    nested.append((i, j))
                else:
                    overlapping.append((i, j))
        notes = ""
        if nested and not overlapping:
            pairs = "; ".join(
                f"loop {j + 1} ({loops[j]['kind']}) sits inside loop {i + 1} "
                f"({loops[i]['kind']})"
                for i, j in nested[:3])
            notes = (f" Note: {pairs} - a loop inside another is a HOLE in that "
                     "face, not a self-intersection, and pad/pocket build it as one "
                     "profile. Total loop area below is therefore larger than the "
                     "profile area; that is expected.")
        if not overlapping:
            return notes
        pairs = "; ".join(
            f"loop {i + 1} ({loops[i]['kind']}, {loops[i]['area']:.1f} mm2) overlaps "
            f"loop {j + 1} ({loops[j]['kind']}, {loops[j]['area']:.1f} mm2)"
            for i, j in overlapping[:4]
        )
        total = sum(loop["area"] for loop in loops)
        return (
            f" WARNING: this sketch holds {len(loops)} closed loops and "
            f"{len(overlapping)} pair(s) of them partially overlap: {pairs}. Two "
            "loops that cross without one containing the other make a "
            "self-intersecting profile - the pad/pocket either fails at update or "
            "builds a solid nobody meant. Total loop area "
            f"{total:.1f} mm2 is NOT the profile area when they overlap. Note that "
            "catia_sketch_rectangle already draws a COMPLETE rectangle, so a "
            "rectangular frame is four LINES, not two rectangle calls. To pocket "
            "or pad their UNION instead: draw each loop in its OWN sketch and "
            "apply the feature once per sketch - the union of the two extrusions "
            "is exactly the merged opening and needs no hand-computed outline "
            "(measured on B30 2026-12-18: a D12 circle and a 12x10 rectangle "
            "overlapping in one 50x30x15 block, one 15 mm symmetric pocket per "
            "sketch, removed 1500.724 mm3 against 1500.724 mm3 analytic union). "
            "A single sketch needs one merged outline whose crossing points you "
            "compute."
        ) + notes

    def _profile_breaks(self) -> dict[str, Any]:
        """The loose endpoints and the gap at each one, as data.

        The same computation ``_profile_warning`` turns into a sentence, kept
        separate because the sentence is what a client cuts off: the 2026-11-06
        report saw the gap list truncated to ``... (1242 chars)`` on a part with
        six-arc outlines, which left nothing to check against and no way to ask
        for the rest (P1-2, third bullet: "put the full gap list in a structured
        field").

        ``closed`` answers three different questions and the difference is the
        point: ``True`` - every endpoint was matched, nothing to fix;
        ``False`` - at least one is loose and ``breaks`` / ``unpaired`` say
        where; ``None`` - no coordinates were recorded in this session (a sketch
        reopened from disk, whose points cannot be read back through
        automation), so this says nothing about the sketch at all and must not
        be mistaken for a clean bill of health.
        """
        import math

        ends = list(self._profile_ends)
        breaks: list[dict[str, Any]] = []
        unpaired: list[list[float]] = []
        report: dict[str, Any] = {
            "closed": None,
            "endpoints": len(ends),
            "endpoints_loose": 0,
            "breaks": breaks,
            "unpaired": unpaired,
            "smallest_gap_mm": None,
            "widest_gap_mm": None,
            "within_tolerance": 0,
            "tolerance_mm": self._NEAR_TOL,
            "endpoint_tolerance_mm": self._END_TOL,
            "measured_from": (
                "coordinates passed to the sketch tools in this session; "
                "CATIA's own points cannot be read back, so a constraint may "
                "have moved them"),
        }
        if not ends:
            if getattr(self, "_profile_closed_curves", 0):
                report["closed"] = True
                report["basis"] = ("every element drawn is a closed curve (a circle "
                                   "or a spline closed on itself), so there is no "
                                   "free end to pair")
            return report
        if len(ends) < 2:
            return report

        used = [False] * len(ends)
        loose: list[tuple[float, float]] = []
        for i, (x, y) in enumerate(ends):
            if used[i]:
                continue
            for j in range(i + 1, len(ends)):
                if used[j]:
                    continue
                if math.hypot(x - ends[j][0], y - ends[j][1]) <= self._END_TOL:
                    used[i] = used[j] = True
                    break
            else:
                used[i] = True
                loose.append((x, y))
        report["endpoints_loose"] = len(loose)
        if not loose:
            report["closed"] = True
            return report
        report["closed"] = False

        # Greedy nearest pairing among the leftovers: each pair is one
        # breakpoint, and the interesting number is the gap. The pairing is
        # arbitrary once three endpoints are loose, so it is kept exactly as the
        # sentence computed it - the 2026-11-06 report quotes these numbers, and
        # re-pairing them would contradict a measurement for no gain.
        remaining = list(range(len(loose)))
        pairs: list[tuple[float, int, int]] = []
        while len(remaining) > 1:
            best: tuple[float, int, int] | None = None
            for ai in range(len(remaining)):
                for bi in range(ai + 1, len(remaining)):
                    a, b = remaining[ai], remaining[bi]
                    gap = math.hypot(loose[a][0] - loose[b][0],
                                     loose[a][1] - loose[b][1])
                    if best is None or gap < best[0]:
                        best = (gap, a, b)
            if best is None:
                break
            pairs.append(best)
            remaining = [r for r in remaining if r not in (best[1], best[2])]
        for gap, a, b in sorted(pairs):
            breaks.append({
                "from": [round(loose[a][0], 6), round(loose[a][1], 6)],
                "to": [round(loose[b][0], 6), round(loose[b][1], 6)],
                "gap_mm": round(gap, 6),
            })
        unpaired.extend([round(loose[i][0], 6), round(loose[i][1], 6)]
                        for i in remaining)
        if pairs:
            gaps = [gap for gap, _, _ in pairs]
            report["smallest_gap_mm"] = round(min(gaps), 6)
            report["widest_gap_mm"] = round(max(gaps), 6)
            report["within_tolerance"] = sum(
                1 for gap in gaps if gap <= self._NEAR_TOL)
        return report

    def _self_crossing_report(self, sketch_name: str | None = None,
                              engraving: bool = False
                              ) -> tuple[str, list[dict[str, Any]], bool]:
        """Does the outline cross itself? Answered from the drawing record.

        The 2026-11-11 eighth report wrote a segment-intersection test in
        Python before daring to feed a 100-point outline to ``catia_pad``,
        because nothing in the toolchain warned when v2's hook curled into a
        loop - it surfaced as "the shape looks wrong", then as a feature that
        would not build. ``_loop_warning`` already catches several OVERLAPPING
        CLOSED LOOPS by bounding box; this is the general case, computed on the
        same record, so it also sees a polyline that doubles back through itself.

        The third value is ``checked``. It is False whenever the record is empty
        - a sketch reopened from disk, or one filled by something else - and the
        reply must not turn that into "no crossings found": the points CATIA
        holds cannot be read back on this build, so there is nothing to check.
        """
        if sketch_name is None:
            try:
                sketch_name = str(self._active_sketch.Name)
            except Exception:  # noqa: BLE001 - no sketch in hand
                sketch_name = None
        drawn = (self._drawn.get(self._sketch_key(sketch_name), [])
                 if sketch_name else [])
        if not drawn:
            return "", [], False
        segments = segments_of(drawn)
        if not segments:
            return "", [], False
        found = crossings(segments)
        return describe(found, len(segments), engraving=engraving), found, True

    def _profile_warning(self) -> str:
        """Name every breakpoint that will make pad/pocket fail.

        The gap itself is invisible in CATIA's error ("open polyline or an arc
        chain with a gap"), and the coordinates cannot be read back afterwards,
        so this is computed from the numbers the sketch tools were given.

        It reports ALL loose endpoints, not just the closest pair (reported
        2026-10-25: point lists rounded to 0.001 mm produce 0.0002-0.0005 mm
        gaps at several joints at once, and a message that names one pair sends
        the caller round the loop once per joint). Where the loose point sits is
        the useful part: two points a few microns apart is a typo, two points
        12 mm apart is a profile that is open on purpose.
        """
        breaks = self._profile_breaks()
        if breaks["closed"] is not False:
            # True: every endpoint was matched, nothing to say. None: nothing
            # was recorded in this session (a sketch reopened from disk), which
            # is not the same as a closed sketch and must not be sold as one.
            return ""
        smallest = breaks["smallest_gap_mm"]
        widest = breaks["widest_gap_mm"]
        # A profile that is open on purpose (a sweep guide, say) must not be
        # nagged about, so the warning only fires when at least one gap is small
        # enough to be a rounding artefact - but then it names EVERY gap, not
        # just that one.
        if smallest is None or smallest > self._NEAR_TOL:
            return ""

        lines = [
            f"({item['from'][0]:.4f}, {item['from'][1]:.4f}) <-> "
            f"({item['to'][0]:.4f}, {item['to'][1]:.4f}) = {item['gap_mm']:.4f} mm"
            for item in breaks["breaks"]
        ]
        if breaks["unpaired"]:
            lines.append("unpaired at " + ", ".join(
                f"({x:.4f}, {y:.4f})" for x, y in breaks["unpaired"]))
        loose_count = breaks["endpoints_loose"]
        break_count = len(breaks["breaks"]) + (1 if breaks["unpaired"] else 0)
        # The summary and the advice come FIRST, the coordinate list last. The
        # list is what makes this message long enough to be cut off by a client
        # (1242 chars in the 2026-11-06 report), and cutting the tail used to
        # throw away the only actionable part - the sentence about rounding
        # artefacts - leaving a wall of coordinates that "cannot be worked
        # with" (reported 2026-11-06, P1-2, third bullet).
        text = (
            f" WARNING: the profile is not closed - {loose_count} loose "
            f"endpoint(s) in {break_count} break(s); "
            f"smallest gap {smallest:.4f} mm, widest {widest:.4f} mm."
        )
        if breaks["within_tolerance"]:
            # It used to say "CATIA still refuses the feature" as a fact. It is
            # not one: this server cannot know whether the update closes a gap of
            # 0.0002 mm, and on the runs measured so far (2026-11-06, three parts
            # with 6-arc outlines) the pad SUCCEEDED every time. Telling an AI
            # caller that a working sketch is broken costs it a rebuild
            # (reported 2026-11-06, P1-2c).
            text += (
                f" The smallest gap(s) are within {self._NEAR_TOL:g} mm: at that "
                "size they are usually a rounding artefact of how the endpoints "
                "were computed, and CATIA closes them at update more often than "
                "not - so close the sketch and try the feature before rebuilding "
                "anything. If pad/pocket do report 'open polyline or an arc chain "
                "with a gap', make the shared coordinate literally identical (the "
                "exact circle-circle intersection at a junction, and a line end "
                "projected onto the arc rather than recomputed)."
            )
        text += (
            " The gaps: " + "; ".join(lines) + "."
        )
        text += (
            " (Computed from the coordinates passed to the sketch tools; "
            "CATIA's own points cannot be read back through automation, so a "
            "constraint may have moved them.)"
        )
        return text

    def _engraving_note(self, breaks: dict[str, Any], strokes: int,
                        elements: int) -> str:
        """The same breaks, said in the voice of an engraving instead of a fault.

        This is the whole of the 2026-11-12 P2-5 fix. Its 26-line text sketch was
        answered with "closed: false, 16 loose endpoints, 8 breaks" and 8 gap
        widths - every number correct, every one of them read as a defect by the
        caller, because nothing in the reply knew the lines were glyphs. Here the
        numbers stay (they are still the only evidence of what is in the sketch)
        and the conclusion changes: branched strokes are what lettering IS.
        """
        loose = breaks.get("endpoints_loose") or 0
        gaps = len(breaks.get("breaks") or []) + (1 if breaks.get("unpaired") else 0)
        spread = ""
        if breaks.get("smallest_gap_mm") is not None:
            spread = (f"; the {gaps} gap(s) run "
                      f"{breaks['smallest_gap_mm']:.4f}..{breaks['widest_gap_mm']:.4f} "
                      "mm and are the space BETWEEN strokes, not a seam to close")
        return (
            f" NOTE: this sketch is not a closed profile, and it was not built as "
            f"one: all {elements} element(s) in it came from catia_text_strokes "
            f"({strokes} stroke(s)), and a glyph is branched by design. The {loose} "
            f"loose endpoint(s) are the FREE ENDS of those strokes{spread}. "
            "Nothing here needs fixing - but nothing here will pad or pocket "
            "either: those want ONE closed contour and will refuse this sketch. "
            "The route for lettering is catia_gsd_project of the strokes onto the "
            "face, then catia_surface_engrave. If you did mean this as a pad "
            "profile, pass purpose='profile' to be warned about it properly."
        )

    @staticmethod
    def _sketch_lookup(part: Any, wanted: str) -> tuple[Any, list[str]]:
        """``(sketch named wanted or None, every sketch name in the part)``.

        SKETCHES LIVE ON THE BODIES, not on Part (2026-12-17 report, issue 5).
        ``part.Sketches`` does not exist on this build - pywin32 answers
        ``AttributeError: <unknown>.Sketches``, which is the text the reporter
        saw and read as a run_plan problem. Every other reader in this package
        walks ``part.Bodies.Item(i).Sketches``; this lookup was the only place
        that did not. Measured on B30 2026-12-17: catia_create_sketch(name=
        'SK_probe') then catia_close_sketch(sketch_name='SK_probe') failed with
        exactly that text.
        """
        found = None
        available: list[str] = []
        bodies = part.Bodies
        for b_index in range(1, int(bodies.Count) + 1):
            try:
                sketches = bodies.Item(b_index).Sketches
            except Exception:          # noqa: BLE001 - a body without sketches
                continue
            for index in range(1, int(sketches.Count) + 1):
                candidate = sketches.Item(index)
                candidate_name = str(candidate.Name)
                available.append(candidate_name)
                if candidate_name == wanted and found is None:
                    found = candidate
        return found, available

    def _close_sketch(self, structured: bool = False,
                      purpose: str | None = None,
                      sketch_name: str | None = None) -> str | dict[str, Any]:
        # Validated before CATIA is touched, so a typo cannot close a sketch the
        # caller meant to keep open for another element.
        if purpose is not None and purpose not in ("profile", "engrave"):
            raise ArgumentRejected(
                f"purpose must be 'profile' or 'engrave'; got {purpose!r}. "
                "Nothing was closed.", code="BAD_ARGUMENT", stage="validate")
        if sketch_name is not None:
            # CLOSE A NAMED SKETCH (2026-12-13 report, P1-1). Without this the
            # tool could only close whatever was in edition, which is not
            # something a batch can control: catia_create_sketch takes `name`,
            # so a run_plan creates named sketches and then had no way to close
            # a chosen one. Look it up in the active part's sketches, refuse by
            # name if absent, and adopt it as the one in edition.
            wanted = str(sketch_name)
            part = self.conn.get_active_part()
            try:
                found, available = self._sketch_lookup(part, wanted)
            except Exception as error:  # noqa: BLE001 - refused below
                raise PreconditionRejected(
                    f"cannot list the sketches of the active part to find "
                    f"{wanted!r}: {error}. Nothing was closed.",
                    code="SKETCH_NOT_FOUND", stage="validate") from error
            if found is None:
                raise PreconditionRejected(
                    f"no sketch named {wanted!r} in the active part (sketches "
                    f"here: {', '.join(available) or 'none'}). Nothing was "
                    "closed - omit sketch_name to close the active sketch "
                    "instead.", code="SKETCH_NOT_FOUND", stage="validate",
                    data={"wanted": wanted, "available": available[:40]})
            self._active_sketch = found
        if self._active_sketch is None:
            # The cached handle does not survive a server restart while CATIA
            # keeps the sketch open in edition. Re-adopt the document's
            # in-work object when it looks like a sketch instead of failing.
            #
            # 0.3.180: `conn.open_sketch` is asked FIRST. It is the handle the
            # connection recorded when the sketch was created, it survives a
            # second tool instance, and it is what catia_delete_feature reads -
            # so a delete that closes the sketch and then a sketcher call cannot
            # disagree about which sketch is open. Measured 2026-12-11: without
            # this, closing an open sketch from another tool class answered "No
            # active sketch" while conn.open_sketch still held it.
            candidate = getattr(self.conn, "open_sketch", None)
            # It is usually the NAME (a str), not the object: the connection
            # records what is open so catia_delete_feature can compare names.
            # Only an object with CloseEdition may be adopted.
            if candidate is not None and hasattr(candidate, "CloseEdition"):
                self._active_sketch = candidate
        if self._active_sketch is None:
            try:
                part = self.conn.get_active_part()
                candidate = part.InWorkObject
                getattr(candidate, "CloseEdition")
                self._active_sketch = candidate
            except Exception:
                pass
        self._ensure_sketch_open()
        sketch = self._active_sketch
        try:
            name = str(sketch.Name)
        except Exception:
            name = "sketch"
        try:
            sketch.CloseEdition()
            owner = getattr(self, "_sketch_part", None) or self.conn.get_active_part()
            owner.UpdateObject(sketch)
            # A reopened sketch that gained geometry leaves the features built on
            # it stale until the part rebuilds - the reporter saw 12000.0 instead
            # of 11214.6 and concluded the edit had not taken (2026-10-24).
            try:
                owner.Update()
            except Exception:  # noqa: BLE001 - the sketch itself is closed
                pass
        finally:
            # Clear cached state even when the close fails, so a broken
            # handle cannot poison subsequent calls.
            self._active_sketch = None
            self._active_factory = None
            # Closed means deletable: CATIA refuses to delete a sketch that is
            # still in edit mode, and the delete lives in another tool class -
            # see CATIAConnection.open_sketch.
            self.conn.open_sketch = None
        self.conn.refresh_display()
        summary = self._profile_summary(name)
        # Read the breaks BEFORE the cache is cleared - and before anything
        # below could raise, so a structured reply still carries them.
        breaks = self._profile_breaks()
        # WHO filled this sketch decides which voice the breaks are reported in.
        # Explicit wins; with no instruction the record itself answers, but only
        # for the one case that admits no doubt: a sketch that is NOTHING but
        # lettering. A mixed sketch stays a profile, because a rectangle plus
        # some text really might be a pad profile with something gone wrong.
        text_elements, strokes, elements, outline_text = (
            self._text_strokes_in(name))
        engraving = (purpose == "engrave"
                     or (purpose is None and bool(elements)
                         and text_elements == elements and not outline_text))
        warning = "" if engraving else self._profile_warning()
        # Lettering from a REAL font is a set of closed contours, so it is a
        # profile - the opposite conclusion from Hershey's single lines, and the
        # only reason the two cases are told apart at all.
        outline_note = (
            " These were drawn from a real font's OUTLINES, so they are CLOSED "
            "contours: pad or pocket them as a profile, "
            "or engrave the contour line itself. The single-line engrave route "
            "(catia_surface_engrave) refuses a closed curve - a point-on-curve "
            "parameter does not exist on one (measured 2026-11-11)."
            if outline_text else "")
        engraving_note = (self._engraving_note(breaks, strokes, elements)
                          if engraving else
                          (f" ({text_elements} element(s) of this sketch came from "
                           "catia_text_strokes - a glyph is branched by design, so "
                           "its free ends are counted among the loose endpoints "
                           "above. Pass purpose='engrave' to have a text sketch "
                           "reported as text.)"
                           if text_elements else ""))
        # An engraving is not a contour, so a stroke crossing itself is not the
        # fatal thing the profile wording says it is: two grooves simply meet.
        loops = self._loop_warning(name)
        crossing_text, crossing_data, crossing_checked = (
            self._self_crossing_report(name, engraving=engraving))
        drawn = self._drawn.get(self._sketch_key(name), [])
        self._profile_ends = []
        self._profile_closed_curves = 0
        breaks["purpose"] = "engrave" if engraving else "profile"
        if engraving:
            # Same fact, different expectation: `closed: false` is still true,
            # and saying why it is expected to be false is what stops the caller
            # from trying to fix it.
            breaks["expected"] = "open"
        message = (
            f"Sketch '{name}' closed."
            + (" Part Design features will REFUSE this sketch on purpose - it is "
               "lettering, not a contour, and the next step is catia_gsd_project "
               "then catia_surface_engrave."
               if engraving else
               " You can now apply Part Design features "
               "(pad, pocket, user pattern on its points, etc.).")
            + summary + warning + engraving_note + outline_note + loops
            + crossing_text
        )
        if not structured:
            return message
        # `modified` is about the SKETCH, and it is knowable: geometry drawn in
        # this session changed it, a reopen-and-close did not. Claiming True
        # unconditionally would report a write for the second case, and False
        # unconditionally would hide the first.
        return operation_result(
            tool="catia_close_sketch",
            ok=True,
            code="SKETCH_CLOSED",
            message=message,
            data={
                "sketch": name,
                "breaks": breaks,
                "loops_warning": loops.strip() or None,
                "elements_drawn": len(drawn),
                # Which voice the reply is in, and why. 'engrave' means the
                # sketch is lettering: `breaks.closed` is still false, and
                # `breaks.expected` says that is the point.
                "purpose": "engrave" if engraving else "profile",
                "expected_open": engraving,
                "text_strokes": strokes,
                "text_elements": text_elements,
                # Checked from the drawing record, so only this session's
                # elements are covered - `checked` says which case this is
                # instead of letting an empty list read as "no crossings".
                "self_intersection_checked": crossing_checked,
                "self_intersections": crossing_data,
            },
            modified=bool(drawn),
        )
