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
    "    Dim spa, m, c(2), p(8), out(15), i\n"
    '    Set spa = doc.GetWorkbench("SPAWorkbench")\n'
    "    Set m = spa.GetMeasurable(ref)\n"
    "    out(0) = m.Area\n"
    "    m.GetCOG c\n"
    "    out(1) = c(0)\n"
    "    out(2) = c(1)\n"
    "    out(3) = c(2)\n"
    "    out(4) = -1\n"
    "    out(14) = 0\n"
    "    out(15) = -1\n"
    "    On Error Resume Next\n"
    "    out(4) = m.GeometryName\n"
    "    If out(4) = 4 Then\n"
    "        Err.Clear\n"
    "        out(15) = m.Radius\n"
    "        If Err.Number <> 0 Then\n"
    "            out(15) = -1\n"
    "        End If\n"
    "    End If\n"
    "    If out(4) = 7 Then\n"
    "        Err.Clear\n"
    "        m.GetPlane p\n"
    "        If Err.Number = 0 Then\n"
    "            For i = 0 To 8\n"
    "                out(5 + i) = p(i)\n"
    "            Next\n"
    "            out(14) = 1\n"
    "        End If\n"
    "    End If\n"
    "    face_info = out\n"
    "End Function\n"
)


PLANE_INFO_SCRIPT = (
    "Public Function plane_info(doc, ref)\n"
    "    Dim spa, m, p(8)\n"
    '    Set spa = doc.GetWorkbench("SPAWorkbench")\n'
    "    Set m = spa.GetMeasurable(ref)\n"
    "    m.GetPlane p\n"
    "    plane_info = p\n"
    "End Function\n"
)

_ORIGIN_PLANE_SPECS: tuple[tuple[str, str, tuple[float, float, float]], ...] = (
    ("xy", "PlaneXY", (0.0, 0.0, 1.0)),
    ("yz", "PlaneYZ", (1.0, 0.0, 0.0)),
    ("zx", "PlaneZX", (0.0, 1.0, 0.0)),
)

_PLANE_KEY_ALIASES: dict[str, str] = {
    "xy": "xy",
    "yz": "yz",
    "zx": "zx",
    "xz": "zx",
    "front": "xy",
    "top": "zx",
    "right": "yz",
}


def _unit_vec3(v: list[float] | tuple[float, float, float]) -> tuple[float, float, float] | None:
    nx, ny, nz = float(v[0]), float(v[1]), float(v[2])
    mag = math.sqrt(nx * nx + ny * ny + nz * nz)
    if mag <= 1e-12:
        return None
    return (nx / mag, ny / mag, nz / mag)


def _walk_hybrid_body_planes(
    app: Any,
    part_doc: Any,
    part: Any,
    hybrid_body: Any,
    prefix: str,
    out: list[dict[str, Any]],
) -> None:
    """Recursively collect GSD plane HybridShapes under a HybridBody."""
    hb_name = str(getattr(hybrid_body, "Name", "") or "").strip()
    cur_prefix = f"{prefix}/{hb_name}" if (prefix and hb_name) else (hb_name or prefix)
    try:
        shapes = hybrid_body.HybridShapes
        scnt = int(shapes.Count)
    except Exception:  # noqa: BLE001
        shapes = None
        scnt = 0
    for i in range(1, scnt + 1):
        try:
            hs = shapes.Item(i)
            hs_name = str(getattr(hs, "Name", "") or "").strip()
            if not hs_name:
                continue
            ref = part.CreateReferenceFromObject(hs)
            vals = app.SystemService.Evaluate(PLANE_INFO_SCRIPT, 0, "plane_info", [part_doc, ref])
            ox, oy, oz = float(vals[0]), float(vals[1]), float(vals[2])
            ux, uy, uz = float(vals[3]), float(vals[4]), float(vals[5])
            vx, vy, vz = float(vals[6]), float(vals[7]), float(vals[8])
            normal = _unit_vec3((
                uy * vz - uz * vy,
                uz * vx - ux * vz,
                ux * vy - uy * vx,
            ))
            if normal is None:
                continue
            hb_path = f"{cur_prefix}/{hs_name}" if cur_prefix else hs_name
            out.append({
                "name": hs_name,
                "hb_path": hb_path,
                "origin_mm": [ox, oy, oz],
                "normal": [normal[0], normal[1], normal[2]],
                "is_origin": False,
                "plane_key": None,
            })
        except Exception:  # noqa: BLE001
            continue
    try:
        sub_hbs = hybrid_body.HybridBodies
        sub_cnt = int(sub_hbs.Count)
    except Exception:  # noqa: BLE001
        sub_hbs = None
        sub_cnt = 0
    for j in range(1, sub_cnt + 1):
        try:
            _walk_hybrid_body_planes(app, part_doc, part, sub_hbs.Item(j), cur_prefix, out)
        except Exception:  # noqa: BLE001
            continue


