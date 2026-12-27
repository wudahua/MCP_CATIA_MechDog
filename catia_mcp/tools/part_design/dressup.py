"""Edge anchors, fillet, chamfer, and overcut-budget rollback mixin."""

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


def _canonicalize_edge_endpoints(
    c_start: list[float], c_end: list[float]
) -> tuple[list[float], list[float], bool]:
    """Order non-closed edge endpoints lexicographically (x, y, z) ascending (tol 1e-6 mm = 1e-9 m)."""
    k_start = (round(float(c_start[0]), 6), round(float(c_start[1]), 6), round(float(c_start[2]), 6))
    k_end = (round(float(c_end[0]), 6), round(float(c_end[1]), 6), round(float(c_end[2]), 6))
    if k_start > k_end:
        return list(c_end), list(c_start), True
    return list(c_start), list(c_end), False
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


class PartDesignDressupMixin:
    def _edge_probe_points(self, part: Any,
                           body: Any = None) -> "_ProbePoints":
        """Scratch points for "which edge is this coordinate on" questions."""
        return _ProbePoints(self.conn, part, body)

    def _anchors_to_edges(
        self, body: Any, anchors: list[list[float]], tol: float,
        on_miss: str = "fail", sweep: float | None = None,
        lengths_out: list[float | None] | None = None,
        records_out: list[dict[str, Any]] | None = None,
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

    def _fillet(self, args: dict[str, Any]) -> dict[str, Any]:
        res = self._fillet_impl(args)
        return self._wrap_ok("catia_fillet", res, data={"radius": args.get("radius")}, modified=True)

    def _fillet_impl(self, args: dict[str, Any]) -> Any:
        names = args.get("edge_names") or []
        if isinstance(names, str):
            names = [names]
        anchors, tol = self._anchor_args(args)
        # ONLY WHEN SET. A new keyword breaks every stand-in for these three
        # methods (a three-argument lambda is what the tests use), so the default
        # call keeps the shape it always had - the same rule 0.3.152 adopted for
        # the measurement keyword.
        extra = {"allow_overcut": True} if args.get("allow_overcut") else {}
        if anchors:
            specs = list(names)
            if args.get("edge_name"):
                specs.append(args["edge_name"])
            resolve_only = bool(args.get("resolve_only"))
            # resolve_only makes no feature, so there is nothing to "skip": a miss
            # that refuses the call only throws away the rows that DID match, and
            # the caller then has to ask again with skip (reported 2026-12-02,
            # §3.4 - "the semantics are the wrong way round for a parse-only
            # call"). One pass returns every row with its own status instead.
            on_miss = str(args.get("on_anchor_miss")
                          or ("skip" if resolve_only else "fail"))
            return self._edges_by_anchor(
                args["radius"], specs, anchors, tol, self._propagation(args),
                kind="fillet", on_miss=on_miss,
                resolve_only=resolve_only, **extra)
        if len(names) > 1 or (names and not args.get("edge_name")):
            return self._fillet_many(
                args["radius"], list(names), self._propagation(args),
                budget_override=(float(args["overcut_budget_mm3"])
                                 if args.get("overcut_budget_mm3") is not None
                                 else None),
                **extra)
        target = args.get("edge_name")
        if target is None:
            return self._fillet_all_edges(args["radius"],
                                          self._propagation(args),
                                          self._edge_budget(args), **extra)
        if args.get("overcut_budget_mm3") is not None:
            return self._fillet_one(
                args["radius"],
                target,
                self._propagation(args),
                budget_override=float(args["overcut_budget_mm3"]),
                **extra,
            )
        return self._fillet_one(args["radius"], target,
                                self._propagation(args), **extra)

    #: Above this many edges the all-edges path stops after ONE batch attempt.
    #: Measured on B30 2026-11-12, with the batch path's single resolve: the
    #: one-at-a-time retry costs about 0.6 s per edge THAT TAKES and more for the
    #: ones that refuse - 54 edges took 15 s, 246 took 145 s (44 built), and the
    #: 381-edge real part took 458 s (101 built). The batch attempt is not the
    #: cheap option either: on that part it took 186 s and built nothing.
    #: 200 edges is therefore about two minutes when most of them take, which a
    #: call survives; the real cost above it is the FEATURES, one per edge that
    #: takes. (An earlier limit of 40 was set from 6.4 s per edge, which was
    #: measured by re-running catia_list_edges before every edge - that pays for
    #: 54 SPA length measurements each time and is not what this path does.)
    _ALL_EDGES_RETRY_LIMIT = 200

    def _edge_budget(self, args: dict[str, Any]) -> int:
        raw = args.get("max_edges")
        if raw is None:
            return self._ALL_EDGES_RETRY_LIMIT
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise ArgumentRejected(
                f"max_edges must be a whole number of edges; got {raw!r}.") from exc
        if value < 1:
            raise ArgumentOutOfRange(
                "max_edges must be at least 1. It bounds how many edges the "
                f"all-edges path retries one at a time; got {value}.",
                code="MAX_EDGES_OUT_OF_RANGE", stage="validate")
        return value

    def _as_enumerated(self, refusal: CodedError, total: int,
                       kind: str) -> CodedError:
        """Re-raise a batch refusal as "the set was chosen by ME, not by you".

        The all-edges paths enumerate the body and hand every edge over, so a
        partial result is still a partial result - but the caller did not choose
        that set, and the sentence has to say which half of the problem they own.
        It is added HERE rather than inside the batch machinery so the batch
        keeps one meaning for both callers (2026-11-23 report, P0-2: a 12-edge
        box answered ok:true reading "Every edge ... enumerated" with 4 built).

        The recipe in the next action is measured, not suggested: on that same
        25x45x80 box, 4 edges parallel to the extrusion in one call and then ONE
        rim edge per end with propagation='tangency' gives the full 26-face
        solid at V 89495.6695 / A 12930.4246 - the corpus values to the digit.
        """
        message = (str(refusal)
                   + f" THIS SET WAS CHOSEN BY THE TOOL, NOT BY YOU: no edge was "
                   f"named, so all {total} edge(s) of the body were offered. "
                   "Refusing the enclosing rims is normal - their ends land on "
                   "the surfaces the first fillets just made - so a partial "
                   "answer here means 'the body cannot take that many fillets "
                   "one per edge', not 'you addressed the wrong edges'.")
        data = dict(getattr(refusal, "data", {}) or {})
        data["self_enumerated"] = True
        return CodedError(
            message,
            code=getattr(refusal, "code", None),
            modified=getattr(refusal, "modified", None),
            stage=getattr(refusal, "stage", None),
            data=data,
            next_actions=list(getattr(refusal, "next_actions", []) or []) + [
                "Take a whole RIM in one call instead of one edge at a time: "
                "catia_%s(edge_name=<one rim edge>, propagation='tangency') "
                "propagates along the tangent chain, so one call closes an end "
                "face. Measured 2026-11-23 on a 25x45x80 block: the 4 edges "
                "parallel to the extrusion in one call plus one rim edge per end "
                "with tangency gives all 26 faces and the exact volume, where 12 "
                "separate calls built 4." % kind,
            ])

    def _fillet_all_edges(self, radius: float, propagation: int,
                          limit: int, allow_overcut: bool = False) -> str:
        """Fillet every edge of the body by ENUMERATING them.

        WHAT THE OLD PATH DID, measured on B30 2026-11-12. Leaving ``edge_name``
        out passed a Reference to the last feature into
        ``AddNewSolidEdgeFilletWithConstantRadius`` and called that "all edges
        of the last feature". That call fails AT CONSTRUCTION on every shape
        tried - a 2-edge cylinder, a 12-edge rectangle, a 54-edge and a 246-edge
        polyline - with "方法 AddNewSolidEdgeFilletWithConstantRadius 失败".
        Changing the reference (feature ref / whole body) and the propagation
        (0 / 1) gave four cells and four failures, so the parameter was never
        the reason and the entry never worked. Its failure also escaped as a
        bare COM_ERROR that named no edge, which is what the 2026-11-11
        report hit twice.

        So: enumerate the body's edges and hand them to the batch path, which
        already rebuilds once, falls back to one-at-a-time, and names every edge
        that took and every edge that did not. Above ``limit`` edges only the
        single batch attempt runs - the measured cost of the rest is in
        ``_ALL_EDGES_RETRY_LIMIT``.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)

        table = self._edge_table(body)
        if not table:
            raise PreconditionRejected(
                "The active body has no edges to fillet yet. Build the solid "
                "first - a sketch alone has no edges to round.")
        total = len(table)
        specs = [{"index": entry["index"],
                  "faces": list(entry["bounded_by"]),
                  "length_mm": entry["length"]}
                 for entry in table]
        sequential = total <= limit
        lengths = sorted(entry["length"] for entry in table
                         if entry["length"] is not None)
        too_short = [value for value in lengths if value < 2 * radius]

        head = (f"All {total} edge(s) of '{body.Name}' were OFFERED to one fillet "
                f"each: enumerated rather than taken from the feature, because "
                f"CATIA's whole-feature fillet call does not build on B30 "
                f"(measured: 2-edge cylinder, 12-edge rectangle and two polylines "
                f"all fail at construction, whatever the propagation). How many "
                f"TOOK is in the next sentence, and it is not always all of them. ")
        # The shortest-edge count is ARITHMETIC and used to sit AFTER the
        # attempt, so callers paid for it before reading it. Measured on the
        # 2026-11-11 report's own part (381 edges, R1.5): the batch attempt took
        # 186 s and built nothing, and only then the reply said 166 of the 381
        # edges were shorter than 2*R. A radius that cannot reach half the part
        # is knowable before touching CATIA, so it goes first.
        if lengths and too_short:
            head += (f"{len(too_short)} of {total} edge(s) "
                     f"({len(too_short) / total * 100:.1f} %) are shorter than "
                     f"2*R = {2 * radius:g} mm. Measured on the 381-edge part "
                     "from the 2026-11-11 report (2026-11-12): R1.5 rounded 0 of "
                     "381, and even R0.25 - where every edge is longer than "
                     "2*R - rounded only 101, because neighbouring edges meet at "
                     "the same corner and compete for the same material. Either "
                     "the radius comes down or the outline loses corners. "
                     f"Shortest edge {lengths[0]:.4f} mm, longest "
                     f"{lengths[-1]:.4f} mm. ")
        # HALF-THICKNESS: R at half the plate makes each side wall a semicircle,
        # so one named edge rounds the WHOLE tangent chain and the overcut guard
        # refuses - unless the caller says the chain is wanted. Measured on this
        # repo's own 1 mm / R0.5 nail-clipper plate (2026-12-12): with
        # allow_overcut, edge-by-edge retry built 12 of its 50 edges (the >=10 mm
        # ones) and restored the volume to +0.20 %; the 2-10 mm edges still
        # refused. The 2026-12-12 B32 report got FEATURE_CREATION_FAILED on all
        # 50 at R 0.5/0.499/0.49/0.4 and never saw that partial path. So this
        # paragraph names BOTH facts: the parameter that unblocks some of the
        # rim, and the truth that it does not close it.
        # Half-thickness (R = plate/2) is NOT detectable from edge lengths: the
        # 1 mm plate of the 2026-12-12 B32 report has no edge shorter than
        # 2R = 1.0 mm (its short edges are 2-10 mm), so every length-based rule
        # above is silent on exactly the case that failed. The real signature is
        # the WALL THICKNESS, which needs a bounding-box read this method does
        # not make - `too_short` is about edge length, not wall thickness, and
        # conflating them would print a warning about the wrong quantity. What
        # this method can say honestly is what the last paragraph already says:
        # one feature per edge, and which edges took. The parameter that unblocks
        # a partial rim (`allow_overcut`) and the fact it does not close the rim
        # are in the tool description and in `<edge>`'s next_actions.
        if not sequential:
            head += (
                f"More than max_edges={limit}, so ONE batch attempt was made and "
                "the edges were NOT retried one at a time. That attempt is not "
                "free either: on a 381-edge part it took 186 s and produced 0 "
                "fillets (measured 2026-11-12), and a retry is a separate "
                "rebuild plus a separate feature - about 0.6 s per edge that "
                "takes and longer for the ones that fail, which is how 381 edges "
                "came to 458 s and 103 features. ")
            head += ("NEXT: choose the edges yourself and send a bounded batch - "
                     "catia_list_edges shows length and bounding faces, and "
                     "catia_fillet(edge_names=[...]) retries each one on its "
                     "own and names what failed. Raise max_edges only if you "
                     "accept the time.")
        # THE CALL GOES LAST, AFTER THE ARITHMETIC (0.3.161). It used to sit
        # first and the sentences about "166 of 381 edges are shorter than 2*R"
        # were appended after it - so when the batch refused (which since
        # 0.3.161 it does, instead of answering ok:true) the caller lost the one
        # paragraph that explains WHY those edges refuse. Everything above is
        # arithmetic on the edge table; none of it needed CATIA.
        started = time.perf_counter()
        try:
            reply = self._fillet_many(radius, specs, propagation,
                                      sequential_retry=sequential, strict=True,
                                      **({"allow_overcut": True}
                                         if allow_overcut else {}))
        except CodedError as refusal:
            enriched = self._as_enumerated(refusal, total, "fillet")
            enriched.args = (head + str(enriched),)
            raise enriched from refusal
        elapsed = time.perf_counter() - started
        # The reply used to end with names and no clock, so a caller could not
        # size the next call - reported 2026-11-12 after 147 edges (46 built,
        # 101 refused) came back from a long call with no elapsed time at all.
        return head + reply + f" Took {elapsed:.1f} s."

    @staticmethod
    def _anchor_args(args: dict[str, Any]) -> tuple[list[list[float]], float]:
        """``edge_anchors`` / ``anchor_tol`` in the shapes callers actually send."""
        raw = args.get("edge_anchors") or []
        if isinstance(raw, dict):
            raw = raw.get("points") or []
        cleaned: list[list[float]] = []
        for item in raw:
            if isinstance(item, dict):
                item = [item.get("x"), item.get("y"), item.get("z")]
            try:
                values = [float(v) for v in item]
            except Exception as exc:  # noqa: BLE001
                raise ArgumentRejected(
                    f"edge_anchors entries must be [x, y, z]; got {item!r}."
                ) from exc
            if len(values) != 3:
                raise ArgumentRejected(
                    f"edge_anchors entries must be [x, y, z]; got {item!r}."
                )
            cleaned.append(values)
        tol = args.get("anchor_tol")
        tol = 0.5 if tol is None else float(tol)
        if tol <= 0:
            raise ArgumentRejected(
                f"anchor_tol must be greater than 0; got {tol}. It is a "
                "distance in mm - 0.5 accepts a coordinate rounded to a tenth."
            )
        return cleaned, tol

    def _edges_by_anchor(self, value: float, specs: list[Any],
                         anchors: list[list[float]], tol: float,
                         propagation: int, kind: str = "fillet",
                         angle: float = 45.0, on_miss: str = "fail",
                         length2: float | None = None,
                         allow_overcut: bool = False,
                         resolve_only: bool = False) -> str:
        """Fillet/chamfer a list of coordinate anchors instead of edge names.

        ``resolve_only`` answers the mapping and builds nothing - the 2026-12-02
        report (§4) paid 3.3 s per call to match one coordinate against every
        edge, and a 14-edge batch that failed and retried paid it 28 times. With
        this, a caller matches once, takes the fingerprints, and addresses the
        rest of the work by fingerprint (which costs no sweep at all).
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        resolve_started = time.perf_counter()
        lengths: list[float | None] = []
        records: list[dict[str, Any]] = []
        labels, refs, report, table = self._anchors_to_edges(
            body, anchors, tol, on_miss=on_miss, sweep=value,
            lengths_out=lengths, records_out=records)
        if specs:
            more_lengths: list[float | None] = []
            more_labels, more_refs = self._resolve_edge_specs(
                body, specs, table=table, lengths_out=more_lengths)
            labels = more_labels + labels
            refs = more_refs + refs
            lengths = more_lengths + lengths
        resolve_ms = int((time.perf_counter() - resolve_started) * 1000)
        timings: dict[str, int] = {"resolve_ms": resolve_ms,
                                   "edge_count": len(table)}
        if resolve_only:
            self._clear_selection()
            return json.dumps({
                "resolved": records,
                "edge_count": len(table),
                "resolve_ms": resolve_ms,
                "anchor_tol": tol,
                "note": ("Nothing was built: 'resolve_only' stops after the "
                         "matching. Feed the 'fingerprint' of each row back to "
                         "catia_fillet / catia_chamfer - a fingerprint resolves "
                         "against one edge and skips the sweep that costs this "
                         "call its milliseconds per edge. 'status' says matched / "
                         "missed / ambiguous / duplicate; only 'matched' rows "
                         "were on the way to becoming a feature."),
                "report": report,
            }, ensure_ascii=False, indent=2)

        if kind == "chamfer":
            # mode 0 = catLengthLength, so the 6th argument is a SECOND LENGTH.
            # That is the only way to get a two-distance bevel from this API
            # (measured 2026-11-21: 25/20 on a 100 mm edge removes exactly
            # 25*20/2*100 = 25 000 mm3, against 11 374 for 25 mm at 20 deg).
            mode, sixth = (0, length2) if length2 else (1, angle)

            def add(ref: Any) -> Any:
                return sf.AddNewChamfer(
                    ref,
                    # catMinimalChamfer = 1 - NOT the tangency value, whatever
                    # the comment said before 0.3.166. Read from PartTypeLib.tlb
                    # on B30 2026-12-02: catTangencyChamfer = 0,
                    # catMinimalChamfer = 1. Kept as it was, so no chamfer changes
                    # shape; only the sentence about it was wrong.
                    1,
                    mode,     # 0 = length/length, 1 = length/angle
                    0,        # catNoReverseChamfer
                    value,
                    sixth,
                )
            label = "Chamfer"
        else:
            def add(ref: Any) -> Any:
                return sf.AddNewSolidEdgeFilletWithConstantRadius(
                    ref, propagation, value)
            label = "Fillet R"

        # What each edge can legitimately give up, so the call can be measured.
        # Chamfers in length/angle mode have no closed-form estimate here (the
        # removed area depends on which face the length is measured along), so
        # they pass None and the reply says the ratio is unknown instead of
        # inventing one.
        if kind == "chamfer":
            estimates = ([self._bevel_removal_mm3(value, length2, length)
                          for length in lengths] if length2 else
                         [None for _ in lengths])
        else:
            estimates = [self._round_removal_mm3(value, length)
                         for length in lengths]
        try:
            out = self._apply_fillets(value, labels, refs, add, part=part,
                                      label=label,
                                      body=body,
                                      estimates=estimates,
                                      allow_overcut=allow_overcut,
                                      enforce=propagation != self._PROPAGATION["tangency"],
                                      # THE RETRY MUST RE-RESOLVE THE ANCHORS, not
                                      # re-use the references it already has.
                                      # `resolve` is only called after a failed
                                      # batch has been deleted, and that rebuild
                                      # kills every topology reference taken
                                      # before it - so `lambda: (labels, refs)`
                                      # handed the retry four dead references and
                                      # every one of them failed again, which is
                                      # how a batch that could only do 2/4 stayed
                                      # at 2/4 (reported 2026-11-17: "the
                                      # edge_anchors path has no retry"). The
                                      # anchors are coordinates, so they survive:
                                      # match them again, and if that matching
                                      # now refuses, fall back to what we had.
                                      resolve=lambda: self._re_resolve_anchors(
                                          body, anchors, tol, (labels, refs)),
                                      context=report,
                                      timings=timings)
        finally:
            self._clear_selection()
            self.conn.refresh_display()
        # WHERE THE TIME WENT. The 2026-11-19 report timed five single-edge
        # chamfers at 25.0-56.3 s on a 140-face part while pad/pocket took
        # 0.2-0.5 s in the same session, and the reply said nothing about which
        # phase was paying. These three numbers answer that without a profiler.
        #
        # The EDGE COUNT and the per-edge cost joined them in 0.3.151: the same
        # report measured 10.3 s on a 186-edge part against the 0.86 s this
        # changelog quoted for a 12-edge box, and the difference is entirely
        # "how many edges does an anchor have to be measured against". Saying the
        # count turns that into arithmetic the caller can act on.
        edges = int(timings.get("edge_count") or 0)
        per_edge = (timings.get("resolve_ms", 0) / edges) if edges else 0
        spent = (f" [timings: edges resolved {timings.get('resolve_ms', 0)} ms"
                 + (f" over {edges} edge(s), {per_edge:.0f} ms each" if edges else "")
                 + f", features built {timings.get('build_ms', 0)} ms, "
                 f"rebuild {timings.get('rebuild_ms', 0)} ms]"
                 + (" [an anchor has to be measured against every edge of the "
                    "body to find the nearest one; an 'Edge.N' or fingerprint "
                    "from catia_list_edges targets one directly and skips that "
                    "pass - worth it above a few hundred edges]"
                    if per_edge >= 8 else ""))
        return out + " " + report + spent

    #: `CatFilletEdgePropagation`, read out of PartTypeLib.tlb on B30 on
    #: 2026-12-02 (pythoncom.LoadTypeLib, the enum's own type info):
    #:     catMinimalFilletEdgePropagation = 0
    #:     catTangencyFilletEdgePropagation = 1
    #: 0.3.165 called 0 "only the given edges" and told the caller that
    #: propagation='none' fillets exactly what it was given. That is not what 0
    #: does and there is no value that does it: on the 2026-12-02 report's part a
    #: 10 mm edge at R3 removed 165.5690 mm3 under 0 (8.57x its analytic 19.3142)
    #: and 496.4937 mm3 under 1, while 2 is refused by the factory call itself
    #: with E_INVALIDARG. 'none' is kept as an ALIAS of 'minimal' so that no
    #: caller's script starts failing over a name, but the reply no longer
    #: promises something the API cannot deliver.
    _PROPAGATION = {"minimal": 0, "none": 0, "tangency": 1}
    #: `CatChamferPropagation`, same type library, same day:
    #:     catTangencyChamfer = 0, catMinimalChamfer = 1
    #: Chamfers have always been built with 1, i.e. MINIMAL - the code comment
    #: said "catTangencyChamferPropagation" and was wrong about its own argument.
    _CHAMFER_PROPAGATION = {"minimal": 1, "none": 1, "tangency": 0}

    @classmethod
    def _propagation(cls, args: dict[str, Any], kind: str = "fillet") -> int:
        """`propagation` -> the value CATIA's call takes, or refuse.

        Unknown names used to be silently read as 0, so a typo chose a mode
        instead of reporting one. There are only two values, both measured, so
        anything else is a caller mistake that costs nothing to catch.
        """
        table = (cls._CHAMFER_PROPAGATION if kind == "chamfer"
                 else cls._PROPAGATION)
        raw = args.get("propagation")
        if raw is None:
            return table["minimal"]
        key = str(raw).strip().lower()
        if key not in table:
            raise ArgumentRejected(
                f"propagation={raw!r} is not a mode this build has. It takes "
                f"{', '.join(sorted(table))} - CATIA exposes exactly two "
                "propagation values and neither means 'this edge only'. "
                "Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        return table[key]

    @staticmethod
    def _edge_failure_reasons(failed: list[tuple[str, str]], radius: float,
                              lengths: list[float | None] | None,
                              names: list[str] | None = None) -> list[dict[str, Any]]:
        """WHY each edge refused, one entry per edge - not one sentence for forty.

        The 2026-12-11 report's P1-1 lost 40 of 50 edges to a single
        `UpdateObject 失败` line: "本版是把 40 条失败混在一句 `UpdateObject 失败`
        里". The reason is already collected per edge; what was missing is a
        classification a caller can act on, so an edge too short for the radius
        is not confused with one whose neighbour took its material.
        """
        by_name: dict[str, float | None] = {}
        if lengths and names and len(lengths) == len(names):
            by_name = {str(name): lengths[index]
                       for index, name in enumerate(names)}
        rows = []
        for name, reason in failed:
            length = by_name.get(str(name))
            text = str(reason or "")
            if length is not None and radius and length < 2.0 * float(radius):
                hint = ("shorter than 2R: a constant-radius round of this size "
                        "cannot fit along it")
            elif "rebuild failed" in text or "更新" in text:
                hint = ("the feature was created and then refused to rebuild - on a "
                        "thin plate this is usually a tangency chain taking the "
                        "material (2026-12-11 report: a 15.19 mm chain on edges "
                        "0.89..4.62 mm long), or a neighbour already rounded")
            elif "锐边" in text or "sharp" in text.lower():
                hint = ("not a sharp edge any more - a previous round in this same "
                        "call already consumed it")
            else:
                hint = "the factory refused this edge; the reason above is CATIA's"
            rows.append({"edge": str(name), "reason": text[:200],
                         "length_mm": None if length is None else round(length, 6),
                         "hint": hint})
        return rows

    def _fillet_many(self, radius: float, specs: list[Any],
                     propagation: int = 0,
                     sequential_retry: bool = True,
                     strict: bool = True,
                     allow_overcut: bool = False,
                     budget_override: float | None = None) -> str:
        """One feature per edge, built as a batch and rebuilt once.

        Two measured facts drive the shape of this method.

        1. Every reference is resolved BEFORE the first feature is created.
           Each fillet renumbers the body's edges, so a loop that re-resolves
           "Edge.N" between cuts ends up pointing at the tangent edge the
           previous fillet just created - which is no longer sharp, and CATIA
           answers with an update diagnostic ("某些选定的边线不是锐边") instead of
           an error. Measured on the drone motor disc: the two Ø69.85 circles
           and the fillet's tangent edge are all 219.440 mm long, so neither
           length nor type can tell them apart afterwards.

        2. The whole batch is rebuilt ONCE, at the end. Updating each fillet as
           it is created invalidates the references still waiting in the queue:
           on the drone body, 12 edges at R5.08 gave "1/12 done" and then every
           remaining factory call failed with a bare "method failed", because
           the first update had rebuilt the topology the other 11 referenced.
           This is also how the CATIA UI works - select many edges, one feature.
           When that single rebuild fails, the batch falls back to one edge at a
           time (``_apply_fillets``), because separate updates are what actually
           works for adjacent edges - measured by the reporter: three edges of
           one face fail as a batch and succeed one by one.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        lengths: list[float | None] = []
        names, refs = self._resolve_edge_specs(body, specs, lengths_out=lengths)

        def add(ref: Any) -> Any:
            return sf.AddNewSolidEdgeFilletWithConstantRadius(ref, propagation, radius)

        #: Positions in ``refs`` that the single feature would not take. Filled by
        #: ``build_all`` and read by ``_apply_fillets``, which must not call those
        #: edges "done" and must not call them "failed" either.
        batch_skipped: list[int] = []

        def build_all(one_refs: list[Any]) -> Any:
            """ONE feature holding every edge - what selecting them in the UI does.

            Measured on B30 2026-12-02, 30x30 block, R3 on the four bottom edges:
            as four features the reply is `2/4 done` (the second fillet has to
            close on the first one's surface and UpdateObject refuses); as ONE
            feature it builds four, 10 faces, no corner patches, and removes
            0.96x of what four 30 mm edges can account for. The report's F-1 is
            exactly this, and its own P01 measured 62/147/80 faces/edges/vertices
            from the hand-built workaround, so the shape was never in doubt.
            """
            # A REFUSED REFERENCE IS NOT A REFUSED FEATURE (2026-12-11 report,
            # P1-1). Until 0.3.185 the first `AddObjectToFillet` that CATIA
            # refused aborted the whole feature, and the batch then fell back to
            # one feature per edge - which on a thin plate is the one shape that
            # cannot work. Measured on B30 2026-12-12 on a stadium plate (1 mm
            # thick, two 40 mm lines and two R10 arcs, R0.5 = half the
            # thickness): the batch answered 0/12, while accumulating the same
            # twelve one at a time built EIGHT, updated once, left ONE fillet in
            # the tree, and removed 10.9587 mm3 against 11.03 mm3 of estimate
            # (0.994x). The four it refused are the 1 mm tangent-seam edges: the
            # round started on an arc runs along the chain and already covers
            # them, so CATIA has nothing left to add there.
            feature = None
            seed = 0
            seed_error: Exception | None = None
            for index, ref in enumerate(one_refs):
                try:
                    feature = sf.AddNewSolidEdgeFilletWithConstantRadius(
                        ref, propagation, radius)
                except Exception as error:        # noqa: BLE001 - next seed
                    seed_error = error
                    batch_skipped.append(index)
                    continue
                seed = index
                break
            if feature is None:
                raise seed_error or RuntimeError(
                    "not one of the selected edges could start a fillet")
            for index in range(seed + 1, len(one_refs)):
                try:
                    feature.AddObjectToFillet(one_refs[index])
                except Exception:                  # noqa: BLE001 - chain has it
                    batch_skipped.append(index)
            return feature

        try:
            return self._apply_fillets(
                radius, names, refs, add, part=part,
                resolve=lambda: self._resolve_edge_specs(body, specs),
                sequential_retry=sequential_retry, strict=strict,
                body=body, allow_overcut=allow_overcut,
                # 'tangency' no longer switches the guard off: 7.44x answered
                # `ok: true` and broke a part (report F-3). It refuses with its
                # own code, and allow_overcut=true is how a wanted chain builds.
                enforce=True,
                build_all=build_all if len(refs) > 1 else None,
                batch_skipped=batch_skipped,
                chain_mode=propagation == self._PROPAGATION["tangency"],
                budget_override=budget_override,
                lengths=lengths,
                estimates=[self._round_removal_mm3(radius, length)
                           for length in lengths])
        finally:
            self._clear_selection()
            self.conn.refresh_display()

    #: How far the measured removal may exceed what the named edges can account
    #: for before the feature is treated as an over-cut. 3.0 is set from two
    #: measurements on the 2026-12-02 report's part: a legitimate fillet that
    #: runs into the end face of its own edge came to 1.34x, and the runaway ones
    #: came to 8.57x. Anything between is published with its ratio and left
    #: alone - a refusal on a legal fillet is as expensive as a silent one.
    _OVERCUT_RATIO = 3.0
    #: A removal this small cannot be told apart from the reading's own noise, so
    #: the ratio is not applied under it.
    _OVERCUT_FLOOR_MM3 = 0.5

    def _solid_volume_mm3(self, part: Any, body: Any = None) -> float | None:
        """The body's volume in mm3, or None when it cannot be read.

        This is the one number that turns "the tool says it made a fillet" into
        something a machine can check. Measured on B30 2026-12-02: one
        `GetMeasurable(body).Volume` is 1-2 ms warm on the reporter's part (the
        171 ms in `catia_get_inertia` is the document lookup and the reply).
        """
        try:
            return self._mass_probe(part, body if body is not None
                                    else part.MainBody)[0]
        except Exception:                       # noqa: BLE001 - reported as None
            return None

    @staticmethod
    def _round_removal_mm3(radius: float, length: float | None,
                           angle_deg: float | None = None) -> float | None:
        """Material a fillet of that radius takes off a straight edge.

        The general section is ``R^2 (cot(t/2) - (pi - t)/2)`` for an edge whose
        two faces meet at ``t`` - at 90 degrees that is (1 - pi/4) R^2, the
        number the 2026-12-02 report checked by hand (R3 on 19 mm = 36.70 mm3,
        on 10 mm 19.31 mm3).

        Until 0.3.170 ``t`` was always 90 degrees, so a 37-degree tip's R4 was
        given a budget of 68.67 mm3 where the geometry takes 536.6 and CATIA
        measured 564.4 - 8.22x, refused as an over-cut (report F-2). Pass the
        measured angle (``_edge_dihedral_deg``) and the section is right; leave
        it None and the answer is the 90-degree one, as before.
        """
        if not length or length <= 0:
            return None
        if angle_deg is None:
            section = 1 - 3.141592653589793 / 4
        else:
            theta = max(1.0, min(179.0, float(angle_deg))) * 3.141592653589793 / 180.0
            section = abs(1.0 / math.tan(theta / 2.0)
                          - (3.141592653589793 - theta) / 2.0)
        return section * radius * radius * length

    @staticmethod
    def _edge_faces(label: str) -> list[str]:
        """The two face keys inside an edge label like ``Edge.4 (L30|A;B)``."""
        inner = label[label.find("(") + 1:label.rfind(")")] if "(" in label else ""
        return [piece for piece in inner.split("|") if ";" in piece]

    def _edge_dihedral_deg(self, part: Any, label: str) -> float | None:
        """The angle between the two faces an edge sits on, or None.

        Both faces have to be PLANAR: `_face_geometry` gets the normal from
        GetPlane, and a cylinder has no plane (it has a Radius instead). None
        means "could not be read", and the caller keeps the 90-degree budget
        rather than inventing an angle.
        """
        faces = self._edge_faces(label)
        if len(faces) != 2:
            return None
        spa = self._topo_measure(part)
        if spa is None:
            return None
        body = self._prepare_body(part)
        wanted = set(faces)
        try:
            cells = topology_cells(self.conn, body, "Face")
        except Exception:                        # noqa: BLE001 - a reading
            return None
        normals: dict[str, list[float]] = {}
        for cell in cells:
            keys = set(face_keys(nls_of(cell)))
            hit = keys & wanted
            if not hit:
                continue
            geometry = self._face_geometry(spa, cell)
            if geometry.get("normal"):
                for key in hit:
                    normals[key] = geometry["normal"]
            if len(normals) == len(wanted):
                break
        if len(normals) < 2:
            return None
        first, second = (normals[faces[0]], normals[faces[1]])
        dot = sum(first[i] * second[i] for i in range(3))
        dot = max(-1.0, min(1.0, dot))
        # theta = pi - angle between the normals: two perpendicular faces (a box
        # edge) give 90, two coplanar faces (a seam) give 180, a 37-degree wedge
        # gives 37. Verified on the report's own P09 tip below.
        return 180.0 - math.degrees(math.acos(dot))

    def _refined_budget_mm3(self, part: Any, label: str, radius: float
                            ) -> tuple[float | None, float | None]:
        """(budget, angle) for one edge, with the angle measured when possible."""
        length = None
        inner = label[label.find("(") + 1:label.rfind(")")] if "(" in label else ""
        head = inner.split("|")[0] if inner else ""
        if head.startswith("L"):
            try:
                length = float(head[1:])
            except ValueError:
                length = None
        if length is None:
            return (None, None)
        angle = self._edge_dihedral_deg(part, label)
        if angle is None:
            return (self._round_removal_mm3(radius, length), None)
        return (self._round_removal_mm3(radius, length, angle), angle)

    def _refined_budgets(self, part: Any, labels: list[str], radius: float
                         ) -> tuple[float | None, str]:
        """Every edge's budget at its own angle, and the sentence that says so."""
        total = 0.0
        angles: list[float | None] = []
        for label in labels:
            value, angle = self._refined_budget_mm3(part, label, radius)
            if value is None:
                return (None, "")
            total += value
            angles.append(angle)
        measured = [angle for angle in angles if angle is not None]
        if not measured:
            return (total, "")
        shown = ", ".join(f"{angle:.1f}°" for angle in measured[:4])
        return (total,
                f" [budget: {len(measured)} of {len(angles)} edge(s) have a measured "
                f"dihedral ({shown}) - the 90° estimate is smaller than these edges "
                "can account for, so the fillet is kept]")

    @staticmethod
    def _angle_note(angle: float | None, budget: float | None) -> str:
        """One sentence saying which angle the budget used, or nothing."""
        if angle is None or budget is None:
            return ""
        return (f" [budget: the 90° estimate would have refused this edge, but its "
                f"two faces meet at {angle:.1f}°, where the fillet can account for "
                f"{budget:.4f} mm3]")

    @staticmethod
    def _bevel_removal_mm3(first: float, second: float,
                           length: float | None) -> float | None:
        """Material a two-leg bevel takes off: first * second / 2 * L.

        Measured on a 100 mm edge at 25/20: 25 000 mm3 exactly (0.3.156).
        """
        if not length or length <= 0:
            return None
        return first * second / 2.0 * length

    @classmethod
    def _is_overcut(cls, removed: float | None, budget: float | None) -> bool:
        """Whether the measured change is more than these edges can explain.

        The SIZE is the question, not the sign. A convex fillet takes material
        off and a concave one puts it back, and until now this compared the
        signed number: measured on a plate 2026-12-02, R15 on a ceiling corner
        answered -1668.4975 mm3 (material ADDED), so a concave fillet that added
        ten times what its edges could explain would have been reported as done.
        That is the same defect as the 8.57x over-cut, on the other sign.
        """
        if removed is None or budget is None or budget <= 0:
            return False
        size = abs(removed)
        if size <= cls._OVERCUT_FLOOR_MM3:
            return False
        return size > cls._OVERCUT_RATIO * budget

    def _apply_fillets(self, radius: float, names: list[str], refs: list[Any],
                       add: Any = None, part: Any = None,
                       label: str = "Fillet R",
                       resolve: Any = None,
                       sequential_retry: bool = True,
                       strict: bool = True,
                       context: str = "",
                       timings: dict[str, int] | None = None,
                       body: Any = None,
                       estimates: list[float | None] | None = None,
                       allow_overcut: bool = False,
                       enforce: bool = True,
                       lengths: list[float | None] | None = None,
                       build_all: Any = None,
                       batch_skipped: list[int] | None = None,
                       chain_mode: bool = False,
                       budget_override: float | None = None,
                       join_call: str = "AddObjectToFillet") -> str:
        """Create one fillet per (name, ref), then rebuild once.

        ``add`` is injectable for tests; it may return the new feature (in which
        case a failed rebuild rolls it back) or None. ``resolve`` re-reads the
        edge references from scratch and is what makes the sequential retry
        possible: deleting the batch rebuilds the topology, so the references
        that were resolved for it are dead by the time the retry needs them.

        ``sequential_retry=False`` stops after the single batch attempt and
        reports why: the retry costs one rebuild per edge (measured about 6 s
        each), so the all-edges path only pays it when the caller bounded the
        edge count.

        ``timings`` collects ``build_ms`` and ``rebuild_ms`` so a caller can see
        where a slow call spent its time instead of guessing (2026-11-19 report,
        P1-4: a single chamfer took 25-56 s and nothing in the reply said why).

        ``estimates`` turns the call into a MEASURED one: a list parallel to
        ``names`` holding the mm3 each edge can legitimately give up, and the
        body's volume is read before and after. This exists because of the
        2026-12-02 report, and the failure it documents is not a wrong number in
        a field - it is a reply that says the fillet was made. A 10 mm edge at R3
        supports 19.31 mm3; CATIA removed 165.57 mm3, because the edge's upper end
        lands on a tangency seam and neither propagation mode stops there, and
        this method answered `1/1 done`, `isError=False`. The reporter found it
        only by subtracting volumes by hand.

        So: an over-cut is treated exactly like a failed rebuild - the batch is
        removed and rebuilt one edge at a time, with a volume reading per edge, so
        the offending edge can be NAMED, rolled back, and the rest kept. That
        ordering matters: without it the only options are "keep 8.6x" and "throw
        the whole call away". ``allow_overcut`` skips the check for a caller who
        knows the chain is what they want.

        ``build_all(refs)`` builds ONE feature holding every reference - what
        the CATIA UI does when several edges are selected - and returns it. That
        is not an optimisation: four edges of a closed loop cannot be built as
        four features, because the second one has to close on the first one's
        surface and `UpdateObject` refuses (report 2026-12-02, F-1: a 30 mm square
        loop answered 2/4). Measured the same day: one feature, four edges, one
        update -> 10 faces (6 + 4 fillets, no corner patches) and a removal of
        0.96x the four edges' own estimate. When `build_all` raises, this method
        falls back to `add` per edge exactly as before.

        ``chain_mode`` is `propagation='tangency'`, and it now REFUSES. Until
        0.3.170 that mode passed ``enforce=False`` on the argument that following
        the chain is the point of it - and the report answered with a 7.44x
        removal reported as `ok: true`, which broke a part without saying so.
        A chain that really is wanted passes ``allow_overcut=true``; a chain that
        happens is a `CHAIN_PROPAGATED` failure.
        """
        done, failed, created = [], [], []
        #: Edges the single feature refused to hold because the chain already
        #: covers them - neither done by this call nor failed in it.
        not_added: list[str] = []
        verify = estimates is not None and not allow_overcut and part is not None
        refuse_overcut = verify and enforce
        overcut: list[dict[str, Any]] = []
        batch_overcut: dict[str, Any] | None = None
        volume_before = self._solid_volume_mm3(part, body) if verify else None
        budget = (sum(value for value in (estimates or []) if value)
                  if verify else None)
        budget_note = ""
        # `modified` WAS AN ASSERTION, AND IT WAS WRONG (2026-12-11 report, P1-2).
        # The report's third attempt answered `done: 0` and `modified: false`
        # while a `倒圆角.1` stayed in the tree and the edge table had been
        # shredded - so the caller retried with a new radius on a part it had
        # been told was untouched, and had to rebuild it three times. The flag is
        # now read off the tree: whatever feature this call left behind makes it
        # true, whatever it claims.
        features_before = (self._body_feature_names(body)
                           if body is not None else None)

        def created_names() -> list[str]:
            """Feature names the features CREATED BY THIS CALL carry now."""
            out: list[str] = []
            for feature in created:
                try:
                    out.append(str(feature.Name))
                except Exception:                # noqa: BLE001 - gone or renamed
                    pass
            return out

        def leftovers() -> list[str]:
            """Stray features: new names that this call did NOT report done."""
            # 0.3.203 (2026-12-23 report B4): this used to be every new name,
            # which included the fillets the call had just BUILT and reported
            # in `done` - so partial_ok=true with 4/8 built printed 'ALSO LEFT
            # BEHIND: 倒圆角.23 ... - this call changed the tree even though no
            # edge was reported done' about the four good fillets themselves,
            # and offered them in data.features_left for deletion.
            if features_before is None:
                return []
            try:
                present = self._body_feature_names(body)
            except Exception:                    # noqa: BLE001 - then say nothing
                return []
            built = set(created_names())
            return [name for name in present
                    if name not in features_before and name not in built]

        build_started = time.perf_counter()
        if build_all is not None:
            try:
                feature = build_all(refs)
                skips = set(batch_skipped or ())
                done.extend(name for index, name in enumerate(names)
                            if index not in skips)
                not_added.extend(name for index, name in enumerate(names)
                                 if index in skips)
                if feature is not None:
                    created.append(feature)
            except Exception as error:        # noqa: BLE001 - fall back below
                # ONE FEATURE FAILED: say so through `rebuild_error`, which the
                # block below already treats as "fall back to one edge at a time".
                # Reporting N separate creation failures would be a fiction.
                failed = [(name, str(error).splitlines()[0][:120]) for name in names]
        else:
            for name, ref in zip(names, refs):
                try:
                    feature = add(ref)
                    done.append(name)
                    if feature is not None:
                        created.append(feature)
                except Exception as error:    # noqa: BLE001 - reported per edge
                    failed.append((name, str(error).splitlines()[0][:120]))
        if timings is not None:
            timings["build_ms"] = int((time.perf_counter() - build_started) * 1000)

        rebuild_error = (failed[0][1] if (build_all is not None and failed
                                           and not done) else None)
        rebuild_started = time.perf_counter()
        if created and part is not None:
            try:
                if len(created) == 1:
                    # ONE FEATURE: update THAT feature, as pad/pocket do. The
                    # 2026-11-19 report measured a single chamfer taking 25-56 s
                    # on a 140-face part while pad took 0.3 s in the same
                    # session, and the difference is exactly this call:
                    # part.Update() rebuilds the whole tree, UpdateObject(feature)
                    # updates one node. A full rebuild is needed only when
                    # several features were created together (their references
                    # all go stale at once), which is the other branch.
                    part.UpdateObject(created[0])
                else:
                    part.Update()
            except Exception as error:        # noqa: BLE001 - reported below
                rebuild_error = str(error).splitlines()[0][:120]
        if timings is not None:
            timings["rebuild_ms"] = int((time.perf_counter() - rebuild_started) * 1000)

        # THE BATCH IS CHECKED AS A WHOLE, ONCE. Per-edge volumes are not
        # available here - the batch builds every feature first and rebuilds
        # once - but the total is enough to know the answer is wrong, and the
        # per-edge retry below then measures each edge separately.
        removed_total: float | None = None
        # WHICH WAY EACH EDGE MOVED, because the net of a mixed group says
        # nothing. A concave fillet adds what a convex one removed, so four R15s
        # answered "net 0.0000 - 0.00x" (2026-12-02 report, §3.2): a number that
        # reads like a failure everywhere else and is the correct answer here.
        taken = put_back = 0.0
        taken_edges = put_edges = 0
        per_edge: list[tuple[str, float, float | None]] = []
        # What the edges that ACTUALLY BUILT can account for. The batch budget is
        # the sum over what was requested, and comparing one built edge's removal
        # with three edges' allowance reads as 1/3 of a fillet (measured
        # 2026-12-02: 203.8717 against 611.6152 answered 0.33x for a legal R5).
        built_budget = 0.0
        built_budgeted = 0
        if verify and not rebuild_error and created:
            volume_after = self._solid_volume_mm3(part, body)
            if volume_before is not None and volume_after is not None:
                removed_total = volume_before - volume_after
                if budget_override is not None:
                    budget = budget_override
                if refuse_overcut and self._is_overcut(removed_total, budget):
                    refined, note = self._refined_budgets(part, names, radius)
                    if refined is not None and not self._is_overcut(removed_total,
                                                                   refined):
                        budget = refined
                        budget_note = note
                    else:
                        batch_overcut = self._overcut_record(
                            list(names), removed_total,
                            refined if refined is not None else budget,
                            radius, label)

        shown = f"{label}{radius}" if label.endswith("R") else f"{label} {radius}"
        head = f"{shown}: {len(done)}/{len(names)} edge(s) done"
        if rebuild_error or batch_overcut:
            # One edge that cannot rebuild used to lose the whole batch: "0/3
            # done" for three edges of which two were fine (reported 2026-10-23).
            # Separate updates are what actually works for adjacent edges, so
            # fall back to one edge at a time - the batch was only ever an
            # optimisation.
            self._remove_created(created)
            done, failed, created = [], [], []
            removed_total = None
            why = (rebuild_error if rebuild_error is not None else
                   f"the batch removed {batch_overcut['removed_mm3']:.4f} mm3 "
                   f"where these edges can account for "
                   f"{batch_overcut['predicted_mm3']:.4f} mm3 "
                   f"({batch_overcut['ratio']:.2f}x)")
            if not sequential_retry:
                head = (f"{shown}: 0/{len(names)} edge(s) done. "
                        f"{'The single batch rebuild failed' if rebuild_error else 'The single batch attempt was rolled back'} "
                        f"({why}) and the features it "
                        "created were removed again, so the body is unchanged. "
                        f"The {len(names)} edges were NOT retried one at a time: "
                        "each retry is a separate rebuild and a separate feature "
                        "(measured: about 0.6 s per edge that takes, more for the "
                        "ones that refuse - 381 edges of a real part took 458 s), "
                        "and this call was given more edges than it will spend "
                        "that on.")
                if strict:
                    # "0/381 done" as ordinary prose is the same half-truth the
                    # 2026-11-14 report caught on a two-edge batch: nothing was
                    # built, and any caller branching on status was told the call
                    # succeeded. It travels as a failure with modified=false.
                    left = leftovers()
                    raise CodedError(
                        head
                        + (f" NOT CLEAN: {len(left)} feature(s) from this call are "
                           f"still in the tree ({', '.join(left[:4])}) and "
                           "effects.modified is true for that reason - inspect the "
                           "part before retrying with another radius."
                           if left else ""),
                        code="EDGES_REJECTED", modified=bool(left),
                        stage="execute",
                        data={"kind": "chamfer" if label == "Chamfer" else "fillet",
                              "value": radius, "requested": len(names), "done": 0,
                              "applied": [], "rejected": [], "not_attempted": True,
                              "features_left": left},
                        next_actions=[
                            "Send a bounded set of edges instead of all of them "
                            "(catia_list_edges shows length and bounding faces), "
                            "or raise max_edges to pay for the one-at-a-time retry",
                        ])
                return head
            fresh_names, fresh_refs = (resolve() if resolve is not None
                                       else (names, refs))
            for position, (name, ref) in enumerate(zip(fresh_names, fresh_refs)):
                edge_before = (self._solid_volume_mm3(part, body)
                               if verify else None)
                try:
                    feature = add(ref)
                except Exception as error:    # noqa: BLE001 - reported per edge
                    failed.append((name, str(error).splitlines()[0][:120]))
                    continue
                try:
                    if feature is not None:
                        part.UpdateObject(feature)
                    else:
                        part.Update()
                except Exception as error:    # noqa: BLE001 - roll this one back
                    if feature is not None:
                        self._remove_created([feature])
                    failed.append((name, "rebuild failed: "
                                        + str(error).splitlines()[0][:110]))
                    continue
                if verify and edge_before is not None:
                    edge_after = self._solid_volume_mm3(part, body)
                    edge_budget = (estimates[position]
                                   if estimates and position < len(estimates)
                                   else None)
                    if edge_after is not None:
                        cut = edge_before - edge_after
                        if refuse_overcut and self._is_overcut(cut, edge_budget):
                            # Before rolling it back, ask what the edge's own
                            # dihedral says: on a 37-degree tip the 90-degree
                            # section is 7.8x too small and the "over-cut" is the
                            # correct answer (report F-2).
                            refined, angle = self._refined_budget_mm3(part, name,
                                                                      radius)
                            if refined is not None and not self._is_overcut(cut,
                                                                           refined):
                                edge_budget = refined
                                budget_note = self._angle_note(angle, refined)
                            else:
                                # ROLLED BACK, and the rollback is the only reason
                                # the next edge can still be built: a runaway
                                # fillet eats the faces its neighbours sit on.
                                if feature is not None:
                                    self._remove_created([feature])
                                record = self._overcut_record(
                                    [name], cut,
                                    refined if refined is not None else edge_budget,
                                    radius, label)
                                record["position"] = position + 1
                                overcut.append(record)
                                continue
                        per_edge.append((name, cut, edge_budget))
                        if edge_budget:
                            built_budget += edge_budget
                            built_budgeted += 1
                        removed_total = (cut if removed_total is None
                                         else removed_total + cut)
                        if cut >= 0:
                            taken += cut
                            taken_edges += 1
                        else:
                            put_back -= cut
                            put_edges += 1
                done.append(name)
                if feature is not None:
                    created.append(feature)
            head = (f"{shown}: {len(done)}/{len(names)} edge(s) done after a "
                    f"one-at-a-time retry ({why})")
        if verify and estimates and not built_budgeted and len(done) < len(names):
            # The SAME accounting on the batch path, where nothing was retried:
            # some edges refused at creation, so the removal is compared with the
            # allowance of the edges that built. `names` and `estimates` are
            # parallel; `left` handles a caller that sent the same label twice.
            left = list(done)
            for label_name, allowance in zip(names, estimates):
                if allowance and label_name in left:
                    left.remove(label_name)
                    built_budget += allowance
                    built_budgeted += 1
        if done:
            # A 246-edge outline can take 44 of them: listing every name turned
            # the reply into twenty thousand characters, so the first twelve are
            # named and the rest are counted.
            head += f" ({', '.join(done[:12])}"
            head += (f" ... and {len(done) - 12} more)" if len(done) > 12 else ")")
            # Which radius each edge got, spelled out: the same edge can be sent
            # again in a later call with a different radius, and the reply used to
            # name the edges without saying what was applied to them (reported
            # 2026-10-25, after two edges were rebuilt at the wrong radius).
            try:
                stamp = f"{float(radius):g}"
            except (TypeError, ValueError):
                stamp = str(radius)
            short = [str(name).split(" ")[0] for name in done[:12]]
            head += " [applied " + ", ".join(f"{n}@R{stamp}" for n in short) + "]"
        if verify:
            # The number the caller came for goes BEFORE the prose about what
            # failed: the 2026-12-02 report (§4) is the case study for a sentence
            # that was already there and never read because of where it sat.
            #
            # An over-cut already rolled itself back, so this is what SURVIVED.
            # When every edge was refused there is no surviving total, and saying
            # "not measured" would be false: the reading is the over-cut below.
            note_budget = (built_budget if (done and len(done) < len(names)
                                            and built_budgeted == len(done))
                           else budget)
            head += ((" [volume: measured for every edge; the OVER-CUT below is "
                      "what the reading said]") if overcut and removed_total is None
                     else self._volume_note(
                         removed_total, note_budget,
                         unreadable=volume_before is None,
                         split=(taken_edges, put_edges, taken, put_back),
                         edges=len(done), per_edge=per_edge))
        if budget_note:
            head += budget_note
        if not_added:
            shown_names = ", ".join(str(name).split(" ")[0]
                                    for name in not_added[:8])
            if len(not_added) > 8:
                shown_names += f" and {len(not_added) - 8} more"
            head += (f". {len(not_added)} of the {len(names)} edge(s) were refused "
                     f"by {join_call} while the single feature was being "
                     f"assembled ({shown_names}), and the feature built and "
                     "updated anyway. The measured cause is the round started on a "
                     "neighbouring edge running along a tangent chain and already "
                     "covering them: on a 1 mm stadium plate at R0.5 the four "
                     "1 mm seam edges were refused for exactly that reason, and "
                     "the eight others removed 0.994x of what they account for "
                     "(2026-12-11 report, P1-1). "
                     + ("Those edges are ROUNDED, as part of the chain - they are "
                        "not in `done` because this call did not add them one by "
                        "one. Do not build them again: a second fillet on a "
                        "covered edge fails and takes the tree with it"
                        if join_call == "AddObjectToFillet" else
                        "Those edges are BEVELLED as part of the chain - they are "
                        "not in `done` because this call did not add them one by "
                        "one. Do not build them again: a second chamfer on a "
                        "covered edge fails and takes the tree with it"))
        if failed:
            head += ". Rejected: " + "; ".join(
                f"{n} -> {m}" for n, m in failed[:8])
            if len(failed) > 8:
                # The count is the information; 202 near-identical lines are not.
                head += (f"; and {len(failed) - 8} more edge(s) refused the same "
                         "way - catia_list_edges lists them all with length and "
                         "bounding faces")
            head += self._rejection_reason([n for n, _ in failed])
            retry = self._retry_later_hint(failed)
            if retry:
                # `_rejection_reason` already ends the sentence with a period.
                head = head.rstrip(".")

                head += retry
            hint = self._coplanar_hint([n for n, _ in failed])
            if hint:
                head += hint
            segmented = self._segmented_outline_hint([n for n, _ in failed], part)
            if segmented:
                head += segmented
        if overcut:
            # A FAILURE STATE, always reported as one. 0.3.165 answered
            # "1/1 edge(s) done" for a fillet that removed 8.6x what the edge
            # supports, and the 2026-12-02 reporter had to subtract volumes by
            # hand to find out. modified is true when something else in the same
            # call still built, because "this failed" and "nothing happened" are
            # different facts.
            head += self._overcut_sentence(overcut, radius, label)
            if chain_mode:
                head += (" This call asked for the tangent CHAIN "
                         "(propagation='tangency'), and the chain ran past the "
                         "edges it was given - which is what it is for, and also "
                         "why it cannot be left unmeasured: 7.44x answered "
                         "`ok: true` on the 2026-12-02 report's part and broke it. "
                         "If the whole chain is what you meant, resend with "
                         "allow_overcut=true.")
            left = leftovers()
            raise CodedError(
                context + head
                + (f" ALSO LEFT BEHIND: {', '.join(left[:4])} - this call changed "
                   "the tree even though it refused." if left else ""),
                code="CHAIN_PROPAGATED" if chain_mode else "FILLET_OVERCUT",
                modified=bool(done) or bool(left),
                stage="execute",
                data={
                    "kind": "chamfer" if label == "Chamfer" else "fillet",
                    "value": radius,
                    "requested": len(names),
                    "done": len(done),
                    "applied": list(done),
                    "overcut": overcut,
                    "rejected": [name for name, _ in failed],
                    "rejected_reasons": self._edge_failure_reasons(
                        failed, radius, lengths, names),
                },
                next_actions=[
                    "The over-cut edge was rolled back, so the body holds only "
                    "the fillets that stayed within their estimate",
                    "Check what the edge ENDS on: an edge whose endpoint lands on "
                    "a tangency seam (a plane meeting a round face at 180 degrees) "
                    "gives CATIA nothing to stop against, and neither propagation "
                    "mode stops there - measured 165.5690 mm3 against 19.3142",
                    "If the whole chain is what you meant, resend it with "
                    "allow_overcut=true and read the 'chain_mm' in data.overcut "
                    "to see how much edge the feature really covered",
                    "Alternatively round the radius in the sketch that creates the "
                    "edge, or cut the transition with the catia_gsd_* tools",
                ])
        # A shortfall fully explained by `not_added` is not a failure: those edges
        # are covered by the chain this call built, so the caller's intent (the
        # whole ring is rounded) is met. Only a real `failed` edge, or a shortfall
        # with no explanation, is refused (2026-12-11 report, P1-1).
        if strict and len(done) < len(names) and (failed or not not_added):
            self._raise_batch_failure(label, radius, names, done, failed, head,
                                      context=context, left=leftovers(),
                                      built=created_names(),
                                      reasons=self._edge_failure_reasons(
                                          failed, radius, lengths, names))
        return head

    @staticmethod
    def _overcut_sentence(overcut: list[dict[str, Any]], radius: Any,
                          label: str) -> str:
        """The over-cut, named edge by edge, with the chain length it implies."""
        shown = []
        for row in overcut[:4]:
            edges = ", ".join(row["edges"][:3])
            if len(row["edges"]) > 3:
                edges += f" and {len(row['edges']) - 3} more"
            size = abs(float(row["removed_mm3"]))
            word = "added" if row["removed_mm3"] < 0 else "removed"
            text = (f"{edges} {word} {size:.4f} mm3 where the "
                    f"edge can account for {row['predicted_mm3']:.4f}")
            if row.get("ratio"):
                text += f" ({row['ratio']:.2f}x)"
            if row.get("chain_mm") and row.get("edge_length_mm"):
                text += (f" - that is {row['chain_mm']:.1f} mm of edge, and the "
                         f"edge is {row['edge_length_mm']:.4f} mm long")
            shown.append(text)
        more = "" if len(overcut) <= 4 else f"; and {len(overcut) - 4} more"
        kind = "chamfer" if label == "Chamfer" else f"fillet R{float(radius):g}"
        return (f" OVER-CUT: {kind} changed the body by far more than the edges "
                f"it was given can explain, so it was ROLLED BACK rather than "
                f"kept. "
                + "; ".join(shown) + more +
                ". CATIA's fillet call has only two propagation modes and neither "
                "means 'this edge only': 0 = catMinimalFilletEdgePropagation, "
                "1 = catTangencyFilletEdgePropagation (PartTypeLib.tlb), and an "
                "edge ending on a tangency seam keeps going under both - measured "
                "165.5690 mm3 at 0 against 496.4937 mm3 at 1 on the same 10 mm "
                "edge.")

    def _overcut_record(self, edges: list[str], removed: float | None,
                        budget: float | None, radius: Any,
                        label: str) -> dict[str, Any]:
        """One over-cut, in the numbers that let a caller decide what to do.

        ``chain_mm`` is the length of edge the removal corresponds to, and it is
        the sentence's whole point: 165.5690 mm3 at R3 is 85.7 mm of fillet on an
        edge that is 10.0000 mm long, which is the geometry saying "I kept going"
        rather than "the radius was too big". ``edge_length_mm`` is recovered
        from the budget, so both numbers come from quantities already measured.
        """
        record: dict[str, Any] = {
            "edges": list(edges),
            "removed_mm3": None if removed is None else round(removed, 4),
            "predicted_mm3": None if budget is None else round(budget, 4),
            "ratio": None,
            "chain_mm": None,
            "edge_length_mm": None,
        }
        if removed is not None and budget:
            # magnitude: a concave fillet ADDS material, and its over-cut is just
            # as much an over-cut (2026-12-02, measured -1668.4975 for a legal R15).
            record["ratio"] = round(abs(removed) / budget, 3)
        rate = None
        try:
            value = float(radius)
        except (TypeError, ValueError):
            value = None
        if label.upper().startswith("FILLET") and value:
            rate = (1 - 3.141592653589793 / 4) * value * value
        if rate:
            record["chain_mm"] = round(abs(removed or 0.0) / rate, 3)
            if budget:
                record["edge_length_mm"] = round(budget / rate, 4)
        return record

    @staticmethod
    def _volume_note(removed: float | None, budget: float | None,
                     unreadable: bool = False,
                     split: tuple[int, int, float, float] | None = None,
                     edges: int = 0,
                     per_edge: list[tuple[str, float, float | None]]
                     | None = None) -> str:
        """What the call actually took off, beside what it was allowed to.

        Published on EVERY verified call, not only on the over-cut: a caller who
        wants to know whether a 14-edge batch did what they meant has no other
        number to check, and the ratio is the one that says "look here".
        """
        if removed is None and budget is None:
            return (" [volume: not measured"
                    + (", because the body's volume could not be read" if unreadable
                       else "") + ", so no over-cut check ran]")
        if removed is None:
            return " [volume: not measured, so no over-cut check ran]"
        word = "removed" if removed >= 0 else "added"
        if split and split[0] and split[1]:
            # Both directions in one call. The net is still published - it is what
            # the body did - but a RATIO on it would compare a sum of additions and
            # removals against a sum of estimates, which is not a fillet's size.
            got_removed, got_added = split[2], split[3]
            # WHICH edge went which way. The counts alone ("2 removed, 2 added")
            # tell a caller that the group cancelled out and not which two to
            # look at; the per-edge readings were already taken here and thrown
            # away. The 2026-12-02 report asked for exactly this (§3.2).
            detail = ""
            if per_edge:
                shown = []
                for edge_name, cut, edge_budget in per_edge[:8]:
                    piece = (f"{str(edge_name).split(' ')[0]} "
                             f"{'removed' if cut >= 0 else 'added'} {abs(cut):.4f}")
                    if edge_budget:
                        piece += f" ({abs(cut) / edge_budget:.2f}x)"
                    shown.append(piece)
                detail = "; per edge: " + ", ".join(shown)
                if len(per_edge) > 8:
                    detail += f", and {len(per_edge) - 8} more"
            return (f" [volume: net {word} {abs(removed):.4f} mm3 "
                    f"({split[0]} edge(s) removed {got_removed:.4f}, "
                    f"{split[1]} edge(s) added {got_added:.4f}){detail}; no ratio - "
                    "a net of mixed signs is not a fillet's size, and the over-cut "
                    "check runs per edge, not on this number]")
        if budget is None:
            return (f" [volume: {word} {abs(removed):.4f} mm3; no estimate for "
                    "these edges, so the ratio is unknown]")
        ratio = abs(removed) / budget if budget else 0.0
        note = (f" [volume: {word} {abs(removed):.4f} mm3 where these edges can "
                f"account for {budget:.4f} - {ratio:.2f}x]")
        if edges > 1 and ratio < 0.5:
            # No per-edge volumes here (the batch builds every feature before one
            # rebuild), so the only honest reading of a near-zero net is "some of
            # these pushed the other way": a concave fillet adds material.
            note += (" [a net this small across "
                     f"{edges} edge(s) is what MIXED SIGNS look like - a concave "
                     "fillet adds what a convex one removed - so this ratio says "
                     "nothing about any single edge; one edge per call gives the "
                     "per-edge numbers]")
        return note

    @staticmethod
    def _retry_later_hint(failed: list[tuple[str, str]]) -> str:
        """The refusals that are about the CURRENT topology, not about the edge.

        Reported 2026-12-02 (§3.1): four top-face edges in one call - the +x pair
        built, then the -x pair's ends became three-face corners and UpdateObject
        failed, including through the one-at-a-time retry (same topology, tried
        again). After the R15 feature had trimmed those edges from 31.0000 mm to
        19.0000 mm, the same two built 2/2 at 0.99x. Nothing in the reply said the
        refusal could be temporary, so the only reading available was "these edges
        cannot be filleted" - and that cost the reporter 10 mm3 of the part.

        Only UpdateObject failures get this sentence. A refusal CATIA explains as
        a geometric impossibility ("no material to remove", an edge too short for
        the radius) is not made better by waiting for the next feature, and saying
        it is would send the caller back with the same call.
        """
        late = [name for name, why in failed if "UpdateObject" in str(why or "")]
        if not late:
            return ""
        shown = "; ".join(late[:6])
        if len(late) > 6:
            shown += f"; and {len(late) - 6} more"
        # A5 (2026-12-04 report): the reporter's workaround was to switch from
        # Edge.N to fingerprints BY HAND, and P04's six hexagon corners then built
        # 6/6. The labels already carry the fingerprint, so the retry can be a
        # paste-ready argument list instead of "find the fingerprint yourself".
        prints = []
        for name in late[:8]:
            inner = str(name).split("(", 1)[1].rstrip(")") if "(" in str(name) else ""
            if "|" in inner:
                prints.append(inner)
        retry = (" Address them by FINGERPRINT in the next call - that is the route "
                 "the 2026-12-04 report used to build all six hexagon corners "
                 f"(edge_fingerprints={prints!r}), because an index is renumbered by "
                 "every feature and a fingerprint is not." if prints else "")
        return (". NOT FINAL: the edge(s) that failed on UpdateObject - " + shown +
                " - failed on this TOPOLOGY, not on geometry. A later feature that "
                "cuts or trims them moves the vertex they end on. Measured on the "
                "2026-12-02 report's part: 2 of 4 top-face edges refused at 31.0000 "
                "mm, then the same 2 built 2/2 at 0.99x once the R15 had trimmed "
                "them to 19.0000 mm. The names above carry their fingerprints, so "
                "send them again after the next feature without re-listing" + retry)

    def _raise_batch_failure(self, label: str, value: float,
                             names: list[str], done: list[str],
                             failed: list[tuple[str, str]], head: str,
                             context: str = "",
                             left: list[str] | None = None,
                             reasons: list[dict[str, Any]] | None = None,
                             built: list[str] | None = None) -> None:
        """A batch that did not do what it was asked is a FAILURE, not a sentence.

        Reported on 2026-11-14 (0.3.126) and again on 2026-11-16 (0.3.138): a
        chamfer asked for two edges answered ``1/2 edge(s) done`` as ordinary
        prose - no ``ok:false``, no ``code``, no ``isError`` - and left an
        asymmetric solid. Every caller that branches on status was told the call
        succeeded, ``catia_run_plan`` counted the step as passed, and the report's
        own volume reading (98007.6155 -> 94081.0753 mm3) is what caught it.

        The sentence was never the problem: it is accurate and detailed. What was
        missing is that ``done < requested`` is a failure state a machine can see.
        So the same text now travels as the message of a ``CodedError``, with the
        applied and rejected lists in ``data``. ``modified`` is true when anything
        did build - "this failed" and "nothing happened" are different facts, and
        the caller of a half-applied bevel needs both.

        ``strict=False`` is for the paths where the CALLER did not ask for a
        specific set: catia_fillet/chamfer with no edge named enumerate every edge
        themselves, and some of those are too short by arithmetic (a bevel of L on
        an edge shorter than 2L cannot meet its neighbour). Counting that as a
        failed call would make the honest use of the tool unusable.
        ``self_enumerated`` is NOT the same as "the caller asked for this set',
        and 0.3.160 got that wrong (2026-11-23 report, P0-2). ``strict=False``
        was justified by "those edges were not named by the caller, so a partial
        result is not a broken promise" - but a 25x45x80 block asked for
        ``catia_fillet(radius=2)`` and answered ``ok: true`` reading "Every edge
        of '零件几何体' (12 edge(s)): enumerated ...", while 4 of the 12 had
        built. The other 8 (the two end faces' rims) refuse because their ends
        land on the fillet surfaces the first four just made, the volume said
        89725.31 against 89495.67, and NOTHING in the reply said a machine could
        read. So the enumerated path passes strict=True as well; what differs is
        the sentence and ``data.self_enumerated``, which tell the caller the
        edges were chosen by the tool rather than by them.
        """
        requested = len(names)
        code = "PARTIAL_EDGES_FAILED" if done else "EDGES_REJECTED"
        kind = "chamfer" if label == "Chamfer" else "fillet"
        # `left` and the per-edge reasons are computed by the caller, which is the
        # only place that can see the tree before and after (2026-12-11, P1-2).
        left = list(left or [])
        raise CodedError(
            context + head
            + (f" ALSO LEFT BEHIND: {', '.join(left[:4])} - this call created "
               "these feature(s) but did not report them as applied."
               if left else ""),
            code=code,
            modified=bool(done) or bool(left),
            next_actions=[
                "catia_list_edges shows each edge's length and bounding faces - a "
                "Fillet.N or Chamfer.N among them is the usual reason the next "
                "one refuses",
                "if the batch is what failed rather than the edge, send the same "
                f"edges one per call (catia_{kind}, one edge each): separate "
                "rebuilds are what works for edges that share a vertex",
            ],
            data={
                "kind": kind,
                "value": value,
                "requested": requested,
                "done": len(done),
                "applied": list(done),
                "applied_features": list(built or []),
                "features_left": left,
                "rejected": [name for name, _ in failed],
                # The dict shape is what 0.3.175 published; the per-edge detail
                # (length, and a classified hint) is added BESIDE it rather than
                # replacing it, so a caller matching on the old key still reads a
                # mapping (2026-12-11 report, P1-1).
                "rejected_reasons": {name: why for name, why in failed},
                "rejected_detail": (reasons if reasons is not None else
                                    [{"edge": name, "reason": why}
                                     for name, why in failed]),
            },
            stage="execute")

    @staticmethod
    def _rejection_reason(labels: list[str]) -> str:
        """Why a fillet can refuse an edge, in the order that actually happens.

        The old sentence named ``catia_gsd_close_surface`` as the usual cause.
        Reported 2026-10-26 with the counter-example: four rejected edges whose
        ``bounded_by`` contained only Sketch and Pad - no GSD surface anywhere -
        while the real common factor was an existing R2.5 fillet meeting them at
        a corner. The fingerprint carries the bounding faces, so the cause can be
        read instead of guessed.
        """
        joined = " ".join(labels)
        if "Fillet." in joined or "Chamfer." in joined:
            return (
                ". These edges are bounded by an existing fillet or chamfer - the "
                "topology, not the argument: two rounds that meet at a corner fight "
                "over the same material, and the second one cannot build. Apply "
                "rounds that share a vertex in ONE call (the batch path builds them "
                "together), or reduce the radius on the later one."
            )
        if "CloseSurface" in joined:
            return (
                ". At least one of these edges came out of a GSD CloseSurface: "
                "those edges cannot take a Part Design fillet, while edges of a "
                "pad in the same body can."
            )
        return (
            ". The refusal is about the topology, not the argument. Usual causes, "
            "in order: an edge adjacent to an existing fillet or chamfer that "
            "shares a vertex with it; an edge shorter than twice the radius; and a "
            "seam edge, where two coplanar faces meet at 180 degrees and there is "
            "no dihedral angle to round off. catia_list_edges shows the bounding "
            "faces of each edge, so a Fillet.N there is the first thing to look for."
        )

    @staticmethod
    def _bounding_faces(label: str) -> int:
        """How many faces the fingerprint inside ``label`` names (0 when none)."""
        inner = label[label.find("(") + 1:label.rfind(")")] if "(" in label else label
        return len([part for part in inner.split("|") if ";" in part])

    @staticmethod
    def _coplanar_hint(labels: list[str]) -> str:
        """Name the real cause when a rejected edge carries three or more faces.

        A solid edge has two bounding faces. Three or more means two of them are
        coplanar - they share a normal and lie in the same plane - so the "edge"
        between them is a 180 degree seam with no dihedral angle and no material
        to round off. Measured by the reporter 2026-10-24: after a boolean union
        of two coplanar bosses, `catia_list_edges` hands out fingerprints like
        `L43.1800|Sketch.9;2|Sketch.10;1|Sketch.9;1`, and every fillet on them
        fails with a bare 'UpdateObject failed' - while their successful edges
        all show exactly two faces. It is a hint rather than a refusal: this
        server cannot measure face normals cheaply, and a part that legitimately
        came out with three bounding faces would still be worth trying.
        """
        suspicious = [label for label in labels
                      if PartDesignDressupMixin._bounding_faces(label) >= 3]
        if not suspicious:
            return ""
        return (
            f" {len(suspicious)} of these edge(s) are bounded by three or more "
            "faces, and a real edge has two: the extra pair is most likely "
            "coplanar (same normal, same plane), so the seam between them has no "
            "dihedral angle and a fillet has no material to remove. That is what "
            "a boolean union of two coplanar bosses leaves behind. Confirm with "
            "catia_list_faces, then either draw the radius in the sketch, or cut "
            "the transition with catia_gsd_* instead of a Part Design fillet. "
            "SECOND CAUSE, and it looks identical: if this edge shares an endpoint "
            "with an edge you have ALREADY filleted, the faces of that fillet are "
            "the extra pair - the boundary really has three faces now. Fillet the "
            "whole chain in ONE call (edge_names=[...]) instead of one by one; "
            "reported 2026-10-25, a six-sided tip took R3.81 on one side and R1.27 "
            "on the next, then refused the third edge for exactly this reason."
        )

    _FINGERPRINT_FACE = re.compile(r"([A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*)\.(\d+);")

    @classmethod
    def _segmented_outline_hint(cls, labels: list[str],
                                part: Any = None) -> str:
        """Name the SEGMENTED OUTLINE when that is why a fillet was refused.

        The 2026-11-13 report (P1-1) paid for this the hard way: a hole cut from a
        12-segment sketch_profile gave a rim of 12 edges, `catia_fillet` refused
        12/12 ("bounded by three or more faces"), and the only advice on offer was
        "draw the radius in the sketch, or cut the transition with catia_gsd_*".
        The reporter then spent a 15-section / 1440-coordinate flare body trying to
        fake a roundover. Redrawing the SAME hole as one closed
        `catia_sketch_spline` left ONE rim edge, and R1.8 filleted 1/1 - the
        measurements are the reporter's, on B30 2026-11-13.

        So when several rejected edges name the SAME sketch or feature, say it: the
        profile was drawn as segments, each segment is its own edge, and the seam
        between two of them has three faces and nothing to round. The fix is at the
        PROFILE, not at the fillet - which is the one thing the old message left
        out.

        Deliberately a hint, not a verdict: this reads fingerprints, and a part can
        legitimately have three faces on an edge for other reasons (an earlier
        fillet meeting it is the other measured one).
        """
        if len(labels) < 3:
            return ""
        # 0.3.203 (2026-12-23 report B4): the fingerprint faces of an edge cut by
        # a ThickSurface are 'ThickSurface.7;1|Sketch.4;1' - the old code took
        # the most frequent face name (ThickSurface.7) and printed the
        # SEGMENTED OUTLINE paragraph for an edge that came from a THICK
        # SURFACE and a sketch that was already ONE closed spline. With the
        # part in hand the hint fires only for a real Sketch with more than one
        # geometric element (single-element sketches and non-sketch owners get
        # no such advice). Without a part (unit tests / direct calls) only
        # sketch-looking names qualify.
        counts: dict[str, int] = {}
        for label in labels:
            named = {f"{m.group(1)}.{m.group(2)}"
                     for m in cls._FINGERPRINT_FACE.finditer(label or "")}
            for name in named:
                counts[name] = counts.get(name, 0) + 1
        if not counts:
            return ""
        owner, hits = max(counts.items(), key=lambda item: item[1])
        # ALL of the rejected edges, not most of them: a fillet that took four and
        # refused four is a different situation (measured on B30 2026-11-13 during
        # 0.3.123's own audit - a mixed batch produced this hint about the PAD's
        # outline, where "redraw it as one spline" is not the fix). The reporter's
        # case was 12/12.
        if hits < 3 or hits != len(labels):
            return ""
        if part is not None:
            obj = None
            try:
                obj = part.FindObjectByName(owner)
            except Exception:                # noqa: BLE001 - unreadable owner
                obj = None
            if obj is None:
                return ""
            elements = getattr(obj, "GeometricElements", None)
            if elements is None:             # a ThickSurface / Pad / ... not a sketch
                return ""
            try:
                if int(elements.Count) <= 1:
                    return ""                  # already ONE curve: not segmented
            except Exception:                # noqa: BLE001 - unknown count, no claim
                return ""
        elif not any(tag in owner for tag in ("Sketch", "草图")):
            return ""
        return (
            f" {hits} of these {len(labels)} edge(s) all come from the same profile "
            f"'{owner}'. That is what a SEGMENTED outline leaves behind: every "
            "segment of the sketch becomes its own edge, and the seam between two "
            "of them is bounded by three or more faces, so there is no dihedral "
            "angle to round. THE FIX IS AT THE PROFILE, NOT AT THE FILLET - "
            "measured by the reporter on B30 2026-11-13 on their own part: a hole "
            "cut from a 12-segment outline refused 12/12, and the SAME hole redrawn "
            "as ONE closed catia_sketch_spline then filleted 1/1 at R1.8. Two calls: "
            "(1) redraw the loop as one curve - catia_sketch_spline(closed=true) "
            "through the same points (catia_sketch_get_geometry lists what the old "
            "sketch holds, and the drawing record has the points if this session "
            "drew them); (2) cut again with catia_pocket and fillet the single rim "
            "edge that results. Keep the radius under half the profile's smallest "
            "radius of curvature, or the fillet will refuse for the next reason "
            "instead.")

    def _fillet_one(self, radius: float, edge_name: Any,
                    propagation: int = 0,
                    allow_overcut: bool = False,
                    budget_override: float | None = None) -> str:
        if not edge_name:
            # Reached only if a caller bypasses _fillet. The whole-feature
            # Reference this branch used to build never worked (see
            # _fillet_all_edges for the four measured cells), so it is gone
            # rather than kept as a dead end. Checked before touching CATIA,
            # so the refusal costs nothing and leaves nothing behind.
            raise ArgumentRejected(
                "catia_fillet needs edge_name, edge_names or edge_anchors. To "
                "round every edge of the body, omit all three and the tool "
                "enumerates them itself.")
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        lengths: list[float | None] = []
        labels, refs = self._resolve_edge_specs(body, [edge_name],
                                               lengths_out=lengths)
        target, scope = refs[0], labels[0]

        fillet = sf.AddNewSolidEdgeFilletWithConstantRadius(
            target,
            propagation,   # 0 = catMinimalFilletEdgePropagation, 1 = tangency
            radius,
        )

        # THE SINGLE-EDGE PATH IS MEASURED TOO. This is the shape the 2026-12-02
        # reporter used for 14 separate calls: `1/1 edge(s) done` came back for a
        # fillet that had removed 165.5690 mm3 where the edge supports 19.3142,
        # and nothing in the reply was checkable by machine.
        before = None if allow_overcut else self._solid_volume_mm3(part, body)
        budget = (
            budget_override
            if budget_override is not None
            else self._round_removal_mm3(radius, lengths[0] if lengths else None)
        )
        budget_note = ""
        try:
            self._safe_update(part, fillet, body)
        except FeatureRejected as error:
            hint = self._coplanar_hint([scope])
            if hint:
                raise FeatureRejected(str(error) + hint,
                                      rolled_back=error.rolled_back) from error
            raise
        removed = None
        if before is not None:
            after = self._solid_volume_mm3(part, body)
            if after is not None:
                removed = before - after
                if self._is_overcut(removed, budget):
                    # Before rolling it back, ask what this edge's own dihedral
                    # says: (1 - pi/4)R^2 L is the 90-degree section, and on a
                    # 37-degree tip the real section is 7.8x bigger (report F-2,
                    # measured on a wedge: 1113.93 against a 1114.10 removal).
                    # Skip the geometric refinement when the caller supplied an
                    # explicit overcut_budget_mm3 ceiling.
                    if budget_override is not None:
                        refined, angle = None, None
                    else:
                        refined, angle = self._refined_budget_mm3(part, scope, radius)
                    if refined is not None and not self._is_overcut(removed,
                                                                   refined):
                        budget = refined
                        budget_note = self._angle_note(angle, refined)
                    else:
                        budget_note = ""
                    if budget_note:
                        pass
                    else:
                        # Rolled back rather than kept: a fillet that ate 8.6x
                        # what the edge supports also ate the faces its neighbours
                        # sit on, so keeping it makes the next call refuse for no
                        # visible reason.
                        self._remove_created([fillet])
                        self.conn.refresh_display()
                        self._clear_selection()
                        record = self._overcut_record([scope], removed, budget,
                                                      radius, "Fillet R")
                        raise CodedError(
                            f"Fillet R{float(radius):g} on {scope} was ROLLED BACK "
                            "instead of reported as done: "
                            + self._overcut_sentence([record], radius, "Fillet R")
                            + " The body is unchanged by this call. The budget "
                            "above is the 90-degree section; a sharper dihedral "
                            "takes more, so pass overcut_budget_mm3= with your own "
                            "figure, or allow_overcut=true to build it anyway.",
                            code="FILLET_OVERCUT", modified=False,
                            stage="execute",
                            data={"kind": "fillet", "value": radius, "requested": 1,
                                  "done": 0, "applied": [], "overcut": [record],
                                  "rejected": [scope]},
                            next_actions=[
                                "This edge's end lands where CATIA has nothing to "
                                "stop the fillet against. Round the whole chain in "
                                "one call (edge_names=[...]) so no intermediate sharp "
                                "edge is needed, or draw the radius in the sketch",
                                "allow_overcut=true builds it anyway and publishes "
                                "'chain_mm' - the length of edge the feature actually "
                                "covered - in data.overcut",
                                "overcut_budget_mm3=<what this edge can remove> keeps "
                                "the guard on with your own number, which is what a "
                                "non-90-degree edge needs",
                            ])
        self.conn.refresh_display()
        self._clear_selection()
        return (f"Fillet created: R{radius} mm on {scope}. Feature: '{fillet.Name}'"
                + self._volume_note(removed, budget) + budget_note
                + self._tree_position(part, body, fillet))

    def _tree_position(self, part: Any, body: Any, feature: Any) -> str:
        """Where the new feature landed in the tree, and why it cannot move.

        Reported 2026-10-25: every Part Design feature is appended to the end of
        the tree and there is no way to place it earlier, so an edge that only
        exists *before* a later feature can never be filleted afterwards - the
        fillet would have to run before that feature, which is a different tree
        order. CATIA's automation surface has no reorder: ``Part`` and ``Body``
        expose no Insert / Reorder / Move (checked on B30 by listing the members
        of both), and dragging is UI-only. Saying where the feature sits and that
        it is last is the only honest answer; the alternative used to be silence
        and a caller wondering why the geometry came out wrong.
        """
        try:
            shapes = body.Shapes
            total = shapes.Count
            index = None
            for i in range(1, total + 1):
                if str(shapes.Item(i).Name) == str(feature.Name):
                    index = i
                    break
        except Exception:  # noqa: BLE001 - the position is informative only
            return ""
        if index is None:
            return ""
        note = (f" It is feature {index} of {total} in '{body.Name}'. New features are "
                "always appended and CATIA exposes no reorder (Part and Body have no "
                "Insert / Reorder / Move), so a fillet cannot be placed before an "
                "existing feature - rebuild in the order you need if it has to.")
        if index != total:
            note += (f" Something already sits after it ({total - index} feature(s)), "
                     "which is worth knowing: the tree order decides which edges exist.")
        return note

    def _chamfer(self, args: dict[str, Any]) -> str:
        # 0.3.156: a two-distance bevel. AddNewChamfer's 3rd argument selects
        # catLengthLength (0) or catLengthAngle (1), and in mode 0 the 6th
        # argument IS the second length. Measured on B30 2026-11-21: on a 100 mm
        # cube, mode 0 with 25 and 20 removes exactly 25*20/2*100 = 25 000 mm3,
        # against 11 374 mm3 for mode 1 at 25 mm / 20 deg. So the capability was
        # always there and only the parameter was missing - the 2026-11-21 report
        # (P0-1) had to cut two triangle sketches instead.
        length2 = args.get("length2")
        if length2 is not None:
            length2 = float(length2)
            if length2 <= 0:
                raise ArgumentRejected(
                    f"length2 must be a positive distance in mm - got {length2:g}. "
                    "Nothing was created.")
        if args.get("swap_distances"):
            # Which adjacent face takes `length` and which takes `length2` is
            # decided by CATIA from the edge's own direction, and this build does
            # NOT expose either length for read-back (measured 2026-11-22:
            # Chamfer.Length and Chamfer.SecondLength both raise 'Item.Length'),
            # so the first attempt can land the wrong way round and the caller
            # cannot tell from the reply. Swapping the two arguments is the whole
            # repair - said here instead of leaving the caller to delete the
            # feature, re-read the docs and rebuild by hand (2026-11-22 report,
            # P1-21). Refused rather than ignored when there is nothing to swap.
            if length2 is None:
                raise ArgumentRejected(
                    "swap_distances=true needs length2: a length/angle bevel has "
                    "no second distance to swap. Send length2 as well, or drop "
                    "this flag. Nothing was created.")
            args = dict(args)
            args["length"], length2 = length2, float(args["length"])
            length2 = float(length2)
        anchors, tol = self._anchor_args(args)
        if anchors:
            specs = []
            names = args.get("edge_names") or []
            if isinstance(names, str):
                names = [names]
            specs.extend(names)
            if args.get("edge_name"):
                specs.append(args["edge_name"])
            # Only passed when it is set: the default call keeps the shape every
            # test double already has (the same rule the measurement code uses).
            extra = {"length2": length2} if length2 else {}
            res = self._edges_by_anchor(
                float(args["length"]), specs, anchors, tol, 1,
                kind="chamfer", angle=float(args.get("angle", 45)),
                on_miss=str(args.get("on_anchor_miss") or "fail"),
                allow_overcut=bool(args.get("allow_overcut")),
                resolve_only=bool(args.get("resolve_only")), **extra)
            return self._wrap_ok(
                "catia_chamfer",
                res,
                data={
                    "length": float(args["length"]),
                    "angle": float(args.get("angle", 45)),
                    "resolve_only": bool(args.get("resolve_only")),
                },
                modified=not bool(args.get("resolve_only")),
            )
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        names = args.get("edge_names") or []
        if isinstance(names, str):
            names = [names]
        if len(names) > 1 or (names and not args.get("edge_name")):
            res = (self._chamfer_many(args["length"], args.get("angle", 45),
                                      list(names), length2=length2)
                   if length2 else
                   self._chamfer_many(args["length"], args.get("angle", 45),
                                      list(names)))
            return self._wrap_ok("catia_chamfer", res, data={"length": args["length"], "angle": args.get("angle", 45)}, modified=True)
        if args.get("edge_name") is None:
            res = (self._chamfer_all_edges(
                       args["length"], args.get("angle", 45),
                       self._edge_budget(args), length2=length2)
                   if length2 else
                   self._chamfer_all_edges(
                       args["length"], args.get("angle", 45),
                       self._edge_budget(args)))
            return self._wrap_ok("catia_chamfer", res, data={"length": args["length"], "angle": args.get("angle", 45)}, modified=True)
        res = (self._chamfer_one(args["length"], args.get("angle", 45),
                                 args.get("edge_name"), length2=length2)
               if length2 else
               self._chamfer_one(args["length"], args.get("angle", 45),
                                 args.get("edge_name")))
        return self._wrap_ok("catia_chamfer", res, data={"length": args["length"], "angle": args.get("angle", 45)}, modified=True)

    def _chamfer_all_edges(self, length: float, angle: float,
                           limit: int, length2: float | None = None) -> str:
        """Chamfer every edge of the body by enumerating them.

        The same dead end as the fillet, measured separately on B30 2026-11-12
        because AddNewChamfer is a different method with a different signature
        (six arguments, mode 1 = length+angle): a Reference to the last feature,
        and a Reference to the whole body, both fail AT CONSTRUCTION with
        "方法 AddNewChamfer 失败" - on a 2-edge cylinder and on a 12-edge
        rectangle, while the volume backs it up by not moving at all. So the
        edges are enumerated and handed to the batch path.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)

        table = self._edge_table(body)
        if not table:
            raise PreconditionRejected(
                "The active body has no edges to chamfer yet. Build the solid "
                "first - a sketch alone has no edges to bevel.")
        total = len(table)
        specs = [{"index": entry["index"],
                  "faces": list(entry["bounded_by"]),
                  "length_mm": entry["length"]}
                 for entry in table]
        sequential = total <= limit
        lengths = sorted(entry["length"] for entry in table
                         if entry["length"] is not None)
        too_short = [value for value in lengths if value < 2 * length]

        head = (f"All {total} edge(s) of '{body.Name}' were OFFERED: the edges "
                f"are enumerated and handed to ONE chamfer feature (what the "
                f"CATIA UI does with a multi-edge selection), because a "
                f"whole-feature chamfer call on a feature/body reference does "
                f"not build on B30 (measured: both fail at construction on a "
                f"2-edge cylinder and a 12-edge rectangle). How many TOOK is in "
                f"the next sentence. ")
        if lengths and too_short:
            # 2*L is where two bevels of this size meet at a shared corner, so
            # the count is a warning about corners, not a proof about any one
            # edge: the arithmetic is the same as the fillet's, which measured
            # 101 of 381 at a radius where every edge was long enough.
            head += (f"{len(too_short)} of {total} edge(s) "
                     f"({len(too_short) / total * 100:.1f} %) are shorter than "
                     f"2*L = {2 * length:g} mm, so a bevel this size meets its "
                     "neighbour at the shared corner - expect those to be "
                     "refused. Shortest edge "
                     f"{lengths[0]:.4f} mm, longest {lengths[-1]:.4f} mm. ")
        if not sequential:
            head += (
                f"More than max_edges={limit}, so ONE batch attempt was made and "
                "the edges were NOT retried one at a time. That attempt is not "
                "free: on a 381-edge part the same batch took 186 s and produced "
                "0 fillets (measured 2026-11-12), and a retry is a separate "
                "rebuild plus a separate feature. ")
            head += ("NEXT: choose the edges yourself and send a bounded batch - "
                     "catia_list_edges shows length and bounding faces.")
        # Same order as the fillet: the arithmetic first, the call last, so a
        # refusal still carries the paragraph that explains the rejected edges.
        started = time.perf_counter()
        try:
            reply = (self._chamfer_many(length, angle, specs,
                                        sequential_retry=sequential, strict=True,
                                        length2=length2)
                     if length2 else
                     self._chamfer_many(length, angle, specs,
                                        sequential_retry=sequential, strict=True))
        except CodedError as refusal:
            enriched = self._as_enumerated(refusal, total, "chamfer")
            enriched.args = (head + str(enriched),)
            raise enriched from refusal
        elapsed = time.perf_counter() - started
        return head + reply + f" Took {elapsed:.1f} s."

    def _chamfer_readback(self, feature: Any, length: float,
                          length2: float | None, angle: float,
                          before_mm3: float | None, after_mm3: float | None,
                          scopes: list[str]) -> str:
        """What the FEATURE says, next to what was asked for (report P1-21).

        The 2026-11-22 report built a 25/20 bevel, saw the right volume, and
        still could not answer "is 25 on the face I meant?" from the reply - the
        tool's own description tells the caller to "do one and look at the
        result", so the reply is where that look belongs.

        What this build can and cannot answer, measured on B30 2026-11-22 on a
        two-distance bevel of a 100 mm cube edge:

        * ``Chamfer.Mode`` reads back (0 = catLengthLength for a two-distance
          bevel, 1 = catLengthAngle) - and stays 0 after ``part.Update()``.
        * ``Chamfer.Length`` and ``Chamfer.SecondLength`` do NOT read back:
          both answer ``Item.Length`` / ``Item.SecondLength``, through the
          typed dispatcher AND through a dynamic one. So the two numbers in
          this sentence are what was SENT, and it says so instead of printing
          them as if they had been confirmed.
        * ``Chamfer.Angle`` reads 45 in mode 0 as well - the default, not a
          bevel angle - so quoting it there would be a reading of something
          that does not apply.

        The removed volume is the physical confirmation: an a x b bevel over L
        mm of edge removes L*a*b/2, which is how the 2026-11-21 report and this
        one both checked the same feature (25 000 mm3 for 25/20 on 100 mm
        against 11 374 for 25 mm at 20 deg).
        """
        try:
            mode = int(feature.Mode)
        except Exception:  # noqa: BLE001 - a removed feature answers nothing
            return ""
        mode_words = {0: "catLengthLength (two distances)",
                      1: "catLengthAngle (length + angle)"}.get(mode, "unknown")
        size = (f"{length:g} x {length2:g} mm" if length2
                else f"{length:g} mm at {angle:g} deg")
        read: list[str] = []
        for name in ("Length", "SecondLength"):
            try:
                value = getattr(feature, name)
                read.append(f"{name}={float(value.Value):g}")
            except Exception:  # noqa: BLE001 - measured absent on this build
                read.append(f"{name}=unreadable")
        lengths_note = (
            "; the feature reads back " + ", ".join(read) + "."
            if all("unreadable" not in item for item in read) else
            f"; the LENGTHS are not readable on this build (measured 2026-11-22: "
            f"Chamfer.Length and .SecondLength both raise 'Item.Length'), so "
            f"{size} are the values that were SENT, not a re-read.")
        text = (f" Read back from '{getattr(feature, 'Name', 'the feature')}': "
                f"Mode={mode} ({mode_words})" + lengths_note)

        removed = None
        if before_mm3 is not None and after_mm3 is not None:
            removed = before_mm3 - after_mm3
        if removed is not None:
            text += f" Removed {removed:.1f} mm3."
            ideal = self._chamfer_ideal(length, length2, angle, scopes)
            if ideal:
                text += (f" An ideal {size} bevel over the {sum(ideal[1]):.1f} mm "
                         f"of edge named here removes {ideal[0]:.1f} mm3; a "
                         "difference means part of the edge was already consumed "
                         "(a neighbouring bevel, a fillet, a corner radius).")
        if length2:
            text += (" Which adjacent face takes which distance follows the edge's "
                     "own direction and cannot be read back here; if the bevel is "
                     "on the wrong side, catia_delete_feature it and repeat with "
                     "swap_distances=true.")
        return text

    @staticmethod
    def _chamfer_ideal(length: float, length2: float | None, angle: float,
                       scopes: list[str]) -> tuple[float, list[float]] | None:
        """Ideal removed volume and the edge lengths it was computed over.

        The scope labels this module builds carry the edge length as
        ``L100.0000`` (see ``_resolve_edge_specs``), which is where the numbers
        come from. When a label does not carry one, the arithmetic is skipped
        rather than guessed - a wrong "expected" value would read as a defect
        in CATIA.
        """
        lengths: list[float] = []
        for scope in scopes:
            match = re.search(r"\bL([0-9.]+)", scope)
            if match is None:
                return None
            try:
                lengths.append(float(match.group(1)))
            except ValueError:
                return None
        if not lengths:
            return None
        total = sum(lengths)
        if length2:
            return (total * length * length2 / 2.0, lengths)
        return (total * length * length * math.tan(math.radians(angle)) / 2.0,
                lengths)

    def _chamfer_many(self, length: float, angle: float, specs: list[Any],
                      sequential_retry: bool = True,
                      strict: bool = True,
                      length2: float | None = None) -> str:
        """Same batching rule as ``_fillet_many``: resolve all, build all, rebuild once."""
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        lengths: list[float | None] = []
        names, refs = self._resolve_edge_specs(body, specs, lengths_out=lengths)

        # mode 0 = catLengthLength, 6th argument = second length (see _chamfer).
        mode, sixth = (0, length2) if length2 else (1, angle)
        created: list[Any] = []

        def add(ref: Any) -> Any:
            feature = sf.AddNewChamfer(
                ref,
                1,       # catTangencyChamferPropagation
                mode,    # 0 = length/length, 1 = length/angle
                0,       # catNoReverseChamfer orientation
                length,
                sixth,   # second length in mode 0, degrees in mode 1
            )
            # Kept for the read-back below: Mode is readable on this build even
            # though the two lengths are not (measured 2026-11-22).
            created.append(feature)
            return feature

        # ONE FEATURE FOR EVERY EDGE (2026-12-17 report, issue 3). The same
        # shape the fillet has had since 0.3.170: Chamfer.AddElementToChamfer
        # appends edges to a feature, which is what selecting several edges in
        # the CATIA UI does. Measured on B30 2026-12-17: a 12-edge box with
        # `catia_chamfer(length=0.25)` answered 4/12 done after the one-at-a-time
        # retry (shared-corner chamfers refuse as separate features); the same
        # 12 edges in ONE feature - seed AddNewChamfer(edge1), AddElementToChamfer
        # for the other 11, one update - built, and removed 6.1667 mm3 against
        # 6.25 mm3 of analytic estimate. The 2026-12-17 report's P06 (wedge key,
        # 13 edges, 0.25 chamfer, 3/13 done) is the same shape.
        batch_skipped: list[int] = []

        def build_chamfer_all(one_refs: list[Any]) -> Any:
            feature = None
            seed = 0
            seed_error: Exception | None = None
            for index, ref in enumerate(one_refs):
                try:
                    feature = sf.AddNewChamfer(
                        ref, 1, mode, 0, length, sixth)
                except Exception as error:      # noqa: BLE001 - next seed
                    seed_error = error
                    batch_skipped.append(index)
                    continue
                seed = index
                break
            if feature is None:
                raise seed_error or RuntimeError(
                    "not one of the selected edges could start a chamfer")
            for index in range(seed + 1, len(one_refs)):
                try:
                    feature.AddElementToChamfer(one_refs[index])
                except Exception:               # noqa: BLE001 - refused by chain
                    batch_skipped.append(index)
            return feature

        before_volume = self._mass_probe(part, body)[0]
        # A bevel has the same failure mode as a fillet - the call says it built
        # and the body says otherwise - so it is measured the same way. Mode 1
        # (length + angle) has no closed-form estimate here, so those pass None
        # and the reply says the ratio is unknown instead of inventing one.
        estimates = ([self._bevel_removal_mm3(length, length2, value)
                      for value in lengths] if length2 else
                     [None for _ in lengths])
        try:
            reply = self._apply_fillets(
                length, names, refs, add, part=part,
                label="Chamfer",
                resolve=lambda: self._resolve_edge_specs(body, specs),
                sequential_retry=sequential_retry,
                strict=strict, body=body,
                estimates=estimates,
                build_all=build_chamfer_all if len(refs) > 1 else None,
                batch_skipped=batch_skipped,
                join_call="AddElementToChamfer")
        except CodedError as refusal:
            # A PARTIAL BEVEL STILL OWES THE READ-BACK. Since 0.3.161 the
            # all-edges path raises when some edges refuse instead of returning
            # that as prose, and the sentence this feature can add - what Mode
            # says and how much material actually went - is exactly what a
            # caller needs then. It is appended rather than lost.
            if created:
                after = self._mass_probe(part, body)[0]
                try:
                    refusal.args = (str(refusal) + self._chamfer_readback(
                        created[0], length, length2, angle,
                        before_volume, after, names),)
                except Exception:  # noqa: BLE001 - the refusal stands without it
                    pass
            raise
        finally:
            self._clear_selection()
            self.conn.refresh_display()
        # A feature that was rolled back answers nothing, and the helper returns
        # "" for it - so a failed batch gains no sentence about a bevel that is
        # not in the tree.
        after_volume = self._mass_probe(part, body)[0] if created else None
        if created:
            reply += self._chamfer_readback(created[0], length, length2, angle,
                                            before_volume, after_volume, names)
        return reply

    def _remove_created(self, features: list[Any]) -> None:
        """Delete features that were created but left the body unbuildable."""
        sel = self.conn.hso
        for feature in features:
            try:
                sel.Clear()
                sel.Add(feature)
                sel.Delete()
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
        try:
            sel.Clear()
        except Exception:
            pass

    def _chamfer_one(self, length: float, angle: float, edge_name: Any,
                     length2: float | None = None) -> str:
        if not edge_name:
            # Same dead end as the fillet: the whole-feature Reference never
            # built (see _chamfer_all_edges). Checked before touching CATIA.
            raise ArgumentRejected(
                "catia_chamfer needs edge_name, edge_names or edge_anchors. To "
                "bevel every edge of the body, omit all three and the tool "
                "enumerates them itself.")
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        labels, refs = self._resolve_edge_specs(body, [edge_name])
        target, scope = refs[0], labels[0]

        # AddNewChamfer(iObjectToChamfer, iPropagation, iMode, iOrientation,
        #               iLength1, iLength2OrAngle) - 6 parameters.
        # iMode matters: 0 is catLengthLength, so the 6th argument is read as a
        # second length. Passing 45 there asked CATIA for a 2 x 45 mm bevel,
        # which can never build - every chamfer failed at UpdateObject until
        # this was measured (2026-10-23). Mode 1 is catLengthAngle, and that is
        # the default; length2 selects mode 0 (measured 2026-11-21).
        mode, sixth = (0, length2) if length2 else (1, angle)
        before_volume = self._mass_probe(part, body)[0]
        chamfer = sf.AddNewChamfer(
            target,
            1,       # catTangencyChamferPropagation
            mode,    # 0 = length/length, 1 = length/angle
            0,       # catNoReverseChamfer orientation
            length,
            sixth,   # second length in mode 0, degrees in mode 1
        )

        update_error = self._try_update(part, chamfer)
        self.conn.refresh_display()
        self._clear_selection()
        if update_error is not None:
            gone = self._remove_feature(part, chamfer, body)
            size = (f"{length:g} x {length2:g} mm (two distances)"
                    if length2 else f"{length} mm at {angle} deg")
            raise CodedError(
                "CATIA rejected the chamfer"
                + (" and it was removed from the tree" if gone else
                   " (the dead feature could NOT be deleted - close the document "
                   "without saving)")
                + f". {size} on {scope}. A chamfer longer "
                "than the adjacent face, or an edge shared with an existing "
                f"fillet, cannot build. Original error: {update_error}"
            , code="FEATURE_REJECTED", stage="execute") from update_error
        size = (f"{length:g} x {length2:g} mm (two distances)"
                if length2 else f"{length} mm at {angle} deg")
        after_volume = self._mass_probe(part, body)[0]
        return (f"Chamfer created: {size} on {scope}. Feature: '{chamfer.Name}'"
                + self._chamfer_readback(chamfer, length, length2, angle,
                                         before_volume, after_volume, [scope]))

    def _var_fillet(self, args: dict[str, Any]) -> str:
        """Create a variable-radius edge fillet via AddNewEdgeFilletWithVaryingRadius."""
        raw_anchors = args.get("edge_anchors")
        if not isinstance(raw_anchors, list) or not raw_anchors:
            raise ArgumentRejected(
                "catia_var_fillet requires a non-empty 'edge_anchors' list of [x, y, z] coordinates (mm).",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        anchors: list[list[float]] = []
        for idx, pt in enumerate(raw_anchors):
            if not isinstance(pt, (list, tuple)) or len(pt) != 3:
                raise ArgumentRejected(
                    f"edge_anchors[{idx}] must be [x, y, z] in mm; got {pt!r}.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            try:
                anchors.append([float(pt[0]), float(pt[1]), float(pt[2])])
            except (TypeError, ValueError) as exc:
                raise ArgumentRejected(
                    f"edge_anchors[{idx}] contains non-numeric value: {pt!r}.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                ) from exc

        has_cps = args.get("control_points") is not None
        has_start = args.get("start_radius") is not None
        has_end = args.get("end_radius") is not None
        if has_cps and (has_start or has_end):
            raise ArgumentRejected(
                "Provide either 'control_points' OR ('start_radius' and 'end_radius'), not both.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        if not has_cps and not (has_start and has_end):
            raise ArgumentRejected(
                "Provide 'control_points' (at least 2 entries) OR both 'start_radius' and 'end_radius'.",
                code="BAD_ARGUMENT",
                stage="validate",
            )

        control_points: list[dict[str, Any]] = []
        if has_cps:
            raw_cps = args["control_points"]
            if not isinstance(raw_cps, list) or len(raw_cps) < 2:
                raise ArgumentRejected(
                    "'control_points' must contain at least 2 entries.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            for idx, cp in enumerate(raw_cps):
                if not isinstance(cp, dict) or cp.get("radius") is None:
                    raise ArgumentRejected(
                        f"control_points[{idx}] must be an object with positive 'radius'.",
                        code="BAD_ARGUMENT",
                        stage="validate",
                    )
                try:
                    r_val = float(cp["radius"])
                except (TypeError, ValueError) as exc:
                    raise ArgumentRejected(
                        f"control_points[{idx}].radius must be numeric.",
                        code="BAD_ARGUMENT",
                        stage="validate",
                    ) from exc
                if not (math.isfinite(r_val) and r_val > 0.0):
                    raise ArgumentRejected(
                        f"control_points[{idx}].radius must be > 0 mm; got {r_val}.",
                        code="BAD_ARGUMENT",
                        stage="validate",
                    )
                has_ratio = cp.get("ratio") is not None
                has_pt = cp.get("point") is not None
                if has_ratio == has_pt:
                    raise ArgumentRejected(
                        f"control_points[{idx}] must specify exactly one of 'ratio' or 'point'.",
                        code="BAD_ARGUMENT",
                        stage="validate",
                    )
                entry: dict[str, Any] = {"radius": r_val}
                if has_ratio:
                    try:
                        ratio = float(cp["ratio"])
                    except (TypeError, ValueError) as exc:
                        raise ArgumentRejected(
                            f"control_points[{idx}].ratio must be numeric.",
                            code="BAD_ARGUMENT",
                            stage="validate",
                        ) from exc
                    if not (math.isfinite(ratio) and 0.0 <= ratio <= 1.0):
                        raise ArgumentRejected(
                            f"control_points[{idx}].ratio must be within [0, 1]; got {ratio}.",
                            code="BAD_ARGUMENT",
                            stage="validate",
                        )
                    entry["ratio"] = ratio
                else:
                    p = cp["point"]
                    if not isinstance(p, (list, tuple)) or len(p) != 3:
                        raise ArgumentRejected(
                            f"control_points[{idx}].point must be [x, y, z] in mm.",
                            code="BAD_ARGUMENT",
                            stage="validate",
                        )
                    entry["point"] = [float(p[0]), float(p[1]), float(p[2])]
                control_points.append(entry)
        else:
            try:
                r0 = float(args["start_radius"])
                r1 = float(args["end_radius"])
            except (TypeError, ValueError) as exc:
                raise ArgumentRejected(
                    "'start_radius' and 'end_radius' must be numeric values in mm.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                ) from exc
            if not (math.isfinite(r0) and r0 > 0.0 and math.isfinite(r1) and r1 > 0.0):
                raise ArgumentRejected(
                    "'start_radius' and 'end_radius' must both be > 0 mm.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            control_points = [
                {"radius": r0, "ratio": 0.0},
                {"radius": r1, "ratio": 1.0},
            ]

        tol = float(args.get("anchor_tol", 1.0))
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory
        app = self.conn.app
        spa = self._topo_measure(part)
        if spa is None:
            raise CodedError(
                "SPAWorkbench is not available; cannot resolve edge anchors for variable fillet.",
                code="UNSUPPORTED_CAPABILITY",
                stage="validate",
                modified=False,
            )

        labels, refs, _report, _missed = self._anchors_to_edges(body, anchors, tol)
        before_volume = self._mass_probe(part, body)[0]

        vb_helpers = (
            "Public Function vf_get_point(m)\n"
            "    Dim p(2)\n"
            "    m.GetPoint p\n"
            "    vf_get_point = p\n"
            "End Function\n"
            "Public Function vf_curve_pts(m)\n"
            "    Dim p(8)\n"
            "    m.GetPointsOnCurve p\n"
            "    vf_curve_pts = p\n"
            "End Function\n"
        )

        def _dist3(a: list[float], b: list[float]) -> float:
            return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)

        def _pt_of_ref(ref_obj: Any) -> list[float]:
            raw = app.SystemService.Evaluate(vb_helpers, 0, "vf_get_point", [spa.GetMeasurable(ref_obj)])
            return [float(raw[0]), float(raw[1]), float(raw[2])]

        # Read start/end coordinates of the primary edge curve (ratio=0 -> pts[0:3], ratio=1 -> pts[6:9])
        curve_raw = app.SystemService.Evaluate(vb_helpers, 0, "vf_curve_pts", [spa.GetMeasurable(refs[0])])
        c_start = [float(curve_raw[0]), float(curve_raw[1]), float(curve_raw[2])]
        c_end = [float(curve_raw[6]), float(curve_raw[7]), float(curve_raw[8])]
        canon_start, canon_end, native_reversed = _canonicalize_edge_endpoints(c_start, c_end)

        # Partition ratio-based endpoints vs interior points
        interior_cps: list[dict[str, Any]] = []
        r_init = control_points[0]["radius"]
        vf = sf.AddNewEdgeFilletWithVaryingRadius(refs[0], 1, 1, r_init)
        for extra_ref in refs[1:]:
            try:
                vf.AddObjectToFillet(extra_ref)
            except Exception as exc:  # noqa: BLE001
                self._remove_feature(part, vf, body)
                raise CodedError(
                    f"CATIA rejected additional edge for variable fillet: {exc}",
                    code="FEATURE_REJECTED",
                    stage="execute",
                ) from exc

        if args.get("name"):
            try:
                vf.Name = str(args["name"])
            except Exception:  # noqa: BLE001
                pass

        try:
            part.Update()
        except Exception as exc:  # noqa: BLE001
            self._remove_feature(part, vf, body)
            raise CodedError(
                f"CATIA rejected variable fillet during initial vertex population: {exc}",
                code="FEATURE_REJECTED",
                stage="execute",
            ) from exc

        # Match ImposedVertices against control points
        imposed = vf.ImposedVertices
        v_count = int(imposed.Count)
        v_entries: list[tuple[Any, list[float]]] = []
        for idx in range(1, v_count + 1):
            vref = imposed.Item(idx)
            v_entries.append((vref, _pt_of_ref(vref)))

        applied_radii: list[dict[str, Any]] = []
        all_ratio = all("ratio" in cp for cp in control_points)
        if all_ratio:
            ordered = sorted(control_points, key=lambda c: float(c["ratio"]))
            cp_start = ordered[0]
            cp_end = ordered[-1]
            interior_cps = ordered[1:-1]
            if v_entries:
                v_start_ref, v_start_pt = min(v_entries, key=lambda ve: _dist3(ve[1], canon_start))
                v_end_ref, v_end_pt = min(v_entries, key=lambda ve: _dist3(ve[1], canon_end))
                vf.ImposedVertexRadius(v_start_ref).Value = float(cp_start["radius"])
                applied_radii.append({"ratio": cp_start["ratio"], "radius_mm": cp_start["radius"], "point_mm": v_start_pt})
                if v_end_ref is not v_start_ref or _dist3(v_end_pt, v_start_pt) > 1e-6:
                    vf.ImposedVertexRadius(v_end_ref).Value = float(cp_end["radius"])
                    applied_radii.append({"ratio": cp_end["ratio"], "radius_mm": cp_end["radius"], "point_mm": v_end_pt})
        else:
            # Match each control point with 'point' to nearest imposed vertex; fall back to ratio endpoints.
            assigned: set[int] = set()
            for cp in control_points:
                target_pt = cp["point"] if "point" in cp else (canon_start if float(cp["ratio"]) <= 0.5 else canon_end)
                best_i = min(range(len(v_entries)), key=lambda i: _dist3(v_entries[i][1], target_pt))
                if best_i in assigned:
                    interior_cps.append(cp)
                    continue
                assigned.add(best_i)
                vref, vpt = v_entries[best_i]
                vf.ImposedVertexRadius(vref).Value = float(cp["radius"])
                applied_radii.append({"radius_mm": cp["radius"], "point_mm": vpt})

        if interior_cps:
            hsf = part.HybridShapeFactory
            hb = None
            try:
                hb = part.HybridBodies.Item("VarFillet_Controls")
            except Exception:  # noqa: BLE001
                hb = part.HybridBodies.Add()
                hb.Name = "VarFillet_Controls"
            for cp in interior_cps:
                try:
                    if "ratio" in cp:
                        native_ratio = (1.0 - float(cp["ratio"])) if native_reversed else float(cp["ratio"])
                        pt_feat = hsf.AddNewPointOnCurveFromPercent(refs[0], None, native_ratio, False)
                    else:
                        px, py, pz = cp["point"]
                        pt_feat = hsf.AddNewPointCoord(px, py, pz)
                    hb.AppendHybridShape(pt_feat)
                    part.UpdateObject(pt_feat)
                    pt_ref = part.CreateReferenceFromObject(pt_feat)
                    vf.AddImposedVertex(pt_ref, float(cp["radius"]))
                    applied_radii.append({"ratio": cp.get("ratio"), "radius_mm": cp["radius"]})
                except Exception as exc:  # noqa: BLE001
                    self._remove_feature(part, vf, body)
                    raise CodedError(
                        f"CATIA rejected interior variable-fillet control point {cp!r}: {exc}",
                        code="FEATURE_REJECTED",
                        stage="execute",
                    ) from exc

        update_error = self._try_update(part, vf)
        self.conn.refresh_display()
        self._clear_selection()
        if update_error is not None:
            gone = self._remove_feature(part, vf, body)
            raise CodedError(
                "CATIA rejected the variable fillet"
                + (" and it was removed from the tree." if gone else " (could not remove dead feature).")
                + f" Edges: {labels}. Original error: {update_error}",
                code="FEATURE_REJECTED",
                stage="execute",
            ) from update_error

        after_volume = self._mass_probe(part, body)[0]
        delta = (after_volume - before_volume) if (before_volume is not None and after_volume is not None) else None
        return success_result(
            "catia_var_fillet",
            f"Variable fillet created on {', '.join(labels)}. Feature: '{vf.Name}'",
            data={
                "feature": str(vf.Name),
                "edges": labels,
                "radii": applied_radii,
                "before_volume_mm3": before_volume,
                "after_volume_mm3": after_volume,
                "delta_volume_mm3": delta,
            },
            modified=True,
        )

