# -*- coding: utf-8 -*-
"""Offline tests for Tier-1 surface hygiene guards and open-sheet verification helpers."""

from __future__ import annotations

import pytest

from catia_mcp.crosscad import exporter
from catia_mcp.crosscad.baseline import compare_baselines
from catia_mcp.crosscad.lowering.surface import lower_loft, lower_surface_offset, lower_thicken
from catia_mcp.crosscad.open_sheet import (
    build_open_sheet_baseline,
    build_open_sheet_metrics,
    count_solid_features,
    measure_hybrid_shape_tight_bbox_mm,
)
from catia_mcp.crosscad.profile_gate import check_catia_profile
from catia_mcp.results import ArgumentRejected


def _offset_graph(schema_version: str, offset_node: dict) -> dict:
    return {
        "schema_version": schema_version,
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_1",
                "type": "sketch",
                "ref": {"datum": "front"},
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.04, "height": 0.04}],
            },
            {"id": "sf_1", "type": "surface_planar", "sketch": "sk_1"},
            offset_node,
        ],
    }


def test_exporter_surface_offset_emits_canonical_reversed_only() -> None:
    n_pos = exporter._build_open_surface_offset_node(
        "off_p", "sf_1", 5.0, [0.0, 0.0, 0.0], [0.0, 0.0, 5.0], [0.0, 0.0, 1.0]
    )
    n_neg = exporter._build_open_surface_offset_node(
        "off_n", "sf_1", 5.0, [0.0, 0.0, 0.0], [0.0, 0.0, -5.0], [0.0, 0.0, 1.0]
    )
    assert n_pos["reversed"] is False and "reverse" not in n_pos
    assert n_neg["reversed"] is True and "reverse" not in n_neg


def test_lower_surface_offset_direction_and_hygiene_rules() -> None:
    ctx_bounded = {"bounded_surface_normals": {"sf_1": [0.0, 0.0, 1.0]}, "schema_version": "crosscad-ir/1.3"}
    st_pos = lower_surface_offset(
        {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "reversed": False, "closed": False},
        ctx_bounded,
    )
    assert st_pos[0]["args"]["reverse"] is True  # compensated for CATIA HybridShapeExtrude -normal
    assert st_pos[0]["args"]["offset"] == pytest.approx(5.0)

    st_neg = lower_surface_offset(
        {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "reversed": True, "closed": False},
        ctx_bounded,
    )
    assert st_neg[0]["args"]["reverse"] is False

    # Negative distance flips effective reverse once
    st_negdist = lower_surface_offset(
        {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": -0.005, "reversed": False, "closed": False},
        {"schema_version": "crosscad-ir/1.3"},
    )
    assert st_negdist[0]["args"]["offset"] == pytest.approx(5.0)
    assert st_negdist[0]["args"]["reverse"] is True

    # Legacy reverse rejected in 1.3/1.4
    with pytest.raises(ArgumentRejected) as exc_13:
        lower_surface_offset(
            {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "reverse": True, "closed": False},
            {"schema_version": "crosscad-ir/1.3"},
        )
    assert exc_13.value.code == "CROSSCAD_PROFILE_INVALID"

    # Conflicting reversed + reverse rejected even in 1.2
    with pytest.raises(ArgumentRejected) as exc_conf:
        lower_surface_offset(
            {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "reversed": True, "reverse": False},
            {"schema_version": "crosscad-ir/1.2"},
        )
    assert exc_conf.value.code == "CROSSCAD_PROFILE_INVALID"

    # Legacy reverse allowed with warning in 1.2
    ctx_12 = {"schema_version": "crosscad-ir/1.2", "warnings": []}
    st_12 = lower_surface_offset(
        {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "reverse": True},
        ctx_12,
    )
    assert st_12[0]["args"]["reverse"] is True
    assert any(w["code"] == "CROSSCAD_PROFILE_INVALID" for w in ctx_12["warnings"])


def test_profile_gate_surface_offset_legacy_and_conflict() -> None:
    g_13 = _offset_graph(
        "crosscad-ir/1.3",
        {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "reverse": True, "closed": False},
    )
    rep_13 = check_catia_profile(g_13, profile="1.3")
    assert not rep_13["accepted"]
    assert any(e["code"] == "CROSSCAD_PROFILE_INVALID" and e["path"].endswith(".reverse") for e in rep_13["errors"])

    g_ok = _offset_graph(
        "crosscad-ir/1.3",
        {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "reversed": True, "closed": False},
    )
    rep_ok = check_catia_profile(g_ok, profile="1.3")
    assert rep_ok["ok"] is True
    assert rep_ok["errors"] == []


def test_thicken_side_omitted_warning_and_explicit_clean() -> None:
    ctx_warn: dict = {"warnings": []}
    st = lower_thicken({"id": "th1", "type": "thicken", "surface": "sf_1", "thickness": 0.002}, ctx_warn)
    assert st[0]["args"]["thickness1"] == pytest.approx(2.0)
    assert st[0]["args"]["thickness2"] == pytest.approx(0.0)
    assert any(w["code"] == "THICKEN_SIDE_OMITTED" and w["node_id"] == "th1" for w in ctx_warn["warnings"])

    ctx_clean: dict = {"warnings": []}
    lower_thicken({"id": "th2", "type": "thicken", "surface": "sf_1", "thickness": 0.002, "side": "both"}, ctx_clean)
    assert ctx_clean["warnings"] == []

    g_omit = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "th1", "type": "thicken", "surface": "sf_1", "thickness": 0.002},
        ],
    }
    rep = check_catia_profile(g_omit, profile="1.3")
    assert any(w["code"] == "THICKEN_SIDE_OMITTED" for w in rep["warnings"])


