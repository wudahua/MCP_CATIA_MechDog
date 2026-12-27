"""Assembly BOM, mass/COG, and two-stage clearance/interference audit tool."""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from catia_mcp.results import ArgumentRejected, success_result
from catia_mcp.tools.assembly.helpers import position_components

logger = logging.getLogger("catia_mcp")


def _compose_pose(
    parent_rot: list[list[float]],
    parent_t: list[float],
    comps12: list[float],
) -> tuple[list[list[float]], list[float]]:
    """Compose child pose ``(ux,uy,uz, vx,vy,vz, wx,wy,wz, tx,ty,tz)`` into world."""
    rc = [
        [comps12[0], comps12[3], comps12[6]],
        [comps12[1], comps12[4], comps12[7]],
        [comps12[2], comps12[5], comps12[8]],
    ]
    tc = [comps12[9], comps12[10], comps12[11]]
    rw = [
        [sum(parent_rot[i][k] * rc[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]
    tw = [
        parent_t[i] + sum(parent_rot[i][k] * tc[k] for k in range(3))
        for i in range(3)
    ]
    return rw, tw


def _transform_triangles(
    tris: list[tuple[Any, list[Any]]],
    rot: list[list[float]],
    trans: list[float],
) -> list[list[list[float]]]:
    out: list[list[list[float]]] = []
    for _normal, verts in tris:
        tv: list[list[float]] = []
        for x, y, z in verts:
            wx = trans[0] + rot[0][0] * x + rot[0][1] * y + rot[0][2] * z
            wy = trans[1] + rot[1][0] * x + rot[1][1] * y + rot[1][2] * z
            wz = trans[2] + rot[2][0] * x + rot[2][1] * y + rot[2][2] * z
            tv.append([wx, wy, wz])
        out.append(tv)
    return out


class AssemblyAuditMixin:
    """Audit methods for AssemblyTools."""

    def _collect_leaf_poses(
        self,
        product: Any,
        parent_rot: list[list[float]],
        parent_t: list[float],
        prefix: str,
        out: dict[str, tuple[Any, list[list[float]], list[float]]],
    ) -> None:
        try:
            children = product.Products
            count = int(children.Count)
        except Exception:  # noqa: BLE001
            return
        for idx in range(1, count + 1):
            try:
                child = children.Item(idx)
                name = str(child.Name)
            except Exception:  # noqa: BLE001
                continue
            path_key = f"{prefix}/{name}" if prefix else name
            try:
                comps = position_components(self.conn.app, child.Position)
                rw, tw = _compose_pose(parent_rot, parent_t, comps)
            except Exception:  # noqa: BLE001
                rw, tw = parent_rot, parent_t
            try:
                sub_count = int(child.Products.Count)
            except Exception:  # noqa: BLE001
                sub_count = 0
            if sub_count > 0:
                self._collect_leaf_poses(child, rw, tw, path_key, out)
            else:
                out[path_key] = (child, rw, tw)
                if name not in out:
                    out[name] = (child, rw, tw)

    def _attach_narrowphase_meshes(
        self,
        orig_doc: Any,
        product: Any,
        meas: Any,
        records: list[dict[str, Any]],
        candidate_names: set[str],
        *,
        max_triangles: int = 4000,
    ) -> dict[str, int]:
        """Export one STL per distinct candidate part and attach world-space triangles.

        Caches parsed local triangles on ``self.conn.audit_mesh_cache`` keyed by
        ``(normalized_path, mtime_ns, size_bytes, max_triangles)`` for saved,
        unmodified documents so repeated pose-adjustment audits skip temp-copy
        exports. Unsaved/dirty documents always export fresh.
        """
        session_cache = getattr(self.conn, "audit_mesh_cache", None)
        if not isinstance(session_cache, dict):
            session_cache = {}
            try:
                self.conn.audit_mesh_cache = session_cache
            except Exception:  # noqa: BLE001
                pass
        cache_stats = {"hits": 0, "misses": 0, "cached_parts": len(session_cache)}
        if not candidate_names:
            return cache_stats
        from catia_mcp.tools.measurement.mesh_analysis import _stl_triangles

        identity = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        leaves: dict[str, tuple[Any, list[list[float]], list[float]]] = {}
        self._collect_leaf_poses(product, identity, [0.0, 0.0, 0.0], "", leaves)

        tmp_dir = tempfile.mkdtemp(prefix="catia_audit_stl_")
        local_mesh_cache: dict[str, list[tuple[Any, list[Any]]]] = {}
        reactivate = False
        try:
            for rec in records:
                name = str(rec.get("name") or "")
                path_key = str(rec.get("path") or "")
                if name not in candidate_names and path_key not in candidate_names:
                    continue
                hit = leaves.get(path_key) or leaves.get(name)
                if hit is None:
                    logger.warning("Narrowphase mesh lookup missed leaf %r (path=%r)", name, path_key)
                    continue
                child, rw, tw = hit
                try:
                    ref_prod = child.ReferenceProduct
                    doc = ref_prod.Parent
                    full = str(getattr(doc, "FullName", "") or "")
                    doc_key = full or str(getattr(doc, "Name", ""))
                    saved_flag = getattr(doc, "Saved", True)
                    is_saved = True if saved_flag is None else bool(saved_flag)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Narrowphase could not resolve document for %r: %s", name, exc)
                    continue
                disk_key: tuple[str, int, int, int] | None = None
                if is_saved and full and os.path.isfile(full):
                    try:
                        st = os.stat(full)
                        disk_key = (
                            os.path.normcase(os.path.abspath(full)),
                            int(st.st_mtime_ns),
                            int(st.st_size),
                            int(max_triangles),
                        )
                    except OSError:
                        disk_key = None
                if doc_key not in local_mesh_cache:
                    if disk_key is not None and disk_key in session_cache:
                        local_mesh_cache[doc_key] = session_cache[disk_key]
                        cache_stats["hits"] += 1
                    else:
                        cache_stats["misses"] += 1
                        stl_path = os.path.join(tmp_dir, f"part_{len(local_mesh_cache)}.stl")
                        tris: list[tuple[Any, list[Any]]] = []
                        try:
                            meas._export_stl(doc, stl_path)
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("Direct narrowphase STL export failed for %r: %s", doc_key, exc)
                        if not (os.path.isfile(stl_path) and os.path.getsize(stl_path) >= 128):
                            if full and os.path.isfile(full):
                                copy_path = os.path.join(tmp_dir, f"copy_{len(local_mesh_cache)}.CATPart")
                                opened = None
                                try:
                                    shutil.copyfile(full, copy_path)
                                    opened = self.conn.documents.Open(os.path.normpath(copy_path))
                                    reactivate = True
                                    try:
                                        self.conn.part_of(opened).Update()
                                    except Exception:  # noqa: BLE001
                                        pass
                                    meas._export_stl(opened, stl_path)
                                except Exception as exc:  # noqa: BLE001
                                    logger.warning("Copy narrowphase STL export failed for %r: %s", doc_key, exc)
                                finally:
                                    if opened is not None:
                                        try:
                                            opened.Close()
                                        except Exception:  # noqa: BLE001
                                            pass
                        if os.path.isfile(stl_path) and os.path.getsize(stl_path) >= 128:
                            try:
                                tris = _stl_triangles(stl_path, cap=max_triangles)
                            except Exception as exc:  # noqa: BLE001
                                logger.warning("Narrowphase STL parse failed for %r: %s", doc_key, exc)
                        else:
                            logger.warning("Narrowphase STL empty for %r (%s)", doc_key, stl_path)
                        local_mesh_cache[doc_key] = tris
                        if disk_key is not None and tris:
                            if len(session_cache) >= 64:
                                oldest = next(iter(session_cache))
                                session_cache.pop(oldest, None)
                            session_cache[disk_key] = tris
                tris = local_mesh_cache.get(doc_key) or []
                if tris:
                    rec["mesh_triangles"] = _transform_triangles(tris, rw, tw)
        finally:
            cache_stats["cached_parts"] = len(session_cache)
            if reactivate:
                try:
                    orig_doc.Activate()
                except Exception:  # noqa: BLE001
                    pass
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return cache_stats

    @staticmethod
    def _write_audit_report(report: dict[str, Any], report_path: str) -> str:
        from catia_mcp.assembly_audit import render_assembly_audit_markdown

        target = Path(report_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        suffix = target.suffix.lower()
        if suffix == ".json":
            payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        else:
            payload = render_assembly_audit_markdown(report)
        tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
        tmp.write_text(payload, encoding="utf-8", newline="\n")
        os.replace(tmp, target)
        return str(target)

    @staticmethod
    def _write_bom_csv(report: dict[str, Any], bom_csv_path: str) -> str:
        from catia_mcp.assembly_audit import render_assembly_bom_csv

        target = Path(bom_csv_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = render_assembly_bom_csv(report)
        tmp = target.with_name(f"{target.name}.tmp.{os.getpid()}")
        tmp.write_text(payload, encoding="utf-8", newline="")
        os.replace(tmp, target)
        return str(target)

    def _assembly_audit(self, args: dict[str, Any]) -> dict[str, Any]:
        """BOM, total volume/area/mass/COG, and two-stage clearance/interference audit."""
        from catia_mcp.assembly_audit import audit_assembly_records

        threshold = float(args.get("clearance_threshold_mm", 1.0))
        touch_tol = float(args.get("touch_tol_mm", 0.05))
        interference_tol = float(args.get("interference_tol_mm", 0.05))
        include_clearance = bool(args.get("include_clearance", True))
        verify_overlaps = bool(args.get("verify_overlaps", True))
        bbox_method = str(args.get("bbox_method", "auto") or "auto").strip().lower()
        max_pairs = int(args.get("max_pairs", 500))
        report_path = args.get("report_path")
        bom_csv_path = args.get("bom_csv_path")
        if bbox_method not in ("auto", "vertices", "mesh"):
            raise ArgumentRejected(
                f"Invalid bbox_method {bbox_method!r}; choose auto, vertices, or mesh."
            )

        literal_components = args.get("components")
        if literal_components is not None:
            report = audit_assembly_records(
                literal_components,
                clearance_threshold_mm=threshold,
                touch_tol_mm=touch_tol,
                interference_tol_mm=interference_tol,
                include_clearance=include_clearance,
                verify_overlaps=verify_overlaps,
                max_pairs=max_pairs,
            )
            report["source"] = "literal"
        else:
            self.conn.ensure_connected()
            product = self._require_active_product()
            doc = self.conn.active_document
            from catia_mcp.tools.measurement import MeasurementTools

            meas = MeasurementTools(self.conn)
            inertia_raw = json.loads(meas._assembly_inertia(doc=doc))
            inertia_leaves = inertia_raw.get("components") or []

            boxes_by_key: dict[str, dict[str, Any]] = {}
            if include_clearance:
                box_raw = json.loads(meas._assembly_box(doc, method=bbox_method))
                for entry in box_raw.get("components") or []:
                    key = str(entry.get("path") or entry.get("name") or "")
                    if key and isinstance(entry.get("min"), dict) and isinstance(entry.get("max"), dict):
                        boxes_by_key[key] = {"min": entry["min"], "max": entry["max"]}
                    nm = str(entry.get("name") or "")
                    if nm and nm not in boxes_by_key and isinstance(entry.get("min"), dict) and isinstance(entry.get("max"), dict):
                        boxes_by_key[nm] = {"min": entry["min"], "max": entry["max"]}

            records: list[dict[str, Any]] = []
            for leaf in inertia_leaves:
                key = str(leaf.get("path") or leaf.get("name") or "")
                nm = str(leaf.get("name") or key)
                bbox = boxes_by_key.get(key) or boxes_by_key.get(nm)
                records.append({
                    "name": nm,
                    "path": key,
                    "part_number": str(leaf.get("component") or nm),
                    "volume_mm3": leaf.get("volume_mm3"),
                    "area_mm2": leaf.get("area_mm2"),
                    "center_of_gravity_mm": leaf.get("center_of_gravity_mm"),
                    "bbox": bbox,
                })
            # Stage 1 broadphase
            report = audit_assembly_records(
                records,
                clearance_threshold_mm=threshold,
                touch_tol_mm=touch_tol,
                interference_tol_mm=interference_tol,
                include_clearance=include_clearance,
                verify_overlaps=False,
                max_pairs=max_pairs,
            )
            # Stage 2 narrow-phase mesh check only for candidate pairs
            if include_clearance and verify_overlaps:
                cand_names: set[str] = set()
                for item in report.get("issues") or []:
                    if item.get("status") in ("overlap", "near", "touching"):
                        for p in item.get("pair") or []:
                            cand_names.add(str(p))
                if cand_names:
                    mesh_cache_stats = self._attach_narrowphase_meshes(
                        doc, product, meas, records, cand_names
                    )
                    report = audit_assembly_records(
                        records,
                        clearance_threshold_mm=threshold,
                        touch_tol_mm=touch_tol,
                        interference_tol_mm=interference_tol,
                        include_clearance=include_clearance,
                        verify_overlaps=True,
                        max_pairs=max_pairs,
                    )
                    report["clearance_summary"]["mesh_cache"] = mesh_cache_stats
            report["source"] = "live"
            report["document"] = str(getattr(doc, "Name", "") or getattr(product, "Name", ""))

        if report_path:
            report["report_file"] = self._write_audit_report(report, str(report_path))
        if bom_csv_path:
            report["bom_csv_file"] = self._write_bom_csv(report, str(bom_csv_path))

        totals = report["totals"]
        cs = report["clearance_summary"]
        msg = (
            f"Assembly audit: {report['verdict']} · {totals['instance_count']} instance(s) "
            f"({totals['unique_parts']} unique part(s))"
            + (
                f" · total volume {totals['total_volume_mm3']} mm3"
                if totals["total_volume_mm3"] is not None else ""
            )
            + (
                f" · {cs['true_interferences']} true interference(s), "
                f"{cs.get('nominal_fits', 0)} nominal fit(s), "
                f"{cs['overlaps']} overlap(s), "
                f"{cs['aabb_false_positives_eliminated']} AABB FP eliminated, "
                f"{cs['near']} near, {cs['contacts']} contact(s), {cs['clear']} clear"
                if include_clearance else ""
            )
            + (f" · report saved to {report['report_file']}" if report.get("report_file") else "")
            + "."
        )
        return success_result("catia_assembly_audit", msg, data=report, modified=False)
