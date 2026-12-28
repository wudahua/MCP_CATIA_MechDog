# -*- coding: utf-8 -*-
"""One-click external STEP (.stp / .step) assembly & part audit runner."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

_STEP_EXTENSIONS = frozenset({".stp", ".step"})


def _parse_tool_reply(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "message": str(raw), "data": {}}


def _close_new_documents(app: Any, existing_names: set[str]) -> None:
    """Close only documents opened by this audit (products/STEPs before child parts)."""
    for _ in range(256):
        try:
            cnt = int(app.Documents.Count)
        except Exception:  # noqa: BLE001
            break
        targets: list[tuple[bool, Any]] = []
        for i in range(1, cnt + 1):
            try:
                d = app.Documents.Item(i)
                nm = str(getattr(d, "Name", "") or "")
            except Exception:  # noqa: BLE001
                continue
            if nm and nm not in existing_names:
                low = nm.lower()
                is_container = low.endswith((".catproduct", ".stp", ".step"))
                targets.append((is_container, d))
        if not targets:
            break
        targets.sort(key=lambda pair: 0 if pair[0] else 1)
        try:
            targets[0][1].Close()
        except Exception:  # noqa: BLE001
            break


def _save_unsaved_child_parts(app: Any, existing_names: set[str], tmp_dir: Path) -> int:
    """Save unsaved STEP-imported child .CATParts into ``tmp_dir`` so STL export works."""
    saved = 0
    try:
        cnt = int(app.Documents.Count)
    except Exception:  # noqa: BLE001
        return 0
    for i in range(1, cnt + 1):
        try:
            d = app.Documents.Item(i)
            nm = str(getattr(d, "Name", "") or "")
        except Exception:  # noqa: BLE001
            continue
        if not nm or nm in existing_names or not nm.lower().endswith(".catpart"):
            continue
        try:
            full = str(getattr(d, "FullName", "") or "")
        except Exception:  # noqa: BLE001
            full = ""
        if full and os.path.isfile(full):
            continue
        safe = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in Path(nm).stem) or f"part_{i}"
        target = tmp_dir / f"{safe}_{i}.CATPart"
        try:
            d.SaveAs(str(target))
            saved += 1
        except Exception:  # noqa: BLE001
            continue
    return saved


def _write_part_markdown(report: dict[str, Any], out_path: Path) -> None:
    inertia = report.get("inertia") or {}
    bbox = report.get("bounding_box") or {}
    topo = report.get("topology") or {}
    lines = [
        f"# STEP Part Audit: `{report.get('source_file', '')}`",
        "",
        f"- **Document type**: `part`",
        f"- **Volume (mm³)**: `{inertia.get('volume_mm3')}`",
        f"- **Surface area (mm²)**: `{inertia.get('area_mm2')}`",
        f"- **Center of gravity (mm)**: `{inertia.get('center_of_gravity_mm')}`",
        f"- **Bounding box min (mm)**: `{bbox.get('min')}`",
        f"- **Bounding box max (mm)**: `{bbox.get('max')}`",
        f"- **Topology (faces/edges/vertices)**: `{topo.get('faces')}` / `{topo.get('edges')}` / `{topo.get('vertices')}`",
        "",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")


def audit_step_file(
    step_path: str | Path,
    *,
    output_dir: str | Path | None = None,
    report_path: str | Path | None = None,
    bom_csv_path: str | Path | None = None,
    closeup_dir: str | Path | None = None,
    closeup_top_k: int = 3,
    clearance_threshold_mm: float = 1.0,
    touch_tol_mm: float = 0.05,
    interference_tol_mm: float = 0.05,
    verify_overlaps: bool = True,
    keep_open: bool = False,
    fail_on_interference: bool = True,
    server_factory: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Open an external STEP file in CATIA V5, audit it, and return ``(exit_code, report)``.

    Exit codes: ``0`` clean/pass, ``1`` input or runtime error, ``2`` true
    interferences detected (when ``fail_on_interference=True``).
    """
    src = Path(step_path).expanduser().resolve()
    if not src.is_file():
        return 1, {"ok": False, "code": "FILE_NOT_FOUND", "error": f"STEP file not found: {src}"}
    if src.suffix.lower() not in _STEP_EXTENSIONS:
        return 1, {
            "ok": False,
            "code": "BAD_EXTENSION",
            "error": f"Expected .stp or .step file, got {src.suffix!r}: {src}",
        }

    out_dir_path = Path(output_dir).expanduser().resolve() if output_dir else None
    if out_dir_path is not None:
        out_dir_path.mkdir(parents=True, exist_ok=True)
    stem = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in src.stem) or "step_model"
    eff_report = Path(report_path).expanduser().resolve() if report_path else (
        out_dir_path / f"{stem}_audit.md" if out_dir_path is not None else None
    )
    eff_bom = Path(bom_csv_path).expanduser().resolve() if bom_csv_path else (
        out_dir_path / f"{stem}_bom.csv" if out_dir_path is not None else None
    )
    eff_closeups = Path(closeup_dir).expanduser().resolve() if closeup_dir else (
        out_dir_path / "closeups" if out_dir_path is not None else None
    )
    eff_json = out_dir_path / f"{stem}_audit.json" if out_dir_path is not None else None

    if server_factory is None:
        from catia_mcp.server import CATIAMCPServer

        srv = CATIAMCPServer(profile="assembly")
    else:
        srv = server_factory()

    conn = srv.connection
    conn.ensure_connected()
    app = conn.app

    existing_names: set[str] = set()
    try:
        for i in range(1, int(app.Documents.Count) + 1):
            existing_names.add(str(app.Documents.Item(i).Name))
    except Exception:  # noqa: BLE001
        pass

    tmp_save_dir: Path | None = None
    try:
        app.Documents.Open(str(src))
        active_doc = conn.active_document

        # Check Part FIRST: on CATIA V5, PartDocuments also expose a dummy `.Product`,
        # whereas ProductDocuments expose NO `.Part`.
        doc_name_low = str(getattr(active_doc, "Name", "") or "").lower()
        is_part = doc_name_low.endswith(".catpart")
        if not is_part:
            try:
                conn.part_of(active_doc)
                is_part = True
            except Exception:  # noqa: BLE001
                is_part = False

        is_assembly = False
        if not is_part:
            try:
                conn.product_of(active_doc)
                is_assembly = True
            except Exception:  # noqa: BLE001
                is_assembly = False

        if is_assembly:
            saved_children = 0
            if verify_overlaps:
                tmp_save_dir = Path(tempfile.mkdtemp(prefix="catia_step_parts_"))
                saved_children = _save_unsaved_child_parts(app, existing_names, tmp_save_dir)
                try:
                    active_doc.Activate()
                except Exception:  # noqa: BLE001
                    pass
            aud_args: dict[str, Any] = {
                "clearance_threshold_mm": float(clearance_threshold_mm),
                "touch_tol_mm": float(touch_tol_mm),
                "interference_tol_mm": float(interference_tol_mm),
                "include_clearance": True,
                "verify_overlaps": bool(verify_overlaps),
            }
            if eff_report is not None:
                aud_args["report_path"] = str(eff_report)
            if eff_bom is not None:
                aud_args["bom_csv_path"] = str(eff_bom)
            if eff_closeups is not None:
                aud_args["interference_closeup_dir"] = str(eff_closeups)
                aud_args["interference_closeup_top_k"] = int(closeup_top_k)

            raw_res = srv._tool_router["catia_assembly_audit"].execute("catia_assembly_audit", aud_args)
            parsed = _parse_tool_reply(raw_res)
            if not parsed.get("ok", True):
                return 1, {"ok": False, "code": str(parsed.get("code") or "AUDIT_FAILED"), "error": str(parsed.get("message") or "")}
            report = dict(parsed.get("data") or {})
            report["ok"] = True
            report["document_type"] = "assembly"
            report["source_file"] = str(src)
            report["temp_saved_parts"] = saved_children
            if eff_json is not None:
                eff_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                report["json_file"] = str(eff_json)
            true_int = int((report.get("clearance_summary") or {}).get("true_interferences") or 0)
            exit_code = 2 if (fail_on_interference and true_int > 0) else 0
            return exit_code, report

        # Single-part STEP fallback
        inertia: dict[str, Any] = {}
        bbox: dict[str, Any] = {}
        topo: dict[str, Any] = {}
        if "catia_get_inertia" in srv._tool_router:
            ir = _parse_tool_reply(srv._tool_router["catia_get_inertia"].execute("catia_get_inertia", {}))
            if ir.get("ok", True):
                inertia = dict(ir.get("data") or {})
        if "catia_get_bounding_box" in srv._tool_router:
            br = _parse_tool_reply(srv._tool_router["catia_get_bounding_box"].execute("catia_get_bounding_box", {}))
            if br.get("ok", True):
                bbox = dict(br.get("data") or {})
        if "catia_measure_topology" in srv._tool_router:
            tr = _parse_tool_reply(srv._tool_router["catia_measure_topology"].execute("catia_measure_topology", {}))
            if tr.get("ok", True):
                topo = dict(tr.get("data") or {})
        report = {
            "ok": True,
            "document_type": "part",
            "verdict": "PART_MEASURED",
            "source_file": str(src),
            "document": str(getattr(active_doc, "Name", src.name)),
            "inertia": inertia,
            "bounding_box": bbox,
            "topology": topo,
        }
        if eff_report is not None:
            _write_part_markdown(report, eff_report)
            report["report_file"] = str(eff_report)
        if eff_json is not None:
            eff_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            report["json_file"] = str(eff_json)
        return 0, report
    except Exception as exc:  # noqa: BLE001
        return 1, {"ok": False, "code": str(getattr(exc, "code", "COM_ERROR")), "error": str(exc)}
    finally:
        if not keep_open:
            _close_new_documents(app, existing_names)
        if tmp_save_dir is not None and tmp_save_dir.is_dir():
            shutil.rmtree(tmp_save_dir, ignore_errors=True)


