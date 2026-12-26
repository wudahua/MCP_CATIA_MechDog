"""0.3.175 - the 2026-12-04 report: A1 (empty files), A2 (broken instances), A3.

The measurements behind these are in the CHANGELOG and in the acceptance script;
what is pinned here is the arithmetic a fake can check without CATIA.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.planner import PlannerTools


# --------------------------------------------------------------------- A1: saving
class _Doc:
    def __init__(self, name: str, path: str | None, saved: bool) -> None:
        self.Name = name
        self.FullName = path or ""
        self.Saved = saved


def _planner(docs: dict[str, _Doc], saved_paths: list[str],
             fail_save: bool = False) -> PlannerTools:
    planner = PlannerTools(SimpleNamespace(app=None))

    class _Saver:
        @staticmethod
        def execute(tool, arguments):  # noqa: ANN001, ARG004
            if fail_save:
                raise RuntimeError("disk is full")
            saved_paths.append(arguments["document"])
            docs[arguments["document"]].Saved = True
            return "saved"

    planner.bind({"catia_save_document": _Saver()})
    planner._named_document = lambda name: docs[name]  # type: ignore[assignment]
    return planner


def test_a_dirty_document_with_a_path_is_saved_and_reported(tmp_path):
    path = str(tmp_path / "P1.CATPart")
    open(path, "wb").write(b"x" * 100)
    docs = {"P1.CATPart": _Doc("P1.CATPart", path, saved=False)}
    saved: list[str] = []
    report = _planner(docs, saved)._save_touched(["P1.CATPart"], auto_save=True,
                                                failed=False)
    assert report["status"] == "all_saved"
    assert report["documents"][0]["state"] == "saved"
    assert report["documents"][0]["path"] == path
    assert saved == ["P1.CATPart"]


def test_an_already_saved_document_is_not_written_again(tmp_path):
    path = str(tmp_path / "P2.CATPart")
    open(path, "wb").write(b"x")
    docs = {"P2.CATPart": _Doc("P2.CATPart", path, saved=True)}
    saved: list[str] = []
    report = _planner(docs, saved)._save_touched(["P2.CATPart"], auto_save=True,
                                                failed=False)
    assert report["documents"][0]["state"] == "already_saved"
    assert saved == []


def test_a_pathless_document_says_it_cannot_be_saved():
    docs = {"Scratch": _Doc("Scratch", None, saved=False)}
    report = _planner(docs, [])._save_touched(["Scratch"], auto_save=True,
                                              failed=False)
    row = report["documents"][0]
    assert row["state"] == "no_path"
    assert "defer_save" in row["error"]
    assert report["status"] == "partly_unsaved"


def test_auto_save_false_leaves_the_model_alone_and_says_so(tmp_path):
    path = str(tmp_path / "P3.CATPart")
    open(path, "wb").write(b"x")
    docs = {"P3.CATPart": _Doc("P3.CATPart", path, saved=False)}
    saved: list[str] = []
    report = _planner(docs, saved)._save_touched(["P3.CATPart"], auto_save=False,
                                                failed=False)
    assert report["documents"][0]["state"] == "left_unsaved"
    assert saved == []


def test_a_failed_plan_is_never_saved(tmp_path):
    path = str(tmp_path / "P4.CATPart")
    open(path, "wb").write(b"x")
    docs = {"P4.CATPart": _Doc("P4.CATPart", path, saved=False)}
    saved: list[str] = []
    planner = _planner(docs, saved)
    report = planner._save_touched(["P4.CATPart"], auto_save=True, failed=True)
    assert report["status"] == "skipped_plan_failed"
    assert saved == []
    assert "half-built" in planner._saved_sentence(report)


def test_a_save_that_fails_is_a_warning_in_the_first_sentence():
    docs = {"P5.CATPart": _Doc("P5.CATPart", "/tmp/P5.CATPart", saved=False)}
    planner = _planner(docs, [], fail_save=True)
    report = planner._save_touched(["P5.CATPart"], auto_save=True, failed=False)
    assert report["status"] == "partly_failed"
    sentence = planner._saved_sentence(report)
    assert "WARNING" in sentence
    assert "NOT on disk" in sentence


def test_the_success_sentence_counts_both_kinds():
    docs = {"A": _Doc("A", "/tmp/a.CATPart", saved=True),
            "B": _Doc("B", "/tmp/b.CATPart", saved=True)}
    planner = _planner(docs, [])
    report = planner._save_touched(["A", "B"], auto_save=True, failed=False)
    assert planner._saved_sentence(report) == " 2 already up to date to disk."


def test_expect_saved_must_be_a_boolean():
    planner = PlannerTools(SimpleNamespace(app=None))
    problems = planner._validate_expect({"saved": "yes"})
    assert problems and "must be true or false" in problems[0]
    assert planner._validate_expect({"saved": True}) == []


def test_the_saved_assertion_reads_the_documents_own_flag():
    planner = PlannerTools(SimpleNamespace(app=None))

    class _Measured:
        Saved = False

    planner._named_document = lambda name: _Measured()  # type: ignore[assignment]
    state, note = planner._saved_state("P")
    assert state is False
    assert "UNSAVED CHANGES" in note

    _Measured.Saved = True
    state, note = planner._saved_state("P")
    assert state is True and note is None


def test_run_plan_accepts_a_plan_file_and_says_which_it_read(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"steps": [{"tool": "catia_no_such_tool"}]}),
                    encoding="utf-8")
    planner = PlannerTools(SimpleNamespace(app=None))
    planner.bind({})
    answer = planner.execute("catia_run_plan", {"plan_file": str(plan)})
    payload = answer if isinstance(answer, dict) else json.loads(answer)
    text = json.dumps(payload)
    assert "catia_no_such_tool" in text     # the file WAS read
    assert payload.get("ok") is False


# ----------------------------------------------------------------- A2: saved product
def test_a_saved_product_is_found_by_the_part_name_in_its_bytes(tmp_path):
    part = tmp_path / "Gripper12.CATPart"
    part.write_bytes(b"part")
    (tmp_path / "Gripper12_asm.CATProduct").write_bytes(
        b"\x00header\x00Gripper12\x00payload")
    (tmp_path / "Other.CATProduct").write_bytes(b"\x00nothing here\x00")
    tools = DocumentTools(SimpleNamespace())
    found = tools._saved_assemblies_using(str(part))
    assert [os.path.basename(item) for item in found] == ["Gripper12_asm.CATProduct"]


def test_the_warning_names_the_repair_call_and_the_damage(tmp_path):
    part = tmp_path / "G2.CATPart"
    part.write_bytes(b"part")
    (tmp_path / "asm.CATProduct").write_bytes(b"G2\x00junk")
    tools = DocumentTools(SimpleNamespace())
    text = tools._saved_reference_warning(str(part))
    assert "catia_replace_component" in text
    assert "UNLOADED" in text
    assert "keep_name=true" in text


def test_no_saved_product_means_no_sentence(tmp_path):
    part = tmp_path / "Alone.CATPart"
    part.write_bytes(b"part")
    tools = DocumentTools(SimpleNamespace())
    assert tools._saved_reference_warning(str(part)) == ""


# --------------------------------------------------------------- A9: one bore only
class _RecordedSketch:
    Name = "H1"


def _hole_tools(elements: list[dict]) -> PartDesignTools:
    conn = SimpleNamespace(
        sketch_outlines={"X.CATPart::H1": {"elements": elements,
                                           # The record's own spelling:
                                           # sketch_frames.frame_of reads
                                           # 'base' + 'distance'.
                                           "placement": {"base": "xy",
                                                         "distance": 0.0}}},
        active_document=SimpleNamespace(Name="X.CATPart"))
    return PartDesignTools(conn)


def test_two_points_in_one_hole_sketch_is_refused_not_silently_halved():
    tools = _hole_tools([
        {"kind": "point", "x": 10, "y": 10},
        {"kind": "point", "x": 30, "y": 30},
        {"kind": "circle", "cx": 10, "cy": 10, "radius": 4.25},
    ])
    with pytest.raises(ArgumentRejected) as caught:
        tools._place_bore(SimpleNamespace(), _RecordedSketch())
    assert caught.value.code == "HOLE_ONE_PER_SKETCH"
    assert "567.4502" in str(caught.value)
    assert caught.value.modified is False


def test_two_circles_in_one_hole_sketch_is_refused_the_same_way():
    tools = _hole_tools([
        {"kind": "circle", "cx": 10, "cy": 10, "radius": 4.25},
        {"kind": "circle", "cx": 40, "cy": 10, "radius": 4.25},
    ])
    with pytest.raises(ArgumentRejected) as caught:
        tools._place_bore(SimpleNamespace(), _RecordedSketch())
    assert caught.value.code == "HOLE_ONE_PER_SKETCH"


def test_one_circle_one_point_still_goes_through():
    tools = _hole_tools([
        {"kind": "point", "x": 10, "y": 10},
        {"kind": "circle", "cx": 10, "cy": 10, "radius": 4.25},
    ])
    sentence, target = tools._place_bore(SimpleNamespace(), _RecordedSketch())
    assert target == [10.0, 10.0, 0.0]
    assert sentence == ""


# ------------------------------------------------------------------ A4 / A10: schema
def _schema(tool_name: str) -> dict:
    tools = DocumentTools(SimpleNamespace())
    return next(tool for tool in tools.get_tool_definitions()
                if tool["name"] == tool_name)


def test_new_product_takes_overwrite_like_new_part():
    props = _schema("catia_new_product")["inputSchema"]["properties"]
    assert "overwrite" in props
    assert props["overwrite"]["default"] is False


def test_save_document_takes_a_document_name():
    props = _schema("catia_save_document")["inputSchema"]["properties"]
    assert "document" in props
    # It must say it saves IN PLACE, which is what distinguishes it from file_path.
    assert "in place" in props["document"]["description"].lower()


def test_the_three_naming_parameters_accept_aliases():
    open_props = _schema("catia_open_document")["inputSchema"]["properties"]
    close_props = _schema("catia_close_document")["inputSchema"]["properties"]
    assert "path" in open_props
    assert "name" in close_props


# ------------------------------------------------------------------ A6: the exact route
def test_the_mesh_box_reply_names_the_exact_route():
    from pathlib import Path

    meas_dir = Path(__file__).resolve().parents[1] / "catia_mcp" / "tools" / "measurement"
    source = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(meas_dir.rglob("*.py"))
    )
    assert '"exact_route"' in source
    assert "catia_get_extreme_point" in source
