# -*- coding: utf-8 -*-
"""Open-sheet tight bounding box, baseline, and invariant helpers (zero COM except measurement)."""

from __future__ import annotations

import math
import os
import tempfile
from typing import Any

from catia_mcp.crosscad.units import _cross, _dot, _norm, vec_mm_to_m

_AXIS_PLANES: tuple[tuple[str, int, str], ...] = (
    ("x", 0, "PlaneYZ"),
    ("y", 1, "PlaneZX"),
    ("z", 2, "PlaneXY"),
)
_PROBE_SPANS_MM: tuple[float, ...] = (50.0, 200.0, 1000.0, 5000.0)
_PROBE_DELTA_MM = 50.0


def _is_vec3_finite(val: Any) -> bool:
    if not isinstance(val, (list, tuple)) or len(val) != 3:
        return False
    try:
        return all(math.isfinite(float(c)) for c in val)
    except (TypeError, ValueError):
        return False


def measure_hybrid_shape_tight_bbox_mm(
    part: Any,
    spa: Any,
    hs_obj: Any,
    *,
    cog_mm: list[float] | tuple[float, ...] | None = None,
    tolerance_mm: float = 1e-4,
) -> dict[str, dict[str, float]] | None:
    """Measure exact 6-axis tight bounding box (mm) of a ``HybridShape`` via floating plane-gap subtraction.

    Never appends the temporary datum plane to any ``HybridBody`` so the feature tree
    remains untouched. Returns ``None`` if any axis fails slope-1 linearity.
    """
    try:
        hsf = part.HybridShapeFactory
        origin_elems = part.OriginElements
        hs_ref = part.CreateReferenceFromObject(hs_obj)
    except Exception:  # noqa: BLE001
        return None

    lin_tol = max(1e-3, 10.0 * float(tolerance_mm))
    bounds_min: dict[str, float] = {}
    bounds_max: dict[str, float] = {}

    for axis, idx, plane_name in _AXIS_PLANES:
        try:
            base_ref = part.CreateReferenceFromObject(getattr(origin_elems, plane_name))
            plane = hsf.AddNewPlaneOffset(base_ref, 0.0, False)
            part.UpdateObject(plane)
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(plane))
        except Exception:  # noqa: BLE001
            return None

        base_coord = float(cog_mm[idx]) if _is_vec3_finite(cog_mm) else 0.0

        def _gap(where: float) -> float:
            plane.Offset.Value = float(where)
            part.UpdateObject(plane)
            return float(measurable.GetMinimumDistance(hs_ref))

        found_max: float | None = None
        found_min: float | None = None
        for span in _PROBE_SPANS_MM:
            t1 = base_coord + span
            t2 = t1 + _PROBE_DELTA_MM
            try:
                g1 = _gap(t1)
                g2 = _gap(t2)
            except Exception:  # noqa: BLE001
                return None
            if g1 > 1.0 and abs((g2 - g1) - _PROBE_DELTA_MM) <= lin_tol:
                found_max = t1 - g1
                break
        if found_max is None:
            return None

        for span in _PROBE_SPANS_MM:
            t1 = base_coord - span
            t2 = t1 - _PROBE_DELTA_MM
            try:
                g1 = _gap(t1)
                g2 = _gap(t2)
            except Exception:  # noqa: BLE001
                return None
            if g1 > 1.0 and abs((g2 - g1) - _PROBE_DELTA_MM) <= lin_tol:
                found_min = t1 + g1
                break
        if found_min is None:
            return None

        if -1e-5 <= (found_max - found_min) < 0.0:
            mid = 0.5 * (found_min + found_max)
            found_min = mid
            found_max = mid
        elif found_max < found_min:
            return None

        bounds_min[axis] = float(found_min)
        bounds_max[axis] = float(found_max)

    return {"min": bounds_min, "max": bounds_max}


def count_solid_features(part: Any) -> int:
    """Safely count solid features across ``part.Bodies`` (falling back to ``part.MainBody``)."""
    try:
        bodies = part.Bodies
        count = int(bodies.Count)
    except Exception:  # noqa: BLE001
        bodies = None
        count = 0

    if bodies is not None and count > 0:
        total = 0
        for i in range(1, count + 1):
            try:
                total += int(bodies.Item(i).Shapes.Count)
            except Exception:  # noqa: BLE001
                continue
        return total

    try:
        return int(part.MainBody.Shapes.Count)
    except Exception:  # noqa: BLE001
        return 0