def _enumerate_part_datum_planes(app: Any, part_doc: Any) -> list[dict[str, Any]]:
    """Enumerate origin planes and user GSD datum planes in a Part document (mm).

    ``SPAWorkbench.GetMeasurable(plane_ref).GetPlane`` returns 9 values in mm:
    ``[ox, oy, oz, ux, uy, uz, vx, vy, vz]`` (verified live on CATIA B30 SP0).
    """
    part = part_doc.Part
    oe = part.OriginElements
    part_name = str(getattr(part, "Name", "") or "").strip()
    planes: list[dict[str, Any]] = []
    for pkey, attr, normal in _ORIGIN_PLANE_SPECS:
        try:
            plane_obj = getattr(oe, attr)
            pname = str(plane_obj.Name)
        except Exception:  # noqa: BLE001
            continue
        planes.append({
            "name": pname,
            "hb_path": f"{part_name}/{pname}" if part_name else pname,
            "origin_mm": [0.0, 0.0, 0.0],
            "normal": [normal[0], normal[1], normal[2]],
            "is_origin": True,
            "plane_key": pkey,
        })
    try:
        hbs = part.HybridBodies
        hb_cnt = int(hbs.Count)
    except Exception:  # noqa: BLE001
        hbs = None
        hb_cnt = 0
    for i in range(1, hb_cnt + 1):
        try:
            _walk_hybrid_body_planes(app, part_doc, part, hbs.Item(i), "", planes)
        except Exception:  # noqa: BLE001
            continue
    return planes


