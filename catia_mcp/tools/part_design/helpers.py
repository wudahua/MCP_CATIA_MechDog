"""Shared Part Design constants, _ProbePoints helper, and geometry utils."""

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


# Shared by catia_fillet and catia_chamfer: pick edges by a coordinate that is
# ON them instead of by an index. Reports come in the other direction - a spec
# sheet says 'fillet R2.5 on the edge at (0, 65, -20)' and never says Edge.11.
_EDGE_ANCHOR_PROPERTIES: dict[str, Any] = {
    "edge_anchors": {
        "type": "array",
        "items": {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 3,
            "maxItems": 3,
        },
        "description": (
            "Edges given as [x, y, z] points that lie ON them. Each anchor is "
            "matched to the edge whose minimum distance to it is smallest, and "
            "the reply states the edge name and the measured distance for every "
            "anchor - so 'I selected the wrong edge' becomes visible instead of "
            "producing a legal fillet in the wrong place. An anchor that is "
            "outside anchor_tol, or equally close to two edges, is refused with "
            "the candidates and their distances. Can be combined with edge_names."
        ),
    },
    "anchor_tol": {
        "type": "number",
        "default": 0.5,
        "exclusiveMinimum": 0,
        "description": (
            "How far an anchor may sit from the edge it means, in mm. 0.5 "
            "accepts a coordinate rounded to a tenth; tighten it when two "
            "candidate edges pass close together."
        ),
    },
    "on_anchor_miss": {
        "type": "string",
        "enum": ["fail", "skip"],
        "default": "fail",
        "description": (
            "'fail' (default) refuses the whole batch if ANY anchor is beyond "
            "anchor_tol or ambiguous, and lists every one of them - nothing is "
            "filleted, so no edge gets a feature nobody asked for. 'skip' fillets "
            "the anchors that do match and reports the misses in the reply, which "
            "is what a long coordinate table needs: 20 anchors with one bad "
            "coordinate should not cost 20 round trips."
        ),
    },
    "resolve_only": {
        "type": "boolean",
        "default": False,
        "description": (
            "Match the anchors and STOP - build nothing, return JSON. Each row "
            "carries {anchor, edge, fingerprint, length_mm, bounded_by, "
            "distance_mm, status}. Matching costs one measurement per anchor per "
            "edge of the body (46 ms each on the 91-edge part in the 2026-12-02 "
            "report, 3.3 s for one anchor), and every call that takes anchors "
            "pays it again - so a caller with a coordinate table should resolve "
            "ONCE here, then address the edges by 'fingerprint', which needs no "
            "sweep at all. Nothing is created, so this is safe to run against a "
            "part you are not ready to change."
        ),
    },
}


