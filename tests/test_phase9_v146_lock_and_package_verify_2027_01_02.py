# -*- coding: utf-8 -*-
"""Offline tests for Phase 9 v1.4.6 lock, package verify, and 6-DOF dof-audit gates."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import crosscad_ir

from catia_mcp.crosscad.exporter import export_part_to_ir


class _FakeCol:
    def __init__(self, items: list[object]) -> None:
        self._items = items

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, idx: int) -> object:
        return self._items[idx - 1]


def test_crosscad_ir_v146_locked() -> None:
    ver = tuple(int(x) for x in crosscad_ir.__version__.split(".")[:3])
    assert ver >= (1, 4, 6), f"expected crosscad-ir >= 1.4.6, got {crosscad_ir.__version__}"


def test_export_part_package_passes_strict_verify_package(tmp_path: Path, monkeypatch) -> None:
    part = SimpleNamespace(
        Name="Part1",
        MainBody=SimpleNamespace(Name="PartBody", Shapes=_FakeCol([])),
        HybridBodies=_FakeCol([]),
    )
    doc = SimpleNamespace(Name="Part1.CATPart", Part=part)
    conn = SimpleNamespace(ensure_connected=lambda: None, app=object(), active_document=doc)

    # Inject a minimal valid graph via the internal builder so no live CATIA COM is touched.
    sample_graph = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.01}],
            },
            {"id": "ex1", "type": "extrude", "sketch": "sk1", "operation": "boss", "depth": 0.01},
        ],
    }
    monkeypatch.setattr(
        "catia_mcp.crosscad.exporter._export_part_doc_to_graph",
        lambda *_a, **_kw: {
            "graph": sample_graph,
            "nodes": sample_graph["nodes"],
            "schema_version": "crosscad-ir/1.2",
            "gaps": [],
            "warnings": [],
            "validation": crosscad_ir.validate(sample_graph),
            "export_verify": crosscad_ir.verify_export(sample_graph),
            "open_surface_baseline": None,
        },
    )

    pkg_dir = tmp_path / "part_pkg"
    res = export_part_to_ir(
        conn,
        {},
        {"format": "package", "output_path": str(pkg_dir), "include_baseline": False},
    )
    assert res["ok"] is True
    assert res["data"]["package_verify"]["ok"] is True

    manifest = json.loads((pkg_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "baseline_file" not in manifest
    assert "baseline_sha256" not in manifest
    assert len(manifest["ir_sha256"]) == 64

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "crosscad_ir.cli",
            "package",
            "verify",
            str(pkg_dir),
            "--strict-export",
            "--strict-intent",
            "--strict-fields",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"CLI package verify failed: {proc.stdout}\n{proc.stderr}"


def test_assembly_package_verify_and_dof_audit_strict(tmp_path: Path) -> None:
    (tmp_path / "parts").mkdir()
    (tmp_path / "assemblies").mkdir()
    part = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.01}],
            },
            {"id": "ex1", "type": "extrude", "sketch": "sk1", "operation": "boss", "depth": 0.01},
        ],
    }
    pb = (json.dumps(part) + "\n").encode("utf-8")
    (tmp_path / "parts" / "a.ir.json").write_bytes(pb)
    (tmp_path / "parts" / "b.ir.json").write_bytes(pb)
    psha = hashlib.sha256(pb).hexdigest()

    asm = {
        "schema_version": "crosscad-ir/1.2",
        "document_type": "assembly",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "a1",
                "type": "component",
                "source": {"path": "parts/a.ir.json"},
                "rotation_order": "row_major",
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
            },
            {
                "id": "b1",
                "type": "component",
                "source": {"path": "parts/b.ir.json"},
                "rotation_order": "row_major",
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0.01, 1],
            },
            {"id": "m1", "type": "mate", "mate_type": "lock", "sides": [{"component": "a1", "kind": "component"}]},
            {
                "id": "m2",
                "type": "mate",
                "mate_type": "concentric",
                "sides": [
                    {
                        "component": "a1",
                        "kind": "axis",
                        "anchor": {"near": [0, 0, 0.005], "dir": [0, 0, 1], "kind": "cylinder"},
                    },
                    {
                        "component": "b1",
                        "kind": "axis",
                        "anchor": {"near": [0, 0, 0.005], "dir": [0, 0, 1], "kind": "cylinder"},
                    },
                ],
            },
            {
                "id": "m3",
                "type": "mate",
                "mate_type": "coincident",
                "sides": [
                    {
                        "component": "a1",
                        "kind": "face",
                        "anchor": {"near": [0, 0, 0.01], "dir": [0, 0, 1], "kind": "plane"},
                    },
                    {
                        "component": "b1",
                        "kind": "face",
                        "anchor": {
                            "near": [0, 0, 0],
                            "dir": [0, 0, 1],
                            "kind": "plane",
                            "origin_anchor_verified": True,
                        },
                    },
                ],
                "alignment": "anti_aligned",
            },
        ],
    }
    ab = (json.dumps(asm) + "\n").encode("utf-8")
    (tmp_path / "assemblies" / "top.ir.json").write_bytes(ab)
    asha = hashlib.sha256(ab).hexdigest()
    manifest = {
        "package_schema": "crosscad-package/1",
        "package_version": "crosscad-package/1",
        "kind": "assembly",
        "schema_version": "crosscad-ir/1.2",
        "source_cad": "catia",
        "entry": "assemblies/top.ir.json",
        "entry_sha256": asha,
        "assemblies": [{"path": "assemblies/top.ir.json", "sha256": asha}],
        "parts": [
            {"path": "parts/a.ir.json", "sha256": psha},
            {"path": "parts/b.ir.json", "sha256": psha},
        ],
        "gaps": [],
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")

    p1 = subprocess.run(
        [
            sys.executable,
            "-m",
            "crosscad_ir.cli",
            "package",
            "verify",
            str(tmp_path),
            "--strict-export",
            "--strict-intent",
            "--strict-fields",
            "--check-dof",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1.returncode == 0, f"package verify failed: {p1.stdout}\n{p1.stderr}"

    p2 = subprocess.run(
        [sys.executable, "-m", "crosscad_ir.cli", "dof-audit", str(tmp_path), "--strict"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p2.returncode == 0, f"dof-audit failed: {p2.stdout}\n{p2.stderr}"
    dof_rep = crosscad_ir.audit_assembly_dof(tmp_path)
    assert dof_rep.ok is True
    assert dof_rep.system_dof == 1
    assert dof_rep.isolated_axial_spin_dof == 1
    assert dof_rep.coupled_mechanism_dof == 0
