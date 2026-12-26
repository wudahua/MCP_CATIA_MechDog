"""Topology selection search with localized-type-name fallback.

CATIA's ``Selection.Search`` query language uses *localized* type names on
non-English installations. On a Simplified Chinese build (verified on
V5-6R2020 B30) the English type names raise E_FAIL, while the localized
ones resolve:

    English              Simplified Chinese
    --------             -----------------
    Topology.Edge        拓扑.边线
    Topology.Face        拓扑.面
    Topology.Vertex      拓扑.顶点

Hardcoded English names therefore break edge/face enumeration (and every
tool built on it: fillet, chamfer, measure, drawing views) on such
machines. ``search_topology`` tries the English name first (works on
English builds) and falls back to the localized name, so the same code
runs on both.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple
from catia_mcp.results import ArgumentOutOfRange, PreconditionRejected
from catia_mcp.results import InternalError

# Verified localized type names (Simplified Chinese CATIA V5).
_LOCALIZED_TYPE_NAMES: dict[str, str] = {
    "Edge": "拓扑.边线",
    "Face": "拓扑.面",
    "Vertex": "拓扑.顶点",
    "Cell": "拓扑.单元",
    "Line": "拓扑.线",
    "Plane": "拓扑.平面",
    "Point": "拓扑.点",
    "Curve": "拓扑.曲线",
    "Surface": "拓扑.曲面",
}


def search_topology(sel: Any, kind: str) -> None:
    """Run ``sel.Search("<Type>,sel")`` for the given topology kind.

    Tries the English type name first; on failure falls back to the
    localized name. Raises the English attempt's error when no localized
    name is known.
    """
    try:
        sel.Search(f"Topology.{kind},sel")
        return
    except Exception:
        pass
    localized = _LOCALIZED_TYPE_NAMES.get(kind)
    if localized is None:
        # Re-raise the original (English) error for a clear message.
        sel.Search(f"Topology.{kind},sel")
        return
    sel.Search(f"{localized},sel")


class TopoRef(NamedTuple):
    """A resolved topology cell: the reference, and CATIA's name for it."""

    reference: Any
    name: str


# A topology search on a body returns construction geometry as well as the
# solid's own topology. Measured on V5-6R2020 B30, a part whose final shape has
# 16 real faces exposes 30 "faces" in the search: the rest are the three datum
# planes and the sketch wires. They have no length and cannot be filleted or
# measured, but they occupied the low indices - so ``Edge.1`` was a datum-plane
# border, not an edge of the model, and every length-based selection built on
# those indices was reading construction geometry.
_CONSTRUCTION_PREFIXES = (
    "Selection_BorderREdge",    # datum-plane border
    "Selection_WireREdge",      # sketch wire
    "Selection_BorderRSur",     # datum-plane face
    "Selection_WireFVertex",    # sketch wire corner
    "Selection_BorderRVertex",  # datum-plane corner
)

# The word CATIA puts in front of a cell's type name is the whole difference
# between construction geometry and the solid: a vertex of the solid is
# ``Selection_FVertex``, a corner of a sketch wire is ``Selection_WireFVertex``.
# The list above only ever covered edges and faces, so *every* vertex passed the
# test and a deleted-but-still-referenced sketch stretched a bounding box. That
# was invisible in the single-part box (the polluted points happened to sit
# inside the solid) and only showed up per component in an assembly: a
# 40 x 20 x 10 pad measured 60 x 80 x 10 (reported 2026-10-25, reproduced here
# 2026-10-25 - 20 vertices found, 4 of them ``Selection_WireFVertex``).
#
# Matching the marker anywhere in the leading type token, rather than listing
# every name CATIA can invent, also covers the variants nobody has met yet
# (``Selection_WireRVertex``, ``Selection_BorderRFVertex``...). It is checked
# against the head only - the full NLS path mentions ``Brp:(Sketch.1;...)``
# everywhere and nothing in it may be read as a marker.
_CONSTRUCTION_MARKERS = ("Wire", "Border")


def nls_of(cell: Any) -> str:
    """CATIA's NLS path for a selected topology cell ('' when unavailable).

    The path names the feature that produced the element: a real edge reads
    ``Selection_REdge:(Edge:(Face:(Brp:(Pad.5;0:...``, so it tells you *which
    feature* an edge belongs to - the one thing length and type cannot.
    """
    try:
        return str(cell.Value.Name)
    except Exception:  # noqa: BLE001 - purely diagnostic
        return ""


