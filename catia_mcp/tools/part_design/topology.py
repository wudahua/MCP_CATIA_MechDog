"""Face/edge topology query, selectors, census, and face-loop mixin."""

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
    face_fingerprint,
    face_keys,
    is_face_alias,
    is_face_fingerprint,
    match_face_fingerprint,
    nls_features,
    nls_of,
    parse_face_fingerprint,
    resolve_face_alias,
    search_topology,
    topology_cells,
    topology_reference,
    topology_references,
)
from catia_mcp.update_errors import describe, failing_elements
from catia_mcp.tools.part_design.dressup_anchors import _batch_edge_sweep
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


class PartDesignTopologyMixin:
    def _topo_measure(self, part: Any) -> Any:
        """SPA workbench for edge/face geometry, or None if unavailable."""
        try:
            return part.Parent.GetWorkbench("SPAWorkbench")
        except Exception:
            try:
                return self.conn.app.GetWorkbench("SPAWorkbench")
            except Exception:
                return None

    def _cell_measure(self, spa: Any, cell: Any, prop: str,
                      measurable: Any = None) -> float | None:
        """Read Area/Length off an HSO cell, or None when the value is not real.

        ``measurable`` lets a caller that has already built one pass it in:
        ``GetMeasurable`` is the expensive call (53 ms per edge on the first
        pass, B30 2026-11-19), not the property read.

        SPA does not raise for topology it cannot resolve - it hands back a
        placeholder constant (field-measured on V5-6R2020 B30: 2e7 for an edge
        of a GSD CloseSurface solid, 8e7 for an extract of that same edge, and
        0.0 for a face area). Publishing those numbers is worse than publishing
        nothing: 2e7 reads like a measurement and silently poisons any
        length-based edge selection.
        """
        if spa is None:
            return None
        try:
            if measurable is None:
                measurable = spa.GetMeasurable(cell.Reference)
            raw = getattr(measurable, prop)
        except Exception:
            return None
        if prop == "Area":
            value = raw * 1e6            # SPA gives m2
            limit = 1e10                 # 100 m x 100 m
        else:
            value = raw                  # Length already comes back in mm
            limit = 1e5                  # 100 m
        if value <= 0 or value > limit:
            return None
        return value

    def _topology_cells(self, kind: str, body: Any = None) -> tuple[list[Any], int]:
        """The body's solid cells of ``kind`` and their count.

        The body is searched, not ``Shapes.Item(last)``: only the body resolves
        to the final solid's topology, and ``topology_reference`` - which is what
        ``Edge.N`` / ``Face.N`` mean everywhere else - searches the body too.
        Listing from the last feature instead used to hand out indices that
        pointed at a different element by the time fillet resolved them.

        Construction geometry is filtered out by ``topology_cells`` so these
        indices match the ones fillet/chamfer/measure resolve.
        """
        body = body if body is not None else self.conn.get_active_part_body()
        if body.Shapes.Count == 0:
            raise PreconditionRejected(
                f"Body '{body.Name}' has no solid shape yet."
            )
        cells = topology_cells(self.conn, body, kind)
        return cells, len(cells)

    @staticmethod
    def _face_kind(entry: dict[str, Any]) -> tuple[str, str]:
        """The analytic kind of a face, and the evidence it was read from.

        ``Face.Type`` is only honest for two of the four kinds: it answers
        "PlanarFace" and "CylindricalFace", and plain "Face" for everything else
        (``catFaceTypeOther``). The 2026-12-11 report's acceptance list needed
        planar 11 / cylindrical 16 / conical 18 / toroidal 17 and got
        ``{"other": {"Face": 2}}`` instead, which is not a count of anything.

        MEASURED on B30 2026-12-11, one document per kind, via
        `Measurable` on the face's own reference:

        ==========  ==========  =======  =======
        kind        Face.Type   Radius   Angle
        ==========  ==========  =======  =======
        planar      PlanarFace  raises   raises
        cylindrical Cylindrical 20.0     raises
        conical     Face        RAISES   360.0
        toroidal    Face        raises   raises   (fillet on a rim)
        spherical   Face        20.0     raises   (shaft of a semicircle)
        ==========  ==========  =======  =======

        So a "Face" that answers Angle is conical, one that answers Radius is
        spherical, and one that answers neither is the torus a fillet leaves.
        The last two are INFERRED, not typed by CATIA: a full torus might answer
        Angle the way a cone does, which is why the census labels these buckets
        and prints the evidence instead of asserting the word "torus".
        """
        raw = str(entry.get("type") or "Face")
        word = raw[:-4].lower() if raw.lower().endswith("face") else raw.lower()
        if word == "planar":
            return "planar", "Face.Type"
        if word == "cylindrical":
            return "cylindrical", "Face.Type"
        if word in ("conical", "toroidal", "spherical"):
            return word, "Face.Type"
        if entry.get("angle_deg") is not None:
            return "conical", "Measurable.Angle"
        if entry.get("radius_mm") is not None:
            return "spherical", "Measurable.Radius"
        return "toroidal", "Face.Type=Face, neither Radius nor Angle reads"

    #: What a selector's "type" word means in this file's vocabulary.
    _SELECTOR_KINDS = {
        "plane": "planar", "planar": "planar", "flat": "planar",
        "cylinder": "cylindrical", "cylindrical": "cylindrical",
        "cone": "conical", "conical": "conical",
        "torus": "toroidal", "toroidal": "toroidal",
        "sphere": "spherical", "spherical": "spherical",
    }

    @staticmethod
    def _selector_facts(selectors: list[Any]) -> dict[str, bool]:
        """Which face facts the selectors actually need read."""
        need = {"kind": False, "radius": False, "angle": False,
                "position": False, "area": False}
        for selector in selectors:
            if not isinstance(selector, dict):
                continue
            if selector.get("type"):
                need["kind"] = True
            if selector.get("radius") is not None:
                need["radius"] = True
            if selector.get("area_mm2") is not None:
                need["area"] = True
            if (selector.get("axis") is not None or selector.get("normal")
                    or selector.get("offset") is not None
                    or selector.get("near") is not None):
                need["position"] = True
        # A conical / toroidal / spherical selector can only be answered from
        # Radius and Angle, because Face.Type calls all three "Face".
        for selector in selectors:
            if not isinstance(selector, dict):
                continue
            if PartDesignTopologyMixin._SELECTOR_KINDS.get(
                    str(selector.get("type") or "").lower()) in (
                        "conical", "toroidal", "spherical"):
                need["radius"] = need["angle"] = True
        return need

    @staticmethod
    def _selector_hits(selector: dict[str, Any],
                       facts: dict[str, Any]) -> bool:
        """Whether one face, as read, is the face this selector names."""
        kind = PartDesignTopologyMixin._SELECTOR_KINDS.get(
            str(selector.get("type") or "").lower())
        if kind is not None and facts.get("kind") != kind:
            return False
        radius = selector.get("radius")
        if radius is not None:
            have = facts.get("radius_mm")
            if have is None:
                return False
            tolerance = selector.get("radius_tolerance")
            if tolerance is None:
                # Half a percent of the radius, with a 0.01 mm floor - the same
                # pair catia_sketch_profile uses for a radius that arrives as two
                # numbers, and for the same reason: an absolute 1e-6 on a 113 mm
                # radius demands more than the model can hold.
                tolerance = max(0.01, 0.005 * abs(float(radius)))
            if abs(float(have) - float(radius)) > float(tolerance):
                return False
        area = selector.get("area_mm2")
        if area is not None:
            have = facts.get("area_mm2")
            if have is None:
                return False
            tolerance = float(selector.get("area_tolerance") or 0.5)
            if abs(float(have) - float(area)) > tolerance:
                return False
        normal = selector.get("normal")
        if normal is not None:
            have = facts.get("normal")
            if have is None:
                return False
            dot = sum(float(a) * float(b) for a, b in zip(normal, have))
            length = (math.sqrt(sum(float(a) ** 2 for a in normal))
                      * math.sqrt(sum(float(b) ** 2 for b in have)))
            # A face normal's SIGN is not guaranteed outward (measured: the
            # bottom face of a plain block pointed inward), so the selector
            # compares the LINE the face lies in, not the arrow.
            if length <= 0 or abs(dot) / length < 0.999:
                return False
        axis = str(selector.get("axis") or "").lower()
        offset = selector.get("offset")
        if offset is not None:
            if axis not in ("x", "y", "z"):
                raise ArgumentRejected(
                    "A face selector with 'offset' also needs 'axis' ('x', 'y' "
                    "or 'z'): the plane x=5.35 and the plane y=5.35 are different "
                    "faces. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            centre = facts.get("centroid")
            if centre is None or len(centre) < 3:
                return False
            tolerance = float(selector.get("position_tolerance") or 0.01)
            position = float(centre["xyz".index(axis)])
            if abs(position - float(offset)) > tolerance:
                return False
        near = selector.get("near")
        if near is not None:
            if not isinstance(near, (list, tuple)) or len(near) != 3:
                return False
            centre = facts.get("centroid")
            if centre is None or len(centre) < 3:
                return False
            tol = float(selector.get("near_tolerance") or 1.0)
            dist = math.sqrt(sum((float(centre[i]) - float(near[i])) ** 2 for i in range(3)))
            if dist > tol:
                return False
        return True

    def _select_faces(self, spa: Any, cells: list[Any],
                      selectors: list[Any]) -> tuple[list[str], list[dict]]:
        """Turn names AND geometric selectors into Face.N names.

        The 2026-12-11 report's Q3: a plan that carries "Face.3" is not
        reproducible, because the same part answered Face.3 on one build path and
        Face.8 on another (measured by the reporter), and the wrong face opens
        silently. A selector is a statement about the geometry, so it survives -
        and it FAILS LOUDLY when it stops describing anything, which is the whole
        point: zero matches and (unless match='all') more than one are refusals.
        """
        need = self._selector_facts(selectors)
        has_fp = any(
            is_face_fingerprint(item)
            or is_face_alias(item)
            or (
                isinstance(item, dict)
                and (is_face_fingerprint(item.get("fingerprint")) or bool(item.get("alias")))
            )
            for item in selectors
        )
        if not any(need.values()) and not has_fp and all(isinstance(item, str)
                                          for item in selectors):
            return [str(item) for item in selectors], []

        names: list[str] = []
        report: list[dict] = []
        for selector in selectors:
            if isinstance(selector, str) and not is_face_fingerprint(selector) and not is_face_alias(selector):
                names.append(selector)
                report.append({"selector": selector, "resolved": [selector],
                               "matched": 1, "by": "name"})
                continue
            fp_token: str | None = None
            from_alias: str | None = None
            area_tol_pct = 2.0
            pos_tol_mm = 0.5
            normal_tol_deg = 2.0
            radius_tol_mm = 0.1
            match_all = False
            if is_face_alias(selector):
                from_alias, fp_token = resolve_face_alias(self.conn, str(selector))
            elif isinstance(selector, dict) and selector.get("alias") and not selector.get("fingerprint"):
                from_alias, fp_token = resolve_face_alias(self.conn, str(selector["alias"]))
                area_tol_pct = float(selector.get("area_tolerance_pct", 2.0))
                pos_tol_mm = float(selector.get("position_tolerance_mm", 0.5))
                normal_tol_deg = float(selector.get("normal_tolerance_deg", 2.0))
                radius_tol_mm = float(selector.get("radius_tolerance_mm", 0.1))
                match_all = selector.get("match") == "all"
            elif is_face_fingerprint(selector):
                fp_token = str(selector).strip()
            elif isinstance(selector, dict) and is_face_fingerprint(selector.get("fingerprint")):
                fp_token = str(selector["fingerprint"]).strip()
                area_tol_pct = float(selector.get("area_tolerance_pct", 2.0))
                pos_tol_mm = float(selector.get("position_tolerance_mm", 0.5))
                normal_tol_deg = float(selector.get("normal_tolerance_deg", 2.0))
                radius_tol_mm = float(selector.get("radius_tolerance_mm", 0.1))
                match_all = selector.get("match") == "all"
            if fp_token is not None:
                spec = parse_face_fingerprint(fp_token)
                if spec is None:
                    raise ArgumentRejected(
                        f"Malformed face fingerprint {fp_token!r}. Expected 'F:<kind>|...'.",
                        code="BAD_ARGUMENT", stage="validate", modified=False)
                scored_hits: list[tuple[float, str, dict[str, Any]]] = []
                for index, cell in enumerate(cells, start=1):
                    facts = self._read_face_facts(spa, cell)
                    if facts is None:
                        continue
                    ok, score = match_face_fingerprint(
                        spec,
                        facts,
                        area_tol_pct=area_tol_pct,
                        pos_tol_mm=pos_tol_mm,
                        normal_tol_deg=normal_tol_deg,
                        radius_tol_mm=radius_tol_mm,
                    )
                    if ok:
                        scored_hits.append((score, f"Face.{index}", facts))
                if not scored_hits:
                    raise ArgumentRejected(
                        f"No face matches fingerprint {fp_token!r}. The body has {len(cells)} face(s).",
                        code="SELECTOR_NO_MATCH", stage="validate", modified=False,
                        data={"selector": fp_token, "faces": len(cells)},
                        next_actions=["Call catia_list_faces to inspect current face fingerprints."])
                scored_hits.sort(key=lambda item: item[0])
                if len(scored_hits) > 1 and not match_all:
                    # Only tie-break when the parent feature uniquely distinguishes the winner.
                    parent_bonus = (
                        spec.get("parent")
                        and scored_hits[0][0] + 0.04 < scored_hits[1][0]
                    )
                    if not parent_bonus:
                        matches = [h[1] for h in scored_hits]
                        raise ArgumentRejected(
                            f"Fingerprint {fp_token!r} matches {len(matches)} faces "
                            f"({', '.join(matches[:8])}). Tighten tolerance or use a selector.",
                            code="SELECTOR_AMBIGUOUS", stage="validate", modified=False,
                            data={"selector": fp_token, "matches": matches})
                chosen = [h[1] for h in scored_hits] if match_all else [scored_hits[0][1]]
                names.extend(chosen)
                report.append({
                    "selector": selector,
                    "resolved": chosen,
                    "matched": len(scored_hits),
                    "by": "alias" if from_alias else "fingerprint",
                    **({"alias": from_alias} if from_alias else {}),
                })
                continue
            if not isinstance(selector, dict):
                raise ArgumentRejected(
                    f"faces_to_remove entry {selector!r} is neither a face name "
                    "('Face.N') nor a selector object. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            hits: list[str] = []
            for index, cell in enumerate(cells, start=1):
                try:
                    facts: dict[str, Any] = {"type": str(cell.Type)}
                except Exception:              # noqa: BLE001 - unreadable: skip
                    continue
                if need["kind"] or need["radius"] or need["angle"]:
                    try:
                        measurable = spa.GetMeasurable(cell.Reference)
                    except Exception:          # noqa: BLE001
                        measurable = None
                    if need["radius"]:
                        try:
                            facts["radius_mm"] = float(measurable.Radius)
                        except Exception:      # noqa: BLE001 - no radius here
                            pass
                    if need["angle"] and "radius_mm" not in facts:
                        try:
                            facts["angle_deg"] = float(measurable.Angle)
                        except Exception:      # noqa: BLE001
                            pass
                    facts["kind"] = self._face_kind(facts)[0]
                if need["position"] or need["area"]:
                    if need["area"]:
                        area = self._cell_measure(spa, cell, "Area")
                        if area is not None:
                            facts["area_mm2"] = round(float(area), 6)
                    if need["position"]:
                        facts.update(self._face_geometry(spa, cell))
                if self._selector_hits(selector, facts):
                    hits.append(f"Face.{index}")
            if not hits:
                raise ArgumentRejected(
                    f"No face matches this selector: {json.dumps(selector, ensure_ascii=False)}. "
                    f"The body has {len(cells)} face(s); catia_list_faces lists "
                    "each one's type, radius_mm, area_mm2 and centroid, and its "
                    "group_by='radius' gives the buckets in one call. Nothing was "
                    "created - a selector that stops matching must stop the plan, "
                    "not open a different face.",
                    code="SELECTOR_NO_MATCH", stage="validate", modified=False,
                    data={"selector": selector, "faces": len(cells)},
                    next_actions=[
                        "catia_list_faces(group_by='radius') prints the buckets "
                        "the selector has to be written against",
                        "An index ('Face.N') is accepted too, but it is the thing "
                        "that does not survive a rebuild on another machine",
                    ])
            if len(hits) > 1 and not selector.get("match") == "all":
                raise ArgumentRejected(
                    f"This selector matches {len(hits)} faces "
                    f"({', '.join(hits[:8])}"
                    + (f" and {len(hits) - 8} more" if len(hits) > 8 else "")
                    + f"). Add 'match': 'all' if every one of them is meant, or "
                    "tighten it (radius / area_mm2 / offset). Nothing was created.",
                    code="SELECTOR_AMBIGUOUS", stage="validate", modified=False,
                    data={"selector": selector, "matches": hits})
            chosen = hits if selector.get("match") == "all" else hits[:1]
            names.extend(chosen)
            report.append({"selector": selector, "resolved": chosen,
                           "matched": len(hits), "by": "geometry"})
        return names, report

    @staticmethod
    def _face_census(faces: list[dict[str, Any]],
                     raw_total: int | None = None) -> dict[str, Any]:
        """Faces grouped by analytic type, with count and area per bucket.

        The bucketing the 2026-12-02 report (§3.3) asked for, split out from
        `_list_faces` so it can be tested without CATIA: the report had to write
        this aggregation itself, and its source model's own census (planar /
        cylindrical by radius / toroidal) is in exactly this shape. On its P01
        the two big buckets matched exactly - planar 11 against 11, cylindrical
        30 against 30 - and the whole 12-face difference sat in the toroidal
        bucket, where CATIA had merged 12 tangent faces into their neighbours.
        """
        buckets: dict[str, dict[str, Any]] = {}
        total_area = 0.0
        for entry in faces:
            kind, evidence = PartDesignTopologyMixin._face_kind(entry)
            radius = entry.get("radius_mm")
            if kind == "planar":
                key = "planar"
            elif kind == "cylindrical" and radius is not None:
                # radius is the thing that identifies a cylinder: the report's own
                # census is "r=17: 4 faces, r=3: 14", and two different cylinders
                # in one bucket would hide a missing one.
                key = f"cylindrical r={float(radius):g}"
            else:
                # A torus's .Radius is its tube radius, not a size that identifies
                # the face, so these group by TYPE: the report compares them as
                # one bucket ("环面及其他 21"), and that is the comparable unit.
                key = kind
            bucket = buckets.setdefault(
                key, {"faces": 0, "area_mm2": 0.0, "evidence": evidence,
                      "inferred": evidence != "Face.Type"})
            bucket["faces"] += 1
            area = float(entry.get("area_mm2") or 0.0)
            bucket["area_mm2"] = round(bucket["area_mm2"] + area, 3)
            total_area += area
        return {
            "count": len(faces),
            "total_area_mm2": round(total_area, 3),
            "buckets": buckets,
            "group_by": "radius",
            "raw_total": raw_total,
            "note": (
                "A COUNT of all faces is not comparable across kernels: CATIA "
                "MERGES tangent faces into one, so the same part can answer 50 "
                "here and 62 in the model it was rebuilt from (measured on the "
                "2026-12-02 report's P01: planar 11 against 11 and cylindrical "
                "30 against 30 matched exactly, and the whole 12-face difference "
                "sat in the toroidal bucket). Compare the buckets, not the total, "
                "and treat a bucket's AREA as the check that the merge kept the "
                "surface."),
            "kind_note": (
                "planar and cylindrical are Face.Type's own answer. conical, "
                "spherical and toroidal are READ OFF the face's Measurable, "
                "because Face.Type says plain 'Face' for all three: on B30 "
                "2026-12-11 a cone answers Angle 360.0 with Radius raising, a "
                "sphere answers Radius 20.0 with Angle raising, and a fillet's "
                "torus raises on both. Each bucket carries 'evidence' and "
                "'inferred'; treat the inferred ones as 'this face bends both "
                "ways', not as a proof of the word."),
        }

    @staticmethod
    def _collinear(trio: list[list[float]]) -> bool:
        """Whether an edge sampled at 0 / 50 / 100 % is a straight line."""
        if len(trio) < 3:
            return False
        import math as _math

        a, m, b = trio
        span = _math.dist(a, b)
        if span <= 1e-9:
            # A CLOSED RIM: its two ends are the same point, so "is the middle on
            # the chord" has no chord to be on. Measured on B30 2026-12-05: a
            # D10 through hole's rim came back with start == end, this test said
            # "straight", the edge was given two points instead of being
            # densified, the loop had fewer than 3 points and vanished - the
            # plate with two holes answered "1 outer + 1 inner" instead of 3
            # inner. A closed edge is curved by definition of being closed.
            return False
        if span == 0:
            return True
        ax = [b[i] - a[i] for i in range(3)]
        am = [m[i] - a[i] for i in range(3)]
        cross = [ax[1] * am[2] - ax[2] * am[1],
                 ax[2] * am[0] - ax[0] * am[2],
                 ax[0] * am[1] - ax[1] * am[0]]
        return _math.sqrt(sum(c * c for c in cross)) / span <= 1e-6

    def _circular_edge(self, spa: Any, cell: Any) -> dict[str, Any] | None:
        """A full circular edge, from its own measurable: centre, radius, axis.

        Closed rims cannot be sampled on this build - ``AddNewPointOnCurveFrom
        Percent`` answers "type mismatch" for every percentage from 0 to 1
        (measured B30 2026-12-05), which is why they had no coordinates in
        catia_list_edges either. Their measurable DOES answer ``Radius``, and
        ``GetCenter`` / ``GetDirection`` give the circle's centre and normal
        (a D5 padded rim: Radius 5.0, centre (5, 0, 10), direction (0, 0, 1)).
        ``None`` when the edge is not a full circle: Length must agree with
        2*pi*R, so an arc that merely has a Radius member is not mistaken for a
        closed rim.
        """
        import math as _math

        from catia_mcp.tools.measurement import read_measurable_array

        try:
            measurable = spa.GetMeasurable(cell.Reference)
            radius = float(measurable.Radius)
            if radius <= 0:
                return None
            length = float(measurable.Length)
            if abs(length - 2.0 * _math.pi * radius) > max(1e-3, 1e-4 * length):
                return None
            centre = [float(v) for v in read_measurable_array(
                self.conn.app, measurable, "GetCenter", 3)]
            axis = [float(v) for v in read_measurable_array(
                self.conn.app, measurable, "GetDirection", 3)]
            norm = _math.sqrt(sum(v * v for v in axis)) or 1.0
            return {"center": centre, "radius": radius,
                    "axis": [v / norm for v in axis], "length": length}
        except Exception:  # noqa: BLE001 - not a circle is the answer, not an error
            return None

    def _face_loops(self, axis: str = "z", side: str = "max",
                    at_mm: Any = None, tolerance_mm: float = 0.01,
                    samples: int = 0,
                    body_name: str | None = None) -> dict[str, Any]:
        """Loops of a planar face, reconstructed from the edges in that plane.

        The 2026-12-04 report (P2-2) asked for ``{outer_loops, inner_loops,
        loop_areas}`` and this build has no member that answers it directly:
        measured 2026-12-04, ``GetIDsOfNames`` on a Face and an Edge answers Name
        / Type / Value / Reference / GetCoordinates only - no ``Edges``,
        ``Loops``, ``Wires`` or ``Boundary``, and no face adjacency. So the loops
        are rebuilt the only way left: sample every edge, keep the ones that lie
        in the plane, join their endpoints, walk the cycles.

        What each number is worth, and the reply says so:

        ``edges_in_plane`` / loop counts are TOPOLOGY - exact, within the plane
        tolerance the caller gave and the join tolerance printed in the reply.
        ``area_mm2`` is a SAMPLED POLYGON: straight edges contribute their two
        endpoints (exact), a curved one is densified to about one point per
        0.5 mm (at most 96 by default), so a full circle's area is short by about
        0.2 % at R5 and less as the radius grows.

        A component whose nodes do not all have degree 2 is reported under
        ``open_chains`` instead of being closed by rounding: on a real part that
        means the plane tolerance cut an edge, and the caller needs the positions
        to see which.
        """
        from catia_mcp import loops as loop_math
        from catia_mcp.tools.measurement import (
            read_measurable_array,
            read_measurable_points,
        )

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        if body_name:
            try:
                body = part.Bodies.Item(str(body_name))
            except Exception:
                names = ", ".join(str(part.Bodies.Item(i).Name)
                                  for i in range(1, part.Bodies.Count + 1))
                raise ArgumentRejected(
                    f"No body named '{body_name}'. Top-level bodies: {names or 'none'}."
                )
        key = str(axis).strip().lower()
        if key not in ("x", "y", "z"):
            raise ArgumentRejected(
                f"axis='{axis}' is not an axis this tool knows; it is 'x', 'y' or "
                f"'z'. Nothing was read.",
                code="BAD_ARGUMENT", stage="validate")
        which = str(side).strip().lower()
        if which not in ("max", "min"):
            raise ArgumentRejected(
                f"side='{side}' is not a side this tool knows; it is 'max' or "
                f"'min' (which extreme of the body along axis='{key}'). Nothing "
                "was read.",
                code="BAD_ARGUMENT", stage="validate")
        if tolerance_mm <= 0:
            raise ArgumentOutOfRange(
                f"tolerance_mm={tolerance_mm:g} has to be positive: it is how far "
                "off the plane an edge may sit and still belong to the face.",
                code="TOLERANCE_OUT_OF_RANGE", stage="validate")
        samples = int(samples or 0)
        if samples < 0:
            raise ArgumentOutOfRange(
                f"samples={samples} has to be zero (automatic) or positive.",
                code="OUT_OF_RANGE", stage="validate")

        column = {"x": 0, "y": 1, "z": 2}[key]
        plane_axes = {"x": (1, 2), "y": (0, 2), "z": (0, 1)}[key]
        spa = self._topo_measure(part)
        if spa is None:
            raise PreconditionRejected(
                "The SPA workbench is not available, so no edge can be sampled "
                "and no loop can be reconstructed. Nothing was changed.")
        cells, _count = self._topology_cells("Edge", body)
        if not cells:
            raise PreconditionRejected(
                f"Body '{body.Name}' has no edges: build a solid before asking "
                "for its faces' loops.")

        probe = self._edge_probe_points(part, body)
        failures: list[str] = []
        try:
            # 1. Three probes per edge - enough to find the plane and to tell a
            #    straight edge from a curved one. A CLOSED rim refuses them all
            #    (measured B30 2026-12-05: every ratio from 0 to 1 answers
            #    "type mismatch"), and a closed rim is exactly what bounds a
            #    hole - so it is read analytically instead: its measurable
            #    answers Radius, GetCenter and GetDirection.
            records: list[dict[str, Any]] = []
            for index, cell in enumerate(cells, start=1):
                entry: dict[str, Any] = {"cell": cell, "trio": None, "circle": None}
                try:
                    # cell.Value IS THE OBJECT THE FACTORY TAKES, and READING IT
                    # is part of the attempt, not a preamble to it. Measured on
                    # B30 2026-12-06: AddNewPointOnCurveFromPercent refuses the
                    # HSO cell itself - "type mismatch" on all 14 edges of a
                    # 60x40 plate with one hole - and accepts cell.Value on the
                    # 12 open ones. On B32, reading Value on a CLOSED rim is what
                    # raises "The Python instance can not be converted to a COM
                    # object": the 2026-12-05 report's P0, on 7 of 8 parts.
                    # It used to sit OUTSIDE this try, so that raise escaped the
                    # loop and took the whole tool down - and the boundary was
                    # exactly "a face with an inner loop", because a hole is
                    # bounded by a closed rim. One edge that cannot be read is
                    # one edge, not the call.
                    value = getattr(cell, "Value", None) or cell
                    trio: list[Any] = []
                    for ratio in (0.0, 0.5, 1.0):
                        point = probe.add_on_edge(value, ratio)
                        part.UpdateObject(point)
                        trio.append(point)
                    entry["trio"] = trio
                except Exception as error:  # noqa: BLE001 - one edge, not the run
                    circle = self._circular_edge(spa, cell)
                    if circle is None:
                        failures.append(
                            f"edge {index}: {str(error).splitlines()[0][:80]}")
                        continue
                    entry["circle"] = circle
                records.append(entry)

            sampled = [entry for entry in records if entry["trio"]]
            refs = [part.CreateReferenceFromObject(point)
                    for entry in sampled for point in entry["trio"]]
            coords = read_measurable_points(
                self.conn.app, spa, refs,
                fallback=lambda ref: read_measurable_array(
                    self.conn.app, spa.GetMeasurable(ref), "GetPoint", 3))
            if len(coords) != 3 * len(sampled):
                raise CodedError(
                    f"CATIA returned {len(coords)} point(s) for "
                    f"{3 * len(sampled)} sampled position(s); a loop count built "
                    "on that would be a guess. Nothing was changed.",
                    code="LOOP_SAMPLES_UNREADABLE", stage="execute")
            probes_by_edge: dict[int, list[list[float]]] = {}
            for cursor, entry in enumerate(sampled):
                probes_by_edge[id(entry["cell"])] = list(
                    coords[3 * cursor:3 * cursor + 3])
            circles_by_edge = {id(entry["cell"]): entry["circle"]
                               for entry in records if entry["circle"]}

            axis_values = [
                point[column]
                for trio in probes_by_edge.values() for point in trio
            ] + [circle["center"][column] for circle in circles_by_edge.values()]
            if at_mm is None:
                position = max(axis_values) if which == "max" else min(axis_values)
                how = (f"{which} extreme of the {len(axis_values)} sampled "
                       "coordinate(s)")
            else:
                try:
                    position = float(at_mm)
                except (TypeError, ValueError) as exc:
                    raise ArgumentRejected(
                        f"at_mm={at_mm!r} is not a number. Nothing was read.",
                        code="BAD_ARGUMENT", stage="validate") from exc
                how = "at_mm"

            def in_plane(cell: Any) -> bool:
                trio = probes_by_edge.get(id(cell))
                if trio is not None:
                    return max(abs(point[column] - position) for point in trio) \
                        <= tolerance_mm
                circle = circles_by_edge.get(id(cell))
                if circle is None:
                    return False
                return (abs(circle["center"][column] - position) <= tolerance_mm
                        and abs(circle["axis"][column]) >= 0.999)

            plane_cells = [cell for cell in cells if in_plane(cell)]
            plane_probes = [cell for cell in plane_cells
                            if id(cell) in probes_by_edge]
            plane_circles = [cell for cell in plane_cells
                             if id(cell) in circles_by_edge]
            if not plane_cells:
                nearest = min(abs(value - position) for value in axis_values)
                raise CodedError(
                    f"No edge of '{body.Name}' lies within {tolerance_mm:g} mm of "
                    f"{key}={position:.4f} (chosen by {how}): the nearest sampled "
                    f"coordinate is {nearest:.4f} mm away. Either the plane is not "
                    "on this solid, or tolerance_mm is too tight for the "
                    "coordinates - a CURVED face has no planar loop set at all, "
                    "and this tool refuses rather than reporting a meaningless "
                    "count. Nothing was changed.",
                    code="NO_PLANAR_FACE", stage="execute", modified=False,
                    data={"axis": key, "position_mm": position,
                          "nearest_edge_mm": round(nearest, 4),
                          "tolerance_mm": tolerance_mm})

            # 2. Densify the CURVED open edges, so an area is not one chord per
            #    arc. Straight ones use their two endpoints, which is exact.
            lengths: dict[int, float | None] = {}
            polygons_by_edge: dict[int, list[list[float]]] = {}
            plan: dict[int, int] = {}
            for cell in plane_probes:
                trio = probes_by_edge[id(cell)]
                length = self._cell_measure(spa, cell, "Length")
                lengths[id(cell)] = length
                if self._collinear(trio) or not length:
                    polygons_by_edge[id(cell)] = [trio[0], trio[2]]
                else:
                    steps = samples or max(8, min(96,
                                                  int(math.ceil(length / 0.5))))
                    plan[id(cell)] = steps
                    polygons_by_edge[id(cell)] = []
            dens: list[tuple[Any, Any]] = []
            for cell, steps in plan.items():
                try:
                    value = getattr(cell, "Value", None) or cell
                    for step in range(steps + 1):
                        point = probe.add_on_edge(value, step / steps)
                        part.UpdateObject(point)
                        dens.append((cell, point))
                except Exception as error:  # noqa: BLE001 - one edge, not the run
                    # Half-densified would give a loop that closes and an area
                    # that is wrong - the worst of both. Drop the edge, keep the
                    # count honest, and let `complete` say it is incomplete.
                    failures.append(
                        f"edge (area samples): {str(error).splitlines()[0][:80]}")
                    polygons_by_edge[id(cell)] = []
            if dens:
                dense_coords = read_measurable_points(
                    self.conn.app, spa,
                    [part.CreateReferenceFromObject(point) for _cell, point in dens],
                    fallback=lambda ref: read_measurable_array(
                        self.conn.app, spa.GetMeasurable(ref), "GetPoint", 3))
                if len(dense_coords) != len(dens):
                    raise CodedError(
                        f"CATIA returned {len(dense_coords)} point(s) for "
                        f"{len(dens)} area sample(s); the loops would be right and "
                        "the areas would not. Nothing was changed.",
                        code="LOOP_SAMPLES_UNREADABLE", stage="execute")
                for (cell, _point), point in zip(dens, dense_coords):
                    polygons_by_edge[id(cell)].append(point)

            usable_probes = [cell for cell in plane_probes
                             if len(polygons_by_edge.get(id(cell)) or []) >= 2]
            segments = [(polygons_by_edge[id(cell)][0],
                         polygons_by_edge[id(cell)][-1], local)
                        for local, cell in enumerate(usable_probes)]
            join_tol = max(1e-3, tolerance_mm * 0.1)
            cycles, chains = loop_math.assemble(segments, join_tol)

            def polygon_of(cycle: list[int]) -> list[list[float]]:
                points: list[list[float]] = []
                for local in cycle:
                    cell = usable_probes[local]
                    piece = list(polygons_by_edge[id(cell)])
                    if points:
                        if math.dist(points[-1], piece[-1]) < math.dist(
                                points[-1], piece[0]):
                            piece.reverse()
                        points.extend(piece[1:])
                    else:
                        points.extend(piece)
                if len(points) > 1 and math.dist(points[0], points[-1]) <= join_tol:
                    points.pop()
                return points

            flat: list[list[float]] = []
            meta: list[dict[str, Any]] = []
            for cycle in cycles:
                points = polygon_of(cycle)
                if len(points) < 3:
                    continue
                shape = [[p[plane_axes[0]], p[plane_axes[1]]] for p in points]
                flat.append(shape)
                area = abs(loop_math.polygon_area(shape))
                meta.append({
                    "edges": len(cycle),
                    "perimeter_mm": round(sum(lengths.get(id(usable_probes[local]))
                                              or 0.0 for local in cycle), 3),
                    "area_mm2": round(area, 3),
                    "_area": area,
                    "points": len(points),
                })
            # 3. Closed rims: one loop each, analytically where it is a full
            #    circle - the measurable gives its radius and centre, so the
            #    area is pi*R^2, not a chord estimate.
            for cell in plane_circles:
                circle = circles_by_edge[id(cell)]
                centre = circle["center"]
                normal = circle["axis"]
                radius = circle["radius"]
                seed = [0.0, 0.0, 1.0]
                if abs(normal[2]) > 0.9:
                    seed = [1.0, 0.0, 0.0]
                u = [normal[1] * seed[2] - normal[2] * seed[1],
                     normal[2] * seed[0] - normal[0] * seed[2],
                     normal[0] * seed[1] - normal[1] * seed[0]]
                norm = math.sqrt(sum(value * value for value in u)) or 1.0
                u = [value / norm for value in u]
                v = [normal[1] * u[2] - normal[2] * u[1],
                     normal[2] * u[0] - normal[0] * u[2],
                     normal[0] * u[1] - normal[1] * u[0]]
                ring = []
                for step in range(64):
                    angle = 2.0 * math.pi * step / 64.0
                    ring.append([centre[axis_index]
                                 + radius * (math.cos(angle) * u[axis_index]
                                             + math.sin(angle) * v[axis_index])
                                 for axis_index in range(3)])
                flat.append([[p[plane_axes[0]], p[plane_axes[1]]] for p in ring])
                exact = math.pi * radius * radius
                meta.append({
                    "edges": 1,
                    "perimeter_mm": round(2.0 * math.pi * radius, 3),
                    "area_mm2": round(exact, 3),
                    "_area": exact,
                    "points": 64,
                    "closed_rim": True,
                    "radius_mm": round(radius, 6),
                })
            kinds = loop_math.classify(flat) if flat else []
            loops: list[dict[str, Any]] = []
            for index, (entry, kind) in enumerate(zip(meta, kinds), start=1):
                loops.append({"loop": index, **kind, **entry})
            loops.sort(key=lambda item: (-item["area_mm2"], item["loop"]))
            for position_index, entry in enumerate(loops, start=1):
                entry["loop"] = position_index
            outer = [item for item in loops if item["kind"] == "outer"]
            inner = [item for item in loops if item["kind"] == "inner"]
            # Material area is the nesting parity: outer adds, a hole subtracts,
            # an island inside a hole adds again. Summed from the UNROUNDED
            # areas: adding the printed 78.54 twice and subtracting from 2400
            # put the net 0.0004 mm2 off the analytic 2114.9204.
            net = sum((1 if item["depth"] % 2 == 0 else -1) * item["_area"]
                      for item in loops)
            outer_total = sum(item["_area"] for item in outer)
            inner_total = sum(item["_area"] for item in inner)
            for item in loops:
                item.pop("_area", None)

            open_chains = []
            for chain in chains:
                ends = []
                for local in chain[:6]:
                    cell = usable_probes[local]
                    ends.extend([
                        [round(v, 4) for v in polygons_by_edge[id(cell)][0]],
                        [round(v, 4) for v in polygons_by_edge[id(cell)][-1]]])
                open_chains.append({"edges": len(chain), "endpoints": ends[:12]})

            payload: dict[str, Any] = {
                "summary": (
                    f"{len(loops)} loop(s) on {key}={position:.4f}: "
                    f"{len(outer)} outer + {len(inner)} inner"
                    + (f", {len(open_chains)} open chain(s)" if open_chains else "")
                    + f"; net material area {net:.3f} mm2"),
                "body": str(body.Name),
                "plane": {"axis": key, "position_mm": round(position, 4),
                          "chosen_by": how, "tolerance_mm": tolerance_mm},
                "outer_loops": len(outer),
                "inner_loops": len(inner),
                "loops": loops,
                "outer_area_mm2": round(outer_total, 3),
                "inner_area_mm2": round(inner_total, 3),
                "net_area_mm2": round(net, 3),
                "edges_total": len(cells),
                "edges_in_plane": len(plane_cells),
                "method": "sampled_polygon",
                "sampling": {
                    "curved_edge_step_mm": 0.5,
                    "samples_override": samples or None,
                    "join_tolerance_mm": round(join_tol, 6),
                    "closed_rims_read_analytically": len(plane_circles),
                    "note": (
                        "loop COUNTS come from the edge topology in the plane. "
                        "Areas of open-edged loops are sampled polygons - straight "
                        "edges use their two endpoints (exact), a curved edge "
                        "about one point per 0.5 mm, so an arc is short by roughly "
                        "0.2 % at R5 and less as R grows. A CLOSED circular rim "
                        "cannot be sampled on this build at all (every percentage "
                        "answers type mismatch), so it is read from its own "
                        "measurable: radius and centre, area = pi*R^2 exactly. "
                        "catia_list_faces gives the face's own area as a third "
                        "check"),
                },
                "open_chains": open_chains,
                "complete": not open_chains and not failures,
            }
            if failures:
                payload["unreadable_edges"] = failures[:10]
                payload["unreadable_edge_count"] = len(failures)
            # ONE SHAPE, SUCCESS OR FAILURE (2026-12-05 report, P2). A string
            # reply reaches the client as bare text with no `ok` and no
            # `structuredContent`, while every refusal arrives as
            # {ok: false, code, message, data} - so a caller could not read a
            # success and a failure through one path, and the reporter's first
            # driver read the very first success as None. Returning the
            # operation envelope puts the numbers under `data` exactly where a
            # refusal puts them.
            return {
                "ok": True,
                "code": "OK",
                "tool": "catia_face_loops",
                "message": payload["summary"],
                "modified": False,
                "data": payload,
            }
        finally:
            probe.close()

    def _list_faces(self, body_name: str | None = None,
                    with_geometry: bool = True,
                    group_by: str | None = None,
                    document: str | None = None) -> str:
        if group_by and str(group_by).lower() != "radius":
            # Refused before CATIA is touched: a typo in a grouping does not need
            # a connection to answer, and a caller without CATIA gets the same
            # sentence as one with it.
            raise ArgumentRejected(
                f"group_by='{group_by}' is not a grouping this tool knows. The "
                "only one is 'radius' (planar / cylindrical by radius / toroidal "
                "/ spherical / conical / other, with count and area per bucket).",
                code="INVALID_ARGUMENT", stage="validate")
        self.conn.ensure_connected()
        # READ ANOTHER DOCUMENT WITHOUT ACTIVATING IT (2026-12-13 report, P1-2).
        # catia_get_inertia / measure_topology / get_bounding_box all take
        # `document=`, and listing faces was the one reader that did not: the
        # caller had to catia_activate_document and switch away from the
        # assembly, then switch back, to read one part's faces. activate=False
        # reads the part's own document and leaves the active one where it was.
        part, _document_name = self._target_part(document, activate=False)
        body = self._prepare_body(part)
        if body_name:
            # The name used to be validated and then dropped, so the listing
            # always described the ACTIVE body - silently wrong on any part with
            # more than one solid.
            try:
                body = part.Bodies.Item(body_name)
            except Exception:
                names = ", ".join(str(part.Bodies.Item(i).Name)
                                  for i in range(1, part.Bodies.Count + 1))
                raise ArgumentRejected(
                    f"No body named '{body_name}'. Top-level bodies: {names or 'none'}."
                )
        spa = self._topo_measure(part)

        faces = []
        raw_total = None
        try:
            cells, count = self._topology_cells("Face", body)
            for i, cell in enumerate(cells, start=1):
                entry: dict[str, Any] = {"index": i, "name": f"Face.{i}"}
                try:
                    entry["type"] = str(cell.Type)
                except Exception:
                    pass
                nls = nls_of(cell)
                if nls:
                    entry["nls"] = nls
                    entry["created_by"] = nls_features(nls)
                    entry["bounded_by"] = face_keys(nls)
                area = self._cell_measure(spa, cell, "Area")
                if area is None:
                    entry["area_unknown"] = True
                else:
                    entry["area_mm2"] = round(area, 3)
                if with_geometry:
                    entry.update(self._face_geometry(spa, cell))
                entry["kind"] = self._face_kind(entry)[0]
                entry["fingerprint"] = face_fingerprint(entry)
                faces.append(entry)
        except Exception as e:
            return operation_result(
                tool="catia_list_faces",
                ok=False,
                code="TOPOLOGY_ENUMERATION_FAILED",
                message=f"Could not enumerate faces: {e}",
                data={},
                modified=False,
            )
        finally:
            self._clear_selection()
        raw_total = self._raw_topology_count(body, "Face")

        if not faces:
            return success_result(
                "catia_list_faces",
                "No faces found on the final shape",
                data={"count": 0, "raw_total": raw_total, "faces": []},
                modified=False,
            )
        if group_by:
            census = self._face_census(faces, raw_total)
            return success_result(
                "catia_list_faces",
                f"Face census for {len(faces)} face(s).",
                data=census,
                modified=False,
            )
        payload: dict[str, Any] = {
            "count": len(faces),
            "raw_total": raw_total,
            "faces": faces,
        }
        if with_geometry:
            payload["geometry"] = (
                "centroid is the FACE's own centre of gravity (measured on a "
                "60x40x40 block: top face (30,20,40), bottom (30,20,0) - the solid's "
                "is (30,20,20), so these are not body values). normal exists on "
                "PLANAR faces only and its SENSE is CATIA's own - the plane is "
                "exact, but the sign is not guaranteed to point out of the "
                "material (5 of a plain block's 6 faces pointed outward, the "
                "bottom one inward), so read it as a line, not as an arrow. No "
                "bounding box is reported because a face "
                "has none: Measurable exposes 44 members and no box, Inertia on a "
                "face has no box, and searching Vertex/Edge under a face cell "
                "returns 0 (all measured on B30 2026-11-13).")
        # Publising both numbers is how a shortfall stops being invisible: the
        # report of 2026-10-23 counted 14 faces on a solid and got 10 here, and
        # nothing in the old payload made the difference visible. total_raw is
        # every cell CATIA's search returns; the gap is construction geometry
        # (datum-plane borders, sketch wires) that has no area.
        if raw_total is not None and raw_total != len(faces):
            payload["note"] = (
                f"{raw_total - len(faces)} of {raw_total} searched cell(s) are "
                "construction geometry (datum planes, sketch wires) and are not "
                "part of the solid. Neither count can be independently wrong: "
                "if these do not add up to what the solid really has, report "
                "both numbers with the part."
            )
        return success_result(
            "catia_list_faces",
            f"{len(faces)} face(s) found on the final shape.",
            data=payload,
            modified=False,
        )

    # One VBS round trip per face instead of two: a 9-face part cost 3.5 s with
    # read_measurable_array twice per face, and this halves it. Element 12/13 are
    # the two success flags, because "GetPlane failed" and "the plane is at the
    # origin" are different answers and zeros cannot tell them apart.
    _FACE_GEOMETRY_VBS = (
        "Public Function catia_mcp_facegeom(oMeasurable)\n"
        "    Dim c(2), p(8), a(13), i\n"
        "    On Error Resume Next\n"
        "    Err.Clear\n"
        "    oMeasurable.GetCOG c\n"
        "    a(12) = 0\n"
        "    If Err.Number = 0 Then a(12) = 1\n"
        "    For i = 0 To 2\n"
        "        a(i) = c(i)\n"
        "    Next\n"
        "    Err.Clear\n"
        "    oMeasurable.GetPlane p\n"
        "    a(13) = 0\n"
        "    If Err.Number = 0 Then a(13) = 1\n"
        "    For i = 0 To 8\n"
        "        a(i + 3) = p(i)\n"
        "    Next\n"
        "    catia_mcp_facegeom = a\n"
        "End Function\n"
    )

    def _face_geometry(self, spa: Any, cell: Any) -> dict[str, Any]:
        """One face's centroid, and its plane and normal when it is planar.

        Measured on B30 2026-11-13 on a 60x40x40 block (scripts/
        b30_v0423_probe_faces.py): ``GetCOG`` on a TOPOLOGICAL FACE reference
        answers that face's own centre - (30,20,40) for the top, (30,20,0) for the
        bottom, while the solid's centre is (30,20,20). The 2026-11-10 note that
        "GetMeasurable reads the body that carries the reference" holds for HYBRID
        references; a face is measured as a face. That is why list_faces could not
        publish a centroid then and can now.

        THE NORMAL IS A LINE, NOT AN ARROW. It is the cross product of GetPlane's
        two directions, unflipped - CATIA's own sign. The first version flipped it
        to point away from the solid's centre of gravity, and that was measured
        WRONG the same day: on a 40x40x4 plate with a tube standing 20 mm above it
        the body's centre is above the plate's top face, so the flip turned the
        top face's normal inward. Six faces of a plain block came back 6/6 outward
        with the flip and 5/6 without (only the bottom face pointed inward), and
        there is no inside/outside test in this API to decide it per face - so the
        raw sense is published with the caveat instead of a guess dressed as a
        fact.
        """
        out: dict[str, Any] = {}
        if spa is None:
            out["geometry_unknown"] = "SPAWorkbench is unavailable"
            return out
        try:
            measurable = spa.GetMeasurable(cell.Reference)
            raw = self.conn.app.SystemService.Evaluate(
                self._FACE_GEOMETRY_VBS, 0, "catia_mcp_facegeom", [measurable])
            # A failed GetPlane leaves its nine slots EMPTY (None), not zero - the
            # success flag is what separates "no plane" from "plane at the origin",
            # and float(None) must not cost the centroid that was read fine.
            values = [0.0 if v is None else float(v) for v in raw]
        except Exception as error:  # noqa: BLE001 - reported per face
            out["geometry_unknown"] = str(error).splitlines()[0][:70]
            return out
        if len(values) < 14:
            out["geometry_unknown"] = f"expected 14 values, got {len(values)}"
            return out
        centroid: list[float] | None = None
        if values[12] >= 0.5:
            centroid = [round(v, 4) for v in values[:3]]
            out["centroid"] = centroid
        else:
            out["centroid_unknown"] = True
        if values[13] < 0.5:
            # Not planar. GetPlane raises a CATScript stack on a cylinder, and the
            # area has already been read - a curved face simply has no normal.
            # A CURVED FACE HAS A RADIUS INSTEAD, and until 0.3.166 the only way
            # to find it was to guess from the area (2026-12-02 report, §6).
            # Measured on B30 the same day: Measurable.Radius answers 9.5 for a
            # cylindrical face of P06_bigshaft, in mm, from the measurable this
            # method already holds - one property read, no extra call.
            try:
                out["radius_mm"] = round(float(measurable.Radius), 4)
            except Exception:                   # noqa: BLE001 - torus/other
                pass
            # ... AND A REVOLVED FACE HAS AN ANGLE (2026-12-11 report, Q4).
            # Face.Type answers plain "Face" for a cone, a torus and a sphere,
            # and Radius does not separate them: measured on B30 2026-12-11, a
            # cone's Radius RAISES while its Angle answers 360.0, a fillet's
            # torus raises on both, and a sphere (shaft of a semicircle) answers
            # Radius 20.0 with Angle raising. Reading Angle here is what lets the
            # census name the cone; it is read only when the face is curved and
            # only kept when it answers, so a cylinder (Angle raises) costs one
            # failed property read and nothing else.
            if "radius_mm" not in out:
                try:
                    out["angle_deg"] = round(float(measurable.Angle), 4)
                except Exception:               # noqa: BLE001 - torus/sphere
                    pass
            return out
        plane = values[3:12]
        if not any(abs(v) > 0 for v in plane):
            return out
        out["plane_origin"] = [round(v, 4) for v in plane[:3]]
        d1, d2 = plane[3:6], plane[6:9]
        normal = [d1[1] * d2[2] - d1[2] * d2[1],
                  d1[2] * d2[0] - d1[0] * d2[2],
                  d1[0] * d2[1] - d1[1] * d2[0]]
        length = math.sqrt(sum(c * c for c in normal))
        if length < 1e-12:
            return out
        out["normal"] = [round(c / length, 4) for c in normal]
        return out

    def _read_face_facts(self, spa: Any, cell: Any) -> dict[str, Any] | None:
        """Read full geometric + NLS facts for one face cell (for fingerprinting)."""
        try:
            facts: dict[str, Any] = {"type": str(cell.Type)}
        except Exception:  # noqa: BLE001
            return None
        nls = nls_of(cell)
        if nls:
            facts["nls"] = nls
            facts["created_by"] = nls_features(nls)
            facts["bounded_by"] = face_keys(nls)
        area = self._cell_measure(spa, cell, "Area")
        if area is not None:
            facts["area_mm2"] = round(area, 3)
        facts.update(self._face_geometry(spa, cell))
        facts["kind"] = self._face_kind(facts)[0]
        facts["fingerprint"] = face_fingerprint(facts)
        return facts

    def _resolve_face(self, args: dict[str, Any]) -> dict[str, Any]:
        """Resolve a face fingerprint, name, or geometric selector to current Face.N."""
        selector = args.get("selector")
        if selector is None or selector == "":
            raise ArgumentRejected(
                "catia_resolve_face requires 'selector' ('F:...' fingerprint, "
                "'Face.N', or geometric selector object).",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        body_name = args.get("body_name")
        document = args.get("document")
        return_all = bool(args.get("return_all", False))
        alias = args.get("alias")
        area_tol_pct = float(args.get("area_tolerance_pct", 2.0))
        pos_tol_mm = float(args.get("position_tolerance_mm", 0.5))
        normal_tol_deg = float(args.get("normal_tolerance_deg", 2.0))
        radius_tol_mm = float(args.get("radius_tolerance_mm", 0.1))

        self.conn.ensure_connected()
        part, document_name = self._target_part(document, activate=False)
        body = self._prepare_body(part)
        if body_name:
            try:
                body = part.Bodies.Item(body_name)
            except Exception:
                names = ", ".join(str(part.Bodies.Item(i).Name)
                                  for i in range(1, part.Bodies.Count + 1))
                raise ArgumentRejected(
                    f"No body named '{body_name}'. Top-level bodies: {names or 'none'}."
                )
        spa = self._topo_measure(part)
        candidates: list[dict[str, Any]] = []
        try:
            cells, _count = self._topology_cells("Face", body)
            for idx, cell in enumerate(cells, start=1):
                facts = self._read_face_facts(spa, cell)
                if facts is None:
                    continue
                facts["index"] = idx
                facts["name"] = f"Face.{idx}"
                candidates.append(facts)
        finally:
            self._clear_selection()

        matches: list[tuple[float, dict[str, Any]]] = []
        mode = "geometry"
        resolved_from_alias: str | None = None
        if is_face_alias(selector) or (isinstance(selector, dict) and selector.get("alias") and not selector.get("fingerprint")):
            alias_tok = selector["alias"] if isinstance(selector, dict) else selector
            resolved_from_alias, selector = resolve_face_alias(
                self.conn, str(alias_tok), document_name=document_name
            )
            mode = "alias"
        if isinstance(selector, str) and not is_face_fingerprint(selector):
            m = re.fullmatch(r"Face\.(\d+)", selector.strip(), re.I)
            if not m:
                raise ArgumentRejected(
                    f"Unrecognized face selector {selector!r}. Pass 'F:...' fingerprint, "
                    "'Face.N', or a geometric selector object.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            want_idx = int(m.group(1))
            mode = "name"
            for entry in candidates:
                if entry["index"] == want_idx:
                    matches.append((0.0, entry))
                    break
        elif is_face_fingerprint(selector) or (
            isinstance(selector, dict) and is_face_fingerprint(selector.get("fingerprint"))
        ):
            fp_token = str(selector["fingerprint"] if isinstance(selector, dict) else selector).strip()
            spec = parse_face_fingerprint(fp_token)
            if spec is None:
                raise ArgumentRejected(
                    f"Malformed face fingerprint {fp_token!r}. Expected 'F:<kind>|...'.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            mode = "fingerprint"
            for entry in candidates:
                ok, score = match_face_fingerprint(
                    spec,
                    entry,
                    area_tol_pct=area_tol_pct,
                    pos_tol_mm=pos_tol_mm,
                    normal_tol_deg=normal_tol_deg,
                    radius_tol_mm=radius_tol_mm,
                )
                if ok:
                    matches.append((score, entry))
        elif isinstance(selector, dict):
            for entry in candidates:
                if self._selector_hits(selector, entry):
                    matches.append((0.0, entry))
        else:
            raise ArgumentRejected(
                "selector must be a 'F:...' fingerprint, 'Face.N', or selector object.",
                code="BAD_ARGUMENT", stage="validate", modified=False)

        matches.sort(key=lambda item: item[0])
        matched_entries = [m[1] for m in matches]
        if not matches:
            return operation_result(
                tool="catia_resolve_face",
                ok=False,
                code="SELECTOR_NO_MATCH",
                message=f"No face matched {selector!r} across {len(candidates)} face(s).",
                data={"selector": selector, "matched": 0, "candidates": [], "faces_checked": len(candidates)},
                modified=False,
                next_actions=["Call catia_list_faces to refresh current face fingerprints."],
            )
        if len(matches) > 1 and not return_all:
            unique_by_parent = (
                mode == "fingerprint" and matches[0][0] + 0.04 < matches[1][0]
            )
            if not unique_by_parent:
                return operation_result(
                    tool="catia_resolve_face",
                    ok=False,
                    code="SELECTOR_AMBIGUOUS",
                    message=(
                        f"Selector {selector!r} matched {len(matches)} faces: "
                        + ", ".join(e["name"] for e in matched_entries[:8])
                    ),
                    data={
                        "selector": selector,
                        "matched": len(matches),
                        "candidates": matched_entries,
                    },
                    modified=False,
                    next_actions=["Tighten tolerances or pass return_all=true to inspect candidates."],
                )
        chosen = matched_entries[0]
        if alias:
            store = getattr(self.conn, "face_aliases", None)
            if not isinstance(store, dict):
                store = {}
                self.conn.face_aliases = store
            store[f"{document_name}::{str(alias).strip()}"] = chosen["fingerprint"]
        return success_result(
            "catia_resolve_face",
            f"Resolved {selector!r} -> {chosen['name']} ({chosen['fingerprint']}).",
            data={
                "resolved": chosen["name"],
                "index": chosen["index"],
                "fingerprint": chosen["fingerprint"],
                "mode": mode,
                "matched": len(matched_entries),
                "face": chosen,
                "candidates": matched_entries if return_all else [chosen],
                "alias": str(alias).strip() if alias else None,
                "resolved_from_alias": resolved_from_alias,
            },
            modified=False,
        )

    def _resolve_edge(self, args: dict[str, Any]) -> dict[str, Any]:
        """Resolve an edge fingerprint ('L...'), 'Edge.N', or dict to current Edge.N."""
        selector = args.get("selector")
        if selector is None or selector == "":
            raise ArgumentRejected(
                "catia_resolve_edge requires 'selector' ('L...' fingerprint, "
                "'Edge.N', or {'length_mm': ..., 'faces': [...]}).",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        body_name = args.get("body_name")
        document = args.get("document")
        return_all = bool(args.get("return_all", False))

        self.conn.ensure_connected()
        part, _document_name = self._target_part(document, activate=False)
        body = self._prepare_body(part)
        if body_name:
            try:
                body = part.Bodies.Item(body_name)
            except Exception:
                names = ", ".join(str(part.Bodies.Item(i).Name)
                                  for i in range(1, part.Bodies.Count + 1))
                raise ArgumentRejected(
                    f"No body named '{body_name}'. Top-level bodies: {names or 'none'}."
                )
        try:
            table = self._edge_table(body, lengths=True)
        finally:
            self._clear_selection()

        if not table:
            return operation_result(
                tool="catia_resolve_edge",
                ok=False,
                code="SELECTOR_NO_MATCH",
                message="The target body exposes no edges.",
                data={"selector": selector, "matched": 0, "candidates": []},
                modified=False,
            )

        index, faces, length = self._parse_edge_spec(selector)
        matched_rows: list[dict[str, Any]] = []
        if index is not None:
            if 1 <= index <= len(table):
                matched_rows = [table[index - 1]]
        else:
            want_faces = set(faces or [])
            for row in table:
                row_faces = set(row.get("bounded_by") or [])
                if want_faces and not want_faces.issubset(row_faces):
                    continue
                if length is not None:
                    row_len = row.get("length")
                    if row_len is None or abs(float(row_len) - float(length)) > 0.05:
                        continue
                matched_rows.append(row)
            if len(matched_rows) > 1 and length is not None:
                matched_rows.sort(key=lambda r: abs(float(r.get("length") or 0.0) - float(length)))

        def _row_view(row: dict[str, Any]) -> dict[str, Any]:
            row_len = row.get("length")
            return {
                "index": row["index"],
                "name": f"Edge.{row['index']}",
                "fingerprint": row.get("fingerprint"),
                "length_mm": round(float(row_len), 4) if row_len is not None else None,
                "bounded_by": list(row.get("bounded_by") or []),
            }

        views = [_row_view(r) for r in matched_rows]
        if not views:
            return operation_result(
                tool="catia_resolve_edge",
                ok=False,
                code="SELECTOR_NO_MATCH",
                message=f"No edge matched {selector!r} across {len(table)} edge(s).",
                data={"selector": selector, "matched": 0, "candidates": [], "edges_checked": len(table)},
                modified=False,
                next_actions=["Call catia_list_edges to refresh current edge fingerprints."],
            )
        if len(views) > 1 and not return_all:
            return operation_result(
                tool="catia_resolve_edge",
                ok=False,
                code="SELECTOR_AMBIGUOUS",
                message=(
                    f"Edge selector {selector!r} matched {len(views)} edges: "
                    + ", ".join(v["name"] for v in views[:8])
                ),
                data={"selector": selector, "matched": len(views), "candidates": views},
                modified=False,
                next_actions=["Include length_mm or pass return_all=true to inspect candidates."],
            )
        chosen = views[0]
        return success_result(
            "catia_resolve_edge",
            f"Resolved {selector!r} -> {chosen['name']} ({chosen['fingerprint']}).",
            data={
                "resolved": chosen["name"],
                "index": chosen["index"],
                "fingerprint": chosen["fingerprint"],
                "length_mm": chosen["length_mm"],
                "bounded_by": chosen["bounded_by"],
                "matched": len(views),
                "candidates": views if return_all else [chosen],
            },
            modified=False,
        )

    def _raw_topology_count(self, body: Any, kind: str) -> int | None:
        """Cells CATIA's search returns, construction geometry included."""
        sel = self.conn.hso
        try:
            sel.Clear()
            sel.Add(body)
            search_topology(sel, kind)
            return sel.Count
        except Exception:  # noqa: BLE001 - reported as null
            return None
        finally:
            try:
                sel.Clear()
            except Exception:
                pass

    def _attach_edge_points(self, part: Any, rows: list[dict[str, Any]],
                            edges: list[dict[str, Any]]) -> str | None:
        """Give each listed edge a coordinate that lies ON it.

        One measurement per edge, which is why it is opt-in: a 78-edge part pays
        78 SPA calls. Two fields come back, because one is not enough:

        * ``point_on_edge`` - the point ON the edge closest to the body's centre
          of gravity: the midpoint on a long edge (verified on B30 2026-10-25
          against a 60x40x40 box: all 12 edges came back exactly at their
          midpoint), but on a SHORT edge with the body's mass to one side it
          lands on an END, which is a vertex shared with its neighbours and is
          refused as an ambiguous anchor (measured 2026-12-02 on a 16 mm rib
          edge: (0, 47.5, 140) -> -11.5, the edge's own end).
        * ``point_at_mid`` - the middle of that edge, read from the edge object
          at 50 % of its length. 0.3.170 claimed no API reached the middle,
          which was wrong: what refuses on an edge REFERENCE is not what refuses
          on the edge object (see the note this returns). A closed rim has no
          middle and carries ``point_at_mid_unknown`` instead.
        There is no way to read an edge's own vertices through this API: a
        vertex reference answers 'GetPoint failed', so these are the routes to a
        coordinate.
        """
        spa = self._topo_measure(part)
        if spa is None:
            return "point_on_edge was not reported: SPAWorkbench is unavailable."
        try:
            from catia_mcp.tools.measurement import (  # noqa: PLC0415 - cycle
                read_measurable_array,
                read_min_distance_points,
            )
            body = self._prepare_body(part)
            body_ref = part.CreateReferenceFromObject(body)
            centre = read_measurable_array(
                self.conn.app, spa.GetMeasurable(body_ref), "GetCOG", 3)
        except Exception as exc:  # noqa: BLE001 - the listing still stands
            return f"point_on_edge was not reported: {exc}"

        probe = self._edge_probe_points(part)
        failures = 0
        mids: list[tuple[dict[str, Any], Any]] = []
        try:
            point_ref = probe.add(*centre)
            probe.update()
            # Re-enumerate AFTER the rebuild: the references held by the first
            # enumeration died when its selection was cleared, and every
            # coordinate here is measured against them.
            fresh = {entry["index"]: entry for entry in self._edge_table(body)}
            for entry, item in zip(rows, edges):
                source = fresh.get(entry["index"])
                if source is None:
                    failures += 1
                    item["point_on_edge_unknown"] = True
                    item["point_at_mid_unknown"] = (
                        "this edge could not be re-read after the rebuild")
                    continue
                try:
                    on_edge, _ = read_min_distance_points(
                        self.conn.app,
                        spa.GetMeasurable(source["cell"].Reference), point_ref)
                except Exception:  # noqa: BLE001 - one edge, not the listing
                    failures += 1
                    item["point_on_edge_unknown"] = True
                    item["point_at_mid_unknown"] = (
                        "the edge could not be measured against the probe point")
                    continue
                item["point_on_edge"] = [round(v, 4) for v in on_edge]
                item["distance_to_centre_mm"] = round(
                    sum((on_edge[i] - centre[i]) ** 2 for i in range(3)) ** 0.5, 3)
                # THE MIDDLE IS REACHABLE, and 0.3.170 said it was not. What
                # refuses on an edge REFERENCE (`GetCOG`, `GetPoint`,
                # `GetPointsOnCurve`) is not what refuses on the edge OBJECT:
                # `AddNewPointOnCurveFromPercent(edge, 0.5)` is the call
                # `samples` has used since 0.3.43, and it answers the true middle
                # of every OPEN edge. Measured on B30 2026-12-03: 12/12 straight
                # edges of a 30x30x20 block, and the 16 mm boss edge that put
                # point_on_edge on x=80.000 (its own END) came back at x=88.000,
                # which is the middle. A CLOSED rim has no 50 % - the padded
                # circle's two rims refused `UpdateObject` - so those carry
                # point_at_mid_unknown rather than an invented coordinate.
                try:
                    value = getattr(source["cell"], "Value", None) or source["cell"]
                    mid = probe.add_on_edge(value, 0.5)
                    # One update PER POINT: a closed rim that refuses would
                    # otherwise poison the rebuild for every other edge, the
                    # same reason `_attach_edge_samples` updates point by point.
                    part.UpdateObject(mid)
                except Exception as error:  # noqa: BLE001 - one edge
                    item["point_at_mid_unknown"] = str(error).splitlines()[0][:90]
                    continue
                mids.append((item, mid))
            if mids:
                from catia_mcp.tools.measurement import (  # noqa: PLC0415 - cycle
                    _BATCH_POINTS,
                )
                refs = [part.CreateReferenceFromObject(point)
                        for _item, point in mids]
                raw = self.conn.app.SystemService.Evaluate(
                    _BATCH_POINTS, 0, "catia_mcp_points", [spa, refs])
                values = [float(v) for v in raw]
                cursor = 0
                for item, _point in mids:
                    item["point_at_mid"] = [round(values[cursor + axis], 4)
                                            for axis in range(3)]
                    cursor += 3
        finally:
            probe.close()
        return self._edge_coords_note(failures)

    @staticmethod
    def _edge_coords_note(failures: int) -> str:
        """What the two coordinate fields mean, in the words the caller reads.

        Kept as a method so a test can pin the RUNTIME sentence, not only the
        schema: 0.3.170 shipped a note promising `point_at_mid` that the code
        never wrote, and the schema plus the note disagreed with each other for a
        release. Both are checked now.
        """
        note = (
            "point_on_edge is the point ON the edge closest to the BODY's centre "
            "of gravity: the midpoint on a long straight edge, but on a short one "
            "whose body mass sits to one side it can land on an END, which is a "
            "vertex shared with other edges and is refused as an ambiguous anchor "
            "(measured 2026-12-02 on a 16 mm boss edge: x=80.000, its own end, "
            "where the middle is x=88.000). point_at_mid is the middle of THAT "
            "edge, read from the edge itself at 50 % of its length - 12/12 straight "
            "edges of a 30x30x20 block on B30 2026-12-03, and the 16 mm boss edges "
            "above came back at x=88.000. It needs an OPEN edge: a closed rim (a "
            "hole's rim) has no middle, carries point_at_mid_unknown with CATIA's "
            "own words, and point_on_edge is the field to use there. Pass either "
            "back to catia_fillet / catia_chamfer as edge_anchors when the source "
            "data gives coordinates instead of Edge.N."
        )
        if failures:
            note += (f" {failures} edge(s) could not be measured and carry "
                     "point_on_edge_unknown instead.")
        return note

    def _attach_edge_samples(self, part: Any, rows: list[dict[str, Any]],
                             edges: list[dict[str, Any]],
                             samples: int) -> str | None:
        """N points spread along each listed edge, so a curve can be rebuilt.

        The 2026-11-13 report (13th round, P1-5) asked for this because ONE point
        per edge cannot reconstruct anything: its author had to recompute every
        contour from side files. The limit this was expected to hit is not the
        limit it met - measured on B30 2026-11-15, a topological edge DOES accept
        `AddNewPointOnCurveFromPercent`:
        12/12 edges of a padded plate, 18/18 once four corners were filleted
        (so arcs work too), and five points at 0/25/50/75/100 % of a 40 mm edge
        came back exactly 10.000 mm apart. What refuses is a CLOSED rim - the two
        rims of a padded circle went 0/2 - because a point-on-curve parameter
        needs a curve with two ends, the same matrix the engrave code measured.

        An edge that refuses is MARKED, not dropped: the listing still answers
        every other edge, and `samples_unavailable` says which one could not and
        why. Guessing a point that is not on the edge would be worse than saying
        so - a rebuilt contour from invented points is a profile the part never
        had.

        `UpdateObject` per point, not one `part.Update()` for the batch: a single
        closed rim would poison the rebuild for every other edge, and the whole
        call would report nothing.
        """
        try:
            from catia_mcp.tools.measurement import _BATCH_POINTS  # noqa: PLC0415
        except Exception:  # noqa: BLE001 - the listing still stands without it
            return "samples were not reported: the point reader is unavailable."
        spa = self._topo_measure(part)
        if spa is None:
            return ("samples were not reported: SPAWorkbench is unavailable, so a "
                    "coordinate cannot be read back.")
        ratios = [index / (samples - 1) for index in range(samples)]
        probe = self._edge_probe_points(part)
        refused = 0
        planned: list[tuple[dict[str, Any], list[Any]]] = []
        try:
            for entry, item in zip(rows, edges):
                source = entry["cell"]
                value = getattr(source, "Value", None) or source
                placed: list[Any] = []
                failure = ""
                for ratio in ratios:
                    try:
                        point = probe.add_on_edge(value, ratio)
                        part.UpdateObject(point)
                    except Exception as error:  # noqa: BLE001 - one edge
                        failure = str(error).splitlines()[0][:90]
                        break
                    placed.append(point)
                if failure:
                    refused += 1
                    item["samples_unavailable"] = failure
                    continue
                planned.append((item, placed))
            if planned:
                refs = [part.CreateReferenceFromObject(point)
                        for _item, placed in planned for point in placed]
                raw = self.conn.app.SystemService.Evaluate(
                    _BATCH_POINTS, 0, "catia_mcp_points", [spa, refs])
                values = [float(v) for v in raw]
                cursor = 0
                for item, placed in planned:
                    item["samples_mm"] = [
                        [round(values[cursor + 3 * index + axis], 4)
                         for axis in range(3)]
                        for index in range(len(placed))]
                    item["sample_ratios"] = [round(r, 4) for r in ratios]
                    cursor += 3 * len(placed)
        finally:
            probe.close()
        note = (
            f"samples_mm holds {samples} points spread evenly along each edge "
            "(ratios in sample_ratios), measured on the edge itself - enough to "
            "rebuild the curve instead of only locating it. It works on OPEN "
            "edges: straight AND arc, measured on B30 2026-11-15, 18/18 on a "
            "filleted plate. It does NOT work on a CLOSED rim (a hole's rim: 0/2 "
            "on a padded circle) - a point-on-curve parameter needs a curve with "
            "two ends - and such an edge carries 'samples_unavailable' with "
            "CATIA's own words instead of invented points."
        )
        if refused:
            note += (f" {refused} of {len(rows)} edge(s) refused and carry "
                     "samples_unavailable; their point_on_edge (if asked for) is "
                     "still valid.")
        return note

    @staticmethod
    def _bounded_by_flags(faces: list[str]) -> dict[str, Any]:
        """Mark an edge whose fingerprint names fewer than two bounding faces.

        A solid edge is bounded by two faces, so one is an incomplete record
        rather than a strange part - and that missing face is the whole question
        behind "is this edge bounded by three or more faces", which is what a
        fillet refusal turns on. Reported 2026-11-13 (P2-2): a hole rim came back
        as 'Sketch.5;1' alone, and nothing said the list was short.
        """
        if len(faces) < 2:
            return {"bounded_by_incomplete": True}
        return {}

    def _list_edges(self, min_length: float | None = None,
                    max_length: float | None = None,
                    faces: list[str] | None = None,
                    offset: int = 0, limit: int = 0,
                    include_nls: bool = True,
                    coords: bool = False,
                    samples: int = 0) -> str:
        """List solid edges, filterable and pageable, with a stable fingerprint.

        The fingerprint is the point: ``Edge.N`` moves when the topology changes,
        the pair of bounding faces plus the length does not. Feed it back to
        catia_fillet / catia_chamfer instead of an index and the "fillet one,
        re-list everything, fillet the next" loop disappears.

        A part with 67 edges produced ~50 000 characters of NLS text per call
        (reported 2026-10-23), so ``include_nls=False`` and the paging arguments
        exist for exactly that case.
        """
        # A typo here costs N points per edge to discover otherwise, and the
        # number of points is the one thing this call cannot take back.
        try:
            samples = int(samples or 0)
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"samples has to be a whole number of points per edge; got "
                f"{samples!r}. 0 (the default) reports no samples. Nothing was "
                "read.", code="BAD_ARGUMENT", stage="validate")
        if samples and samples < 2:
            raise ArgumentRejected(
                f"samples={samples} cannot describe an edge: two points are the "
                "minimum (its two ends). Pass 2 or more, or leave it out. Nothing "
                "was read.", code="BAD_ARGUMENT", stage="validate")
        if samples > 50:
            raise ArgumentRejected(
                f"samples={samples} is more than this will place per edge: every "
                "point is a real object in a scratch set and a rebuild of its own, "
                "so 50 is the ceiling. Nothing was read.",
                code="BAD_ARGUMENT", stage="validate")
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)

        table: list[dict[str, Any]] | None = None
        raw_total: int | None = None
        used_batch_sweep = False
        try:
            if not coords and not samples:
                spa = self._topo_measure(part)
                sel = self.conn.hso
                for attempt in (1, 2):
                    sel.Clear()
                    sel.Add(body)
                    search_topology(sel, "Edge")
                    sweep = _batch_edge_sweep(
                        getattr(self.conn, "app", None), sel, spa, read_lengths=True
                    )
                    if sweep is None:
                        break
                    r_total, b_rows = sweep
                    if attempt == 1 and len(b_rows) <= 1 and r_total >= 8:
                        continue
                    raw_total = r_total
                    table = b_rows
                    used_batch_sweep = True
                    break
            if table is None:
                table = self._edge_table(body)
        except Exception as e:
            return operation_result(
                tool="catia_list_edges",
                ok=False,
                code="TOPOLOGY_ENUMERATION_FAILED",
                message=f"Could not enumerate edges: {e}. Use CATIA selection to identify edge names.",
                data={},
                modified=False,
            )
        finally:
            self._clear_selection()

        total = len(table)
        if not used_batch_sweep:
            raw_total = self._raw_topology_count(body, "Edge")
        wanted = [f for f in (faces or []) if f]
        rows = table
        if wanted:
            rows = [e for e in rows if set(wanted) <= set(e["bounded_by"])]
        if min_length is not None:
            rows = [e for e in rows if e["length"] is None or e["length"] >= min_length]
        if max_length is not None:
            rows = [e for e in rows if e["length"] is None or e["length"] <= max_length]
        matched = len(rows)
        if offset:
            rows = rows[offset:]
        if limit and limit > 0:
            rows = rows[:limit]

        if samples and rows and len(rows) * samples > 400:
            raise ArgumentRejected(
                f"that is {len(rows)} edge(s) x {samples} point(s) = "
                f"{len(rows) * samples} scratch points, above the 400 this will "
                "place in one call. Narrow with min_length / faces, page with "
                "offset+limit, or ask for fewer samples per edge. Nothing was "
                "read.", code="TOO_MANY_SAMPLES", stage="validate",
                data={"edges": len(rows), "samples": samples})

        edges = []
        points_on_edges: list[tuple[dict[str, Any], list[float]]] = []
        for entry in rows:
            item: dict[str, Any] = {
                "index": entry["index"],
                "name": entry["name"],
                "fingerprint": entry["fingerprint"],
                "bounded_by": entry["bounded_by"],
            }
            if entry.get("type"):
                item["type"] = str(entry["type"])
            elif "cell" in entry:
                try:
                    item["type"] = str(entry["cell"].Type)
                except Exception:
                    pass
            if entry["length"] is None:
                # SPA hands back a placeholder rather than raising for topology
                # it cannot resolve, so "unknown" has to be said out loud.
                item["length_unknown"] = True
            else:
                item["length_mm"] = round(entry["length"], 4)
            # A REAL EDGE HAS TWO BOUNDING FACES. When the fingerprint names
            # one, the list is incomplete rather than the part being odd - and
            # that missing face is exactly what tells a caller whether the edge
            # carries three or more faces, which is why a fillet refuses it.
            # Reported 2026-11-13 (P2-2) on a hole rim that came back as
            # "Sketch.5;1" alone. Saying it beats letting the field look complete.
            item.update(self._bounded_by_flags(entry["bounded_by"]))
            if include_nls and entry.get("nls"):
                item["nls"] = entry["nls"]
                item["created_by"] = nls_features(entry["nls"])
            edges.append(item)

        coordinates_note = None
        if coords and rows:
            coordinates_note = self._attach_edge_points(part, rows, edges)
        samples_note = None
        if samples and rows:
            samples_note = self._attach_edge_samples(part, rows, edges, samples)

        if not edges:
            empty_payload = {
                "count": 0, "total": total,
                "hint": "No edge matched the filter.",
                "edges": [],
            }
            return success_result(
                "catia_list_edges",
                f"No edge matched the filter (total={total}).",
                data=empty_payload,
                modified=False,
            )
        payload: dict[str, Any] = {
            "count": len(edges),
            "matched": matched,
            "total": total,
            "raw_total": raw_total,
            "offset": offset,
            # The fingerprint survives renumbering; 'name' does not. Say it in
            # the payload, because that is where the caller will look.
            "note": ("Pass 'fingerprint' (or {\"length_mm\":..., \"faces\":[...]}) to "
                     "catia_fillet / catia_chamfer instead of 'name': Edge.N is "
                     "renumbered by every feature that changes the topology."),
            "edges": edges,
        }
        if coordinates_note:
            payload["coordinates"] = coordinates_note
        if samples_note:
            payload["samples"] = samples_note
        if raw_total is not None and raw_total != total:
            # Same sentence as catia_measure_topology: one definition of "edge of
            # the solid", so an acceptance script cannot get 109 from one tool and
            # 101 from the other (reported three releases running).
            payload["excluded"] = {
                "total": raw_total - total,
                "raw_total": raw_total,
                "reason": ("consumed sketch wires and datum-plane borders, which the "
                           "Edge search also returns; 'total' and Edge.N count only "
                           "the solid's own edges"),
            }
        return success_result(
            "catia_list_edges",
            f"{len(edges)} edge(s) returned (matched={matched}, total={total}).",
            data=payload,
            modified=False,
        )