def match_datum_plane_anchor(
    planes: list[dict[str, Any]],
    anchor: dict[str, Any],
) -> dict[str, Any]:
    """Select a unique datum plane matching ``anchor`` (``near`` mm, optional ``dir``)."""
    near = anchor.get("near")
    if near is None or not isinstance(near, (list, tuple)) or len(near) != 3:
        raise ArgumentRejected(
            f"datum plane anchor requires near=[x, y, z] in mm, got {near!r}",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    nx, ny, nz = float(near[0]), float(near[1]), float(near[2])
    tol_mm = float(anchor.get("tol_mm", 1.0))

    raw_dir = anchor.get("dir")
    want_dir: tuple[float, float, float] | None = None
    if raw_dir is not None:
        if not isinstance(raw_dir, (list, tuple)) or len(raw_dir) != 3:
            raise ArgumentRejected(
                f"datum plane anchor.dir must be [nx, ny, nz], got {raw_dir!r}",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        want_dir = _unit_vec3(raw_dir)
        if want_dir is None:
            raise ArgumentRejected(
                "datum plane anchor.dir cannot be a zero vector.",
                code="BAD_ARGUMENT",
                stage="validate",
            )

    near_is_origin = math.sqrt(nx * nx + ny * ny + nz * nz) <= 1e-3
    scored: list[tuple[float, dict[str, Any]]] = []
    for pl in planes:
        ox, oy, oz = (float(x) for x in pl["origin_mm"])
        px, py, pz = _unit_vec3(pl["normal"]) or (0.0, 0.0, 1.0)
        if want_dir is not None:
            dot_n = abs(want_dir[0] * px + want_dir[1] * py + want_dir[2] * pz)
            if dot_n < 1.0 - 1e-3:
                continue
        plane_dist = abs((nx - ox) * px + (ny - oy) * py + (nz - oz) * pz)
        if plane_dist > tol_mm:
            continue
        origin_dist = math.dist((nx, ny, nz), (ox, oy, oz))
        score = plane_dist + 0.01 * origin_dist
        if near_is_origin and pl.get("is_origin"):
            score -= 1e-4
        scored.append((score, pl))

    if not scored:
        raise CodedError(
            f"No unique datum plane matched anchor {anchor!r} among {len(planes)} candidate plane(s).",
            code="ANCHOR_UNRESOLVED",
            stage="execute",
            modified=False,
        )

    scored.sort(key=lambda item: item[0])
    best_score, best_pl = scored[0]
    if len(scored) >= 2 and abs(scored[1][0] - best_score) < 1e-3:
        raise CodedError(
            f"Ambiguous datum plane anchor {anchor!r}: top 2 candidates tied "
            f"(scores {best_score:.6f} vs {scored[1][0]:.6f}).",
            code="ANCHOR_UNRESOLVED",
            stage="execute",
            modified=False,
        )
    out = dict(best_pl)
    out["score"] = round(best_score, 6)
    return out


def resolve_lca_owner(
    root_product: Any,
    path1: list[str],
    path2: list[str],
) -> tuple[Any, str, list[str]]:
    """Return ``(lca_product, lca_name, lca_prefix_segments)`` for two instance paths.

    * Two siblings inside ``SUB.1`` (``["SUB.1", "A.1"]`` & ``["SUB.1", "B.1"]``)
      yield ``SUB.1.ReferenceProduct`` (required by B30 for sibling constraints).
    * Cross-level pairs (``["BASE.1"]`` & ``["SUB.1", "A.1"]``) yield ``root_product``
      (verified live on B30 SP0: ``TOP/SUB.1/A.1/!...`` succeeds with ``Status=0``).
    """
    prefix_segs: list[str] = []
    max_len = min(len(path1), len(path2)) - 1
    for i in range(max_len):
        if path1[i] == path2[i]:
            prefix_segs.append(path1[i])
        else:
            break
    cur = root_product
    for seg in prefix_segs:
        try:
            child = cur.Products.Item(seg)
            cur = child.ReferenceProduct
        except Exception as exc:  # noqa: BLE001
            raise ComponentNotFound(
                f"Sub-assembly '{seg}' not found along LCA path {'/'.join(prefix_segs)}: {exc}"
            ) from exc
    return cur, str(getattr(cur, "Name", "") or ""), prefix_segs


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
            face_rec: dict[str, Any] = {
                "nls": nls,
                "area_raw": area_raw,
                "area_mm2": _normalize_area_mm2(area_raw),
                "cog_mm": cog,
                "geometry_name": geom_name,
            }
            if len(info) >= 15 and int(info[14]) == 1:
                ox, oy, oz = float(info[5]), float(info[6]), float(info[7])
                ux, uy, uz = float(info[8]), float(info[9]), float(info[10])
                vx, vy, vz = float(info[11]), float(info[12]), float(info[13])
                pn = _unit_vec3((
                    uy * vz - uz * vy,
                    uz * vx - ux * vz,
                    ux * vy - uy * vx,
                ))
                if pn is not None:
                    face_rec["plane_origin_mm"] = [ox, oy, oz]
                    face_rec["plane_normal"] = [pn[0], pn[1], pn[2]]
            if len(info) >= 16 and float(info[15]) > 0.0:
                face_rec["radius_mm"] = float(info[15])
            faces.append(face_rec)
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
    want_radius = anchor.get("radius_mm")
    want_radius_val = float(want_radius) if want_radius is not None else None
    radius_tol_mm = float(anchor.get("radius_tol_mm", 0.5))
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
        on_plane_fallback = False
        plane_dist = 0.0
        on_axis_fallback = False
        axis_score = 0.0
        if near_pt is not None:
            cog = f["cog_mm"]
            dist = math.dist(cog, near_pt)
            if dist > tol_mm:
                p_orig = f.get("plane_origin_mm")
                p_norm = f.get("plane_normal")
                raw_dir = anchor.get("dir")
                if (
                    not require_cylinder
                    and (geom_id == 7 or want_geom == 7)
                    and isinstance(p_orig, (list, tuple))
                    and len(p_orig) == 3
                    and isinstance(p_norm, (list, tuple))
                    and len(p_norm) == 3
                ):
                    pn = _unit_vec3(p_norm)
                    if pn is not None:
                        plane_dist = abs(
                            (near_pt[0] - float(p_orig[0])) * pn[0]
                            + (near_pt[1] - float(p_orig[1])) * pn[1]
                            + (near_pt[2] - float(p_orig[2])) * pn[2]
                        )
                        if plane_dist <= min(tol_mm, 1.0):
                            on_plane_fallback = True
                elif (
                    (require_cylinder or geom_id == 4 or want_geom == 4)
                    and isinstance(raw_dir, (list, tuple))
                    and len(raw_dir) == 3
                ):
                    u = _unit_vec3(raw_dir)
                    if u is not None:
                        vx = near_pt[0] - float(cog[0])
                        vy = near_pt[1] - float(cog[1])
                        vz = near_pt[2] - float(cog[2])
                        axial = abs(vx * u[0] + vy * u[1] + vz * u[2])
                        radial = math.sqrt(max(0.0, vx * vx + vy * vy + vz * vz - axial * axial))
                        if radial <= min(tol_mm, 1.0):
                            on_axis_fallback = True
                            axis_score = radial + 0.01 * axial
                if not on_plane_fallback and not on_axis_fallback:
                    continue

        area_score = 0.0
        if want_area_val is not None:
            denom = max(1e-6, abs(want_area_val))
            rel = abs(float(f["area_mm2"]) - want_area_val) / denom
            if rel > area_rel_tol:
                continue
            area_score = rel * 10.0

        radius_score = 0.0
        if want_radius_val is not None and f.get("radius_mm") is not None:
            r_diff = abs(float(f["radius_mm"]) - want_radius_val)
            if r_diff > radius_tol_mm:
                continue
            radius_score = r_diff * 5.0

        if on_plane_fallback:
            base_dist = plane_dist + 1e-3 * dist
        elif on_axis_fallback:
            base_dist = axis_score
        else:
            base_dist = dist
        scored.append((base_dist + area_score + radius_score, f))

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
    *,
    owner_override: tuple[Any, str, list[str]] | None = None,
) -> AssemblyRef:
    """Build a verified ``AssemblyRef`` from a logical element descriptor.

    Supported ``element["kind"]`` values:
      - ``"component"``: ``{"component": "Part1.1", "kind": "component"}``
      - ``"datum"`` / ``"datum_plane"``:
        ``{"component": "Part1.1", "kind": "datum", "plane": "xy"|"yz"|"zx"|"front"|"top"|"right"}``
        or ``{"component": "Part1.1", "kind": "datum_plane", "anchor": {"near": [...], "dir"?: [...]}}``
      - ``"face"``: ``{"component": "Part1.1", "kind": "face", "anchor": {...}}``
      - ``"axis"``: ``{"component": "Part1.1", "kind": "axis", "anchor": {...}}``

    When ``owner_override=(lca_product, lca_name, lca_prefix_segs)`` is provided,
    references are built relative to that lowest-common-ancestor product so both
    sub-assembly sibling mates and cross-level mates resolve cleanly on B30 SP0.
    """
    if not isinstance(element, dict) or "component" not in element:
        raise ArgumentRejected(
            f"Constraint element must be an object with 'component', got {element!r}",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    raw_kind = str(element.get("kind", "component") or "component").strip().lower()
    if raw_kind not in ("component", "datum", "datum_plane", "face", "axis"):
        raise ArgumentRejected(
            f"Unsupported element kind {raw_kind!r}; expected component, datum, datum_plane, face, or axis.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    kind = "datum" if raw_kind == "datum_plane" else raw_kind

    owner_product, owner_name, leaf_comp, inst_name, inst_path = resolve_owner_and_instance(
        root_product, element["component"]
    )
    if owner_override is not None:
        owner_product, owner_name, prefix_segs = owner_override
        rel_segs = inst_path[len(prefix_segs):]
        if not rel_segs:
            raise ArgumentRejected(
                f"Component path {'/'.join(inst_path)} cannot be empty relative to owner '{owner_name}'.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        chain = "/".join([owner_name, *rel_segs])
    else:
        chain = f"{owner_name}/{inst_name}"
    prefix = f"{chain}/!"
    matched: dict[str, Any] = {}

    if kind == "component":
        ref_path = f"{prefix}{chain}/"
    elif kind == "datum":
        raw_plane = element.get("plane")
        if raw_plane is not None and str(raw_plane).strip() != "":
            pkey_raw = str(raw_plane).strip().lower()
            plane_key = _PLANE_KEY_ALIASES.get(pkey_raw)
            if plane_key is None:
                raise ArgumentRejected(
                    f"datum plane must be 'xy', 'yz', 'zx', 'front', 'top', or 'right', got {raw_plane!r}.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            part = leaf_comp.ReferenceProduct.Parent.Part
            oe = part.OriginElements
            plane_obj = {"xy": oe.PlaneXY, "yz": oe.PlaneYZ, "zx": oe.PlaneZX}[plane_key]
            plane_name = str(plane_obj.Name)
            ref_path = f"{prefix}{plane_name}"
            matched = {"plane": plane_key, "plane_name": plane_name, "is_origin": True}
        elif isinstance(element.get("anchor"), dict):
            part_doc = leaf_comp.ReferenceProduct.Parent
            planes = _enumerate_part_datum_planes(conn.app, part_doc)
            chosen = match_datum_plane_anchor(planes, element["anchor"])
            target_name = chosen["name"] if chosen.get("is_origin") else chosen.get("hb_path", chosen["name"])
            ref_path = f"{prefix}{target_name}"
            matched = chosen
        else:
            part = leaf_comp.ReferenceProduct.Parent.Part
            plane_name = str(part.OriginElements.PlaneXY.Name)
            ref_path = f"{prefix}{plane_name}"
            matched = {"plane": "xy", "plane_name": plane_name, "is_origin": True}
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