class _ProbePoints:
    """A few scratch points in a throwaway geometrical set.

    CATIA's minimum-distance API takes a POINT REFERENCE, not a coordinate, so
    turning "[x, y, z] from a report" into "which edge is this" needs a real
    point object. They are collected in one set and that set is deleted on the
    way out (field-verified on B30 2026-10-25: Selection.Delete removes the set
    itself, leaving HybridBodies.Count back at 0), so the reply can quote
    coordinates without leaving anything in the caller's model tree.
    """

    NAME = "MCP_probe_points"

    def __init__(self, conn: Any, part: Any, body: Any = None) -> None:
        self.conn = conn
        self.part = part
        #: The body the anchors will be matched in, when the caller has it.
        #: ``close`` updates THIS instead of the whole document when it can - see
        #: ``update`` for why a full rebuild per anchor is not acceptable.
        self.body = body
        self.factory = part.HybridShapeFactory
        # What was in work BEFORE the scratch set existed. Adding a HybridBody
        # moves InWorkObject onto it, and deleting the set does not move it
        # back: in a document that already holds a geometrical set (any GSD
        # write leaves one), the in-work object ends up on that other set, and
        # every Part Design factory then answers a bare E_FAIL while the
        # references are perfectly good. Field-measured 2026-10-30 on B30: the
        # same edge reference that fails there builds a fillet the moment
        # InWorkObject is set back to the body.
        self._in_work = self._read_in_work()
        self.set = part.HybridBodies.Add()
        self.set.Name = self.NAME
        self.shapes: list[Any] = []
        self._updated = False

    def _read_in_work(self) -> Any:
        try:
            return self.part.InWorkObject
        except Exception:  # noqa: BLE001 - nothing to restore is fine
            return None

    def _restore_in_work(self) -> None:
        previous = self._in_work
        if previous is None:
            return
        try:
            if str(self.part.InWorkObject.Name) == str(previous.Name):
                return
        except Exception:  # noqa: BLE001 - unreadable means "probably wrong"
            pass
        try:
            self.part.InWorkObject = previous
        except Exception:  # noqa: BLE001 - better a stale in-work than a raise
            pass

    def add(self, x: float, y: float, z: float) -> Any:
        point = self.factory.AddNewPointCoord(float(x), float(y), float(z))
        self.set.AppendHybridShape(point)
        self.shapes.append(point)
        self._updated = False
        return point

    def add_on_edge(self, edge: Any, ratio: float) -> Any:
        """A point at ``ratio`` along a TOPOLOGICAL edge.

        Measured on B30 2026-11-15 (`scripts/b30_v0431_probe_edge_samples.py`):
        this works on every OPEN edge - 12/12 on a padded plate, 18/18 once four
        corners were filleted, and five points at 0/25/50/75/100 % of a 40 mm edge
        landed at exactly 10.000 mm apart - and is refused on a CLOSED rim (0/2
        on a padded circle's two rims), the same matrix the engrave code found:
        point-on-curve needs a curve with two ends.

        The edge is passed as the OBJECT, not as ``cell.Reference``: both work,
        but ``TriDimFeatEdge.GetCurve()`` does NOT exist on this build (measured
        the same day: ``<unknown>.GetCurve``), which is why the route through the
        edge's curve is closed and this one is not.
        """
        point = self.factory.AddNewPointOnCurveFromPercent(edge, float(ratio), 0)
        self.set.AppendHybridShape(point)
        self.shapes.append(point)
        self._updated = False
        return point

    def update(self) -> None:
        """One rebuild for every point added since the last one.

        THE SCOPE OF THE REBUILD IS THE POINT (2026-11-19 report, P1-4). This
        used to be ``part.Update()`` - the WHOLE document's tree - and it ran once
        per anchor, so a twenty-anchor fillet rebuilt the entire part twenty
        times: the report measured single-edge chamfers at 25-56 s on a 140-face
        part while pad took 0.3 s, and the reply said nothing about where the time
        went. ``UpdateObject(self.set)`` updates the scratch set, which is all a
        probe point needs: measured on B30 2026-11-19, the distance from the
        probe to the edge it sits on is exactly 0.0000 mm after it, exactly as
        after a full rebuild. The full rebuild stays as the fallback, so a build
        that refuses a partial update behaves as it did.
        """
        if self._updated or not self.shapes:
            return
        try:
            self.part.UpdateObject(self.set)
        except Exception:  # noqa: BLE001 - fall back to what always worked
            self.part.Update()
        self._updated = True

    def close(self) -> None:
        try:
            sel = self.conn.hso
            sel.Clear()
            sel.Add(self.set)
            sel.Delete()
            sel.Clear()
        except Exception:  # noqa: BLE001 - a leftover probe set is not fatal
            pass
        # Updating the BODY, not the document, for the same reason `update` does:
        # the solid's topology did not change when the scratch set went away, and
        # a full tree rebuild here was the second half of the cost the 2026-11-19
        # report measured.
        try:
            if self.body is not None:
                self.part.UpdateObject(self.body)
            else:
                self.part.Update()
        except Exception:  # noqa: BLE001
            pass
        # After the rebuild, because deleting a set can itself move the in-work
        # object. This is the line whose absence made edge_anchors fail with
        # E_FAIL in every document that had ever seen a GSD write.
        self._restore_in_work()


# Where a sketch's own (x, y) sits in the part's coordinate system. The table
# itself lives in catia_mcp.sketch_frames, because the GSD side and the sketcher
# need the same one - two copies is how they stop agreeing (2026-11-09).
_SKETCH_BASES = BASES


