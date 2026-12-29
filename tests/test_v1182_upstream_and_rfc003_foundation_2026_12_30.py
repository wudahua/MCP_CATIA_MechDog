# -*- coding: utf-8 -*-
"""Offline unit tests for v1.18.2 upstream cherry-picks (#17, #26, --read-only)
and RFC-003 Stage 3 B30 foundation helpers (P0-A2, P0-A5-2, _schemas/part_design split).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.results import ArgumentOutOfRange, ArgumentRejected, CodedError
from catia_mcp.server import CATIAMCPServer, parse_args
from catia_mcp.tools._schemas.part_design import get_tool_definitions as pd_defs
from catia_mcp.tools.gsd.wireframe import (
    build_associative_plane_on_curve,
    build_plane3pts,
    build_point_on_curve_percent,
    build_point_on_plane_ref,
)
from catia_mcp.tools.part_design.holes_and_patterns import (
    PartDesignHolesPatternsMixin,
    create_cosmetic_thread_feature,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_part_design_schema_split_integrity_and_max_lines() -> None:
    defs = pd_defs()
    assert len(defs) == 34
    hole = next(d for d in defs if d["name"] == "catia_hole")
    props = hole["inputSchema"]["properties"]
    for key in ("reverse", "thread_diameter", "thread_pitch", "thread_depth", "thread_side"):
        assert key in props, f"missing {key} on catia_hole"
    # Ensure pad/pocket were not polluted
    for other in ("catia_pad", "catia_pocket"):
        d = next(x for x in defs if x["name"] == other)
        assert "thread_diameter" not in d["inputSchema"]["properties"]
        assert "reverse" not in d["inputSchema"]["properties"]
    max_lines = max(
        len(p.read_text(encoding="utf-8").splitlines())
        for p in (REPO_ROOT / "catia_mcp").rglob("*.py")
    )
    assert max_lines < 2950, f"max file too large: {max_lines} lines"


class _FakeColl:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, idx: int) -> Any:
        return self._items[idx - 1]


class _FakeBody:
    def __init__(self, name: str, shapes: list[Any] | None = None, sketches: list[Any] | None = None) -> None:
        self.Name = name
        self.Shapes = _FakeColl(shapes or [])
        self.Sketches = _FakeColl(sketches or [])


def test_get_active_part_body_upstream_17_resolution() -> None:
    conn = CATIAConnection()
    feat_in_b2 = SimpleNamespace(Name="Pad.9")
    feat_with_parent = SimpleNamespace(Name="Pocket.3")
    b1 = _FakeBody("PartBody")
    b2 = _FakeBody("Body.2", shapes=[feat_in_b2, feat_with_parent])
    feat_with_parent.Parent = b2
    geoset = SimpleNamespace(Name="Geometrical Set.1")  # no Shapes attr

    part = SimpleNamespace(MainBody=b1, Bodies=_FakeColl([b1, b2]), InWorkObject=b2)
    conn.get_active_part = lambda: part  # type: ignore[method-assign]
    conn.active_body = None

    # 1. Direct Body InWorkObject
    assert conn.get_active_part_body() is b2
    # 2. Feature with .Parent pointing to Body.2
    part.InWorkObject = feat_with_parent
    assert conn.get_active_part_body() is b2
    # 3. Feature without .Parent resolved via Bodies Shapes name scan
    part.InWorkObject = feat_in_b2
    assert conn.get_active_part_body() is b2
    # 4. Geometrical Set falls back to MainBody
    part.InWorkObject = geoset
    assert conn.get_active_part_body() is b1
    # 5. None InWorkObject falls back to MainBody
    part.InWorkObject = None
    assert conn.get_active_part_body() is b1
    # 6. Explicit remembered active_body owned by part takes priority
    conn.active_body = b1
    conn.body_in_part = lambda p, b: b is b1  # type: ignore[method-assign]
    part.InWorkObject = b2
    assert conn.get_active_part_body() is b1


def test_read_only_mode_filters_and_rejects_writers(monkeypatch: pytest.MonkeyPatch) -> None:
    srv = CATIAMCPServer(read_only=True)
    names = set(srv._tool_router)
    for required in (
        "catia_connect",
        "catia_open_document",
        "catia_get_inertia",
        "catia_list_features",
        "catia_measure_distance",
        "catia_inspect_editable_parameters",
        "catia_probe_assembly_dofs",
    ):
        assert required in names, f"read-only mode missing {required}"
    for forbidden in (
        "catia_pad",
        "catia_hole",
        "catia_save_document",
        "catia_close_document",
        "catia_export_step",
        "catia_screenshot",
    ):
        assert forbidden not in names, f"read-only mode must hide {forbidden}"

    res = srv._execute_tool("catia_pad", {"length": 10})
    assert res.isError is True
    payload = json.loads(res.content[0].text)
    assert payload["code"] == "READ_ONLY_MODE"
    assert payload["effects"]["modified"] is False

    assert parse_args(["--read-only"]).read_only is True
    monkeypatch.setenv("CATIA_MCP_READ_ONLY", "1")
    assert parse_args([]).read_only is True


class _FakeDim:
    def __init__(self, v: float = 0.0) -> None:
        self.Value = v


class _FakeHoleObj:
    def __init__(self, fail_reverse: bool = False) -> None:
        self.Name = "Hole.1"
        self.Diameter = _FakeDim()
        self.BottomType = 0
        self.BottomLimit = SimpleNamespace(LimitMode=0, Dimension=_FakeDim())
        self.ThreadingMode = 1
        self.ThreadDiameter = _FakeDim()
        self.ThreadPitch = _FakeDim()
        self.ThreadDepth = _FakeDim()
        self.ThreadSide = 0
        self.reversed = False
        self._fail_reverse = fail_reverse

    def Reverse(self) -> None:
        if self._fail_reverse:
            raise RuntimeError("reverse refused")
        self.reversed = True


class _HoleHarness(PartDesignHolesPatternsMixin):
    def __init__(self, hole_obj: _FakeHoleObj) -> None:
        self.hole_obj = hole_obj
        self.removed = False
        self.updates = 0
        self.conn = SimpleNamespace(
            ensure_connected=lambda: None,
            get_active_part=lambda: self.part,
            refresh_display=lambda: None,
        )
        self.part = SimpleNamespace(
            ShapeFactory=SimpleNamespace(AddNewHoleFromSketch=lambda sk, d: hole_obj),
            Update=self._update,
            InWorkObject=None,
        )
        self._vols = [1000.0, 900.0]
        self._vol_idx = 0

    def _update(self) -> None:
        self.updates += 1

    def _prepare_body(self, part: Any) -> Any:
        return SimpleNamespace(Name="PartBody")

    def _insert_plan(self, part: Any, body: Any, target: Any) -> Any:
        return None

    def _get_last_sketch(self, name: Any) -> Any:
        return SimpleNamespace(Name=name or "Sketch.1")

    def _hole_profile(self, sketch: Any) -> dict[str, Any]:
        return {"placement": None}

    def _place_bore(self, part: Any, sketch: Any) -> tuple[str, Any]:
        return "", None

    def _mass_probe(self, part: Any, body: Any) -> tuple[float, Any, Any]:
        v = self._vols[min(self._vol_idx, len(self._vols) - 1)]
        self._vol_idx += 1
        return v, None, None

    def _update_placed(self, part: Any, feat: Any, insert: Any) -> None:
        self.updates += 1

    def _remove_feature(self, part: Any, feat: Any, body: Any) -> bool:
        self.removed = True
        return True

    def _bore_length_note(self, *args: Any) -> str:
        return ""

    def _bore_position_note(self, *args: Any) -> str:
        return ""


def test_hole_reverse_and_thread_param_validation() -> None:
    # 1. Thread params without threaded=true rejected
    h = _HoleHarness(_FakeHoleObj())
    with pytest.raises(ArgumentRejected):
        h._hole({"diameter": 8.5, "depth": 15.0, "thread_diameter": 10.0})
    # 2. thread_diameter <= diameter rejected
    with pytest.raises(ArgumentRejected):
        h._hole({"diameter": 10.0, "depth": 15.0, "threaded": True, "thread_diameter": 10.0})
    # 3. thread_depth > blind hole depth rejected
    with pytest.raises(ArgumentRejected):
        h._hole({"diameter": 8.5, "depth": 10.0, "threaded": True, "thread_depth": 12.0})
    # 4. reverse=True + full M10x1.5 thread params applied
    ho = _FakeHoleObj()
    h = _HoleHarness(ho)
    res = h._hole({
        "diameter": 8.5,
        "depth": 15.0,
        "reverse": True,
        "threaded": True,
        "thread_diameter": 10.0,
        "thread_pitch": 1.5,
        "thread_depth": 12.0,
        "thread_side": "left",
    })
    payload = res if isinstance(res, dict) else json.loads(res)
    assert payload["ok"] is True
    assert ho.reversed is True
    assert ho.ThreadingMode == 0
    assert ho.ThreadDiameter.Value == 10.0
    assert ho.ThreadPitch.Value == 1.5
    assert ho.ThreadDepth.Value == 12.0
    assert ho.ThreadSide == 1
    assert payload["data"]["reversed"] is True
    assert payload["data"]["thread_params"]["thread_side"] == "left"
    # 5. reverse failure rolls back feature cleanly
    h_fail = _HoleHarness(_FakeHoleObj(fail_reverse=True))
    with pytest.raises(CodedError) as exc_info:
        h_fail._hole({"diameter": 8.5, "depth": 15.0, "reverse": True})
    assert exc_info.value.code == "HOLE_REVERSE_FAILED"
    assert exc_info.value.rolled_back is True
    assert h_fail.removed is True


def test_create_cosmetic_thread_feature_helper() -> None:
    created: dict[str, Any] = {}

    class _FakeThread:
        Name = "Thread.1"
        Standard = ""
        Diameter = 0.0
        Pitch = 0.0
        Depth = 0.0
        Side = 0

    def _add_thread(lat: Any, lim: Any) -> _FakeThread:
        t = _FakeThread()
        created["args"] = (lat, lim)
        created["obj"] = t
        return t

    part = SimpleNamespace(
        ShapeFactory=SimpleNamespace(AddNewThreadWithRef=_add_thread),
        Update=lambda: created.setdefault("updated", True),
    )
    out = create_cosmetic_thread_feature(
        part,
        "lat_ref",
        "lim_ref",
        thread_diameter_mm=10.0,
        thread_pitch_mm=1.5,
        thread_depth_mm=12.0,
        thread_side="right",
        measure_volume_mm3=lambda: 1570.7963,
    )
    assert created["args"] == ("lat_ref", "lim_ref")
    assert created["updated"] is True
    assert created["obj"].Diameter == 10.0
    assert created["obj"].Pitch == 1.5
    assert created["obj"].Depth == 12.0
    assert created["obj"].Side == 0
    assert out["volume_delta_mm3"] == 0.0

    with pytest.raises(ArgumentRejected):
        create_cosmetic_thread_feature(part, "a", "b", thread_diameter_mm=-1, thread_pitch_mm=1.5, thread_depth_mm=5)


def test_gsd_associative_helpers_rfc003_a5() -> None:
    calls: list[tuple[str, Any]] = []

    class _FakeHSF:
        def AddNewPointOnCurveFromPercent(self, crv: Any, ratio: float, ori: int) -> Any:
            o = SimpleNamespace(Name="")
            calls.append(("pt_crv", (crv, ratio, ori)))
            return o

        def AddNewPlaneNormal(self, crv: Any, pt: Any) -> Any:
            o = SimpleNamespace(Name="")
            calls.append(("pln_norm", (crv, pt)))
            return o

        def AddNewPlaneOffsetPt(self, ref_pln: Any, pt: Any) -> Any:
            o = SimpleNamespace(Name="")
            calls.append(("pln_off_pt", (ref_pln, pt)))
            return o

        def AddNewPlaneOffset(self, ref_pln: Any, dist: float, rev: bool) -> Any:
            o = SimpleNamespace(Name="")
            calls.append(("pln_off", (ref_pln, dist, rev)))
            return o

        def AddNewPointOnPlaneWithReference(self, pln: Any, ref_pt: Any, u: float, v: float) -> Any:
            o = SimpleNamespace(Name="")
            calls.append(("pt_pln_ref", (pln, ref_pt, u, v)))
            return o

        def AddNewPointCoord(self, x: float, y: float, z: float) -> Any:
            o = SimpleNamespace(Name="", xyz=(x, y, z))
            calls.append(("pt_coord", (x, y, z)))
            return o

        def AddNewPlane3Points(self, p0: Any, p1: Any, p2: Any) -> Any:
            o = SimpleNamespace(Name="")
            calls.append(("pln_3pts", (p0, p1, p2)))
            return o

    appended: list[Any] = []
    part = SimpleNamespace(
        HybridShapeFactory=_FakeHSF(),
        CreateReferenceFromObject=lambda o: ("ref", o),
        UpdateObject=lambda o: None,
    )
    geoset = SimpleNamespace(AppendHybridShape=lambda o: appended.append(o))

    with pytest.raises(ArgumentOutOfRange):
        build_point_on_curve_percent(part, geoset, "crv", 1.5)

    res_n = build_associative_plane_on_curve(part, geoset, "crv", 0.0, mode="curve_normal", name="pn")
    assert res_n["plane"] is res_n["base_plane"]
    assert calls[0][0] == "pt_crv" and calls[1][0] == "pln_norm"

    res_p = build_associative_plane_on_curve(
        part, geoset, "crv", 0.75, mode="point_on_curve", ref_plane="xy", normal_offset_mm=3.5355339, name="pp"
    )
    assert res_p["plane"] is not res_p["base_plane"]
    assert any(c[0] == "pln_off_pt" for c in calls)
    assert any(c[0] == "pln_off" and abs(c[1][1] - 3.5355339) < 1e-9 for c in calls)

    pt_r = build_point_on_plane_ref(part, geoset, "pln_ref", "pt_ref", 10.0, -5.0, name="pr")
    assert pt_r.Name == "pr"
    assert calls[-1] == ("pt_pln_ref", ("pln_ref", "pt_ref", 10.0, -5.0))

    pln3 = build_plane3pts(part, geoset, (0, 10, 0), (1, 0, 0), (0, 0, 1), name="p3")
    assert pln3.Name == "p3"
    assert calls[-1][0] == "pln_3pts"

    with pytest.raises(ArgumentRejected):
        build_plane3pts(part, geoset, (0, 0, 0), (1, 0, 0), (2, 0, 0))
