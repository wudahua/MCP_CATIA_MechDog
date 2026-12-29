# -*- coding: utf-8 -*-
"""Reusable Feature Graph IR -> CATIA MCP replayer for the H-845 Stewart Platform.

Parses the Appendix Z JSON ledger (``STEWART-TXT-REBUILD-LEDGER/1.0``) from
``斯图尔特机器人平台_跨软件三维建模自然语言说明_v1.2.txt`` and rebuilds:
  * 11 unique parts (``P01``-``P11``)
  * 1 nested sub-assembly ``SW_A01_PinAssembly.CATProduct`` (5 instances)
  * 1 root assembly ``SW_A02_StewartPlatform.CATProduct`` (74 top-level = 170 leaf instances)
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path
from typing import Any

EXAMPLES_DIR = Path(__file__).resolve().parent
if str(EXAMPLES_DIR) not in sys.path:
    sys.path.insert(0, str(EXAMPLES_DIR))

import mechdog_ir_replayer as md  # noqa: E402

SPEC_FILENAME = "斯图尔特机器人平台_跨软件三维建模自然语言说明_v1.2.txt"

PART_ORDER: list[tuple[str, str, str]] = [
    ("P01", "H-845 Axis pin", "SW_P01_AxisPin"),
    ("P02", "H-845 2nd Axis pin", "SW_P02_AxisPin2"),
    ("P03", "H-845 3rd Axis pin", "SW_P03_AxisPin3"),
    ("P04", "H-845 Universal joint connecter", "SW_P04_UJConnecter"),
    ("P05", "H-845 Top Platform", "SW_P05_TopPlatform"),
    ("P06", "H-845 Actuator Top Arm", "SW_P06_TopArm"),
    ("P07", "H-845 Bottom Platform", "SW_P07_BottomPlatform"),
    ("P08", "H-845 Actuator Bottom Arm", "SW_P08_BottomArm"),
    ("P09", "H-845 Actuator Bracket", "SW_P09_ActuatorBracket"),
    ("P10", "H-845 Actuator Tip Aug 12", "SW_P10_ActuatorTip"),
    ("P11", "H-845 Actuator Bottom Bracket", "SW_P11_BottomBracket"),
]

PID_BY_NAME: dict[str, str] = {name: pid for pid, name, _ in PART_ORDER}
NAME_BY_PID: dict[str, str] = {pid: name for pid, name, _ in PART_ORDER}
PART_SLUGS: dict[str, str] = {pid: slug for pid, _, slug in PART_ORDER}

# Authoritative OutSolid ground truth from TXT section 二 (mm^3).
PART_GROUND_TRUTH: dict[str, dict[str, Any]] = {
    "P01": {"volume_mm3": 6_981.81, "faces": 4, "edges": 4, "vertices": 0},
    "P02": {"volume_mm3": 6_565.01, "faces": 12, "edges": 12, "vertices": 0},
    "P03": {"volume_mm3": 10_919.7, "faces": 12, "edges": 12, "vertices": 0},
    "P04": {"volume_mm3": 57_958.2, "faces": 32, "edges": 56, "vertices": 24},
    "P05": {"volume_mm3": 6_037_070.0, "faces": 197, "edges": 262, "vertices": 36},
    "P06": {"volume_mm3": 533_983.0, "faces": 26, "edges": 26, "vertices": 0},
    "P07": {"volume_mm3": 15_345_400.0, "faces": 769, "edges": 1514, "vertices": 754},
    "P08": {"volume_mm3": 1_734_460.0, "faces": 297, "edges": 591, "vertices": 302},
    "P09": {"volume_mm3": 178_242.0, "faces": 102, "edges": 233, "vertices": 122},
    "P10": {"volume_mm3": 175_141.0, "faces": 102, "edges": 233, "vertices": 122},
    "P11": {"volume_mm3": 169_199.0, "faces": 99, "edges": 230, "vertices": 122},
}

PIN_ASM_GROUND_TRUTH: dict[str, Any] = {
    "volume_mm3": 41_951.2,
    "leaf_count": 5,
    "unique_parts": 3,
}

ASSEMBLY_GROUND_TRUTH: dict[str, Any] = {
    "volume_mm3": 40_900_458.1,
    "leaf_count": 170,
    "top_level_count": 74,
    "unique_parts": 11,
    "bbox_span_mm": (751.655, 708.216, 787.071),
}

_DATUM_SW_FRAMES: dict[str, tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = {
    "front": ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
    "top": ((0.0, 1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, -1.0)),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
}


def find_default_spec_path() -> Path | None:
    """Locate the Stewart Platform TXT spec via env var or relative directory scan."""
    env_val = os.environ.get("STEWART_SPEC_PATH", "").strip()
    if env_val:
        p = Path(env_val).expanduser().resolve()
        return p if p.is_file() else None
    repo_root = EXAMPLES_DIR.parent
    candidates = [
        repo_root / "specs" / SPEC_FILENAME,
        repo_root.parent / "2026-10-20-13-31-14" / "测试用例" / "建模文本汇总（20261227）" / SPEC_FILENAME,
    ]
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def parse_stewart_spec(spec_path: Path) -> dict[str, Any]:
    """Load the embedded Appendix Z JSON ledger from the Stewart Platform TXT."""
    marker = '{"format":"STEWART-TXT-REBUILD-LEDGER/1.0"'
    for line in spec_path.read_text(encoding="utf-8").splitlines():
        if line.startswith(marker):
            return json.loads(line)
    raise ValueError(f"Appendix Z ledger not found in {spec_path}")


def resolve_sketch_frame(sk_node: dict[str, Any]) -> dict[str, Any]:
    """Return an explicit SI ``frame`` dict, synthesizing from ``ref.datum`` if absent."""
    fr = sk_node.get("frame")
    if isinstance(fr, dict) and fr.get("origin") and fr.get("xdir") and fr.get("ydir"):
        return {
            "origin": [float(c) for c in fr["origin"]],
            "xdir": [float(c) for c in fr["xdir"]],
            "ydir": [float(c) for c in fr["ydir"]],
        }
    ref = sk_node.get("ref") or {}
    datum = str(ref.get("datum") or "front").strip().lower()
    offset = float(ref.get("offset", 0.0) or 0.0)
    normal, xdir, ydir = _DATUM_SW_FRAMES.get(datum, _DATUM_SW_FRAMES["front"])
    return {
        "origin": [normal[0] * offset, normal[1] * offset, normal[2] * offset],
        "xdir": list(xdir),
        "ydir": list(ydir),
    }


def parse_flat_spline_points(raw_pts: list[Any], sf: md.SketchFrame) -> list[list[float]]:
    """Convert flat SI coordinate array ``[x0,y0,x1,y1,...]`` into mapped mm 2D pairs."""
    if not raw_pts or len(raw_pts) % 2 != 0:
        raise ValueError(f"Expected even non-empty flat spline point array, got len={len(raw_pts)}")
    out: list[list[float]] = []
    for i in range(0, len(raw_pts), 2):
        h, v = sf.map_pt(float(raw_pts[i]), float(raw_pts[i + 1]))
        out.append([h, v])
    return out


def compute_up_to_surface_depth_mm(sf: md.SketchFrame, ex_node: dict[str, Any]) -> tuple[float, str]:
    """Compute exact blind depth (mm) and CATIA direction for ``up_to_surface`` extrude."""
    face = (ex_node.get("up_to") or {}).get("face") or {}
    near = face.get("near") or [0.0, 0.0, 0.0]
    near_mm = (float(near[0]) * 1000.0, float(near[1]) * 1000.0, float(near[2]) * 1000.0)
    delta = (
        near_mm[0] - sf.origin_mm[0],
        near_mm[1] - sf.origin_mm[1],
        near_mm[2] - sf.origin_mm[2],
    )
    signed_mm = md._dot(delta, sf.normal_sw)
    dist_mm = round(abs(signed_mm), 5)
    if dist_mm <= 1e-4:
        dist_mm = 1.0
    direction = sf.extrude_direction(signed_mm < 0.0)
    return dist_mm, direction


def _draw_entities_extended(runner: Any, entities: list[dict[str, Any]], sf: md.SketchFrame) -> None:
    """Draw lines/arcs/circles/rectangles plus flat-point splines, skipping construction lines."""
    base_ents: list[dict[str, Any]] = []
    splines: list[dict[str, Any]] = []
    for e in entities:
        if e.get("construction"):
            continue
        if e.get("kind") == "spline":
            splines.append(e)
        else:
            base_ents.append(e)
    if base_ents:
        md._draw_profile_entities(runner, base_ents, sf, draw_construction=False)
    for sp in splines:
        pts = parse_flat_spline_points(sp.get("points") or [], sf)
        if len(pts) >= 2:
            runner.call("catia_sketch_spline", {"points": pts, "closed": False})


def _match_edge_fingerprints_from_list(
    edges: list[dict[str, Any]],
    edge_specs: list[dict[str, Any]],
) -> list[str]:
    """Match edge fingerprints from a cached ``catia_list_edges`` payload."""
    fps: list[str] = []
    seen: set[str] = set()
    for spec in edge_specs:
        if not isinstance(spec, dict) or not spec.get("near"):
            continue
        nx, ny, nz = (float(v) * 1000.0 for v in spec["near"])
        raw_len = spec.get("length") if spec.get("length") is not None else spec.get("len")
        want_len = float(raw_len) * 1000.0 if raw_len is not None else None
        best_fp: str | None = None
        best_score = float("inf")
        for e in edges:
            poe = e.get("point_on_edge")
            if not poe:
                continue
            d = math.sqrt((poe[0] - nx) ** 2 + (poe[1] - ny) ** 2 + (poe[2] - nz) ** 2)
            score = d
            if want_len is not None and e.get("length_mm") is not None:
                score += 0.25 * abs(float(e["length_mm"]) - want_len)
            if score < best_score:
                best_score = score
                best_fp = str(e["fingerprint"])
        if best_fp and best_score <= 5.0 and best_fp not in seen:
            seen.add(best_fp)
            fps.append(best_fp)
    return fps


def _match_edge_fingerprints_stewart(runner: Any, edge_specs: list[dict[str, Any]]) -> list[str]:
    """Match edge fingerprints accepting either ``len`` or ``length`` (meters)."""
    edges = runner.call("catia_list_edges", {"coords": True, "include_nls": False})["data"]["edges"]
    return _match_edge_fingerprints_from_list(edges, edge_specs)


def _execute_stewart_extrude(
    runner: Any,
    sk_node: dict[str, Any],
    ex_node: dict[str, Any],
    *,
    batch_circle_limit: int = 24,
) -> None:
    frame = resolve_sketch_frame(sk_node)
    sf = md.project_sketch_frame(frame)
    raw_prof = [e for e in (sk_node.get("profile") or []) if isinstance(e, dict) and not e.get("construction")]
    if not raw_prof:
        return

    op = str(ex_node.get("operation", "boss")).lower()
    end = str(ex_node.get("end") or ex_node.get("end_condition") or "blind").lower()
    tool = "catia_pad" if op == "boss" else "catia_pocket"
    dim_key = "height" if op == "boss" else "depth"

    def _run_batch(ents: list[dict[str, Any]], feat_args: dict[str, Any], *, allow_flip_retry: bool) -> None:
        runner.call("catia_create_sketch", {"plane": sf.plane, "offset": sf.offset_mm})
        _draw_entities_extended(runner, ents, sf)
        runner.call("catia_close_sketch", {})
        try:
            runner.call(tool, feat_args)
        except Exception as exc:  # noqa: BLE001
            if allow_flip_retry and op == "cut" and "NO_MATERIAL" in str(exc) and "direction" in feat_args:
                flipped = dict(feat_args)
                flipped["direction"] = "normal" if feat_args["direction"] == "reverse" else "reverse"
                runner.call("catia_create_sketch", {"plane": sf.plane, "offset": sf.offset_mm})
                _draw_entities_extended(runner, ents, sf)
                runner.call("catia_close_sketch", {})
                runner.call(tool, flipped)
            else:
                raise

    if end == "mid_plane":
        feat_args = {dim_key: round(float(ex_node["depth"]) * 1000.0, 5), "symmetric": True}
        allow_flip = False
    elif end == "up_to_surface":
        dist_mm, direction = compute_up_to_surface_depth_mm(sf, ex_node)
        feat_args = {dim_key: dist_mm, "direction": direction}
        allow_flip = True
    elif end == "through_all":
        direction = sf.extrude_direction(bool(ex_node.get("reversed", False)))
        feat_args = {"through_all": True, "direction": direction}
        allow_flip = True
    else:
        d_mm = round(float(ex_node["depth"]) * 1000.0, 5)
        direction = sf.extrude_direction(bool(ex_node.get("reversed", False)))
        feat_args = {dim_key: d_mm, "direction": direction}
        allow_flip = True

    # For large pure-circle hole arrays (e.g., 91 or 188 holes), batch to keep CATIA Sketcher fast.
    if op == "cut" and all(e.get("kind") == "circle" for e in raw_prof) and len(raw_prof) > batch_circle_limit:
        for i in range(0, len(raw_prof), batch_circle_limit):
            _run_batch(raw_prof[i : i + batch_circle_limit], feat_args, allow_flip_retry=allow_flip)
        return

    _run_batch(raw_prof, feat_args, allow_flip_retry=allow_flip)


def replay_stewart_part(
    runner: Any,
    pid: str,
    graph: dict[str, Any],
    *,
    skip_dressup: bool = False,
) -> dict[str, Any]:
    """Replay one Stewart Platform part (P01-P11) into a new active ``.CATPart``."""
    nodes = list(graph.get("nodes") or [])
    by_id: dict[str, dict[str, Any]] = {str(n["id"]): n for n in nodes if isinstance(n, dict) and n.get("id")}
    slug = PART_SLUGS[pid]

    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": slug})

    warnings: list[str] = []
    cached_edges: list[dict[str, Any]] | None = None
    for n in nodes:
        nid = str(n.get("id") or "")
        ntype = str(n.get("type") or "")
        if ntype == "extrude":
            sk = by_id.get(str(n.get("sketch") or ""))
            if sk is None:
                warnings.append(f"{pid}/{nid}: missing sketch {n.get('sketch')!r}")
                continue
            try:
                _execute_stewart_extrude(runner, sk, n)
                cached_edges = None  # invalidate after geometry changes
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"{pid}/{nid} extrude: {str(exc).splitlines()[0][:140]}")
        elif ntype in ("fillet", "chamfer") and not skip_dressup:
            try:
                edge_specs = n.get("edges") or []
                if not edge_specs:
                    continue
                if cached_edges is None:
                    cached_edges = runner.call(
                        "catia_list_edges", {"coords": True, "include_nls": False}
                    )["data"]["edges"]
                fps = _match_edge_fingerprints_from_list(cached_edges, edge_specs)
                if not fps:
                    warnings.append(f"{pid}/{nid} {ntype}: no matching edge fingerprint")
                    continue
                if ntype == "fillet":
                    r_mm = round(float(n["radius"]) * 1000.0, 4)
                    runner.call("catia_fillet", {"radius": r_mm, "edge_names": fps})
                else:
                    d_mm = round(float(n["distance"]) * 1000.0, 4)
                    ang_deg = round(math.degrees(float(n.get("angle", math.pi / 4.0))), 4)
                    runner.call("catia_chamfer", {"length": d_mm, "angle": ang_deg, "edge_names": fps})
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"{pid}/{nid} {ntype}: {str(exc).splitlines()[0][:140]}")
    return {"pid": pid, "slug": slug, "warnings": warnings}


def _source_basename(raw_path: str) -> str:
    return raw_path.replace("/", "\\").split("\\")[-1]


def _placement_from_transform13(component_name: str, tf13: list[float]) -> dict[str, Any]:
    return {
        "component_name": component_name,
        "rotation_rows": [
            [float(tf13[0]), float(tf13[1]), float(tf13[2])],
            [float(tf13[3]), float(tf13[4]), float(tf13[5])],
            [float(tf13[6]), float(tf13[7]), float(tf13[8])],
        ],
        "translation": [
            float(tf13[9]) * 1000.0,
            float(tf13[10]) * 1000.0,
            float(tf13[11]) * 1000.0,
        ],
    }


def _insert_grouped_components(
    runner: Any,
    comp_specs: list[tuple[str, str, list[float]]],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Insert components grouped by file path and return placements + name->key map."""
    by_path: dict[str, list[tuple[str, list[float]]]] = {}
    for key, fpath, tf in comp_specs:
        by_path.setdefault(fpath, []).append((key, tf))

    placements: list[dict[str, Any]] = []
    key_by_name: dict[str, str] = {}
    for fpath, entries in by_path.items():
        res = runner.call("catia_add_component", {"file_path": fpath, "count": len(entries)})["data"]
        if "instances" in res and isinstance(res["instances"], list):
            names = [str(x["name"] if isinstance(x, dict) else x) for x in res["instances"]]
        else:
            names = [str(res["component"])]
        for nm, (key, tf) in zip(names, entries):
            key_by_name[nm] = key
            placements.append(_placement_from_transform13(nm, tf))
    return placements, key_by_name


