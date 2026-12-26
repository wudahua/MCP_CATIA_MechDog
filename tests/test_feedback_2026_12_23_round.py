# -*- coding: utf-8 -*-
"""Regression tests for the 2026-12-23 report on 0.3.202.

A1/A4 catia_gsd_split documentation (side kept; series cuts)
A2  planner orphans = failed-step residual only, not features of succeeded steps
A3  plan_file stop_on_error read; ran-to-end status is partial_success_unsaved
B1  solid loft LOFT_REJECTED names closing_points
B2  material hint uses the tip feature (not the sketch-polluted body)
B3  fingerprint length tolerance separates 90.551617 / 90.551775
B4  fillet leftovers exclude built features; segmented hint needs a real
    multi-element Sketch
B5  delete-feature batch with an undeleted name refuses (DELETE_INCOMPLETE) -
    pinned in test_reported_issues_2026_11_03_v0350.py
B6  bounding box body= mesh asks for the named-body (hide sets) path
C1  catia_set_color transparency (VisProperties.SetRealOpacity)
C2  catia_get_parameters feature filter
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catia_mcp.results import CodedError


# ── A1 / A4: split documentation ──────────────────────────────────────────
def test_split_description_states_the_measured_side_and_series_example():
    from catia_mcp.tools.gsd import GSDTools

    tool = next(d for d in GSDTools(connection=None).get_tool_definitions()
                if d["name"] == "catia_gsd_split")
    text = tool["description"]
    assert "reverse=true kept the" in text and "INSIDE lens region" in text
    assert "reverse=false kept the" in text and "OUTSIDE region" in text
    assert "NON-CONVEX OUTLINES ARE NOT CLEAN" in text
    assert "the second call must name the FIRST RESULT" in text
    assert "Splitting twice on the same element does NOT stack" not in text


# ── A2 / A3: planner ──────────────────────────────────────────────────────
def _planner_with(router_map, snapshots):
    from catia_mcp.tools.planner import PlannerTools

    calls = {"n": 0}

    def snapshot():
        index = calls["n"]
        calls["n"] += 1
        return snapshots[index] if index < len(snapshots) else snapshots[-1]

    class Handler:
        def __init__(self, outcome):
            self.outcome = outcome
            self.seen = []

        def execute(self, tool, args):
            self.seen.append(tool)
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome

    tools = PlannerTools(connection=None)
    tools.bind({name: Handler(outcome) for name, outcome in router_map.items()})
    tools._snapshot_names = snapshot
    return tools


def test_a_failed_plan_orphans_only_the_failed_steps_residual():
    """A2: steps 1 built Thick1 and succeeded; step 2 failed leaving Datum.

    The old reply listed BOTH as orphans and offered
    catia_delete_feature(names=['Datum','Thick1']) - deleting the model.
    """
    snapshots = [
        {"document": "P", "names": {}},                       # before
        {"document": "P", "names": {"Thick1": 0}},            # after step 1
        {"document": "P", "names": {"Thick1": 0, "Datum": 1}},  # after step 2
    ]
    tools = _planner_with({"catia_thick": "built Thick1",
                           "catia_fail": RuntimeError("NO_MATERIAL")},
                          snapshots)
    tools._measure_part = lambda *a, **k: {}
    tools._save_touched = lambda touched, auto_save, failed, completed=False: {
        "status": "skipped_plan_failed"}
    result = tools._run_plan({"steps": [{"tool": "catia_thick"},
                                        {"tool": "catia_fail"}],
                              "measure": False})
    data = result["data"]
    assert data["kept_features_from_succeeded_steps"] == ["Thick1"]
    assert data["residual_from_failed_step"] == ["Datum"]
    assert data["orphans"] == ["Datum"]
    assert data["orphans_call"] == "catia_delete_feature(names=['Datum'])"
    assert "Thick1" not in data["orphans_call"]
    assert "NOT orphans" in result["message"]


def test_plan_file_stop_on_error_false_is_read_and_runs_every_step(tmp_path):
    """A3 test 1: stop_on_error inside the plan file used to be ignored."""
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({
        "steps": [{"tool": "catia_fail"}, {"tool": "catia_ok"}],
        "stop_on_error": False,
    }), encoding="utf-8")
    snapshot = {"document": "P", "names": {}}
    tools = _planner_with({"catia_fail": RuntimeError("ARGUMENT_REJECTED: nope"),
                           "catia_ok": "built"},
                          [snapshot])
    tools._measure_part = lambda *a, **k: {}
    tools._save_touched = lambda touched, auto_save, failed, completed=False: {
        "status": "partial_success_unsaved" if completed else "skipped_plan_failed"}
    result = tools._run_plan({"plan_file": str(plan), "measure": False})
    assert result["data"]["executed"] == 2
    assert result["data"]["planned"] == 2
    assert "ran to the end" in result["message"]


def test_save_status_separates_ran_to_the_end_from_aborted():
    from catia_mcp.tools.planner import PlannerTools

    tools = PlannerTools(connection=None)
    tools._saved_state = lambda name: (False, "unsaved")
    done = tools._save_touched(["P.CATPart"], auto_save=True, failed=True,
                               completed=True)
    assert done["status"] == "partial_success_unsaved"
    assert "ran ALL its steps" in done["note"]
    aborted = tools._save_touched(["P.CATPart"], auto_save=True, failed=True)
    assert aborted["status"] == "skipped_plan_failed"


# ── B1: solid loft closing_points hint ────────────────────────────────────
def test_loft_rejection_names_closing_points():
    import inspect

    from catia_mcp.tools.part_design import PartDesignTools

    source = inspect.getsource(PartDesignTools._solid_loft)
    assert "closing_points=[...]" in source
    assert "take their parameter 0 where CATIA chooses" in source


# ── B2: material hint uses the tip feature; sketch origin is echoed ───────
def test_material_offset_hint_measures_the_tip_feature_not_the_body(monkeypatch):
    from catia_mcp.tools import measurement as measurement_module
    from catia_mcp.tools.part_design import PartDesignTools

    tip = SimpleNamespace(Name="Tip")
    shapes = SimpleNamespace(Count=1, Item=lambda index: tip)
    body = SimpleNamespace(Name="Frame_Body", Shapes=shapes)
    part = SimpleNamespace(
        Parent=SimpleNamespace(GetWorkbench=lambda name: object()),
        CreateReferenceFromObject=lambda obj: ("REF", obj))
    conn = SimpleNamespace(
        active_document=SimpleNamespace(Name="P.CATPart"),
        sketch_outlines={"P.CATPart::SK": {
            "placement": {"base": "zx", "distance": -60.0}}},
        get_active_part=lambda: part)
    tools = PartDesignTools(conn)
    tools._prepare_body = lambda p: body
    calls = {}

    def fake_extreme(_part, _spa, reference, axis, _tol):
        calls[axis] = reference
        return {"extreme_mm": -33.0 if axis == "-y" else 20.0}

    monkeypatch.setattr(measurement_module.MeasurementTools, "_extreme_along",
                        lambda self, *args, **kwargs: fake_extreme(*args))
    hint = tools._material_offset_hint(None, "SK")
    assert calls["-y"] == ("REF", tip), "must not measure the sketch-polluted body"
    assert "y -33.000..20.000" in hint
    assert "origin (0, -60, 0) mm" in hint
    assert "-33.000" in hint


def test_create_sketch_origin_note_gives_world_coordinates():
    from catia_mcp.tools.sketcher import SketcherTools

    assert "(0, -60, 0)" in SketcherTools._origin_note(
        {"base": "zx", "distance": -60.0})
    assert "(10, 0, 0)" in SketcherTools._origin_note(
        {"base": "yz", "distance": 10.0})
    assert "(5, 6, 7)" in SketcherTools._origin_note(
        {"base": "frame", "origin": [5, 6, 7]})
    assert SketcherTools._origin_note(None) == ""


# ── B3: fingerprint tolerance ─────────────────────────────────────────────
def test_fingerprint_tolerance_separates_091_mm_apart_lengths():
    from catia_mcp.tools.part_design import PartDesignTools

    faces = ["ThickSurface.7;1", "Sketch.4;1"]
    table = [
        {"name": "Edge.25", "bounded_by": faces, "length": 90.5516174736975,
         "fingerprint": "L90.5516|ThickSurface.7;1|Sketch.4;1"},
        {"name": "Edge.26", "bounded_by": faces, "length": 90.55177572959354,
         "fingerprint": "L90.5518|ThickSurface.7;1|Sketch.4;1"},
    ]
    first = PartDesignTools._match_edge(
        table, faces, 90.5516, "L90.5516|ThickSurface.7;1|Sketch.4;1")
    second = PartDesignTools._match_edge(
        table, faces, 90.5518, "L90.5518|ThickSurface.7;1|Sketch.4;1")
    assert first["name"] == "Edge.25"
    assert second["name"] == "Edge.26"


# ── B4: fillet leftovers and segmented-outline diagnosis ─────────────────
def test_segmented_hint_requires_a_real_multi_element_sketch():
    from catia_mcp.tools.part_design import PartDesignTools

    labels = [f"\'Edge.{i}\' (L9.71|ThickSurface.7;1|Sketch.4;1)"
              for i in range(1, 5)]
    thick = SimpleNamespace()                       # no GeometricElements
    part_thick = SimpleNamespace(FindObjectByName=lambda name: thick)
    assert PartDesignTools._segmented_outline_hint(labels, part_thick) == ""

    single = SimpleNamespace(GeometricElements=SimpleNamespace(Count=1))
    sketch_labels = [f"\'Edge.{i}\' (L9.71|Sketch.4;1)" for i in range(1, 5)]
    part_single = SimpleNamespace(FindObjectByName=lambda name: single)
    assert PartDesignTools._segmented_outline_hint(sketch_labels,
                                                   part_single) == ""

    multi = SimpleNamespace(GeometricElements=SimpleNamespace(Count=12))
    part_multi = SimpleNamespace(FindObjectByName=lambda name: multi)
    assert "SEGMENTED" in PartDesignTools._segmented_outline_hint(sketch_labels,
                                                                  part_multi)


def test_partial_failure_does_not_call_built_features_leftovers():
    from catia_mcp.tools.part_design import PartDesignTools

    tools = PartDesignTools(connection=None)
    with pytest.raises(CodedError) as caught:
        tools._raise_batch_failure(
            "Fillet", 0.7, ["e1", "e2"], ["e1"],
            [("e2", "UpdateObject failed")],
            "Fillet 0.7: 1/2 edge(s) done", left=[], built=["倒圆角.23"],
            reasons=[{"edge": "e2", "reason": "UpdateObject failed"}])
    message = str(caught.value)
    assert "ALSO LEFT BEHIND" not in message
    assert caught.value.data["applied_features"] == ["倒圆角.23"]
    assert caught.value.data["features_left"] == []


# ── B6: bounding box body= takes the named-body route ────────────────────
def test_bbox_body_mode_passes_named_body_flag():
    from catia_mcp.tools.measurement import MeasurementTools

    tools = MeasurementTools(connection=None)
    tools._measurable_body = lambda part, name: (object(), "the named body")
    captured = {}

    def fake(part, method, body, allow_truncated=False, named_body=False):
        captured["named_body"] = named_body
        return json.dumps({"ok": True})

    tools._part_bbox_of_body = fake
    tools._part_bbox(object(), "mesh", "Frame_Body")
    assert captured["named_body"] is True
    tools._part_bbox(object(), "mesh")
    assert captured["named_body"] is False


# ── C1: transparency in catia_set_color ───────────────────────────────────
def test_set_color_exposes_transparency_through_real_opacity():
    import inspect

    from catia_mcp.tools.appearance import AppearanceTools

    tool = next(d for d in AppearanceTools(connection=None).get_tool_definitions()
                if d["name"] == "catia_set_color")
    transparency = tool["inputSchema"]["properties"]["transparency"]
    assert transparency["minimum"] == 0 and transparency["maximum"] == 100
    assert "SetRealOpacity" in transparency["description"]
    source = inspect.getsource(AppearanceTools._opacity_note)
    assert "SetRealOpacity" in source and "GetRealOpacity" in source


# ── C2: get_parameters feature filter ─────────────────────────────────────
def test_get_parameters_filters_by_feature():
    from catia_mcp.tools.measurement import MeasurementTools

    class Params:
        Count = 2

        def Item(self, index):
            names = ["零件几何体\\加厚曲面.4\\厚度1", "零件几何体\\凹槽.1\\深度"]
            return SimpleNamespace(Name=names[index - 1], Value=4.4, Comment="")

    part = SimpleNamespace(Parameters=Params())
    tools = MeasurementTools(SimpleNamespace(
        ensure_connected=lambda: None, get_active_part=lambda: part))
    raw = tools._get_parameters(None, "加厚曲面.4")
    data = raw["data"]["parameters"]
    assert len(data) == 1 and "加厚曲面.4" in data[0]["name"]
    tool = next(d for d in MeasurementTools(connection=None).get_tool_definitions()
                if d["name"] == "catia_get_parameters")
    assert "feature" in tool["inputSchema"]["properties"]
