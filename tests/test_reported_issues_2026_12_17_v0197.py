"""2026-12-17 report (0.3.194): three fixes verified offline.

  * issue 5 - `catia_close_sketch(sketch_name=...)` looked the sketch up in
    `part.Sketches`, which does not exist on this build (`<unknown>.Sketches`).
    Sketches live on the BODIES. Found live on B30 2026-12-17.
  * issue 4 - pocket NO_MATERIAL read `sketch.Name` AFTER the rollback, where
    the dead handle answers the auto-number (草图.2) instead of the name the
    drawing record is keyed by (SK_selfx) -> "this session holds no drawing
    record for it" about a sketch that HAD one.
  * issue 2 - a groove that removed nothing answered ok:true with only a
    WARNING. Now it rolls back and raises GROOVE_NO_MATERIAL carrying the axis
    (with direction), the sketch's plane normal and which side of the axis the
    profile's own coordinates sit on. axis_point/axis_vector were added too.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from catia_mcp.results import ArgumentRejected, FeatureRejected
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools


# ── shared fakes ─────────────────────────────────────────────────────────
class _Sketch:
    def __init__(self, name):
        self.Name = name


class _SketchList:
    def __init__(self, sketches):
        self._items = list(sketches)

    @property
    def Count(self):
        return len(self._items)

    def Item(self, key):
        if isinstance(key, int):
            return self._items[key - 1]
        for s in self._items:
            if s.Name == key:
                return s
        raise KeyError(key)


class _Body:
    def __init__(self, sketches):
        self.Sketches = _SketchList(sketches)


class _BodyList:
    def __init__(self, bodies):
        self._items = list(bodies)

    @property
    def Count(self):
        return len(self._items)

    def Item(self, index):
        return self._items[index - 1]


def _part_with(sketch_names_by_body):
    bodies = [_Body([_Sketch(n) for n in names]) for names in sketch_names_by_body]
    return SimpleNamespace(Bodies=_BodyList(bodies))


# ── issue 5: sketches live on bodies ─────────────────────────────────────
def test_sketch_lookup_walks_the_bodies_and_finds_the_name() -> None:
    part = _part_with([["草图.1"], ["SK_probe", "SK_other"]])
    found, names = SketcherTools._sketch_lookup(part, "SK_probe")
    assert found is not None and found.Name == "SK_probe"
    assert names == ["草图.1", "SK_probe", "SK_other"]


def test_sketch_lookup_missing_returns_none_and_the_real_names() -> None:
    part = _part_with([["草图.1"], ["SK_probe"]])
    found, names = SketcherTools._sketch_lookup(part, "nope")
    assert found is None
    assert names == ["草图.1", "SK_probe"]


def test_sketch_lookup_survives_a_body_without_sketches() -> None:
    class _NoSketchesBody:
        @property
        def Sketches(self):
            raise RuntimeError("no sketches")

    good = _Body([_Sketch("S1")])
    part = SimpleNamespace(Bodies=_BodyList([_NoSketchesBody(), good]))
    found, names = SketcherTools._sketch_lookup(part, "S1")
    assert found is not None and names == ["S1"]


def test_close_sketch_uses_the_body_walk_not_part_sketches() -> None:
    body = inspect.getsource(SketcherTools._close_sketch)
    assert "_sketch_lookup(part, wanted)" in body
    assert "part.Sketches" not in body


def test_close_sketch_not_found_lists_the_names_it_saw() -> None:
    body = inspect.getsource(SketcherTools._close_sketch)
    assert "no sketch named" in body
    assert '"available": available' in body


# ── issue 4: the sketch name is read BEFORE the rollback ─────────────────
def test_pocket_reads_the_sketch_name_before_removing_the_feature() -> None:
    body = inspect.getsource(PartDesignTools._pocket)
    # the NO_MATERIAL branch: name first, then _remove_feature
    marker = 'if took is False:'
    branch = body[body.index(marker):body.index(marker) + 1400]
    name_pos = branch.index('sketch_name = getattr(sketch, "Name", None)')
    remove_pos = branch.index("_remove_feature(part, pocket, body)")
    assert name_pos < remove_pos, (
        "the name must be read before the rollback: after it the dead handle "
        "answers the auto-number, not the name the record is keyed by")


def test_the_other_rollback_paths_already_read_the_name_first() -> None:
    body = inspect.getsource(PartDesignTools)
    # pad up-to, insert-rejected, pad no-material: name before remove as well
    for fn in ("_up_to_rejected", "_insert_rejected", "_pad"):
        src = inspect.getsource(getattr(PartDesignTools, fn))
        if ("sketch_name = getattr(sketch" in src
                and "_remove_feature(part" in src):
            assert src.index('sketch_name = getattr(sketch') < src.index(
                "_remove_feature(part"), fn


# ── issue 2: groove zero-removal is a failure ────────────────────────────
def _groove_tools(before, after, removed_ok=True):
    conn = SimpleNamespace(ensure_connected=lambda: None,
                           get_active_part=lambda: None)
    tools = PartDesignTools(conn)
    part = SimpleNamespace()
    body = SimpleNamespace()
    sketch = SimpleNamespace(Name="Grv")
    tools._prepare_body = lambda p: body
    tools._get_last_sketch = lambda name=None: sketch
    tools._revolution_angles = lambda args: (360.0, 0.0)
    tools._revolution_axis_spec = lambda p, args: "horizontal"
    tools._sketch_axes = lambda s: None
    tools._build_revolution = lambda *a, **k: SimpleNamespace(Name="旋转槽.1")
    volumes = iter([before, after])
    tools._body_volume_mm3 = lambda p, b: next(volumes)
    tools._remove_feature = lambda p, f, b=None: removed_ok
    return tools


def test_groove_zero_removal_raises_with_code_and_rolls_back() -> None:
    tools = _groove_tools(100.0, 100.0)
    with pytest.raises(FeatureRejected) as caught:
        tools._groove({"axis": "horizontal"})
    error = caught.value
    assert getattr(error, "code", None) == "GROOVE_NO_MATERIAL"
    assert error.rolled_back is True
    assert "removed nothing" in str(error)
    assert "taken back out of the tree" in str(error)


def test_groove_zero_removal_reports_when_rollback_failed() -> None:
    tools = _groove_tools(100.0, 100.0, removed_ok=False)
    with pytest.raises(FeatureRejected) as caught:
        tools._groove({"axis": "horizontal"})
    assert caught.value.rolled_back is False
    assert "left in the tree" in str(caught.value)


def test_groove_success_still_reports_the_removed_volume() -> None:
    tools = _groove_tools(100.0, 80.0)
    text = tools._groove({"axis": "horizontal"})["message"]
    assert "Groove created" in text
    assert "Removed 20.0 mm3" in text


def test_groove_schema_offers_the_explicit_axis() -> None:
    for tool in ("catia_groove", "catia_shaft"):
        for d in PartDesignTools(connection=None).get_tool_definitions():
            if d["name"] == tool:
                props = d["inputSchema"]["properties"]
                assert "axis_point" in props and "axis_vector" in props
                break


# ── issue 2 helpers: axis spec validation, normal, profile side ─────────
def test_axis_spec_refuses_a_point_without_a_vector() -> None:
    tools = PartDesignTools(SimpleNamespace())
    with pytest.raises(ArgumentRejected, match="axis_point"):
        tools._revolution_axis_spec(None, {"axis_point": [0, 0, 0]})


def test_axis_spec_refuses_a_zero_vector() -> None:
    tools = PartDesignTools(SimpleNamespace())
    with pytest.raises(ArgumentRejected, match="axis_vector"):
        tools._revolution_axis_spec(None, {"axis_point": [0, 0, 0],
                                           "axis_vector": [0, 0, 0]})


def test_axis_spec_defaults_to_the_axis_argument() -> None:
    tools = PartDesignTools(SimpleNamespace())
    assert tools._revolution_axis_spec(None, {}) == "horizontal"
    assert tools._revolution_axis_spec(None, {"axis": "vertical"}) == "vertical"


def test_plane_normal_from_the_axis_read() -> None:
    # zx frame: H=+Z, V=+X -> normal = Z x X = +Y
    text = PartDesignTools._plane_normal_text(([0, 0, 0], [0, 0, 1], [1, 0, 0]))
    assert text == ("the sketch's plane normal is "
                    "(+0.0000, +1.0000, +0.0000)")
    assert PartDesignTools._plane_normal_text(None) == ""


def test_profile_side_note_positive_side() -> None:
    conn = SimpleNamespace(
        sketch_outlines={"P::Grv": {"elements": [
            {"kind": "line", "x1": 5, "y1": 2, "x2": 15, "y2": 2},
            {"kind": "line", "x1": 15, "y1": 5, "x2": 5, "y2": 5}]}},
        active_document=SimpleNamespace(Name="P"))
    tools = PartDesignTools(conn)
    note = tools._profile_side_note(SimpleNamespace(Name="Grv"), "horizontal")
    assert "POSITIVE SIDE (v > 0)" in note
    assert "spans u 5.000..15.000, v 2.000..5.000" in note


def test_profile_side_note_negative_side_and_crossing() -> None:
    def _note(elements):
        conn = SimpleNamespace(
            sketch_outlines={"P::G": {"elements": elements}},
            active_document=SimpleNamespace(Name="P"))
        return PartDesignTools(conn)._profile_side_note(
            SimpleNamespace(Name="G"), "horizontal")

    neg = _note([{"kind": "line", "x1": 5, "y1": -5, "x2": 15, "y2": -2}])
    assert "NEGATIVE SIDE (v < 0)" in neg
    cross = _note([{"kind": "line", "x1": 5, "y1": -5, "x2": 15, "y2": 5}])
    assert "CROSSES the axis" in cross


def test_profile_side_note_is_empty_without_a_record() -> None:
    conn = SimpleNamespace(sketch_outlines={},
                           active_document=SimpleNamespace(Name="P"))
    assert PartDesignTools(conn)._profile_side_note(
        SimpleNamespace(Name="G"), "horizontal") == ""
    assert PartDesignTools(conn)._profile_side_note(
        SimpleNamespace(Name="G"), "Edge.3") == ""


# ── issue 1: a machine-readable constraints_available field ──────────────
def test_capabilities_publish_constraints_available(monkeypatch) -> None:
    from catia_mcp.tools.diagnostics import DiagnosticsTools

    monkeypatch.delenv("CATIA_MCP_ASSEMBLY_CONSTRAINTS", raising=False)
    summary = DiagnosticsTools._capability_summary()
    assert summary["constraints_available"] is True
    assert summary["assembly_constraints"] is True

    monkeypatch.setenv("CATIA_MCP_ASSEMBLY_CONSTRAINTS", "off")
    off_summary = DiagnosticsTools._capability_summary()
    assert off_summary["constraints_available"] is False
    assert off_summary["assembly_constraints"] is False


def test_both_component_transform_replies_carry_constraints_available() -> None:
    from catia_mcp.tools.assembly import AssemblyTools

    src = (inspect.getsource(AssemblyTools._set_component_transform)
           + inspect.getsource(AssemblyTools._apply_placements))
    assert src.count('"constraints_available": constraints_ok') == 2
    assert src.count("assembly_constraints_enabled()") >= 2