def format_step_audit_summary(report: dict[str, Any]) -> str:
    """Format a concise human-readable summary for terminal output."""
    if not report.get("ok"):
        return f"ERROR [{report.get('code', 'ERROR')}]: {report.get('error', '')}"
    if report.get("document_type") == "part":
        inertia = report.get("inertia") or {}
        return (
            f"STEP PART AUDIT: {report.get('source_file')}\n"
            f"  volume_mm3={inertia.get('volume_mm3')}  area_mm2={inertia.get('area_mm2')}\n"
            + (f"  report={report['report_file']}\n" if report.get("report_file") else "")
            + (f"  json={report['json_file']}" if report.get("json_file") else "")
        ).rstrip()
    totals = report.get("totals") or {}
    cs = report.get("clearance_summary") or {}
    lines = [
        f"STEP ASSEMBLY AUDIT: {report.get('verdict')} ({report.get('source_file')})",
        f"  instances={totals.get('instance_count')}  unique_parts={totals.get('unique_parts')}  "
        f"volume_mm3={totals.get('total_volume_mm3')}",
        f"  true_interferences={cs.get('true_interferences')}  nominal_fits={cs.get('nominal_fits')}  "
        f"aabb_fp_eliminated={cs.get('aabb_false_positives_eliminated')}  "
        f"engine={cs.get('narrowphase_engine')}",
    ]
    for key in ("report_file", "bom_csv_file", "json_file"):
        if report.get(key):
            lines.append(f"  {key}={report[key]}")
    return "\n".join(lines)
