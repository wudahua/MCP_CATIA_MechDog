"""Edge anchor resolution, fingerprint matching, and fillet/chamfer dispatch helpers."""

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

_BATCH_EDGE_SWEEP = (
    # Enumerate solid edges, filter construction geometry, read Type/NLS and
    # optionally SPA Length inside ONE CATScript call (avoids ~5 COM roundtrips
    # per edge; measured 4-6 min on a 1,514-edge baseplate in Python loop).
    "Public Function catia_mcp_edge_sweep(sel, spa, read_lengths)\n"
    "    Dim i, n, out(), kept, name, head, skip, etype, L\n"
    "    n = sel.Count\n"
    "    ReDim out(2 + 3 * n)\n"
    "    kept = 0\n"
    "    On Error Resume Next\n"
    "    For i = 1 To n\n"
    "        Err.Clear\n"
    "        name = \"\"\n"
    "        name = sel.Item(i).Value.Name\n"
    "        head = name\n"
    "        If InStr(name, \":\") > 0 Then head = Left(name, InStr(name, \":\") - 1)\n"
    "        skip = False\n"
    "        If InStr(head, \"Wire\") > 0 Then skip = True\n"
    "        If InStr(head, \"Border\") > 0 Then skip = True\n"
    "        If InStr(name, \"Brp:(GSMPlane.\") > 0 Then skip = True\n"
    "        If Not skip Then\n"
    "            etype = \"\"\n"
    "            etype = sel.Item(i).Type\n"
    "            L = -1.0\n"
    "            If read_lengths <> 0 Then\n"
    "                Err.Clear\n"
    "                L = spa.GetMeasurable(sel.Item(i).Reference).Length\n"
    "                If Err.Number <> 0 Then L = -1.0\n"
    "            End If\n"
    "            out(2 + 3 * kept) = CStr(etype)\n"
    "            out(2 + 3 * kept + 1) = CStr(name)\n"
    "            out(2 + 3 * kept + 2) = CDbl(L)\n"
    "            kept = kept + 1\n"
    "        End If\n"
    "    Next\n"
    "    out(0) = n\n"
    "    out(1) = kept\n"
    "    catia_mcp_edge_sweep = out\n"
    "End Function\n"
)

_BATCH_EDGE_LENGTHS = (
    "Public Function catia_mcp_edge_lengths(spa, refs)\n"
    "    Dim i, n, out(), L\n"
    "    n = UBound(refs) + 1\n"
    "    ReDim out(n - 1)\n"
    "    On Error Resume Next\n"
    "    For i = 0 To n - 1\n"
    "        Err.Clear\n"
    "        L = -1.0\n"
    "        L = spa.GetMeasurable(refs(i)).Length\n"
    "        If Err.Number <> 0 Then L = -1.0\n"
    "        out(i) = CDbl(L)\n"
    "    Next\n"
    "    catia_mcp_edge_lengths = out\n"
    "End Function\n"
)


def _primary_face_keys(nls: str) -> list[str]:
    """Extract only the primary face key(s) from a Face NLS string.

    Cap faces include adjacent walls after ``;AtLeastOneNoSharedIncluded:(...)``
    inside ``Face:(...)``; returning all ``Brp:`` tokens lets a cap face
    overwrite an adjacent wall's normal in smooth-seam filtering.
    """
    text = nls or ""
    marker = "Face:("
    start = text.find(marker)
    if start < 0:
        return face_keys(text)
    pos = start + len(marker)
    depth = 0
    end = len(text)
    for i in range(pos, len(text)):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                end = i
                break
            depth -= 1
        elif ch == ";" and depth == 0:
            end = i
            break
    return face_keys(text[pos:end])