def _sketch_frame(placement: Any) -> tuple[list[float], list[float],
                                           list[float]] | None:
    """``(origin, u, v)`` in world mm for a recorded sketch placement."""
    return frame_of(placement)


def _sketch_point_world(placement: Any, x: float, y: float) -> list[float] | None:
    """World XYZ of the sketch coordinate ``(x, y)``, or None when unknown."""
    return point_world(placement, x, y)


def _describe_axes(axes: Any) -> str:
    """``origin (x, y, z), H (..), V (..)`` for a reply, or a placeholder."""
    try:
        origin, h, v = axes
        return (f"origin ({origin[0]:.4f}, {origin[1]:.4f}, {origin[2]:.4f}), "
                f"H ({h[0]:g}, {h[1]:g}, {h[2]:g}), "
                f"V ({v[0]:g}, {v[1]:g}, {v[2]:g})")
    except Exception:  # noqa: BLE001 - never worth failing a reply over
        return "axes not printable"


def _in_plane_distance(first: Any, second: Any, placement: Any) -> float | None:
    """Distance between two world points measured IN the sketch plane."""
    frame = _sketch_frame(placement)
    if frame is None or first is None or second is None:
        return None
    _origin, u, v = frame
    normal = [u[1] * v[2] - u[2] * v[1],
              u[2] * v[0] - u[0] * v[2],
              u[0] * v[1] - u[1] * v[0]]
    span = math.sqrt(sum(c * c for c in normal))
    if span == 0:
        return None
    unit = [c / span for c in normal]
    delta = [float(first[i]) - float(second[i]) for i in range(3)]
    along = sum(delta[i] * unit[i] for i in range(3))
    off = [delta[i] - along * unit[i] for i in range(3)]
    return math.sqrt(sum(c * c for c in off))


def _removed_centroid(v0: Any, g0: Any, v1: Any, g1: Any
                      ) -> tuple[list[float] | None, float | None]:
    """Where the vanished material was, from the shift of the centre of gravity.

    ``V0*G0 - V1*G1 = v*g`` for the piece that was cut away, so the volumes and
    centres of gravity read before and after a cut give the centroid of the cut
    itself - the only witness that says WHERE a cut went, as opposed to how much
    it removed. That is exactly the question a bore drilled at the wrong place
    poses: the volume delta looks right and the feature is somewhere else.

    Returns ``(point, amplification)``; ``amplification`` is ``V1/v``, how much
    an error in the COG reading is multiplied by. A 5 mm bore in a 16 000 mm3
    block amplifies by 21 (microns), a 0.1 mm3 nick in a 10 000 000 mm3 part by
    1e8 - so a caller can tell a meaningful check from an arithmetic artefact.
    """
    if v0 is None or v1 is None or g0 is None or g1 is None:
        return None, None
    removed = float(v0) - float(v1)
    if abs(removed) < 1e-9:
        return None, None
    point = [(float(v0) * float(g0[i]) - float(v1) * float(g1[i])) / removed
             for i in range(3)]
    return point, abs(float(v1) / removed)


def _material_names(body: Any) -> set[str]:
    """Names of the features that MAKE MATERIAL in this body.

    ``body.HybridShapes`` is not "the construction inside the body". On a Part
    Design loft it also lists the loft itself - measured on B30 2026-11-14, a
    two-sketch loft in 零件几何体 gave ``body.HybridShapes`` =
    ['Datum_xy_20', 'Body'] where 'Body' is the solid, and ``body.Shapes`` =
    ['Body']. Anything whose name is a shape here is material, whichever
    collection it also appears in, and hiding it takes the model off the screen.
    """
    names: set[str] = set()
    try:
        shapes = body.Shapes
        for index in range(1, int(shapes.Count) + 1):
            try:
                names.add(str(shapes.Item(index).Name))
            except Exception:  # noqa: BLE001 - one unreadable shape
                pass
    except Exception:  # noqa: BLE001 - a body with no shapes
        pass
    return names