@pytest.mark.parametrize("key,val", [
    ("continuity", "G1"),
    ("start_continuity", "tangent"),
    ("end_continuity", "G2"),
    ("boundary_continuity", "curvature"),
    ("tangency", True),
    ("start_tangency", {"mode": "tangent"}),
    ("end_tangency", ["G1"]),
])
def test_continuity_fail_closed_in_lower_loft_and_profile_gate(key: str, val) -> None:
    with pytest.raises(ArgumentRejected) as exc:
        lower_loft({"id": "lf1", "type": "loft", "profiles": ["sk1", "sk2"], key: val}, {})
    assert exc.value.code == "GAP_EXT_PRECONDITION_FAILED"

    for ntype in ("loft", "surface_loft", "surface_fill"):
        g = {
            "schema_version": "crosscad-ir/1.3",
            "units": "meters",
            "source_cad": "catia",
            "nodes": [{"id": "n1", "type": ntype, "profiles": ["sk1", "sk2"], key: val}],
        }
        rep = check_catia_profile(g, profile="1.3")
        assert any(gp["code"] == "GAP_EXT_PRECONDITION_FAILED" for gp in rep["gaps"])


@pytest.mark.parametrize("trivial", [None, False, "", "none", "free", "G0", "position"])
def test_trivial_continuity_allowed_in_lower_loft(trivial) -> None:
    st = lower_loft({"id": "lf_ok", "type": "loft", "profiles": ["sk1", "sk2"], "continuity": trivial}, {})
    assert len(st) == 1
    assert st[0]["tool"] == "catia_solid_loft"


def test_compare_baselines_open_sheet_verdicts() -> None:
    expected = {
        "source_cad": "catia",
        "units": "meters",
        "output_kind": "open_sheet",
        "volume_m3": 0.0,
        "surface_area_m2": 0.0016,
        "center_of_mass_m": [0.0, 0.0, 0.005],
        "tight_bbox_m": {"min": [-0.02, -0.02, 0.005], "max": [0.02, 0.02, 0.005]},
        "normal_dir": [0.0, 0.0, 1.0],
    }
    actual_ok = build_open_sheet_baseline(
        0.0016,
        [0.0, 0.0, 5.0],
        tight_bbox_mm={"min": {"x": -20.0, "y": -20.0, "z": 5.0}, "max": {"x": 20.0, "y": 20.0, "z": 5.0}},
        solid_count=0,
        normal_dir=[0.0, 0.0, 1.0],
    )
    cmp_ok = compare_baselines(expected, actual_ok, output_kind="open_sheet")
    assert cmp_ok["verdict"] == "PASS_CORE_STRICT"
    assert cmp_ok["output_kind"] == "open_sheet"
    assert cmp_ok["metrics"]["bbox_abs_m"] == pytest.approx(0.0)
    osm = build_open_sheet_metrics(actual_ok, expected)
    assert osm["solid_count"] == 0
    assert osm["normal_reversed"] is False
    assert osm["max_normal_deg"] == pytest.approx(0.0)

    # Fake solid rejected
    actual_solid = dict(actual_ok, solid_count=1)
    assert compare_baselines(expected, actual_solid, output_kind="open_sheet")["verdict"] == "FAIL"

    # Missing tight_bbox_m yields UNKNOWN
    actual_nobb = dict(actual_ok)
    actual_nobb.pop("tight_bbox_m")
    assert compare_baselines(expected, actual_nobb, output_kind="open_sheet")["verdict"] == "UNKNOWN"

    # Reversed normal fails
    actual_rev = dict(actual_ok, normal_dir=[0.0, 0.0, -1.0])
    assert compare_baselines(expected, actual_rev, output_kind="open_sheet")["verdict"] == "FAIL"

    # Shifted offset fails
    actual_shift = build_open_sheet_baseline(
        0.0016,
        [0.0, 0.0, -5.0],
        tight_bbox_mm={"min": {"x": -20.0, "y": -20.0, "z": -5.0}, "max": {"x": 20.0, "y": 20.0, "z": -5.0}},
        solid_count=0,
        normal_dir=[0.0, 0.0, 1.0],
    )
    assert compare_baselines(expected, actual_shift, output_kind="open_sheet")["verdict"] == "FAIL"