def _snake_token(text: str) -> str:
    """``BorderFVertex`` -> ``border_f_vertex``.

    CATIA writes its NLS labels without separators (``Selection_BorderFVertex``),
    and lowercasing them straight produced ``construction_borderfvertex`` - which a
    report read as a typo ("多了个 f"). The extra letter was CATIA's, the missing
    underscores were ours, so the fix is to keep CATIA's letters and add the
    separators back.
    """
    import re

    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    spaced = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", spaced)
    return spaced.lower()


def construction_reason(nls: str) -> str | None:
    """Why the NLS path says this cell is not the solid, or None when it is.

    The reason, not just the verdict: a count that excludes 19 of 20 cells and one
    that excludes 8 are very different answers, and the reply used to give the
    total only (reported 2026-10-26, which had to infer the breakdown itself).
    """
    if not nls:
        # No path, no verdict: a cell CATIA will not name is still measured, and
        # guessing "construction" here would silently shrink the model.
        return None
    if nls.startswith("Selection_BorderREdge"):
        return "datum_plane_border_edge"
    if nls.startswith("Selection_WireREdge"):
        return "sketch_wire_edge"
    if nls.startswith("Selection_BorderRSur"):
        return "datum_plane_border_face"
    if nls.startswith("Selection_WireFVertex"):
        return "sketch_wire_vertex"
    if nls.startswith("Selection_BorderRVertex"):
        return "datum_plane_corner"
    head = nls.split(":", 1)[0]
    if any(marker in head for marker in _CONSTRUCTION_MARKERS):
        return "construction_" + _snake_token(head.replace("Selection_", ""))
    if "Brp:(GSMPlane." in nls:
        return "datum_plane_border"
    return None


def is_construction(nls: str) -> bool:
    """True when the NLS path describes geometry that is not the solid."""
    return construction_reason(nls) is not None


def nls_features(nls: str) -> list[str]:
    """Feature names mentioned in an NLS path, in order of appearance.

    ``['EdgeFillet.3', 'CloseSurface.2', 'GSMLoft.2', 'Sketch.6', ...]`` - enough
    to answer "was this edge made by the pad or by the fillet I just added".
    """
    import re

    seen: list[str] = []
    for name in re.findall(r"[A-Za-z][A-Za-z0-9_]*\.\d+", nls):
        if name not in seen:
            seen.append(name)
    return seen


# A topology cell's NLS names the faces it is built from, as
# ``Brp:(Pad.6;2)`` - feature name plus face index. Those pairs are the only
# handle that survives renumbering, because they belong to the *feature*, not to
# the enumeration order. Measured 2026-10-23 by the reporter: after one fillet
# the same edge moved from Edge.30 to Edge.34 and its length changed from
# 17.6112 to 9.8429 mm, while the pair of faces that bound it did not change.
_BRP = re.compile(r"Brp:\(([A-Za-z][A-Za-z0-9_]*\.\d+);(\d+)\)")


def face_keys(nls: str) -> list[str]:
    """``['Pad.6;2', 'Sketch.7;2']`` - the faces a cell is bounded by."""
    seen: list[str] = []
    for feature, index in _BRP.findall(nls or ""):
        key = f"{feature};{index}"
        if key not in seen:
            seen.append(key)
    return seen


def edge_fingerprint(faces: list[str], length: float | None) -> str:
    """A paste-back-able description of one edge: ``L17.6112|Pad.6;2|Sketch.7;2``.

    This is what ``catia_fillet`` accepts in place of ``Edge.N``. The index is
    an enumeration position and drifts after every feature; the bounding faces
    and the length do not.
    """
    stamp = "?" if length is None else "%.4f" % length
    return "L" + stamp + "|" + "|".join(faces)


def canonical_normal(normal: list[float] | tuple[float, ...]) -> list[float]:
    """Normalize a 3D normal vector and canonicalize its sign (line, not arrow).

    CATIA V5's ``GetPlane`` returns a plane whose cross-product normal sense is
    not guaranteed outward (measured on a plain block: 5/6 outward, bottom face
    inward). Flipping so the first component with ``|c| > 1e-4`` is positive
    yields a stable canonical axis for fingerprinting and matching.
    """
    import math

    if len(normal) < 3:
        return [0.0, 0.0, 0.0]
    nx, ny, nz = float(normal[0]), float(normal[1]), float(normal[2])
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length < 1e-12:
        return [0.0, 0.0, 0.0]
    vec = [nx / length, ny / length, nz / length]
    for comp in vec:
        if abs(comp) > 1e-4:
            if comp < 0:
                vec = [-c for c in vec]
            break
    return [0.0 if abs(round(c, 4)) == 0.0 else round(c, 4) for c in vec]