def analyze_stl_open_sheet_topology(
    triangles: list[tuple[tuple[float, float, float], list[Any]]],
    *,
    weld_tol_mm: float = 1e-4,
) -> dict[str, int]:
    """Compute exact ``connected_components`` and ``boundary_loops`` of a triangulated open sheet.

    Vertices are quantized to ``weld_tol_mm`` (default ``0.1 um``, 200x tighter than
    S06b's ``0.02 mm`` gap) so truly disjoint sheets are never accidentally welded.
    """
    if not triangles:
        return {"boundary_loops": 0, "connected_components": 0}

    tol = max(float(weld_tol_mm), 1e-9)
    inv_tol = 1.0 / tol

    def _vid(pt: Any) -> tuple[int, int, int]:
        return (
            round(float(pt[0]) * inv_tol),
            round(float(pt[1]) * inv_tol),
            round(float(pt[2]) * inv_tol),
        )

    tri_count = len(triangles)
    parent = list(range(tri_count))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    edge_to_tris: dict[tuple[tuple[int, int, int], tuple[int, int, int]], list[int]] = {}
    for ti, (_n, verts) in enumerate(triangles):
        if len(verts) < 3:
            continue
        vids = [_vid(verts[0]), _vid(verts[1]), _vid(verts[2])]
        for i in range(3):
            u, v = vids[i], vids[(i + 1) % 3]
            if u == v:
                continue
            ekey = (u, v) if u < v else (v, u)
            edge_to_tris.setdefault(ekey, []).append(ti)

    # Union triangles that share at least one mesh edge.
    boundary_adj: dict[tuple[int, int, int], set[tuple[int, int, int]]] = {}
    for (u, v), tris in edge_to_tris.items():
        if len(tris) >= 2:
            t0 = tris[0]
            for tk in tris[1:]:
                _union(t0, tk)
        elif len(tris) == 1:
            boundary_adj.setdefault(u, set()).add(v)
            boundary_adj.setdefault(v, set()).add(u)

    connected_components = len({_find(i) for i in range(tri_count)})

    visited_v: set[tuple[int, int, int]] = set()
    boundary_loops = 0
    for start in boundary_adj:
        if start in visited_v:
            continue
        boundary_loops += 1
        stack = [start]
        visited_v.add(start)
        while stack:
            cur = stack.pop()
            for nxt in boundary_adj.get(cur, ()):
                if nxt not in visited_v:
                    visited_v.add(nxt)
                    stack.append(nxt)

    return {
        "boundary_loops": int(boundary_loops),
        "connected_components": int(connected_components),
    }


def _get_show_state(doc: Any, obj: Any) -> int | None:
    try:
        app = getattr(doc, "Application", None)
        if app is not None:
            vb = (
                "Public Function cx_get_show_os(doc, o)\n"
                "    Dim s\n"
                "    doc.Selection.Clear\n"
                "    doc.Selection.Add o\n"
                "    doc.Selection.VisProperties.GetShow s\n"
                "    doc.Selection.Clear\n"
                "    cx_get_show_os = s\n"
                "End Function\n"
            )
            return int(app.SystemService.Evaluate(vb, 0, "cx_get_show_os", [doc, obj]))
    except Exception:  # noqa: BLE001
        pass
    return 0