class _FakePlane:
    def __init__(self, axis: str) -> None:
        self.axis = axis
        self.Offset = type("Off", (), {"Value": 0.0})()


class _FakeHSF:
    def AddNewPlaneOffset(self, base_ref: str, offset: float, rev: bool):
        return _FakePlane(base_ref)


class _FakeOrigin:
    PlaneYZ = "x"
    PlaneZX = "y"
    PlaneXY = "z"


class _FakePart:
    def __init__(self) -> None:
        self.HybridShapeFactory = _FakeHSF()
        self.OriginElements = _FakeOrigin()
        self.Bodies = type(
            "Bodies",
            (),
            {"Count": 1, "Item": lambda _self, _i: type("B", (), {"Shapes": type("S", (), {"Count": 0})()})()},
        )()

    def CreateReferenceFromObject(self, obj):
        return obj

    def UpdateObject(self, _obj) -> None:
        pass


class _FakeMeasurable:
    def __init__(self, plane: _FakePlane, box: tuple[float, float, float, float, float, float], jitter: float = 0.0, nonlinear: bool = False) -> None:
        self.plane = plane
        self.box = box
        self.jitter = jitter
        self.nonlinear = nonlinear

    def GetMinimumDistance(self, _ref) -> float:
        if self.nonlinear:
            return 10.0
        mn_x, mx_x, mn_y, mx_y, mn_z, mx_z = self.box
        bounds = {"x": (mn_x, mx_x), "y": (mn_y, mx_y), "z": (mn_z, mx_z)}
        mn, mx = bounds[self.plane.axis]
        w = float(self.plane.Offset.Value)
        if w > mx:
            return (w - mx) + self.jitter
        if w < mn:
            return (mn - w) + self.jitter
        return 0.0


class _FakeSPA:
    def __init__(self, box, jitter: float = 0.0, nonlinear: bool = False) -> None:
        self.box = box
        self.jitter = jitter
        self.nonlinear = nonlinear

    def GetMeasurable(self, plane):
        return _FakeMeasurable(plane, self.box, jitter=self.jitter, nonlinear=self.nonlinear)


def test_measure_hybrid_shape_tight_bbox_flat_sheet_and_nonlinear() -> None:
    part = _FakePart()
    assert count_solid_features(part) == 0

    spa_flat = _FakeSPA((-20.0, 20.0, -20.0, 20.0, 5.0, 5.0), jitter=1e-6)
    bb = measure_hybrid_shape_tight_bbox_mm(part, spa_flat, object(), cog_mm=[0.0, 0.0, 5.0])
    assert bb is not None
    assert bb["min"]["x"] == pytest.approx(-20.0, abs=1e-5)
    assert bb["max"]["x"] == pytest.approx(20.0, abs=1e-5)
    assert bb["min"]["z"] == pytest.approx(5.0, abs=1e-5)
    assert bb["max"]["z"] == pytest.approx(5.0, abs=1e-5)
    assert bb["max"]["z"] >= bb["min"]["z"]

    spa_bad = _FakeSPA((-20.0, 20.0, -20.0, 20.0, 5.0, 5.0), nonlinear=True)
    assert measure_hybrid_shape_tight_bbox_mm(part, spa_bad, object(), cog_mm=[0.0, 0.0, 5.0]) is None