def _infer_face_kind(entry: dict[str, Any]) -> str:
    explicit = str(entry.get("kind") or "").strip().lower()
    if explicit in ("planar", "cylindrical", "conical", "spherical", "toroidal"):
        return explicit
    raw_type = str(entry.get("type") or "").strip().lower()
    if "planar" in raw_type or raw_type == "plane":
        return "planar"
    if "cylind" in raw_type:
        return "cylindrical"
    if entry.get("normal"):
        return "planar"
    if entry.get("angle_deg") is not None:
        return "conical"
    if entry.get("radius_mm") is not None:
        return "cylindrical"
    return "other"


def is_face_fingerprint(value: Any) -> bool:
    """True when ``value`` is a ``F:...`` canonical face fingerprint token."""
    return isinstance(value, str) and value.strip().startswith("F:")


def is_face_alias(value: Any) -> bool:
    """True when ``value`` is a ``@<alias>`` semantic face alias reference."""
    return isinstance(value, str) and value.strip().startswith("@") and len(value.strip()) > 1


def resolve_face_alias(
    conn: Any,
    token: str,
    *,
    document_name: str | None = None,
) -> tuple[str, str]:
    """Resolve ``@<alias>`` (or bare alias name) from ``conn.face_aliases``.

    Returns ``(alias_name, fingerprint)``. Lookup checks:
    1. ``<document_name>::<alias>``
    2. ``<active_document.Name>::<alias>``
    3. Bare ``<alias>``
    4. Unique ``*:: <alias>`` suffix match
    """
    from catia_mcp.results import ArgumentRejected

    alias = str(token or "").strip()
    if alias.startswith("@"):
        alias = alias[1:].strip()
    if not alias:
        raise ArgumentRejected(
            "Face alias cannot be empty after '@'.",
            code="BAD_ARGUMENT",
            stage="validate",
            modified=False,
        )

    store = getattr(conn, "face_aliases", None)
    if not isinstance(store, dict) or not store:
        raise ArgumentRejected(
            f"Face alias '@{alias}' not found (no face aliases recorded in session).",
            code="ALIAS_NOT_FOUND",
            stage="validate",
            modified=False,
            data={"alias": alias, "available_aliases": []},
            next_actions=["Call catia_resolve_face(selector=..., alias=...) first."],
        )

    candidates: list[str] = []
    if document_name:
        candidates.append(f"{document_name}::{alias}")
    try:
        active_doc = getattr(conn, "active_document", None)
        active_name = str(getattr(active_doc, "Name", "") or "")
    except Exception:  # noqa: BLE001
        active_name = ""
    if active_name and f"{active_name}::{alias}" not in candidates:
        candidates.append(f"{active_name}::{alias}")
    candidates.append(alias)

    for key in candidates:
        if key in store and store[key]:
            return alias, str(store[key])

    suffix = f"::{alias}"
    matches = sorted(k for k, v in store.items() if isinstance(k, str) and k.endswith(suffix) and v)
    if len(matches) == 1:
        return alias, str(store[matches[0]])
    if len(matches) > 1:
        raise ArgumentRejected(
            f"Face alias '@{alias}' is ambiguous across documents: {', '.join(matches)}.",
            code="ALIAS_AMBIGUOUS",
            stage="validate",
            modified=False,
            data={"alias": alias, "matches": matches},
        )
    raise ArgumentRejected(
        f"Face alias '@{alias}' not found. Available: {', '.join(sorted(store.keys())) or 'none'}.",
        code="ALIAS_NOT_FOUND",
        stage="validate",
        modified=False,
        data={"alias": alias, "available_aliases": sorted(store.keys())},
        next_actions=["Call catia_resolve_face(selector=..., alias=...) first."],
    )