def build_pin_assembly(
    runner: Any,
    srv: Any,
    ledger: dict[str, Any],
    part_paths: dict[str, str],
    out_product_path: Path,
) -> dict[str, Any]:
    """Build and save nested ``SW_A01_PinAssembly.CATProduct`` (5 instances)."""
    pin_nodes = ledger["pin_assembly"]["nodes"]
    comp_specs: list[tuple[str, str, list[float]]] = []
    for n in pin_nodes:
        if n.get("type") != "component":
            continue
        base = _source_basename(str(n["source"]["path"]))
        stem = base.removesuffix(".SLDPRT")
        pid = PID_BY_NAME[stem]
        comp_specs.append((pid, part_paths[pid], [float(v) for v in n["transform"]]))

    runner.call("catia_new_product", {})
    doc = srv.connection.active_document
    try:
        doc.Product.PartNumber = "SW_A01_PinAssembly"
    except Exception:  # noqa: BLE001
        pass

    placements, key_by_name = _insert_grouped_components(runner, comp_specs)
    runner.call("catia_set_component_transform", {"placements": placements, "verify": True})
    runner.call("catia_save_document", {"file_path": str(out_product_path.resolve()), "overwrite": True})
    iner = runner.call("catia_get_inertia", {})["data"]
    doc.Close()
    return {
        "path": str(out_product_path.resolve()),
        "count": len(comp_specs),
        "key_by_name": key_by_name,
        "inertia": iner,
    }