def measure_hybrid_shape_topology_stl(
    doc: Any,
    part: Any,
    hs_obj: Any,
    *,
    weld_tol_mm: float = 1e-4,
    max_triangles: int = 200000,
) -> dict[str, int] | None:
    """Isolate ``hs_obj``, export a temp STL, and return exact open-sheet topology counts."""
    from catia_mcp.tools.measurement.mesh_analysis import _stl_triangles

    target_name = str(getattr(hs_obj, "Name", "") or "")
    restore: list[tuple[Any, int]] = []
    sel = doc.Selection
    tmp_path = ""
    try:
        # Collect MainBody and all HybridShapes to isolate only hs_obj.
        to_hide: list[Any] = []
        try:
            to_hide.append(part.MainBody)
        except Exception:  # noqa: BLE001
            pass
        try:
            hbs = part.HybridBodies
            for i in range(1, int(hbs.Count) + 1):
                hb = hbs.Item(i)
                hs_col = hb.HybridShapes
                for j in range(1, int(hs_col.Count) + 1):
                    cand = hs_col.Item(j)
                    if str(getattr(cand, "Name", "") or "") != target_name:
                        to_hide.append(cand)
        except Exception:  # noqa: BLE001
            pass

        for obj in to_hide:
            prev = _get_show_state(doc, obj)
            restore.append((obj, 0 if prev is None else prev))
        if to_hide:
            sel.Clear()
            for obj in to_hide:
                sel.Add(obj)
            sel.VisProperties.SetShow(1)  # hide
            sel.Clear()

        prev_tgt = _get_show_state(doc, hs_obj)
        restore.append((hs_obj, 0 if prev_tgt is None else prev_tgt))
        sel.Clear()
        sel.Add(hs_obj)
        sel.VisProperties.SetShow(0)  # show
        sel.Clear()

        fd, tmp_path = tempfile.mkstemp(prefix="catia_cx_os_", suffix=".stl")
        os.close(fd)
        os.unlink(tmp_path)
        doc.ExportData(tmp_path, "stl")
        if not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) < 84:
            return None
        tris = _stl_triangles(tmp_path, max_triangles)
        if not tris:
            return None
        return analyze_stl_open_sheet_topology(tris, weld_tol_mm=weld_tol_mm)
    except Exception:  # noqa: BLE001
        return None
    finally:
        for obj, prev_state in restore:
            try:
                sel.Clear()
                sel.Add(obj)
                sel.VisProperties.SetShow(prev_state)
            except Exception:  # noqa: BLE001
                continue
        try:
            sel.Clear()
        except Exception:  # noqa: BLE001
            pass
        if tmp_path and os.path.isfile(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def build_open_sheet_baseline(
    area_m2: float,
    cog_mm: list[float] | tuple[float, ...],
    *,
    tight_bbox_mm: dict[str, dict[str, float]] | None = None,
    solid_count: int = 0,
    normal_dir: list[float] | tuple[float, ...] | None = None,
    boundary_loops: int | None = None,
    connected_components: int | None = None,
    signed_shift_m: float | None = None,
    source_cad: str = "catia",
) -> dict[str, Any]:
    """Construct a CrossCAD-IR SI baseline dict for an open-sheet surface model."""
    cog_m = vec_mm_to_m([float(cog_mm[0]), float(cog_mm[1]), float(cog_mm[2])])
    out: dict[str, Any] = {
        "source_cad": source_cad,
        "units": "meters",
        "output_kind": "open_sheet",
        "volume_m3": 0.0,
        "surface_area_m2": float(area_m2),
        "center_of_mass_m": list(cog_m),
        "area_centroid_m": list(cog_m),
        "solid_count": int(solid_count),
    }
    if (
        isinstance(tight_bbox_mm, dict)
        and isinstance(tight_bbox_mm.get("min"), dict)
        and isinstance(tight_bbox_mm.get("max"), dict)
    ):
        mn = tight_bbox_mm["min"]
        mx = tight_bbox_mm["max"]
        if all(ax in mn and ax in mx for ax in "xyz"):
            out["tight_bbox_m"] = {
                "min": vec_mm_to_m([mn["x"], mn["y"], mn["z"]]),
                "max": vec_mm_to_m([mx["x"], mx["y"], mx["z"]]),
            }
    if _is_vec3_finite(normal_dir):
        n_vec = [float(c) for c in normal_dir]
        n_norm = math.sqrt(sum(c * c for c in n_vec))
        if n_norm > 1e-12:
            out["normal_dir"] = [c / n_norm for c in n_vec]
    if boundary_loops is not None:
        out["boundary_loops"] = int(boundary_loops)
    if connected_components is not None:
        out["connected_components"] = int(connected_components)
    if signed_shift_m is not None and math.isfinite(float(signed_shift_m)):
        out["signed_shift_m"] = float(signed_shift_m)
    return out


def build_open_sheet_metrics(
    actual_baseline: dict[str, Any],
    expected_baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build optional ``open_sheet_metrics`` for evidence without fabricating unmeasured fields."""
    metrics: dict[str, Any] = {
        "solid_count": int(actual_baseline.get("solid_count", 0)),
    }
    if actual_baseline.get("boundary_loops") is not None:
        metrics["boundary_loops"] = int(actual_baseline["boundary_loops"])
    if actual_baseline.get("connected_components") is not None:
        metrics["connected_components"] = int(actual_baseline["connected_components"])
    if not isinstance(expected_baseline, dict):
        return metrics

    en_raw = expected_baseline.get("normal_dir")
    an_raw = actual_baseline.get("normal_dir")
    if _is_vec3_finite(en_raw) and _is_vec3_finite(an_raw):
        en = _norm([float(c) for c in en_raw])
        an = _norm([float(c) for c in an_raw])
        dot_val = _dot(en, an)
        cross_n = math.sqrt(sum(c * c for c in _cross(en, an)))
        ang_deg = math.degrees(math.atan2(cross_n, dot_val))
        metrics["max_normal_deg"] = ang_deg
        metrics["normal_reversed"] = bool(dot_val < 0.0)

    exp_s = expected_baseline.get("signed_shift_m")
    act_s = actual_baseline.get("signed_shift_m")
    if (
        isinstance(exp_s, (int, float))
        and not isinstance(exp_s, bool)
        and isinstance(act_s, (int, float))
        and not isinstance(act_s, bool)
        and math.isfinite(float(exp_s))
        and math.isfinite(float(act_s))
    ):
        metrics["signed_shift_abs_m"] = abs(float(act_s) - float(exp_s))

    return metrics