def face_fingerprint(entry: dict[str, Any]) -> str:
    """Build a canonical cross-rebuild face fingerprint ``F:<kind>|...``.

    Examples:
    - ``F:planar|A800.000|N0.0000,0.0000,1.0000|C20.000,10.000,10.000|Pad.1``
    - ``F:cylindrical|R5.0000|A314.159|C0.000,0.000,5.000|Hole.1``
    """
    kind = _infer_face_kind(entry)
    parts: list[str] = [f"F:{kind}"]

    radius = entry.get("radius_mm")
    if radius is not None and kind in ("cylindrical", "spherical", "toroidal", "other"):
        parts.append(f"R{float(radius):.4f}")
    angle = entry.get("angle_deg")
    if angle is not None and kind == "conical":
        parts.append(f"D{float(angle):.2f}")

    area = entry.get("area_mm2")
    parts.append(f"A{float(area):.3f}" if area is not None else "A?")

    if kind == "planar":
        normal = entry.get("normal")
        if isinstance(normal, (list, tuple)) and len(normal) >= 3:
            cn = canonical_normal(normal)
            parts.append(f"N{cn[0]:.4f},{cn[1]:.4f},{cn[2]:.4f}")
        else:
            parts.append("N?")

    centroid = entry.get("centroid")
    if isinstance(centroid, (list, tuple)) and len(centroid) >= 3:
        parts.append(f"C{float(centroid[0]):.3f},{float(centroid[1]):.3f},{float(centroid[2]):.3f}")
    else:
        parts.append("C?")

    created = entry.get("created_by")
    if isinstance(created, (list, tuple)) and created:
        parts.append(str(created[0]))
    elif isinstance(entry.get("parent"), str) and entry["parent"]:
        parts.append(str(entry["parent"]))
    return "|".join(parts)


def parse_face_fingerprint(token: str) -> dict[str, Any] | None:
    """Parse a ``F:...`` fingerprint into structured numeric fields."""
    if not is_face_fingerprint(token):
        return None
    segments = [seg.strip() for seg in token.strip().split("|") if seg.strip()]
    if not segments or not segments[0].startswith("F:"):
        return None
    kind = segments[0][2:].strip().lower() or "other"
    spec: dict[str, Any] = {
        "kind": kind,
        "area_mm2": None,
        "normal": None,
        "centroid": None,
        "radius_mm": None,
        "angle_deg": None,
        "parent": None,
    }
    for seg in segments[1:]:
        if seg.startswith("A"):
            val = seg[1:]
            if val != "?":
                try:
                    spec["area_mm2"] = float(val)
                except ValueError:
                    return None
        elif seg.startswith("R"):
            val = seg[1:]
            if val != "?":
                try:
                    spec["radius_mm"] = float(val)
                except ValueError:
                    return None
        elif seg.startswith("D"):
            val = seg[1:]
            if val != "?":
                try:
                    spec["angle_deg"] = float(val)
                except ValueError:
                    return None
        elif seg.startswith("N"):
            val = seg[1:]
            if val != "?":
                try:
                    coords = [float(x) for x in val.split(",")]
                except ValueError:
                    return None
                if len(coords) != 3:
                    return None
                spec["normal"] = canonical_normal(coords)
        elif seg.startswith("C"):
            val = seg[1:]
            if val != "?":
                try:
                    coords = [float(x) for x in val.split(",")]
                except ValueError:
                    return None
                if len(coords) != 3:
                    return None
                spec["centroid"] = coords
        else:
            spec["parent"] = seg
    return spec