def build_main_assembly(
    runner: Any,
    srv: Any,
    ledger: dict[str, Any],
    part_paths: dict[str, str],
    pin_asm_path: str,
    out_product_path: Path,
) -> dict[str, Any]:
    """Build ``SW_A02_StewartPlatform.CATProduct`` (74 top-level = 170 leaf instances)."""
    comp_specs: list[tuple[str, str, list[float]]] = []
    for c in ledger["main_assembly"]["components"]:
        base = _source_basename(str(c["source"]["path"]))
        if base.lower().endswith(".sldasm"):
            comp_specs.append(("PIN_ASM", pin_asm_path, [float(v) for v in c["transform"]]))
        else:
            stem = base.removesuffix(".SLDPRT")
            pid = PID_BY_NAME[stem]
            comp_specs.append((pid, part_paths[pid], [float(v) for v in c["transform"]]))

    runner.call("catia_new_product", {})
    doc = srv.connection.active_document
    try:
        doc.Product.PartNumber = "SW_A02_StewartPlatform"
    except Exception:  # noqa: BLE001
        pass

    placements, key_by_name = _insert_grouped_components(runner, comp_specs)
    runner.call("catia_set_component_transform", {"placements": placements, "verify": True})
    runner.call("catia_save_document", {"file_path": str(out_product_path.resolve()), "overwrite": True})
    return {
        "doc": doc,
        "path": str(out_product_path.resolve()),
        "top_level_count": len(comp_specs),
        "key_by_name": key_by_name,
    }
