# -*- coding: utf-8 -*-
"""Assembly constraint reference builder for CATIA V5 (verified on B30 SP0 & B32 SP6).

Translates logical element descriptors (component / datum / face / axis) into
``Product.CreateReferenceFromName(...)`` references grounded in two rounds of
live B32 probes and three rounds of live B30 probes (2026-12-26 / 2026-12-27):

* Type codes (``CatConstraintType``):
    - ``fix``           -> 0 (``AddMonoEltCst``)
    - ``offset``        -> 1 (``AddBiEltCst`` + ``Dimension.Value`` in mm)
    - ``coincidence``   -> 2 (``AddBiEltCst``)
    - ``concentric``    -> 2 with ``Axis:(<cyl_face_nls>)`` (NEVER code 3!)
    - ``tangent``       -> 4 (``AddBiEltCst``)
    - ``angle``         -> 6 (``AddBiEltCst`` + ``Dimension.Value`` in deg;
                              note B30/B32 opposite-sign rotation convention)
    - ``parallel``      -> 8 (``AddBiEltCst``)
    - ``perpendicular`` -> 11 (``AddBiEltCst``)
    - ``contact``       -> 20 (``AddBiEltCst``, ``SurfContact``)
* Orientation codes (``Constraint.Orientation``):
    - ``aligned`` / ``same``         -> 0
    - ``anti_aligned`` / ``opposite`` -> 1
    - ``undefined`` / ``auto``       -> 2
* Nested sub-assemblies:
    - Sibling parts inside a sub-assembly MUST be constrained on
      ``owner.ReferenceProduct.Connections("CATIAConstraints")`` using that
      owner product's ``Name`` prefix (verified B30 v3b).
* BRep face lookup:
    - Searching faces inside the Product document returns 0 items; enumerate in
      the owning Part document, normalize ``Measurable.Area`` (m² -> mm²), read
      ``GetCOG`` (mm) and ``GeometryName`` (4=cylinder, 7=plane), score uniquely.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Any

from catia_mcp.results import ArgumentRejected, CodedError, ComponentNotFound


def assembly_constraints_enabled() -> bool:
    """Single source of truth: True unless ``CATIA_MCP_ASSEMBLY_CONSTRAINTS=off``."""
    return os.environ.get("CATIA_MCP_ASSEMBLY_CONSTRAINTS", "auto").strip().lower() != "off"

#: Verified CatConstraintType integer codes on CATIA V5-6R2020 B30 & R2022 B32.
CONSTRAINT_TYPE_CODES: dict[str, int] = {
    "fix": 0,
    "offset": 1,
    "coincidence": 2,
    "concentric": 2,
    "tangent": 4,
    "angle": 6,
    "parallel": 8,
    "perpendicular": 11,
    "contact": 20,
}

#: Verified Constraint.Orientation integer codes (code 2 keeps nearest orientation).
ORIENTATION_CODES: dict[str, int] = {
    "aligned": 0,
    "same": 0,
    "anti_aligned": 1,
    "opposite": 1,
    "undefined": 2,
    "auto": 2,
}

MONARY_CONSTRAINTS = frozenset({"fix"})
DIMENSIONAL_CONSTRAINTS = frozenset({"offset", "angle"})

FACE_SEARCH_QUERIES = ("Topology.Face,sel", "拓扑.面,sel")
CONSTRUCTION_MARKERS = ("Wire", "Border")

FACE_INFO_SCRIPT = (
    "Public Function face_info(doc, ref)\n"
    "    Dim spa, m, c(2), out(4)\n"
    '    Set spa = doc.GetWorkbench("SPAWorkbench")\n'
    "    Set m = spa.GetMeasurable(ref)\n"
    "    out(0) = m.Area\n"
    "    m.GetCOG c\n"
    "    out(1) = c(0)\n"
    "    out(2) = c(1)\n"
    "    out(3) = c(2)\n"
    "    out(4) = -1\n"
    "    On Error Resume Next\n"
    "    out(4) = m.GeometryName\n"
    "    face_info = out\n"
    "End Function\n"
)


@dataclass
class AssemblyRef:
    """Resolved CATIA assembly constraint reference and diagnostic metadata."""

    reference: Any
    path: str
    owner_product: Any
    owner_name: str
    instance_name: str
    instance_path: list[str]
    kind: str
    matched: dict[str, Any] = field(default_factory=dict)


def normalize_instance_path(component_spec: str | list[str] | tuple[str, ...]) -> list[str]:
    """Parse ``"Part1.1"``, ``"Sub.1/Part1.1"``, or ``["Sub.1", "Part1.1"]``."""
    if isinstance(component_spec, str):
        parts = [seg.strip() for seg in component_spec.split("/") if seg.strip()]
    elif isinstance(component_spec, (list, tuple)):
        parts = [str(seg).strip() for seg in component_spec if str(seg).strip()]
    else:
        raise ArgumentRejected(
            f"component must be a string or list of instance names, got {component_spec!r}",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    if not parts:
        raise ArgumentRejected(
            "component path cannot be empty.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    return parts


def resolve_owner_and_instance(
    root_product: Any,
    component_spec: str | list[str] | tuple[str, ...],
) -> tuple[Any, str, Any, str, list[str]]:
    """Walk ``root_product`` down to ``instance_path`` and return its owning Product.

    For top-level children, ``owner_product`` is ``root_product``.
    For nested sub-assembly children, ``owner_product`` is the immediate parent's
    ``ReferenceProduct`` (required by B30 for ``Connections("CATIAConstraints")``).
    """
    inst_path = normalize_instance_path(component_spec)
    current_owner = root_product
    parent_comp = None
    leaf_comp = None

    for idx, seg in enumerate(inst_path):
        try:
            child = current_owner.Products.Item(seg)
        except Exception as exc:  # noqa: BLE001
            raise ComponentNotFound(
                f"Component '{seg}' not found along path {'/'.join(inst_path)}: {exc}",
            ) from exc
        if idx < len(inst_path) - 1:
            parent_comp = child
            try:
                current_owner = child.ReferenceProduct
            except Exception:  # noqa: BLE001
                current_owner = child
        else:
            leaf_comp = child

    owner_product = root_product if parent_comp is None else current_owner
    owner_name = str(getattr(owner_product, "Name", "") or "")
    inst_name = str(getattr(leaf_comp, "Name", inst_path[-1]) or inst_path[-1])
    return owner_product, owner_name, leaf_comp, inst_name, inst_path


def _normalize_area_mm2(raw_area: float) -> float:
    """``SPAWorkbench.GetMeasurable(face).Area`` returns m² on CATIA V5."""
    return raw_area * 1e6 if abs(raw_area) < 1.0 else raw_area


def _enumerate_part_faces(app: Any, part_doc: Any) -> list[dict[str, Any]]:
    """Enumerate solid faces inside a Part document (English + Simplified Chinese)."""
    part = part_doc.Part
    body = part.MainBody
    sel = part_doc.Selection
    sel.Clear()
    sel.Add(body)
    used_query = None
    last_exc: Exception | None = None
    for query in FACE_SEARCH_QUERIES:
        try:
            sel.Search(query)
            used_query = query
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    if used_query is None:
        sel.Clear()
        raise CodedError(
            f"Face search failed in part '{getattr(part_doc, 'Name', '?')}': {last_exc}",
            code="ANCHOR_UNRESOLVED",
            stage="execute",
            modified=False,
        )

    faces: list[dict[str, Any]] = []
    try:
        raw_count = int(sel.Count)
        for i in range(1, raw_count + 1):
            cell = sel.Item(i)
            try:
                nls = str(cell.Value.Name)
            except Exception:  # noqa: BLE001
                nls = ""
            head = nls.split(":", 1)[0]
            if any(marker in head for marker in CONSTRUCTION_MARKERS) or "Brp:(GSMPlane." in nls:
                continue
            try:
                info = app.SystemService.Evaluate(
                    FACE_INFO_SCRIPT, 0, "face_info", [part_doc, cell.Reference]
                )
                area_raw = float(info[0])
                cog = [float(info[1]), float(info[2]), float(info[3])]
                geom_name = int(info[4])
            except Exception:  # noqa: BLE001
                continue
            faces.append({
                "nls": nls,
                "area_raw": area_raw,
                "area_mm2": _normalize_area_mm2(area_raw),
                "cog_mm": cog,
                "geometry_name": geom_name,
            })
    finally:
        try:
            sel.Clear()
        except Exception:  # noqa: BLE001
            pass
    return faces


def match_face_anchor(
    faces: list[dict[str, Any]],
    anchor: dict[str, Any],
    *,
    require_cylinder: bool = False,
) -> dict[str, Any]:
    """Select a unique face matching ``anchor`` (``near``, ``area_mm2``, ``geometry_name``).

    Raises ``CodedError(code='ANCHOR_UNRESOLVED')`` on zero hits or ambiguous ties.
    """
    near = anchor.get("near")
    if near is not None:
        if not isinstance(near, (list, tuple)) or len(near) != 3:
            raise ArgumentRejected(
                f"anchor.near must be [x, y, z] in mm, got {near!r}",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        near_pt = (float(near[0]), float(near[1]), float(near[2]))
    else:
        near_pt = None

    want_area = anchor.get("area_mm2")
    want_area_val = float(want_area) if want_area is not None else None
    want_geom = anchor.get("geometry_name")
    if want_geom is None and require_cylinder:
        want_geom = 4
    tol_mm = float(anchor.get("tol_mm", 5.0))
    area_rel_tol = float(anchor.get("area_rel_tol", 0.05))
    nls_hint = anchor.get("nls")

    scored: list[tuple[float, dict[str, Any]]] = []
    for f in faces:
        if nls_hint is not None and f.get("nls") != str(nls_hint):
            continue
        geom_id = f.get("geometry_name", -1)
        if want_geom is not None and geom_id != -1 and geom_id != int(want_geom):
            continue
        if require_cylinder and geom_id not in (4, -1):
            continue

        dist = 0.0
        if near_pt is not None:
            cog = f["cog_mm"]
            dist = math.dist(cog, near_pt)
            if dist > tol_mm:
                continue

        area_score = 0.0
        if want_area_val is not None:
            denom = max(1e-6, abs(want_area_val))
            rel = abs(float(f["area_mm2"]) - want_area_val) / denom
            if rel > area_rel_tol:
                continue
            area_score = rel * 10.0

        scored.append((dist + area_score, f))

    if not scored:
        raise CodedError(
            f"No unique face matched anchor {anchor!r} among {len(faces)} candidate face(s).",
            code="ANCHOR_UNRESOLVED",
            stage="execute",
            modified=False,
        )

    scored.sort(key=lambda item: item[0])
    best_score, best_face = scored[0]
    if len(scored) >= 2 and abs(scored[1][0] - best_score) < 1e-3:
        raise CodedError(
            f"Ambiguous face anchor {anchor!r}: top 2 candidates tied "
            f"(scores {best_score:.6f} vs {scored[1][0]:.6f}).",
            code="ANCHOR_UNRESOLVED",
            stage="execute",
            modified=False,
        )
    out = dict(best_face)
    out["score"] = round(best_score, 6)
    return out


def make_assembly_reference(
    conn: Any,
    root_product: Any,
    element: dict[str, Any],
) -> AssemblyRef:
    """Build a verified ``AssemblyRef`` from a logical element descriptor.

    Supported ``element["kind"]`` values:
      - ``"component"``: ``{"component": "Part1.1", "kind": "component"}``
      - ``"datum"``:     ``{"component": "Part1.1", "kind": "datum", "plane": "xy"|"yz"|"zx"}``
      - ``"face"``:      ``{"component": "Part1.1", "kind": "face", "anchor": {...}}``
      - ``"axis"``:      ``{"component": "Part1.1", "kind": "axis", "anchor": {...}}``
    """
    if not isinstance(element, dict) or "component" not in element:
        raise ArgumentRejected(
            f"Constraint element must be an object with 'component', got {element!r}",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    kind = str(element.get("kind", "component") or "component").strip().lower()
    if kind not in ("component", "datum", "face", "axis"):
        raise ArgumentRejected(
            f"Unsupported element kind {kind!r}; expected component, datum, face, or axis.",
            code="BAD_ARGUMENT",
            stage="validate",
        )

    owner_product, owner_name, leaf_comp, inst_name, inst_path = resolve_owner_and_instance(
        root_product, element["component"]
    )
    prefix = f"{owner_name}/{inst_name}/!"
    matched: dict[str, Any] = {}

    if kind == "component":
        ref_path = f"{prefix}{owner_name}/{inst_name}/"
    elif kind == "datum":
        plane_key = str(element.get("plane", "xy") or "xy").strip().lower()
        if plane_key not in ("xy", "yz", "zx"):
            raise ArgumentRejected(
                f"datum plane must be 'xy', 'yz', or 'zx', got {plane_key!r}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        part = leaf_comp.ReferenceProduct.Parent.Part
        oe = part.OriginElements
        plane_obj = {"xy": oe.PlaneXY, "yz": oe.PlaneYZ, "zx": oe.PlaneZX}[plane_key]
        plane_name = str(plane_obj.Name)
        ref_path = f"{prefix}{plane_name}"
        matched = {"plane": plane_key, "plane_name": plane_name}
    else:
        anchor = element.get("anchor")
        if not isinstance(anchor, dict):
            raise ArgumentRejected(
                f"element kind {kind!r} requires an 'anchor' object.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        part_doc = leaf_comp.ReferenceProduct.Parent
        faces = _enumerate_part_faces(conn.app, part_doc)
        chosen = match_face_anchor(faces, anchor, require_cylinder=(kind == "axis"))
        nls = chosen["nls"]
        ref_path = f"{prefix}Axis:({nls})" if kind == "axis" else f"{prefix}{nls}"
        matched = chosen

    reference = owner_product.CreateReferenceFromName(ref_path)
    return AssemblyRef(
        reference=reference,
        path=ref_path,
        owner_product=owner_product,
        owner_name=owner_name,
        instance_name=inst_name,
        instance_path=inst_path,
        kind=kind,
        matched=matched,
    )