def match_face_fingerprint(
    spec: dict[str, Any],
    candidate: dict[str, Any],
    *,
    area_tol_pct: float = 2.0,
    pos_tol_mm: float = 0.5,
    normal_tol_deg: float = 2.0,
    radius_tol_mm: float = 0.1,
) -> tuple[bool, float]:
    """Return ``(matched, score)`` comparing a parsed fingerprint against a face dict.

    Smaller ``score`` is a tighter geometric match. Planar normals are compared
    as undirected lines (``|dot(n1, n2)|``).
    """
    import math

    spec_kind = str(spec.get("kind") or "other").lower()
    cand_kind = _infer_face_kind(candidate)
    if spec_kind != "other" and cand_kind != spec_kind:
        return False, float("inf")

    score = 0.0
    spec_area = spec.get("area_mm2")
    cand_area = candidate.get("area_mm2")
    if spec_area is not None:
        if cand_area is None:
            return False, float("inf")
        area_tol = max(0.05, abs(float(spec_area)) * (float(area_tol_pct) / 100.0))
        area_err = abs(float(cand_area) - float(spec_area))
        if area_err > area_tol:
            return False, float("inf")
        score += area_err / max(area_tol, 1e-6)

    spec_r = spec.get("radius_mm")
    cand_r = candidate.get("radius_mm")
    if spec_r is not None:
        if cand_r is None:
            return False, float("inf")
        r_err = abs(float(cand_r) - float(spec_r))
        if r_err > float(radius_tol_mm):
            return False, float("inf")
        score += r_err / max(float(radius_tol_mm), 1e-6)

    spec_d = spec.get("angle_deg")
    cand_d = candidate.get("angle_deg")
    if spec_d is not None:
        if cand_d is None:
            return False, float("inf")
        d_err = abs(float(cand_d) - float(spec_d))
        if d_err > float(normal_tol_deg):
            return False, float("inf")
        score += d_err / max(float(normal_tol_deg), 1e-6)

    spec_n = spec.get("normal")
    cand_n = candidate.get("normal")
    if spec_n is not None:
        if not isinstance(cand_n, (list, tuple)) or len(cand_n) < 3:
            return False, float("inf")
        cn1 = canonical_normal(spec_n)
        cn2 = canonical_normal(cand_n)
        dot = abs(cn1[0] * cn2[0] + cn1[1] * cn2[1] + cn1[2] * cn2[2])
        angle_deg = math.degrees(math.acos(max(0.0, min(1.0, dot))))
        if angle_deg > float(normal_tol_deg):
            return False, float("inf")
        score += angle_deg / max(float(normal_tol_deg), 1e-6)

    spec_c = spec.get("centroid")
    cand_c = candidate.get("centroid")
    if spec_c is not None:
        if not isinstance(cand_c, (list, tuple)) or len(cand_c) < 3:
            return False, float("inf")
        dist = math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(spec_c, cand_c)))
        if dist > float(pos_tol_mm):
            return False, float("inf")
        score += dist / max(float(pos_tol_mm), 1e-6)

    parent = spec.get("parent")
    if parent:
        created = candidate.get("created_by") or []
        if isinstance(created, (list, tuple)) and str(parent) in [str(x) for x in created]:
            score -= 0.05
    return True, round(score, 6)


def vertex_references(conn: Any, body: Any
                      ) -> tuple[list[Any], dict[str, list[Any]]]:
    """The solid's vertex references, and the construction ones by reason.

    The counting path (``topology_cells``) throws the excluded cells away, which
    is right for a count and useless for the question the 2026-11-21 report
    (P2-20) asked: "33 faces / 65 edges match the source part, three vertices do
    not - which points are you counting, and what did you drop?" Both groups come
    back here as REFERENCES, so a caller can read their coordinates and compare
    them with another kernel's list instead of arguing about a total.
    """
    sel = conn.hso
    for attempt in (1, 2):
        kept: list[Any] = []
        excluded: dict[str, list[Any]] = {}
        try:
            sel.Clear()
            sel.Add(body)
            search_topology(sel, "Vertex")
            for index in range(1, sel.Count + 1):
                cell = sel.Item(index)
                reason = construction_reason(nls_of(cell))
                if reason is None:
                    kept.append(cell.Reference)
                else:
                    excluded.setdefault(reason, []).append(cell.Reference)
        except Exception:  # noqa: BLE001 - a busy selection, retried once
            if attempt == 1:
                try:
                    sel.Clear()
                except Exception:  # noqa: BLE001
                    pass
                continue
            raise
        return kept, excluded
    return [], {}


def topology_cells(conn: Any, body: Any, kind: str,
                   stats: dict[str, Any] | None = None) -> list[Any]:
    """Every *solid* cell of ``kind`` on the body's final shape, in CATIA order.

    Construction geometry is filtered out so that ``<kind>.N`` means the same
    thing to ``catia_list_edges`` / ``catia_list_faces`` and to the tools that
    resolve ``Edge.N`` / ``Face.N`` afterwards. The search itself is left alone
    (it is the only way to enumerate), and the selection is kept alive because
    a Reference belongs to the selection that produced it.

    ``stats`` is filled with ``raw``, ``retried`` and the ``excluded`` breakdown.
    Two things make it worth carrying:

    * a transient state can make nearly every solid cell look like construction -
      reported 2026-10-26 on B32, where the same untouched part answered
      ``edges 1`` and then ``edges 12``. One enumeration decides the numbering of
      every ``Edge.N`` the caller is about to use, so a suspiciously small result
      is enumerated a second time rather than published;
    * ``Selection.Item`` occasionally fails while CATIA has a modal window up
      (also 2026-10-26). That is not "the model has no edges", so it is retried
      once and then reported as what it is.
    """
    cells, reasons, raw, retried = _enumerate_cells(conn, body, kind)
    if len(cells) <= 1 and raw >= 8:
        # 1 of 20 is not a model, it is an enumeration that went wrong.
        again_cells, again_reasons, again_raw, _ = _enumerate_cells(conn, body, kind)
        if len(again_cells) > len(cells):
            cells, reasons, raw = again_cells, again_reasons, again_raw
            retried = True
    if stats is not None:
        breakdown: dict[str, int] = {}
        for reason in reasons:
            if reason:
                breakdown[reason] = breakdown.get(reason, 0) + 1
        stats.update(raw=raw, retried=retried, excluded=breakdown,
                     kept=len(cells))
    return cells