def _valid_edge_length(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0.0 or value > 1e5:
        return None
    return value


_SEAM_FACE_GEOM_VBS = (
    "Public Function catia_mcp_seam_face_geom(m)\n"
    "    Dim out(11), p(8), d(2), i\n"
    "    For i = 0 To 11 : out(i) = 0.0 : Next\n"
    "    out(0) = -1\n"
    "    out(1) = 0\n"
    "    On Error Resume Next\n"
    "    out(0) = m.GeometryName\n"
    "    If out(0) = 7 Then\n"
    "        Err.Clear\n"
    "        m.GetPlane p\n"
    "        If Err.Number = 0 Then\n"
    "            out(1) = 1\n"
    "            For i = 0 To 8 : out(2 + i) = p(i) : Next\n"
    "        End If\n"
    "    ElseIf out(0) = 4 Then\n"
    "        Err.Clear\n"
    "        m.GetDirection d\n"
    "        If Err.Number = 0 Then\n"
    "            out(1) = 2\n"
    "            out(2) = d(0) : out(3) = d(1) : out(4) = d(2)\n"
    "            out(5) = m.Radius\n"
    "            If Err.Number <> 0 Then out(5) = 0.0\n"
    "        End If\n"
    "    End If\n"
    "    catia_mcp_seam_face_geom = out\n"
    "End Function\n"
)


def _unit3_tuple(vec: list[float] | tuple[float, ...]) -> tuple[float, float, float] | None:
    if len(vec) != 3:
        return None
    mag = math.sqrt(vec[0] * vec[0] + vec[1] * vec[1] + vec[2] * vec[2])
    if not math.isfinite(mag) or mag <= 1e-12:
        return None
    return (vec[0] / mag, vec[1] / mag, vec[2] / mag)


def _surface_normal_at_point(
    geom: dict[str, Any],
    point_mm: list[float] | tuple[float, ...],
) -> tuple[float, float, float] | None:
    """Return a unit normal vector for a plane or cylinder face at ``point_mm``."""
    kind = geom.get("kind")
    if kind == "plane":
        return _unit3_tuple(geom["normal"])
    if kind == "cylinder":
        axis_pt = geom["point"]
        axis_dir = _unit3_tuple(geom["direction"])
        if axis_dir is None:
            return None
        vx = float(point_mm[0]) - float(axis_pt[0])
        vy = float(point_mm[1]) - float(axis_pt[1])
        vz = float(point_mm[2]) - float(axis_pt[2])
        proj = vx * axis_dir[0] + vy * axis_dir[1] + vz * axis_dir[2]
        rx = vx - proj * axis_dir[0]
        ry = vy - proj * axis_dir[1]
        rz = vz - proj * axis_dir[2]
        return _unit3_tuple((rx, ry, rz))
    return None


def is_smooth_tangent_seam_faces(
    geom_a: dict[str, Any] | None,
    geom_b: dict[str, Any] | None,
    anchor_pt_mm: list[float] | tuple[float, ...],
    *,
    cos_tol: float = 0.9994,
) -> bool:
    """Return True if two adjacent faces meet smoothly (G1 ~180 deg) at ``anchor_pt_mm``.

    Matches the cross-kernel SW v0.36.4 / FreeCAD v0.6.3 threshold
    ``|dot(n_a, n_b)| >= 0.9994`` (~2 deg tolerance). Returns False when either
    surface normal cannot be evaluated cleanly so sharp edges are never dropped.
    """
    if not geom_a or not geom_b:
        return False
    na = _surface_normal_at_point(geom_a, anchor_pt_mm)
    nb = _surface_normal_at_point(geom_b, anchor_pt_mm)
    if na is None or nb is None:
        return False
    dot_val = abs(na[0] * nb[0] + na[1] * nb[1] + na[2] * nb[2])
    return dot_val >= cos_tol


def _batch_edge_sweep(
    app: Any,
    sel: Any,
    spa: Any,
    *,
    read_lengths: bool = True,
) -> tuple[int, list[dict[str, Any]]] | None:
    """Return ``(raw_total, rows)`` from one CATScript pass, or None on fallback."""
    if app is None:
        return None
    try:
        sel_count = int(sel.Count)
    except Exception:  # noqa: BLE001
        return None
    if sel_count <= 0:
        return 0, []
    do_len = 1 if (read_lengths and spa is not None) else 0
    spa_arg = spa if do_len else sel
    try:
        raw = app.SystemService.Evaluate(
            _BATCH_EDGE_SWEEP, 0, "catia_mcp_edge_sweep", [sel, spa_arg, do_len]
        )
        seq = list(raw)
        if len(seq) < 2:
            return None
        raw_total = int(seq[0])
        kept = int(seq[1])
        if len(seq) < 2 + 3 * kept:
            return None
    except Exception:  # noqa: BLE001
        return None

    rows: list[dict[str, Any]] = []
    for k in range(kept):
        base = 2 + 3 * k
        etype = str(seq[base] or "")
        nls = str(seq[base + 1] or "")
        faces = face_keys(nls)
        length = _valid_edge_length(seq[base + 2]) if do_len else None
        index = k + 1
        rows.append({
            "index": index,
            "name": f"Edge.{index}",
            "type": etype,
            "nls": nls,
            "bounded_by": faces,
            "length": length,
            "fingerprint": edge_fingerprint(faces, length) if read_lengths else None,
        })
    return raw_total, rows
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


class PartDesignDressupAnchorsMixin:
    def _read_seam_face_geom(self, spa: Any, cell: Any) -> dict[str, Any] | None:
        app = getattr(self.conn, "app", None)
        if app is None or spa is None:
            return None
        try:
            m = spa.GetMeasurable(cell.Reference)
            raw = app.SystemService.Evaluate(
                _SEAM_FACE_GEOM_VBS, 0, "catia_mcp_seam_face_geom", [m]
            )
            vals = [0.0 if v is None else float(v) for v in raw]
        except Exception:  # noqa: BLE001
            return None
        if len(vals) < 11:
            return None
        flag = int(round(vals[1]))
        if flag == 1:
            ux, uy, uz = vals[5], vals[6], vals[7]
            vx, vy, vz = vals[8], vals[9], vals[10]
            n = _unit3_tuple((uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx))
            if n is not None:
                return {"kind": "plane", "normal": n}
        elif flag == 2:
            d = _unit3_tuple((vals[2], vals[3], vals[4]))
            radius_mm = float(vals[5]) if vals[5] > 1e-6 else 0.0
            if d is not None:
                return {"kind": "cylinder", "direction": d, "radius_mm": radius_mm}
        return None

    def _probe_plane_cyl_tangent(
        self,
        part: Any,
        body: Any,
        spa: Any,
        plane_geom: dict[str, Any],
        cyl_geom: dict[str, Any],
        cyl_cell: Any,
        anchor_pt_mm: list[float] | tuple[float, ...],
    ) -> bool:
        """Measure whether a plane & cylinder meet tangentially (G1 ~180 deg) at ``anchor_pt_mm``.

        A cylinder tangent to a plane satisfies ``dot(n_plane, axis_dir) == 0``
        AND departs quadratically along the in-plane tangent perpendicular to
        the axis (``d(t) ~ t^2 / (2R)``). A sharp secant intersection departs
        linearly (``d(t) ~ t * sin(phi)``).
        """
        np_v = plane_geom.get("normal")
        ad_v = cyl_geom.get("direction")
        if not np_v or not ad_v:
            return False
        if abs(np_v[0] * ad_v[0] + np_v[1] * ad_v[1] + np_v[2] * ad_v[2]) > 0.035:
            return False
        t_v = _unit3_tuple((
            np_v[1] * ad_v[2] - np_v[2] * ad_v[1],
            np_v[2] * ad_v[0] - np_v[0] * ad_v[2],
            np_v[0] * ad_v[1] - np_v[1] * ad_v[0],
        ))
        if t_v is None:
            return False
        r_mm = float(cyl_geom.get("radius_mm") or 0.0)
        step = min(0.25, max(0.02, r_mm * 0.06)) if r_mm > 0.0 else 0.05
        # True tangent departure at step t is ~ t^2/(2R); cap at 0.06 * step (~3.4 deg)
        # plus small slack for chordal precision.
        tol = max(0.002, step * 0.06)
        probe = self._edge_probe_points(part, body)
        try:
            ref_plus = probe.add(
                anchor_pt_mm[0] + step * t_v[0],
                anchor_pt_mm[1] + step * t_v[1],
                anchor_pt_mm[2] + step * t_v[2],
            )
            ref_minus = probe.add(
                anchor_pt_mm[0] - step * t_v[0],
                anchor_pt_mm[1] - step * t_v[1],
                anchor_pt_mm[2] - step * t_v[2],
            )
            probe.update()
            m_cyl = spa.GetMeasurable(cyl_cell.Reference)
            d_plus = float(m_cyl.GetMinimumDistance(ref_plus))
            d_minus = float(m_cyl.GetMinimumDistance(ref_minus))
            return min(d_plus, d_minus) <= tol
        except Exception:  # noqa: BLE001
            return False
        finally:
            probe.close()

    def _filter_smooth_tangent_seams(
        self,
        body: Any,
        labels: list[str],
        refs: list[Any],
        lengths: list[float | None],
        records: list[dict[str, Any]],
        *,
        cos_tol: float = 0.9994,
    ) -> tuple[list[str], list[Any], list[float | None], list[dict[str, Any]]]:
        """Filter out 180-deg G1 smooth tangent seam edges prior to filleting (CATIA-1)."""
        if not labels:
            return labels, refs, lengths, []
        part = self.conn.get_active_part()
        spa = self._topo_measure(part)
        if spa is None:
            return labels, refs, lengths, []
        matched_recs = [r for r in records if r.get("status") == "matched"]
        if len(matched_recs) != len(labels):
            return labels, refs, lengths, []

        wanted_keys: set[str] = set()
        for r in matched_recs:
            fb = r.get("bounded_by") or []
            if len(fb) == 2:
                wanted_keys.update(fb)
        if not wanted_keys:
            return labels, refs, lengths, []

        face_geom_by_key: dict[str, dict[str, Any]] = {}
        face_cell_by_key: dict[str, Any] = {}
        try:
            f_cells = topology_cells(self.conn, body, "Face")
        except Exception:  # noqa: BLE001
            return labels, refs, lengths, []
        for fc in f_cells:
            keys = set(_primary_face_keys(nls_of(fc))) & wanted_keys
            if not keys:
                continue
            geom = self._read_seam_face_geom(spa, fc)
            if geom is not None:
                for k in keys:
                    face_geom_by_key[k] = geom
                    face_cell_by_key[k] = fc
            if len(face_geom_by_key) >= len(wanted_keys):
                break

        kept_labels: list[str] = []
        kept_refs: list[Any] = []
        kept_lengths: list[float | None] = []
        filtered: list[dict[str, Any]] = []
        for idx, (lbl, ref, rec) in enumerate(zip(labels, refs, matched_recs)):
            lng = lengths[idx] if idx < len(lengths) else None
            fb = rec.get("bounded_by") or []
            anchor = rec.get("anchor")
            is_smooth = False
            if (
                len(fb) == 2
                and isinstance(anchor, (list, tuple))
                and len(anchor) == 3
                and face_cell_by_key.get(fb[0]) is not face_cell_by_key.get(fb[1])
            ):
                ga = face_geom_by_key.get(fb[0])
                gb = face_geom_by_key.get(fb[1])
                if ga and gb:
                    ka, kb = ga.get("kind"), gb.get("kind")
                    if ka == "plane" and kb == "plane":
                        is_smooth = is_smooth_tangent_seam_faces(ga, gb, anchor, cos_tol=cos_tol)
                    elif ka == "plane" and kb == "cylinder":
                        is_smooth = self._probe_plane_cyl_tangent(
                            part, body, spa, ga, gb, face_cell_by_key[fb[1]], anchor
                        )
                    elif ka == "cylinder" and kb == "plane":
                        is_smooth = self._probe_plane_cyl_tangent(
                            part, body, spa, gb, ga, face_cell_by_key[fb[0]], anchor
                        )
            if is_smooth:
                filtered.append({
                    "edge": rec.get("edge") or lbl,
                    "fingerprint": rec.get("fingerprint"),
                    "anchor": list(anchor),
                    "reason": "smooth_g1_tangent_seam",
                })
                continue
            kept_labels.append(lbl)
            kept_refs.append(ref)
            kept_lengths.append(lng)
        return kept_labels, kept_refs, kept_lengths, filtered

    def _edge_probe_points(self, part: Any,
                           body: Any = None) -> "_ProbePoints":
        """Scratch points for "which edge is this coordinate on" questions."""
        return _ProbePoints(self.conn, part, body)

    def _anchors_to_edges(
        self, body: Any, anchors: list[list[float]], tol: float,
        on_miss: str = "fail", sweep: float | None = None,
        lengths_out: list[float | None] | None = None,
        records_out: list[dict[str, Any]] | None = None,
        hints: list[dict[str, Any]] | None = None,
    ) -> tuple[list[str], list[Any], str, list[dict[str, Any]]]:
        """Map anchor coordinates to edges by minimum distance.

        Measured on B30 2026-10-25: ``Measurable.GetMinimumDistance`` accepts a
        POINT REFERENCE (it rejects a Measurable with "type mismatch"), so a
        coordinate becomes an edge index without ever moving the mouse. The
        distance is reported for every anchor - an anchor that lands 0.4 mm from
        the edge the caller meant looks identical to a correct one if the reply
        only says "fillet created".

        Anything that is not a single unambiguous match is refused rather than
        guessed: a fillet on the wrong edge is a legal feature nobody asked for.
        Every bad anchor is listed at once, not just the first: twenty anchors
        with one wrong coordinate used to cost one round trip per bad anchor, and
        the report that hit it collapsed twenty anchors to nine by hand because
        the tool would only complain about one at a time (reported 2026-10-26).
        ``on_miss="skip"`` fillets the anchors that do match and reports the rest.
        """
        part = self.conn.get_active_part()
        spa = self._topo_measure(part)
        if spa is None:
            raise CodedError(
                "SPAWorkbench is not available, so edge anchors cannot be "
                "measured. Use Edge.N or a fingerprint from catia_list_edges.",
                code="UNSUPPORTED_CAPABILITY",
                stage="validate",
                modified=False,
                next_actions=[
                    "Address the edges as 'Edge.N' or as a fingerprint from "
                    "catia_list_edges - anchors need SPAWorkbench, which this "
                    "session does not expose",
                ],
            )
        # NO LENGTHS HERE: the measurables below are the expensive part and
        # they answer Length too, so asking the table for lengths as well would
        # pay for the same 53-ms-per-edge pass twice (see _edge_table).
        table = self._edge_table(body, lengths=False)
        if not table:
            raise PreconditionRejected("The active body has no edges to fillet yet.")
        measurables = []
        for entry in table:
            try:
                measured = spa.GetMeasurable(entry["cell"].Reference)
                entry["measurable"] = measured
                measurables.append(measured)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"Could not measure {entry['name']}: {exc}"
                ) from exc

        labels: list[str] = []
        refs: list[Any] = []
        matches: list[int] = []
        report: list[str] = []
        missed: list[dict[str, Any]] = []
        ambiguous: list[dict[str, Any]] = []
        seen: set[int] = set()

        def describe(entry: dict[str, Any]) -> dict[str, Any]:
            """Fill the length and the fingerprint of one row, once.

            Both are needed by the reply now: the sentence quotes the
            fingerprint (so the caller can address the edge without another
            30-second listing) and the ratio needs the length. The measurable is
            already in hand from the sweep above, so this is a property read.
            """
            if entry["length"] is None:
                entry["length"] = self._cell_measure(
                    spa, entry["cell"], "Length",
                    measurable=entry.get("measurable"))
            if not entry.get("fingerprint"):
                entry["fingerprint"] = edge_fingerprint(entry["bounded_by"],
                                                        entry["length"])
            return entry

        probe = self._edge_probe_points(part, body)
        point_refs: dict[int, Any] = {}
        try:
            # ALL THE POINTS FIRST, ONE UPDATE. One rebuild per anchor is what
            # made a twenty-anchor fillet rebuild a whole part twenty times
            # (2026-11-19 report, P1-4). The points are independent scratch
            # objects, so one update after the last one is enough for all of them.
            indexed: list[tuple[int, list[float]]] = []
            for position, anchor in enumerate(anchors):
                if len(anchor) != 3:
                    raise ArgumentRejected(
                        f"Each edge anchor must be [x, y, z]; got {anchor!r}."
                    )
                point_refs[position] = probe.add(*anchor)
                indexed.append((position, anchor))
            probe.update()
            for position, anchor in indexed:
                point_ref = point_refs[position]
                dists: list[tuple[float, int]] = []
                for i, measurable in enumerate(measurables):
                    try:
                        dists.append((float(measurable.GetMinimumDistance(point_ref)), i))
                    except Exception:  # noqa: BLE001 - one edge, not the call
                        continue
                dists.sort()
                if not dists:
                    raise PreconditionRejected(
                        f"No edge of the body could be measured against anchor "
                        f"{anchor}."
                    )
                best_distance, best_index = dists[0]
                entry = table[best_index]
                if best_distance > tol:
                    # One length, because the caller's next move is to aim at
                    # this edge: the measurable is already in hand, so this is a
                    # property read, not another 53 ms pass.
                    describe(entry)
                    miss = {
                        "anchor": [round(float(v), 6) for v in anchor],
                        "nearest_edge": entry["name"],
                        "nearest_length_mm": (
                            None if entry["length"] is None else
                            round(entry["length"], 4)),
                        "nearest_fingerprint": entry.get("fingerprint"),
                        "bounded_by": list(entry["bounded_by"]),
                        "distance_mm": round(best_distance, 4),
                        "status": "missed",
                    }
                    missed.append(miss)
                    if records_out is not None:
                        records_out.append(dict(miss))
                    continue
                near = [d for d in dists[1:]
                        if d[0] <= tol and abs(d[0] - best_distance) < 1e-6]
                hint = hints[position] if (hints and position < len(hints) and isinstance(hints[position], dict)) else None
                if near and hint and (hint.get("adjacent_normals") or hint.get("full_loop")):
                    # Disambiguate coincident candidate edges using adjacent_normals / full_loop hints (RFC-004 P0-4).
                    cand_indices = [best_index] + [ci for _, ci in near]
                    want_normals = hint.get("adjacent_normals") or []
                    face_normals_cache: dict[str, tuple[float, float, float]] = {}
                    if want_normals:
                        try:
                            needed_keys: set[str] = set()
                            for ci in cand_indices:
                                needed_keys.update(table[ci].get("bounded_by") or [])
                            for fc in topology_cells(self.conn, body, "Face"):
                                ks = set(_primary_face_keys(nls_of(fc))) & needed_keys
                                if not ks:
                                    continue
                                fg = self._read_seam_face_geom(spa, fc)
                                if fg and fg.get("kind") == "plane" and isinstance(fg.get("normal"), (list, tuple)):
                                    nv = fg["normal"]
                                    mag = (nv[0] ** 2 + nv[1] ** 2 + nv[2] ** 2) ** 0.5
                                    if mag > 1e-9:
                                        un = (nv[0] / mag, nv[1] / mag, nv[2] / mag)
                                        for k in ks:
                                            face_normals_cache[k] = un
                        except Exception:  # noqa: BLE001
                            pass

                    def _hint_score(ci: int) -> tuple[int, int]:
                        ent = table[ci]
                        loop_score = 1 if (hint.get("full_loop") and str(ent.get("type") or "").lower().find("edge") >= 0) else 0
                        norm_score = 0
                        if want_normals:
                            fb = ent.get("bounded_by") or []
                            for wn in want_normals:
                                if any(
                                    k in face_normals_cache
                                    and abs(
                                        face_normals_cache[k][0] * wn[0]
                                        + face_normals_cache[k][1] * wn[1]
                                        + face_normals_cache[k][2] * wn[2]
                                    ) >= 0.90
                                    for k in fb
                                ):
                                    norm_score += 1
                        return (norm_score, loop_score)

                    scored = sorted(((_hint_score(ci), ci) for ci in cand_indices), key=lambda x: x[0], reverse=True)
                    if scored[0][0] > scored[1][0]:
                        best_index = scored[0][1]
                        entry = table[best_index]
                        near = []
                if near:
                    record = {
                        "anchor": [round(float(v), 6) for v in anchor],
                        "candidates": [entry["name"]] + [table[i]["name"] for _, i in near],
                        "candidate_fingerprints": [describe(entry).get("fingerprint")]
                        + [describe(table[i]).get("fingerprint") for _, i in near],
                        "distance_mm": round(best_distance, 4),
                        "status": "ambiguous",
                    }
                    ambiguous.append(record)
                    if records_out is not None:
                        records_out.append(dict(record))
                    continue
                if best_index in seen:
                    report.append(
                        f"Anchor {anchor} -> {entry['name']} @ {best_distance:.4f} mm "
                        "(already selected by an earlier anchor; not added twice)"
                    )
                    continue
                seen.add(best_index)
                matches.append(best_index)
                describe(entry)
                report.append(
                    f"Anchor {anchor} -> {entry['name']} "
                    f"({entry['fingerprint']}) @ {best_distance:.4f} mm")
                if records_out is not None:
                    records_out.append({
                        "anchor": [round(float(v), 6) for v in anchor],
                        "edge": entry["name"],
                        "fingerprint": entry.get("fingerprint"),
                        "length_mm": (None if entry["length"] is None
                                      else round(entry["length"], 4)),
                        "bounded_by": list(entry["bounded_by"]),
                        "distance_mm": round(best_distance, 4),
                        "status": "matched",
                    })
        finally:
            # The probe set is deleted here. Its points are scratch objects in a
            # throwaway geometrical set; the solid's topology is untouched, and
            # the edge references above keep working afterwards (measured on B30
            # 2026-11-19 - see the note where they are taken).
            probe.close()

        trouble = self._anchor_trouble_text(missed, ambiguous, tol)
        if trouble and missed:
            trouble += self._fillet_gap_hint(body, missed)
        if trouble and on_miss != "skip":
            # The candidates travel in `data` as well as in the sentence: a caller
            # correcting coordinates by hand reads the sentence, a caller
            # re-matching them (catia_list_edges + a second call) needs the names
            # and the distances as fields. Without them the 2026-11-17 report had
            # to re-list every edge of the body to find out which one the anchor
            # was 3.22 mm from.
            raise ArgumentRejected(
                trouble + ". Nothing was filleted - the whole batch is refused so "
                "that no edge gets a feature nobody asked for. Fix the coordinates "
                "above, raise anchor_tol, or pass on_anchor_miss='skip' to fillet "
                "the anchors that do match and have these reported instead.",
                code="ANCHORS_NOT_MATCHED", stage="validate",
                data={"anchor_tol": tol,
                      "missed": missed,
                      "ambiguous": ambiguous,
                      "matched": report},
                next_actions=[
                    "catia_list_edges(coords=true) lists every edge with a point "
                    "on it - feed those back as edge_anchors; where an anchor is "
                    "ambiguous (it landed on a vertex) use that row's "
                    "'point_at_mid' instead, which is the middle of the edge "
                    "itself, or edge_name='Edge.N' for the edge you can identify "
                    "by name",
                    "raise anchor_tol if the coordinates come from a coarser "
                    "source; the 'distance_mm' in data.missed says by how much",
                    "on_anchor_miss='skip' fillets the anchors that DO match and "
                    "reports the rest instead of refusing the batch",
                ])
        if trouble:
            report.append("SKIPPED (on_anchor_miss='skip'): " + trouble)
        if not matches:
            raise ArgumentRejected(
                "None of the given edge_anchors matched a distinct edge"
                + (": " + trouble if trouble else ".")
            )
        # NO SECOND ENUMERATION. This used to re-read the whole edge table after
        # the probe set was deleted, on the belief that the references taken
        # earlier died with the selection. Measured on B30 2026-11-19: they do
        # not - a fillet built from a reference taken BEFORE probe.close() went
        # in for 38 ms with the volume moving 16000 -> 15982.8, and
        # topology_cells after the close returns the very same references. That
        # second walk was the expensive one, too: 7 955 ms for 12 edges right
        # after a close against 483 ms cold, because each edge's Length is
        # re-measured. It is most of what made a single-edge chamfer 25-56 s on a
        # 140-face part (2026-11-19 report, P1-4).
        for index in matches:
            entry = table[index]
            labels.append(f"{entry['name']} ({entry.get('fingerprint')})")
            refs.append(entry["cell"].Reference)
            if lengths_out is not None:
                lengths_out.append(entry["length"])
        clash = self._clash_note(table, matches, spa, sweep)
        return (labels, refs,
                "Edge anchors: " + "; ".join(report) + "." + clash, table)

    def _clash_note(self, table: list[dict[str, Any]], matches: list[int],
                    spa: Any, size: float | None,
                    pair_limit: int = 40) -> str:
        """How close the chosen edges pass to each other, in mm.

        THE REPORT ASKED FOR A PRE-CHECK AND THE MEASUREMENT DOWNGRADED IT
        (2026-11-19, P1-3). Its hypothesis was arithmetic: two rounds of size R
        on edges less than 2R apart cannot both exist. That held for its part -
        16 of 20 edges took R3 and the four refusals were the two pairs 0.921 mm
        apart - and it did NOT hold here: on B30 the same day, two edges 0.900 mm
        apart took R3 and both were built (2/2, volume moving as expected). So
        this publishes the DISTANCE and says plainly that it is a flag rather
        than a verdict. A warning that cries wolf on a legal selection is worse
        than the number itself.

        Only pairs that SHARE A FACE are measured - that is where edges run
        alongside each other - and the count is capped, because each distance is
        a COM call. What was not checked is stated as such.
        """
        if not size or len(matches) < 2:
            return ""
        pairs: list[tuple[int, int]] = []
        for first in range(len(matches)):
            for second in range(first + 1, len(matches)):
                pairs.append((matches[first], matches[second]))
        if not pairs:
            return ""
        # FACE-SHARING PAIRS FIRST. Adjacent edges of one wall are the shape the
        # report's tight pairs had, and they are measured before the rest so a
        # capped walk still looks where it is most likely to matter. The 0.9 mm
        # pair measured on B30 shared no face, so the rest are measured too -
        # which is why the cap is higher than the number of face pairs.
        pairs.sort(key=lambda pair: -len(set(table[pair[0]]["bounded_by"])
                                        & set(table[pair[1]]["bounded_by"])))
        checked = 0
        tight: list[tuple[str, str, float]] = []
        for one, other in pairs[:pair_limit]:
            try:
                gap = float(spa.GetMeasurable(
                    table[one]["cell"].Reference).GetMinimumDistance(
                        table[other]["cell"].Reference))
            except Exception:  # noqa: BLE001 - one pair, not the call
                continue
            checked += 1
            if gap < 2.0 * size:
                tight.append((table[one]["name"], table[other]["name"], gap))
        if not tight:
            return (f" Closest pair: the {checked} checked pair(s) of chosen edges "
                    f"are all further apart than 2x{size:g} = "
                    f"{2 * size:g} mm, which is the pattern the 2026-11-19 report "
                    "saw EVERY refusal in - so the size itself is not what would "
                    "refuse one of these.")
        listed = "; ".join(f"{a} and {b} are {gap:.4f} mm apart"
                           for a, b, gap in tight[:6])
        more = "" if len(tight) <= 6 else f"; and {len(tight) - 6} more pair(s)"
        return (f" CLOSE PAIR{'' if len(tight) == 1 else 'S'}: {len(tight)} pair(s) "
                f"of the chosen edges pass closer than 2x{size:g} = "
                f"{2 * size:g} mm - {listed}{more}. That is the situation the "
                "2026-11-19 report lost 4 of 20 edges in (two pairs 0.921 mm "
                "apart), and it is NOT a prediction: measured on B30 the same day, "
                "two edges 0.9 mm apart took R3 and BOTH succeeded. CATIA has the "
                "last word, so read the applied/rejected list rather than this "
                f"number. Checked {checked} of {len(pairs)} pair(s)"
                + ("" if len(pairs) <= pair_limit else
                   " - the rest were not measured, because each costs a COM call")
                + ".")

    def _re_resolve_anchors(self, body: Any, anchors: list[list[float]],
                            tol: float,
                            fallback: tuple[list[str], list[Any]]
                            ) -> tuple[list[str], list[Any]]:
        """Match the anchors again, after a failed batch changed the topology.

        Called by ``_apply_fillets`` only when a batch rebuild failed and its
        features were deleted - so the references resolved before the failure are
        dead, while the ANCHORS are coordinates and mean the same thing as they
        did a second ago. Matching again is the difference between a retry and a
        re-run of the same failure.

        ``on_miss='skip'`` because a retry is not the place to refuse a batch: if
        the topology moved enough that an anchor no longer has an edge, the
        fallback (the pre-failure pair) is what this call had before, and the
        per-edge failures are reported anyway. A refusal here would escape the
        retry loop and leave the caller holding half a body.
        """
        try:
            labels, refs, _report, _table = self._anchors_to_edges(
                body, anchors, tol, on_miss="skip")
        except Exception:  # noqa: BLE001 - the fallback is the old answer
            return fallback
        if not refs:
            return fallback
        return labels, refs

    @staticmethod
    def _fillet_gap_hint(body: Any, missed: list[dict[str, Any]]) -> str:
        """When an anchor is exactly one fillet radius from every edge, say so.

        The 2026-12-02 report (§3) watched the same coordinate resolve "at
        0.0000 mm" and then "3.0 mm from the nearest edge" three calls later, and
        nothing in the reply explained the move. The explanation is geometric: an
        R3 fillet on that edge REPLACES the sharp edge with two tangent seams
        3.0 mm either side, so the coordinate is now 3.0 mm from everything. That
        is the reason the drift is always the radius and never a random offset -
        and it also says the cure, which is not a better coordinate.

        Read from the tree, not guessed: every Fillet in the body answers
        `.Radius.Value`, and the comparison is against those numbers.
        """
        radii: list[tuple[str, float]] = []
        try:
            shapes = body.Shapes
            for i in range(1, shapes.Count + 1):
                shape = shapes.Item(i)
                try:
                    radii.append((str(shape.Name), float(shape.Radius.Value)))
                except Exception:       # noqa: BLE001 - not every feature has one
                    continue
        except Exception:               # noqa: BLE001 - the hint is optional
            return ""
        if not radii:
            return ""
        hits = []
        for row in missed:
            distance = abs(float(row.get("distance_mm") or 0.0))
            if distance <= 0:
                continue
            for name, radius in radii:
                if radius > 0 and abs(distance - radius) <= max(0.02, 0.01 * radius):
                    hits.append((distance, name, radius))
                    break
        if not hits:
            return ""
        distance, name, radius = hits[0]
        listed = ", ".join(sorted({f"'{n}' at R{r:g}" for _, n, r in hits[:4]}))
        many = f"{len(hits)} of these anchors are" if len(hits) > 1 else (
            "one of these anchors is")
        return (f" WHY THE NUMBER IS THE RADIUS: {many} "
                f"{distance:.4f} mm from every edge, and this body has {listed}. "
                f"A fillet REPLACES the sharp edge with two tangent seams "
                f"{radius:g} mm either side, so the coordinate is no longer on an "
                "edge at all - it is in the middle of the round. That is why the "
                "gap comes back as the radius instead of as a random offset, and "
                "no better coordinate will fix it. Either address the fillet's own "
                "boundary edges (catia_list_edges lists them, they are the ones "
                "bounded by the Fillet.N), or delete that fillet and round the "
                "whole chain in ONE call (edge_names=[...]) so no intermediate "
                "sharp edge is needed")

    @staticmethod
    def _anchor_trouble_text(missed: list[dict[str, Any]],
                             ambiguous: list[dict[str, Any]],
                             tol: float) -> str:
        """Every anchor that could not be used, in one sentence."""
        parts: list[str] = []
        if missed:
            parts.append(
                f"{len(missed)} anchor(s) beyond anchor_tol={tol}: " + "; ".join(
                    f"[{', '.join(f'{v:g}' for v in m['anchor'])}] is "
                    f"{m['distance_mm']} mm from the nearest edge "
                    f"({m['nearest_edge']}"
                    + (f", L{m['nearest_length_mm']}" if m["nearest_length_mm"] else "")
                    + ")"
                    for m in missed)
            )
        if ambiguous:
            parts.append(
                f"{len(ambiguous)} ambiguous anchor(s): " + "; ".join(
                    f"[{', '.join(f'{v:g}' for v in a['anchor'])}] is equally close "
                    f"to {', '.join(a['candidates'])}"
                    for a in ambiguous)
            )
        return ". ".join(parts)


    def _topo_reference(self, kind: str, index: int) -> Any:
        """Resolve Face.N / Edge.N on the body's final shape to a Reference.

        Indices match catia_list_faces / catia_list_edges. The resolution
        itself lives in topo_search so the sketcher can put a sketch on a
        solid face with exactly the same rules.
        """
        body = self.conn.get_active_part_body()
        return topology_reference(self.conn, body, kind, index).reference

    @staticmethod
    def _topo_index(name: str, kind: str) -> int:
        m = re.match(rf"^{kind}\.(\d+)$", name or "")
        if not m:
            raise ArgumentRejected(
                f"Expected an indexed name like '{kind}.1' (from "
                f"catia_list_faces / catia_list_edges), got '{name}'."
            )
        return int(m.group(1))

    # ── stable edge references ──────────────────────────────────────────
    #
    # ``Edge.N`` is an enumeration position, not an identity: it is renumbered
    # by every feature that changes the topology. Reported 2026-10-23 with the
    # numbers - the same edge went from Edge.30 to Edge.34 and from 17.6112 to
    # 9.8429 mm long after one neighbouring fillet, and a script that reused
    # the old index filleted a concave edge instead (volume went UP by 49.1
    # mm3). The bounding faces (``Pad.6;2``, ``Sketch.7;2``) and the edge's own
    # length do not drift, so those are what the tools take now.

    def _edge_table(self, body: Any, lengths: bool = True) -> list[dict[str, Any]]:
        """Every solid edge, with the handles that survive a rebuild.

        ``lengths=False`` skips the Length read, and that is not a micro-
        optimisation: ``SPAWorkbench.GetMeasurable`` costs 53 ms per edge the
        FIRST time it is asked for a given reference (measured on B30 2026-11-19
        on a 144-edge star: 7 625 ms for the first pass, 514 ms for the second,
        because SPA caches measurables itself). Length is 312 ms of that 7 625,
        so the pass exists to create the measurables, not to read them - and
        reading them is only needed for a fingerprint, which is only needed to
        MATCH or to REPORT an edge.

        A caller that resolves ``Edge.N`` never needs either. On the 288-edge
        part the 2026-11-19 report used for its 10 s chamfer, that pass was 27 s
        of the 31 s the reply called "edges resolved".

        Rows carry ``length=None`` and ``fingerprint=None`` when it was skipped;
        ``_length_filler`` fills them for the few rows that need it.
        """
        part = self.conn.get_active_part()
        spa = self._topo_measure(part)
        cells = topology_cells(self.conn, body, "Edge")
        table: list[dict[str, Any]] = []
        for index, cell in enumerate(cells, start=1):
            nls = nls_of(cell)
            faces = face_keys(nls)
            length = self._cell_measure(spa, cell, "Length") if lengths else None
            table.append({
                "index": index,
                "name": f"Edge.{index}",
                "cell": cell,
                "nls": nls,
                "bounded_by": faces,
                "length": length,
                "fingerprint": (edge_fingerprint(faces, length) if lengths
                                else None),
            })
        return table

    def _length_filler(self, table: list[dict[str, Any]]):
        """A function that fills ``length``/``fingerprint`` for the rows given.

        Lazy twice over: nothing is measured until a row is actually asked for,
        and the workbench is not even looked up until then - a caller that
        resolves ``Edge.N`` never needs a length, and on a 288-edge part the
        whole-body pass is 27 s (``GetMeasurable`` is 53 ms per edge the first
        time, see ``_edge_table``). Idempotent: a row that already knows its
        length costs nothing.
        """

        def fill(entries: list[dict[str, Any]]) -> None:
            pending = [entry for entry in entries if entry.get("length") is None]
            if not pending:
                return
            part = self.conn.get_active_part()
            spa = self._topo_measure(part)
            app = getattr(self.conn, "app", None)
            if spa is not None and app is not None and len(pending) >= 8:
                try:
                    refs = [entry["cell"].Reference for entry in pending]
                    raw = app.SystemService.Evaluate(
                        _BATCH_EDGE_LENGTHS, 0, "catia_mcp_edge_lengths", [spa, refs]
                    )
                    vals = list(raw)
                    if len(vals) == len(pending):
                        for entry, raw_len in zip(pending, vals):
                            entry["length"] = _valid_edge_length(raw_len)
                            entry["fingerprint"] = edge_fingerprint(
                                entry["bounded_by"], entry["length"]
                            )
                        return
                except Exception:  # noqa: BLE001 - fall back to per-edge reads
                    pass
            for entry in pending:
                entry["length"] = self._cell_measure(
                    spa, entry["cell"], "Length",
                    measurable=entry.get("measurable"))
                entry["fingerprint"] = edge_fingerprint(entry["bounded_by"],
                                                        entry["length"])

        return fill

    @staticmethod
    def _parse_edge_spec(spec: Any) -> tuple[int | None, list[str], float | None]:
        """``Edge.N`` | ``L17.6112|Pad.6;2|Sketch.7;2`` | dict -> (index, faces, length)."""
        if isinstance(spec, int):
            return spec, [], None
        if isinstance(spec, dict):
            index = spec.get("index")
            faces = spec.get("faces") or spec.get("bounded_by") or []
            if isinstance(faces, str):
                faces = [f.strip() for f in faces.split("|") if f.strip()]
            length = spec.get("length_mm", spec.get("length"))
            return (int(index) if index is not None else None), list(faces), (
                float(length) if length is not None else None)
        text = str(spec).strip()
        m = re.fullmatch(r"[Ee]dge\.(\d+)", text)
        if m:
            return int(m.group(1)), [], None
        stamp, _, rest = text.partition("|")
        m = re.fullmatch(r"[Ll](-?\d+(?:\.\d+)?|\?)", stamp.strip())
        if m:
            length = None if m.group(1) == "?" else float(m.group(1))
            faces = [f for f in rest.split("|") if f.strip()]
            return None, faces, length
        # 0.3.43's fix table named this exact call as an example of the new
        # envelope and the site was never converted, so the one row the
        # CHANGELOG used to demonstrate the rule was the row that broke it
        # (reported 2026-11-05, P1 §2.1).
        raise ArgumentRejected(
            f"Edge reference '{spec}' is neither 'Edge.N' nor a fingerprint from "
            "catia_list_edges ('L17.6112|Pad.6;2|Sketch.7;2'), nor an object "
            "like {\"length_mm\": 17.6112, \"faces\": [\"Pad.6;2\"]}.",
            next_actions=[
                "Run catia_list_edges and pass one of the 'Edge.N' indices it "
                "returns, or copy one of its fingerprint strings unchanged - "
                "nothing was changed by this call",
            ],
        )

    def _resolve_edge_specs(self, body: Any, specs: list[Any],
                            table: list[dict[str, Any]] | None = None,
                            lengths_out: list[float | None] | None = None,
                            ) -> tuple[list[str], list[Any]]:
        """Resolve edge references against the body as it is *now*.

        Returns ``(labels, references)``. The labels keep both handles
        (``Edge.30 (L17.6112|Pad.6;2|...)``) so the caller can see what was
        matched. Faces decide the match; the length only breaks a tie, because
        a neighbouring fillet legitimately shortens an edge.

        ``table`` lets a caller that has just enumerated the edges reuse that
        enumeration. It is not an optimisation: re-enumerating clears the
        selection, and every Reference from the previous enumeration dies with
        it - so a call that mixes anchors (which enumerate) with names has to
        resolve both against ONE table.
        """
        if table is None:
            table = self._edge_table(body, lengths=False)
        if not table:
            raise PreconditionRejected("The active body has no edges to fillet yet.")
        fill = self._length_filler(table)
        labels: list[str] = []
        refs: list[Any] = []
        for spec in specs:
            index, faces, length = self._parse_edge_spec(spec)
            if index is not None:
                if not 1 <= index <= len(table):
                    raise ArgumentOutOfRange(
                        f"Edge.{index} is out of range: the final shape exposes "
                        f"{len(table)} edge(s).")
                entry = table[index - 1]
                if faces and set(faces) != set(entry["bounded_by"]):
                    # An index plus faces means the caller wanted a specific one
                    # of two indistinguishable edges. If the index no longer
                    # carries those faces, the tree changed under them, and
                    # quietly filleting the wrong edge is worse than stopping.
                    raise ArgumentRejected(
                        f"Edge.{index} is not the edge you fingerprinted: its "
                        f"bounding faces are {sorted(entry['bounded_by'])} but the "
                        f"spec gave {sorted(set(faces))}. Re-run catia_list_edges "
                        "and take the Edge.N from that listing."
                    )
            else:
                entry = self._match_edge(table, faces, length, spec, fill=fill)
            fill([entry])       # the label quotes the length, so one row is read
            labels.append(f"{entry['name']} ({entry['fingerprint']})")
            refs.append(entry["cell"].Reference)
            if lengths_out is not None:
                # The length is already in hand from the label, so the mm3 an edge
                # can give up costs nothing extra to collect - and without it the
                # over-cut check has nothing to compare against.
                lengths_out.append(entry["length"])
        return labels, refs

    @classmethod
    def _match_edge(cls, table: list[dict[str, Any]], faces: list[str],
                    length: float | None, spec: Any, fill: Any = None,
                    ) -> dict[str, Any]:
        """The one edge ``spec`` means, or a refusal that lists the candidates.

        ``fill`` reads lengths on demand - only the rows that could still be the
        answer, plus the whole table on the "nothing matches" path, where the
        reply has to quote what it looked at.
        """
        fill = fill or (lambda entries: None)
        wanted = set(faces)
        candidates = [e for e in table if wanted and set(e["bounded_by"]) == wanted]
        if not candidates and wanted:
            candidates = [e for e in table if wanted <= set(e["bounded_by"])]
        if not candidates and not wanted:
            candidates = list(table)
        if length is not None and candidates:
            fill(candidates)
            # 0.3.203 (2026-12-23 report B3): 0.01 mm was 100x coarser than
            # the 4-decimal stamp in the fingerprint, so two edges 0.000158 mm
            # apart (90.551617 and 90.551775, L90.5516 vs L90.5518) BOTH matched
            # either fingerprint and answered 'matches 2 edges'. The stamp is
            # rounded to 4 decimals (max error 5e-5), so 1e-4 separates them.
            # A tie still falls back to nearest below when no edge is that close.
            close = [e for e in candidates if e["length"] is not None
                     and abs(e["length"] - length) <= 1e-4]
            if close:
                candidates = close
            elif len(candidates) > 1:
                candidates = sorted(
                    candidates,
                    key=lambda e: abs((e["length"] or 0.0) - length))[:1]
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            fill(table)         # the refusal quotes what it looked at
            near = sorted(table, key=lambda e: abs((e["length"] or 0.0) - (length or 0.0)))[:5]
            raise ArgumentRejected(
                f"No edge matches '{spec}'. The body's edges are (nearest first): "
                + "; ".join(f"{e['fingerprint']}" for e in near)
                + ". Fingerprints come from catia_list_edges and are re-resolved "
                "on every call, so they survive renumbering - an Edge.N does not."
            )
        fill(candidates)
        same_print = len({e["fingerprint"] for e in candidates}) == 1
        raise ArgumentRejected(
            f"'{spec}' matches {len(candidates)} edges: "
            + "; ".join(f"{e['name']} len={e['length']} {e['fingerprint']}"
                        for e in candidates[:6])
            + (" - and their FINGERPRINTS ARE IDENTICAL, so length and bounding "
               "faces cannot tell them apart. This happens at a fillet boundary: "
               "the fillet cuts a new edge beside the original one, with the same "
               "length and the same two faces. Pass "
               '{"index": N, "faces": [...]} instead of a bare fingerprint - the '
               "Edge.N values above are the disambiguator, and nothing rebuilds "
               "between this listing and the retry, so they are still valid."
               if same_print else
               ". Add length_mm, or pass one fingerprint per edge.")
        )

    @staticmethod
    def _partial_ok_result(refusal: CodedError, args: dict[str, Any],
                           kind: str) -> dict[str, Any] | None:
        """A batch that some edges refused, turned into ok:true when asked to.

        Reported 2026-12-06 (P1-3): 12 anchors, all matched at 0.0000 mm, 8
        built and 4 refused on ``UpdateObject`` - and the call answered ok:false
        with code=PARTIAL_EDGES_FAILED, which inside a ``stop_on_error`` plan
        aborts every remaining step. The refusal was correct; the caller had no
        way to say "the 8 are what I wanted".

        ``partial_ok=true`` says it. The 8 stay in the model, the 4 are listed in
        ``data.rejected`` with their reasons, and the code becomes PARTIAL so a
        machine can still see it was not all of them. It is NOT the default: a
        caller who named 12 edges and got 8 has a model that does not match the
        drawing, and that has to stay a failure unless they say otherwise.
        """
        if not args.get("partial_ok"):
            return None
        if getattr(refusal, "code", None) != "PARTIAL_EDGES_FAILED":
            return None
        data = dict(getattr(refusal, "data", {}) or {})
        done = int(data.get("done") or 0)
        if done <= 0:
            return None
        requested = int(data.get("requested") or 0)
        rejected = list(data.get("rejected") or [])
        data["partial_ok"] = True
        data["not_built"] = rejected
        return {
            "ok": True,
            "code": "PARTIAL",
            "tool": f"catia_{kind}",
            "message": (
                str(refusal)
                + f" ACCEPTED AS PARTIAL (partial_ok=true): {done} of {requested} "
                f"edge(s) are in the model and {len(rejected)} were NOT built "
                f"({', '.join(str(name) for name in rejected[:6])}"
                + (f" and {len(rejected) - 6} more" if len(rejected) > 6 else "")
                + "). The model therefore does NOT match the set that was asked "
                "for; data.not_built lists them. The rejected edges failed on this "
                "TOPOLOGY - a later feature that trims them can make the same "
                "edges build, and their fingerprints are in the message above."),
            "modified": True,
            "data": data,
        }

    @staticmethod
    def _wrap_ok(
        tool: str,
        reply: str | dict[str, Any],
        *,
        data: dict[str, Any] | None = None,
        modified: bool = True,
    ) -> dict[str, Any]:
        if isinstance(reply, dict) and "ok" in reply:
            return reply
        return success_result(tool, str(reply), data=data or {}, modified=modified)

