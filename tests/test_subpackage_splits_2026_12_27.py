# -*- coding: utf-8 -*-
"""Subpackage split regression tests (Direction B, 2026-12-27).

Verifies that:
1. ``part_design``, ``gsd``, ``measurement``, and ``sketcher`` are all
   multi-file subpackages (old single ``.py`` monoliths removed).
2. No ``.py`` file inside ``part_design/``, ``gsd/``, or ``measurement/``
   exceeds 3,500 lines.
3. All historical imports (34 measurement, 7 gsd, 7 part_design) remain
   importable from their package roots.
4. ``PartDesignTools``, ``GSDTools``, and ``MeasurementTools`` have zero
   shadowed duplicate methods across their mixin MROs.
5. Zero-baseline AST gates (``bare_tools`` and ``scan_bare_raises``) stay green.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from catia_mcp.tools import assembly, gsd, measurement, part_design, sketcher
from tests.test_argument_envelopes import scan_bare_raises
from tests.test_server_gate_offline_tools_2026_12_12 import bare_tools

TOOLS_DIR = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"


def test_all_four_large_tools_are_subpackages() -> None:
    for name in ("part_design", "gsd", "measurement", "sketcher", "assembly"):
        pkg_dir = TOOLS_DIR / name
        assert pkg_dir.is_dir(), f"{name}/ directory missing"
        assert (pkg_dir / "__init__.py").is_file(), f"{name}/__init__.py missing"
        assert not (TOOLS_DIR / f"{name}.py").exists(), f"old {name}.py still exists"
        py_files = list(pkg_dir.glob("*.py"))
        assert len(py_files) >= 3, f"{name}/ expected >=3 files, got {len(py_files)}"


def test_no_split_submodule_exceeds_3500_lines() -> None:
    for name in ("part_design", "gsd", "measurement", "assembly", "sketcher"):
        for py_file in sorted((TOOLS_DIR / name).glob("*.py")):
            line_count = len(py_file.read_text(encoding="utf-8").splitlines())
            assert line_count <= 3500, (
                f"{py_file.relative_to(TOOLS_DIR)} has {line_count} lines (> 3500)"
            )


def test_historical_package_root_exports_intact() -> None:
    meas_syms = [
        "EmptyMesh", "MESH_ASKED_FOR", "MESH_NO_VERTEX", "MESH_SOURCES",
        "MeasurementTools", "RESOLVABLE_LENGTH_RATIO", "_BATCH_SWEEP",
        "_COLD_RATIO_NOTE", "_NLS_NOTE", "_cost_first", "_cost_remainder",
        "_curvature_stats", "_doc_is_saved", "_fold_stats", "_from_mesh",
        "_group_same_warnings", "_hide_body_datums", "_hide_body_sketches",
        "_hide_construct_geometry", "_hide_other_bodies", "_nls_fields",
        "_pick", "_placement_scale_check", "_pose_note", "_principal_moments",
        "_region_bounds", "_route_name", "_seam_hint", "_shape_profile",
        "_sig", "_stl_extent", "_stl_scan", "_uniform_thickness",
        "reset_session_books",
    ]
    gsd_syms = [
        "GSDTools", "_SPLIT_FAILURE_ACTIONS", "_answered_boxes",
        "_deviation_verdict", "_engrave_outcome", "_missing_key_error",
        "_normalise_arguments",
    ]
    pd_syms = [
        "FeatureRejected", "PartDesignTools", "_ProbePoints",
        "_in_plane_distance", "_material_names", "_removed_centroid",
        "_sketch_point_world",
    ]
    sketcher_syms = [
        "DEFAULT_SAMPLING_TOLERANCE_MM", "MAX_SAMPLES_PER_SPAN", "_limited_by",
        "_pair", "_on_circle", "_point_gap", "CENTRE_MIRROR_TOL_MM",
        "_centre_mirrors", "_centre_mirror_hint", "_seam_report",
        "HALF_CIRCLE_TOL", "DIRECTION_WINS_TOL", "_sweep_choice",
        "ARC_CENTRE_DRIFT_LIMIT", "ARC_RADIUS_SPLIT_REL", "ARC_RADIUS_SPLIT_ABS",
        "CHORD_TOL", "_circle_at_radius", "_project_to_circle", "_fmt_coord",
        "_fmt_point", "_fmt_gap", "_fmt_gap_signed", "_mm", "_stroke_box",
        "_stroke_data", "_vector_text", "PLANE_MAP", "SketcherTools",
    ]
    for mod, syms in (
        (measurement, meas_syms),
        (gsd, gsd_syms),
        (part_design, pd_syms),
        (sketcher, sketcher_syms),
    ):
        missing = [s for s in syms if not hasattr(mod, s)]
        assert not missing, f"{mod.__name__} missing exports: {missing}"


def test_zero_duplicate_methods_across_mixin_mros() -> None:
    for cls in (
        measurement.MeasurementTools,
        gsd.GSDTools,
        part_design.PartDesignTools,
        assembly.AssemblyTools,
        sketcher.SketcherTools,
    ):
        seen: Counter[str] = Counter()
        for base in cls.__mro__:
            if base is object:
                continue
            for attr, val in base.__dict__.items():
                if callable(val) and not (attr.startswith("__") and attr.endswith("__")):
                    seen[attr] += 1
        dups = {k: v for k, v in seen.items() if v > 1}
        assert not dups, f"{cls.__name__} has shadowed methods in MRO: {dups}"


def test_zero_baseline_ast_gates_after_split() -> None:
    assert bare_tools(TOOLS_DIR) == set()
    assert scan_bare_raises() == []