def _enumerate_cells(conn: Any, body: Any, kind: str
                     ) -> tuple[list[Any], list[str | None], int, bool]:
    """One search + filter pass, retried once if ``Selection.Item`` fails."""
    for attempt in (1, 2):
        sel = conn.hso
        sel.Clear()
        sel.Add(body)
        search_topology(sel, kind)
        cells: list[Any] = []
        reasons: list[str | None] = []
        try:
            for i in range(1, sel.Count + 1):
                cell = sel.Item(i)
                reason = construction_reason(nls_of(cell))
                reasons.append(reason)
                if reason is None:
                    cells.append(cell)
        except Exception as error:  # noqa: BLE001 - reported as a busy selection
            if attempt == 1:
                try:
                    sel.Clear()
                except Exception:  # noqa: BLE001
                    pass
                continue
            raise RuntimeError(
                f"CATIA refused to hand over {kind} number "
                f"{len(reasons) + 1} of {sel.Count} ({error}). That is the "
                "SELECTION being unavailable, not the model having no "
                f"{kind.lower()}s: a modal dialog (often a '闭合' prompt raised "
                "while a sketch is still in edition) can hold it. Dismiss the "
                "dialog, or catia_activate_document the part again, and repeat "
                "the call - the geometry is untouched."
            ) from error
        return cells, reasons, sel.Count, False
    raise InternalError("unreachable")


def topology_reference(conn: Any, body: Any, kind: str, index: int,
                       hint: str | None = None, keep: bool = True) -> TopoRef:
    """Resolve ``<kind>.<index>`` on the body's final shape to a Reference.

    References come from the selection's ``Reference`` property because
    ``CreateReferenceFromObject`` rejects HSO-resolved topology cells
    (field-verified E_INVALIDARG). Indices match ``catia_list_faces`` /
    ``catia_list_edges``.

    The body is searched rather than ``Shapes.Item(last)``: only the body
    resolves to the final solid's topology - a shape reference yields the
    region that feature itself created.

    ``keep`` leaves the selection holding the element. That is not an
    optimisation, it is required: the Reference returned by
    ``Selection.Item(i).Reference`` belongs to the selection and is invalidated
    the moment the selection is cleared. A factory call given a cleared
    reference fails with "method failed" and no explanation - which is what
    made every fillet, chamfer, shell and draft look like a bad edge on
    V5-6R2020 B30. Callers that build a feature must therefore leave the
    selection alone until the feature exists, then clear it themselves; pass
    ``keep=False`` only when the reference is used for reading.
    """
    if body.Shapes.Count == 0:
        raise PreconditionRejected("The active body has no solid shape yet.")
    sel = conn.hso
    cells = topology_cells(conn, body, kind)
    count = len(cells)
    if index < 1 or index > count:
        where = hint or (
            "Use catia_list_faces / catia_list_edges to enumerate valid indices."
        )
        try:
            sel.Clear()
        except Exception:
            pass
        raise ArgumentOutOfRange(
            f"{kind}.{index} is out of range: the final shape exposes "
            f"{count} {kind.lower()}(s). {where}"
        )
    cell = cells[index - 1]
    ref = TopoRef(cell.Reference, str(cell.Name))
    if not keep:
        try:
            sel.Clear()
        except Exception:
            pass
    return ref


def topology_references(conn: Any, body: Any, kind: str,
                        indices: list[int]) -> list[TopoRef]:
    """Resolve several cells of the same kind in one search.

    One search, not one per index: each ``topology_reference`` call starts with
    ``sel.Clear()``, so a second call would invalidate the first reference.
    """
    if not indices:
        return []
    if body.Shapes.Count == 0:
        raise PreconditionRejected("The active body has no solid shape yet.")
    cells = topology_cells(conn, body, kind)
    out = []
    for index in indices:
        if index < 1 or index > len(cells):
            raise ArgumentOutOfRange(
                f"{kind}.{index} is out of range: the final shape exposes "
                f"{len(cells)} {kind.lower()}(s)."
            )
        cell = cells[index - 1]
        out.append(TopoRef(cell.Reference, str(cell.Name)))
    return out


