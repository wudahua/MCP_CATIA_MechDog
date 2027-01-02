# -*- coding: utf-8 -*-
"""Assembly component (fixed pose) and 4-stage mate node lowering (zero COM)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import m_to_mm, rad_to_deg, vec_m_to_mm

#: Deterministic mate solving order (CA-06):
#:   0 = grounding (fix / lock)
#:   1 = coaxial / concentric
#:   2 = contact / coincident / coincidence
#:   3 = offset / distance / parallel / perpendicular
#:   4 = angle / tangent / other
MATE_STAGE_ORDER: dict[str, int] = {
    "fix": 0,
    "lock": 0,
    "concentric": 1,
    "coaxial": 1,
    "contact": 2,
    "coincident": 2,
    "coincidence": 2,
    "offset": 3,
    "distance": 3,
    "parallel": 3,
    "perpendicular": 3,
    "angle": 4,
    "tangent": 4,
}

_MATE_TYPE_ALIASES: dict[str, str] = {
    "coaxial": "concentric",
    "coincident": "coincidence",
    "distance": "offset",
    "lock": "fix",
}

_ANCHOR_KIND_TO_GEOM_NAME: dict[str, int] = {
    "cylinder": 4,
    "circle": 4,
    "cone": 5,
    "sphere": 6,
    "plane": 7,
}

_ORIGIN_DATUM_NORMALS: tuple[tuple[str, tuple[float, float, float]], ...] = (
    ("xy", (0.0, 0.0, 1.0)),
    ("yz", (1.0, 0.0, 0.0)),
    ("zx", (0.0, 1.0, 0.0)),
)


def _match_origin_plane_key(near_mm: Any, dir_vec: Any) -> str | None:
    if not (isinstance(near_mm, (list, tuple)) and len(near_mm) == 3):
        return None
    if not (isinstance(dir_vec, (list, tuple)) and len(dir_vec) == 3):
        return None
    nx, ny, nz = float(near_mm[0]), float(near_mm[1]), float(near_mm[2])
    if (nx * nx + ny * ny + nz * nz) > 1e-6:
        return None
    dx, dy, dz = float(dir_vec[0]), float(dir_vec[1]), float(dir_vec[2])
    mag = (dx * dx + dy * dy + dz * dz) ** 0.5
    if mag <= 1e-12:
        return None
    ux, uy, uz = dx / mag, dy / mag, dz / mag
    for pkey, (ax, ay, az) in _ORIGIN_DATUM_NORMALS:
        if abs(ux * ax + uy * ay + uz * az) >= 1.0 - 1e-4:
            return pkey
    return None


def mate_stage_for_type(mate_type: str) -> int:
    """Return deterministic solve stage (1..4) for a mate type."""
    key = str(mate_type or "").strip().lower()
    return MATE_STAGE_ORDER.get(key, 4)


def lower_component(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    ctx.setdefault("component_ids", set()).add(nid)
    src = node.get("source") or {}
    path = src.get("path") or node.get("path") or ""
    steps: list[dict[str, Any]] = [
        {
            "id": f"{nid}_add",
            "node_id": nid,
            "tool": "catia_add_component",
            "args": {"file_path": str(path), "count": 1},
            "expect": {},
        }
    ]
    tf = node.get("transform")
    if isinstance(tf, list) and len(tf) == 13:
        t = [float(x) for x in tf]
        rot_order = str(node.get("rotation_order") or "row_major").strip().lower()
        if rot_order != "column_major":
            # CrossCAD-IR default is row_major; catia_set_component_transform expects column-major.
            t13 = [t[0], t[3], t[6], t[1], t[4], t[7], t[2], t[5], t[8], t[9], t[10], t[11], t[12]]
        else:
            t13 = t
        steps.append({
            "id": f"{nid}_pose",
            "node_id": nid,
            "tool": "catia_set_component_transform",
            "args": {
                "component_name": f"${nid}_add.data.component",
                "transform_13": t13,
                "translation_unit": "m",
                "verify": True,
            },
            "expect": {},
        })
    if bool(node.get("fixed", False)):
        steps.append({
            "id": f"{nid}_fix",
            "node_id": nid,
            "tool": "catia_add_assembly_constraint",
            "args": {
                "type": "fix",
                "element1": {
                    "component": f"${nid}_add.data.component",
                    "kind": "component",
                },
                "name": f"Fix.{nid}",
            },
            "mate_stage": 0,
            "expect": {},
        })
    return steps


def _raw_anchor_kind(elem: Any) -> str:
    if not isinstance(elem, dict):
        return ""
    anc = elem.get("anchor")
    if isinstance(anc, dict) and anc.get("kind"):
        return str(anc.get("kind") or "").strip().lower()
    return ""


def _normalize_mate_element(
    elem: dict[str, Any],
    mtype: str,
    component_ids: set[str],
    *,
    warnings: list[dict[str, Any]] | None = None,
    node_id: str = "",
) -> dict[str, Any]:
    out = dict(elem)
    comp = out.get("component")
    if isinstance(comp, str) and not comp.startswith("$"):
        if "/" in comp:
            head, rest = comp.split("/", 1)
            if head in component_ids:
                out["component"] = f"${head}_add.data.component/{rest}"
        elif comp in component_ids:
            out["component"] = f"${comp}_add.data.component"

    raw_elem_kind = str(out.get("kind") or "").lower()
    raw_anc_kind = ""
    if isinstance(out.get("anchor"), dict):
        anc = dict(out["anchor"])
        is_legacy_mm = ("geometry_name" in anc) or ("tol_mm" in anc)
        if not is_legacy_mm:
            near = anc.get("near")
            if isinstance(near, (list, tuple)) and len(near) == 3:
                anc["near"] = vec_m_to_mm(near)
            raw_anc_kind = str(anc.pop("kind", "") or "").strip().lower()
            if raw_anc_kind in _ANCHOR_KIND_TO_GEOM_NAME:
                anc["geometry_name"] = _ANCHOR_KIND_TO_GEOM_NAME[raw_anc_kind]
                if raw_anc_kind == "circle":
                    anc["from_circle_edge"] = True
            elif raw_anc_kind and raw_anc_kind != "datum_plane":
                anc["unsupported_kind"] = raw_anc_kind
                if warnings is not None:
                    warnings.append({
                        "code": "UNKNOWN_MATE_ANCHOR_KIND",
                        "node_id": node_id,
                        "kind": raw_anc_kind,
                        "message": (
                            f"Unsupported mate anchor kind {raw_anc_kind!r}; "
                            "kept as face-level anchor instead of silently degrading to component."
                        ),
                    })
            if "tol" in anc and anc["tol"] is not None:
                anc["tol_mm"] = m_to_mm(float(anc.pop("tol")))
            else:
                anc["tol_mm"] = 5.0
            if "radius" in anc and anc["radius"] is not None:
                anc["radius_mm"] = m_to_mm(float(anc.pop("radius")))
            if anc.get("origin_anchor_verified") is True:
                anc["origin_anchor_verified"] = True
            else:
                anc.pop("origin_anchor_verified", None)
        else:
            raw_anc_kind = str(anc.get("kind") or "").strip().lower()
        out["anchor"] = anc

    is_datum_plane = raw_elem_kind in ("datum", "datum_plane") or raw_anc_kind == "datum_plane"
    if is_datum_plane:
        out["kind"] = "datum"
        if not out.get("plane") and isinstance(out.get("anchor"), dict):
            pkey = _match_origin_plane_key(out["anchor"].get("near"), out["anchor"].get("dir"))
            if pkey is not None:
                out["plane"] = pkey
                out.pop("anchor", None)
    elif not out.get("kind"):
        if mtype == "fix":
            out["kind"] = "component"
        elif mtype == "concentric" or raw_anc_kind in ("cylinder", "circle"):
            out["kind"] = "axis"
        elif raw_anc_kind in ("plane", "cone", "sphere"):
            out["kind"] = "face"
        elif raw_anc_kind:
            out["kind"] = "face"

    if mtype == "concentric" and str(out.get("kind") or "").lower() in ("face", "edge"):
        geom = str(out.get("geometry") or "").lower()
        if not geom or geom in ("cylinder", "circle"):
            out["kind"] = "axis"
    return out


def lower_mate(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    raw_type = str(node.get("mate_type", node.get("kind", "coincidence"))).strip().lower()
    stage = mate_stage_for_type(raw_type)
    mtype = _MATE_TYPE_ALIASES.get(raw_type, raw_type)
    component_ids = ctx.get("component_ids") or set()
    warnings: list[dict[str, Any]] = ctx.setdefault("warnings", [])

    sides = node.get("sides")
    if isinstance(sides, list) and len(sides) > 0:
        raw_e1 = sides[0]
        raw_e2 = sides[1] if len(sides) >= 2 else None
    else:
        raw_e1 = node.get("element1")
        raw_e2 = node.get("element2")

    k1 = _raw_anchor_kind(raw_e1)
    k2 = _raw_anchor_kind(raw_e2)
    if raw_type in ("coincident", "coincidence") and k1 in ("circle", "cylinder") and k2 in ("circle", "cylinder"):
        mtype = "concentric"
        stage = 1
        warnings.append({
            "code": "CIRCLE_COINCIDENT_LOWERED_TO_CONCENTRIC",
            "node_id": nid,
            "message": (
                "Lowered coincident(circle, circle) mate to CATIA concentric axis alignment (4-DOF); "
                "axial end-face coincidence is not stacked automatically to avoid over-constraint."
            ),
        })

    args: dict[str, Any] = {"type": mtype}
    if isinstance(raw_e1, dict):
        args["element1"] = _normalize_mate_element(
            raw_e1, mtype, component_ids, warnings=warnings, node_id=nid
        )
    elif raw_e1:
        args["element1"] = raw_e1
    if isinstance(raw_e2, dict):
        args["element2"] = _normalize_mate_element(
            raw_e2, mtype, component_ids, warnings=warnings, node_id=nid
        )
    elif raw_e2:
        args["element2"] = raw_e2

    if node.get("distance") is not None:
        args["value"] = m_to_mm(float(node["distance"]))
    elif node.get("angle") is not None:
        args["value"] = rad_to_deg(float(node["angle"]))
    elif node.get("value") is not None:
        if mtype == "angle":
            args["value"] = rad_to_deg(float(node["value"]))
        else:
            args["value"] = m_to_mm(float(node["value"]))

    if node.get("alignment"):
        args["orientation"] = str(node["alignment"]).lower()
    return [{
        "id": nid,
        "node_id": nid,
        "tool": "catia_add_assembly_constraint",
        "args": args,
        "mate_stage": stage,
        "expect": {},
    }]
