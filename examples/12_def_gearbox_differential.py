# -*- coding: utf-8 -*-
"""Full 8-part, 7-instance Def Gearbox Differential (v1.3 spec) showcase.

Parses Appendix I JSON of ``Def Gearbox差速器_跨软件三维建模自然语言说明_v1.3.txt``
via :mod:`def_gearbox_replayer`, rebuilds all 8 unique parts (``Part1``, ``Part2``,
``Part3``, ``Part6``, ``Part7``, ``gear1``, ``gear2``, ``gear3``), places the 7
top-level instances (``I001``-``I007``) using exact row-major transforms (m -> mm),
runs two-stage BVH ``catia_assembly_audit`` BEFORE colorizing, optionally executes
``--stroke-check`` (13:13 bevel-gear meshing rotation sweep + v1.15.0 L4 MATE08
axial-clearance edit & 6-DOF probe), applies an industrial palette, and captures
a tree-free elevated isometric render.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "examples") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "examples"))

import def_gearbox_replayer as dg  # noqa: E402

PART_COLORS_RGB: dict[str, tuple[int, int, int]] = {
    "Part1": (71, 85, 105),    # Cast-iron housing
    "Part2": (59, 130, 246),   # Cobalt side gear / flange
    "Part3": (203, 213, 225),  # Machined planet carrier
    "Part6": (100, 116, 139),  # Planet gear shaft
    "Part7": (245, 158, 11),   # Amber spacer ring
    "gear1": (148, 163, 184),  # Steel bevel gear 1
    "gear2": (217, 166, 33),   # Brass bevel gear 2 (22-lobe bore)
    "gear3": (46, 134, 171),   # Steel-blue bevel gear 3 (hub + 15 slots)
}

PART_ORDER = ("Part7", "Part2", "Part6", "Part1", "Part3", "gear1", "gear2", "gear3")


def _row_major_13_to_rot_trans_mm(a13: list[float]) -> tuple[list[list[float]], list[float]]:
    rot = [
        [float(a13[0]), float(a13[1]), float(a13[2])],
        [float(a13[3]), float(a13[4]), float(a13[5])],
        [float(a13[6]), float(a13[7]), float(a13[8])],
    ]
    trans_mm = [float(a13[9]) * 1000.0, float(a13[10]) * 1000.0, float(a13[11]) * 1000.0]
    return rot, trans_mm


def _mat_det(m: list[list[float]]) -> float:
    return (
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    )


def _rot_x(deg: float) -> list[list[float]]:
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    return [[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]]


def _matmul3(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _mat_vec(m: list[list[float]], v: list[float]) -> list[float]:
    return [m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2] for i in range(3)]


def _close_all_safe(app: Any, docs_before: int, root_doc: Any = None) -> None:
    if root_doc is not None:
        try:
            root_doc.Close()
        except Exception:  # noqa: BLE001
            pass
    for pass_ext in (".catproduct", ".catpart"):
        for _ in range(128):
            try:
                cnt = int(app.Documents.Count)
            except Exception:  # noqa: BLE001
                return
            if cnt <= docs_before:
                break
            closed = False
            for idx in range(cnt, 0, -1):
                try:
                    d = app.Documents.Item(idx)
                    if str(getattr(d, "Name", "") or "").lower().endswith(pass_ext):
                        d.Close()
                        closed = True
                        break
                except Exception:  # noqa: BLE001
                    continue
            if not closed:
                break


def _colorize_dg(srv: Any, product: Any) -> None:
    from catia_mcp.colours import APPLY

    doc = srv.connection.active_document
    sel = doc.Selection
    children = product.Products
    for idx in range(1, int(children.Count) + 1):
        ch = children.Item(idx)
        name = str(getattr(ch, "Name", "") or "")
        rgb = None
        for key, slug in dg.PART_SLUGS.items():
            if slug in name:
                rgb = PART_COLORS_RGB[key]
                break
        if rgb is None:
            continue
        try:
            sel.Clear()
            sel.Add(ch)
            sel.VisProperties.SetRealColor(rgb[0], rgb[1], rgb[2], APPLY)
        except Exception:  # noqa: BLE001
            pass
    try:
        sel.Clear()
    except Exception:  # noqa: BLE001
        pass


def _call_router(router: dict[str, Any], name: str, args: dict[str, Any]) -> dict[str, Any]:
    res = router[name].execute(name, args)
    return json.loads(res) if isinstance(res, str) else res


def _run_l4_mate08_check(srv: Any, part1_path: Path, part7_path: Path, work_dir: Path) -> dict[str, Any]:
    """Run v1.15.0 L4 edit & 6-DOF probe simulating MATE08 axial clearance (1.0 -> 2.0 -> 0.5 mm)."""
    router = srv._tool_router
    app = srv.connection.app
    docs_before = int(app.Documents.Count)
    l4_path = work_dir / "DG_L4_MATE08_Stroke.CATProduct"
    asm_doc = None
    try:
        _call_router(router, "catia_new_product", {})
        asm_doc = srv.connection.active_document
        asm_doc.Product.PartNumber = "DG_L4_MATE08_Stroke"
        r1 = _call_router(router, "catia_add_component", {"file_path": str(part1_path), "count": 1})
        r2 = _call_router(router, "catia_add_component", {"file_path": str(part7_path), "count": 1})
        p1_inst = r1["data"]["component"]
        p7_inst = r2["data"]["component"]

        _call_router(router, "catia_set_component_transform", {
            "component_name": p7_inst,
            "rotation_rows": [[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]],
            "translation": [46.5, 0.0, 0.0],
        })
        _call_router(router, "catia_add_assembly_constraint", {
            "type": "fix",
            "element1": {"component": p1_inst, "kind": "component"},
            "name": "Fix_Part1",
        })
        for pl1, pl2 in (("xy", "yz"), ("zx", "xy")):
            _call_router(router, "catia_add_assembly_constraint", {
                "type": "coincidence",
                "element1": {"component": p1_inst, "kind": "datum", "plane": pl1},
                "element2": {"component": p7_inst, "kind": "datum", "plane": pl2},
                "name": f"Coinc_{pl1}_{pl2}",
            })
        off_res = _call_router(router, "catia_add_assembly_constraint", {
            "type": "offset",
            "element1": {"component": p1_inst, "kind": "datum", "plane": "yz"},
            "element2": {"component": p7_inst, "kind": "datum", "plane": "zx"},
            "value": 1.0,
            "orientation": "aligned",
            "name": "MATE08_Clearance",
        })
        if not off_res.get("ok"):
            return {"ok": False, "error": f"MATE08 offset constraint failed: {off_res}"}

        _call_router(router, "catia_save_document", {"file_path": str(l4_path), "overwrite": True})
        _close_all_safe(app, docs_before, asm_doc)
        asm_doc = None
        srv.connection.documents.Open(str(l4_path))

        insp = _call_router(router, "catia_inspect_editable_parameters", {"editable_only": True})
        offs = [c for c in insp["data"]["constraints"] if c.get("type_code") == 1]
        if not offs:
            return {"ok": False, "error": f"No offset constraint discovered: {insp['data']}"}
        cst_name = offs[0]["name"]
        init_val = float(offs[0]["value"])
        e1 = _call_router(router, "catia_l4_edit_parameter", {
            "target_kind": "assembly_constraint",
            "name": cst_name,
            "value": 2.0,
            "expected_before": init_val,
            "before_tol": 0.05,
            "verify_reload": True,
        })
        e2 = _call_router(router, "catia_l4_edit_parameter", {
            "target_kind": "assembly_constraint",
            "name": cst_name,
            "value": 0.5,
            "expected_before": 2.0,
            "before_tol": 0.05,
            "verify_reload": True,
        })
        dof = _call_router(router, "catia_probe_assembly_dofs", {
            "component_name": p7_inst,
            "suppress_constraint": cst_name,
        })
        return {
            "ok": bool(e1["ok"] and e2["ok"] and dof["ok"]),
            "constraint": cst_name,
            "initial_mm": init_val,
            "step_2_mm": e1["data"].get("readback_after"),
            "step_0p5_mm": e2["data"].get("readback_after"),
            "free_dofs_when_suppressed": dof["data"].get("free_dofs"),
            "dof_reset_err_mm": dof["data"].get("reset_max_err_mm"),
        }
    finally:
        _close_all_safe(app, docs_before, asm_doc)


def _write_markdown_report(path: Path, summary: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 《Def Gearbox 差速器 v1.3》CATIA V5-6R2020 (B30 SP0) 重建与行程审计报告",
        "",
        f"- 生成日期：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 唯一零件数：**8** · 装配实例数：**7**（`I001`–`I007`，严格附录 I 行主序变换）",
        f"- 装配总体积：**`{summary['assembly_volume_mm3']:.2f} mm³`**（权威基准 **`{summary['ref_assembly_volume_mm3']:.2f} mm³`**，ΔV = **`{summary['assembly_dv_pct']:+.2f}%`**）",
        f"- BVH 窄相：真干涉 **`{summary['true_interferences']}`** · 名义配合 **`{summary['nominal_fits']}`** · 消除假阳性 **`{summary['aabb_fp_eliminated']}`**",
        f"- 结束状态：`CATIA_OPEN_DOCS == {summary['docs_after']}`",
        "",
        "## 一、逐件构建对账（对比附录 A `Out2_Solid` 权威指纹）",
        "",
        "| 零件 | 零件号 | 实测 V (mm³) | 基准 V (mm³) | ΔV | ΔA | 备注 / 降级 |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for p in summary["parts"]:
        note = "; ".join(p.get("warnings") or []) or "OK"
        lines.append(
            f"| `{p['key']}` | `{p['part_number']}` | {p['volume_mm3']:.2f} | {p['ref_volume_mm3']:.2f} "
            f"| {p['dv_pct']:+.2f}% | {p['da_pct']:+.2f}% | {note} |"
        )
    if summary.get("bevel_mesh_stations"):
        lines.extend([
            "",
            "## 二、13:13 锥齿轮啮合旋转行程复核（`MATE18`）",
            "",
            "| `gear3` 旋转角 (°) | `gear2` 反向角 (°) | 真干涉 | 名义配合 | 判定 |",
            "| ---: | ---: | ---: | ---: | --- |",
        ])
        for st in summary["bevel_mesh_stations"]:
            lines.append(
                f"| {st['gear3_deg']:+.1f} | {st['gear2_deg']:+.1f} | {st['true_interferences']} "
                f"| {st['nominal_fits']} | `{st['verdict']}` |"
            )
    if summary.get("l4_mate08_stroke"):
        g = summary["l4_mate08_stroke"]
        lines.extend([
            "",
            "## 三、`MATE08` 轴向间隙 `v1.15.0` L4 改参及 6-DOF 闭环",
            "",
            f"- 约束名：`{g.get('constraint')}` · 初始值：`{g.get('initial_mm')}` mm",
            f"- 重载改参：`{g.get('initial_mm')}` → **`{g.get('step_2_mm')}`** → **`{g.get('step_0p5_mm')}`** mm",
            f"- 抑制自由度：`{g.get('free_dofs_when_suppressed')}` · 复位误差：**`{g.get('dof_reset_err_mm')} mm`**",
        ])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_showcase(
    *,
    spec_path: Path | None = None,
    report_path: Path | None = None,
    bom_csv_path: Path | None = None,
    json_path: Path | None = None,
    save_dir: Path | None = None,
    reuse_parts: bool = False,
    colorize: bool = True,
    screenshot_path: Path | None = None,
    stroke_check: bool = False,
    keep_open: bool = False,
) -> int:
    if str(REPO_ROOT / "benchmarks") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "benchmarks"))
    import run_benchmark as rb
    from catia_mcp.server import CATIAMCPServer

    t0 = time.perf_counter()
    data = dg.load_def_gearbox_data(spec_path)
    own_tmp = save_dir is None
    work_dir = Path(save_dir).resolve() if save_dir else Path(tempfile.mkdtemp(prefix="catia_defgearbox_"))
    work_dir.mkdir(parents=True, exist_ok=True)

    srv = CATIAMCPServer(profile="full")
    srv.connection.ensure_connected()
    docs_before = rb._doc_count(srv)
    runner = rb.CountingRunner(srv)
    asm_doc = None
    part_paths: dict[str, Path] = {}
    part_results: list[dict[str, Any]] = []
    try:
        for key in PART_ORDER:
            pp = work_dir / f"{dg.PART_SLUGS[key]}.CATPart"
            part_paths[key] = pp
            if reuse_parts and pp.is_file():
                srv.connection.documents.Open(str(pp))
                m = runner.call("catia_get_inertia", {})["data"]
                runner.call("catia_close_document", {"save": False})
                fp = data["parts"][key]["fingerprint"]
                vol = float(m.get("volume_mm3", 0.0))
                area = float(m.get("area_mm2", 0.0))
                rv, ra = float(fp["volume_m3"]) * 1e9, float(fp["area_m2"]) * 1e6
                part_results.append({
                    "key": key,
                    "part_number": dg.PART_SLUGS[key],
                    "volume_mm3": vol,
                    "ref_volume_mm3": rv,
                    "dv_pct": (vol - rv) / rv * 100.0,
                    "area_mm2": area,
                    "ref_area_mm2": ra,
                    "da_pct": (area - ra) / ra * 100.0,
                    "warnings": ["reused"],
                })
            else:
                part_results.append(dg.build_dg_part(runner, key, data, pp))

        # Assemble 7 instances from Appendix I
        runner.call("catia_new_product", {})
        asm_doc = srv.connection.active_document
        asm_doc.Product.PartNumber = "DG_Assem2_7inst"

        inst_map: dict[str, tuple[str, list[list[float]], list[float]]] = {}
        for inst in data["instances"]:
            part_file = inst["part"]
            key = next(k for k in PART_ORDER if part_file.startswith(k))
            rot, trans_mm = _row_major_13_to_rot_trans_mm(inst["A"])
            res = runner.call("catia_add_component", {"file_path": str(part_paths[key]), "count": 1})["data"]
            nm = str(res["component"])
            runner.call("catia_set_component_transform", {
                "component_name": nm,
                "rotation_rows": rot,
                "translation": trans_mm,
            })
            inst_map[inst["id"]] = (nm, rot, trans_mm)

        asm_path = work_dir / "DG_Assem2_7inst.CATProduct"
        runner.call("catia_save_document", {"file_path": str(asm_path), "overwrite": True})

        audit_res = runner.call("catia_assembly_audit", {
            "interference_tol_mm": 0.05,
            "verify_overlaps": True,
        })["data"]
        cs = audit_res.get("clearance_summary") or {}
        inert = runner.call("catia_get_inertia", {})["data"]
        ref_asm_vol = 280074.025
        asm_vol = float(inert.get("volume_mm3", 0.0))
        asm_dv = (asm_vol - ref_asm_vol) / ref_asm_vol * 100.0

        stats = {
            "verdict": audit_res.get("verdict"),
            "true_interferences": int(cs.get("true_interferences", 0)),
            "nominal_fits": int(cs.get("nominal_fits", 0)),
            "aabb_fp_eliminated": int(cs.get("aabb_false_positives_eliminated", 0)),
        }
        print(f"[AUDIT] V={asm_vol:.2f} mm3 (ΔV={asm_dv:+.2f}%) | {stats}")

        bevel_stations: list[dict[str, Any]] = []
        l4_mate08: dict[str, Any] | None = None
        if stroke_check:
            for deg in (0.0, 10.0, 20.0):
                for iid, ang in (("I002", deg), ("I004", -deg)):
                    nm, base_r, base_t = inst_map[iid]
                    rx = _rot_x(ang)
                    new_r = _matmul3(rx, base_r)
                    new_t = _mat_vec(rx, base_t)
                    runner.call("catia_set_component_transform", {
                        "component_name": nm,
                        "rotation_rows": new_r,
                        "translation": new_t,
                    })
                st_a = runner.call("catia_assembly_audit", {
                    "interference_tol_mm": 0.05,
                    "verify_overlaps": True,
                })["data"]
                st_cs = st_a.get("clearance_summary") or {}
                rec = {
                    "gear3_deg": deg,
                    "gear2_deg": -deg,
                    "true_interferences": int(st_cs.get("true_interferences", 0)),
                    "nominal_fits": int(st_cs.get("nominal_fits", 0)),
                    "verdict": st_a.get("verdict"),
                }
                bevel_stations.append(rec)
                print(f"[STROKE] {rec}")
            for iid in ("I002", "I004"):
                nm, base_r, base_t = inst_map[iid]
                runner.call("catia_set_component_transform", {
                    "component_name": nm,
                    "rotation_rows": base_r,
                    "translation": base_t,
                })

        if colorize:
            _colorize_dg(srv, asm_doc.Product)

        if screenshot_path is not None:
            screenshot_path.parent.mkdir(parents=True, exist_ok=True)
            win = srv.connection.app.ActiveWindow
            try:
                win.Layout = 1
                win.Activate()
            except Exception:  # noqa: BLE001
                pass
            viewer = win.ActiveViewer
            viewer.RenderingMode = 1
            vp = viewer.Viewpoint3D
            vp.PutSightDirection([1.0, -1.0, -0.7])
            vp.PutUpDirection([0.0, 0.0, 1.0])
            viewer.Reframe()
            viewer.Update()
            viewer.CaptureToFile(4, str(screenshot_path.resolve()))
            print(f"[SHOT] saved {screenshot_path}")

        if not keep_open:
            _close_all_safe(srv.connection.app, docs_before, asm_doc)
            asm_doc = None

        if stroke_check:
            l4_mate08 = _run_l4_mate08_check(srv, part_paths["Part1"], part_paths["Part7"], work_dir)
            print(f"[L4_MATE08] {l4_mate08}")

        docs_after = rb._doc_count(srv)
        summary = {
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "parts": part_results,
            "instance_count": len(data["instances"]),
            "assembly_volume_mm3": asm_vol,
            "ref_assembly_volume_mm3": ref_asm_vol,
            "assembly_dv_pct": asm_dv,
            "audit_verdict": stats["verdict"],
            "true_interferences": stats["true_interferences"],
            "nominal_fits": stats["nominal_fits"],
            "aabb_fp_eliminated": stats["aabb_fp_eliminated"],
            "bevel_mesh_stations": bevel_stations,
            "l4_mate08_stroke": l4_mate08,
            "docs_before": docs_before,
            "docs_after": docs_after,
        }
        if report_path is not None:
            _write_markdown_report(report_path, summary)
        if json_path is not None:
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        if bom_csv_path is not None:
            bom_csv_path.parent.mkdir(parents=True, exist_ok=True)
            with bom_csv_path.open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["key", "part_number", "volume_mm3", "ref_volume_mm3", "dv_pct"])
                for p in part_results:
                    w.writerow([p["key"], p["part_number"], f"{p['volume_mm3']:.2f}", f"{p['ref_volume_mm3']:.2f}", f"{p['dv_pct']:+.2f}%"])
        print(f"CATIA_OPEN_DOCS={docs_after} ELAPSED={summary['elapsed_s']}s")
        return 0 if docs_after == docs_before else 1
    finally:
        if not keep_open:
            _close_all_safe(srv.connection.app, docs_before, asm_doc)
        if own_tmp:
            shutil.rmtree(work_dir, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Def Gearbox Differential v1.3 (8 parts / 7 inst) CATIA showcase")
    ap.add_argument("--info", action="store_true")
    ap.add_argument("--spec", type=Path, default=None)
    ap.add_argument("--save-dir", type=Path, default=None)
    ap.add_argument("--reuse-parts", action="store_true")
    ap.add_argument("--colorize", action="store_true")
    ap.add_argument("--stroke-check", action="store_true")
    ap.add_argument("--screenshot", type=Path, default=None)
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--bom-csv", type=Path, default=None)
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--keep-open", action="store_true")
    args = ap.parse_args()

    if args.info:
        data = dg.load_def_gearbox_data(args.spec)
        dets = [_mat_det(_row_major_13_to_rot_trans_mm(x["A"])[0]) for x in data["instances"]]
        n1 = data["resources"]["artifacts"]["Part1"]["ir_graph"]["nodes"][0]
        sp = next(e for e in n1["profile"] if e["kind"] == "spline")
        pts = dg.eval_bspline_2d(sp["control_points"], int(sp["order"]), sp["knots"], num_samples=33)
        print(json.dumps({
            "unique_parts": len(data["parts"]),
            "instances": len(data["instances"]),
            "mates": len(data["mates"]),
            "min_det": min(dets),
            "max_det": max(dets),
            "part1_spline_samples": len(pts),
            "part1_spline_start_m": pts[0],
            "part1_spline_end_m": pts[-1],
        }, ensure_ascii=False, indent=2))
        return 0

    return run_showcase(
        spec_path=args.spec,
        report_path=args.report,
        bom_csv_path=args.bom_csv,
        json_path=args.json,
        save_dir=args.save_dir,
        reuse_parts=args.reuse_parts,
        colorize=args.colorize,
        screenshot_path=args.screenshot,
        stroke_check=args.stroke_check,
        keep_open=args.keep_open,
    )


if __name__ == "__main__":
    raise SystemExit(main())
