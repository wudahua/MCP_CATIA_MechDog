"""0.3.173: F-6 closed by pattern, and F-12 answered with a pose table.

F-6's P01 wanted 1 rib + 2 holes to become 4 ribs + 8 holes; the mirror was
refused, so four pads and two pockets were written by hand. Measured on B30
2026-12-03: a 10x15x20 rib pad patterned 2x2 at 20/20 mm gives 4.00 ribs
(6000.0000 mm3 against 1500.0000 per rib) in three tree elements - a translational
repeat is a pattern, and only a CHIRAL feature must be built twice.

F-12 asked for catia_fix_root / catia_freeze_all. A Fix constraint is still
unavailable (fourth round, 2026-12-03 with force: true: AddMonoEltCst E_FAIL), so
the freeze is delivered as a pose table: `catia_freeze_assembly` captures every
instance's twelve numbers to one JSON and restores them through the same verified
batch path - not a constraint, and it does not stop a human dragging an instance,
but the delivered pose is on disk and recoverable in one call.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catia_mcp.results import ArgumentRejected


def _asm():
    from catia_mcp.tools.assembly import AssemblyTools

    return AssemblyTools(connection=None)


# ── F-12: the pose table ───────────────────────────────────────────────


def _row(name: str, values: list[float]) -> dict:
    return {"name": name, "part_number": name.split(".")[0],
            "position_components": values,
            "translation": values[9:12]}


IDENTITY = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]


def test_the_capture_is_the_argument_list_of_the_batch_placement():
    tools = _asm()
    table = tools._pose_table("A.CATProduct",
                              [_row("Rib.1", IDENTITY)], "2026-12-03T08:00:00")
    assert table["format"] == tools.POSE_FORMAT
    assert table["count"] == 1
    assert table["placements"] == [{"component_name": "Rib.1",
                                    "position_components": IDENTITY,
                                    "translation": [0.0, 0.0, 0.0]}]
    assert table["document"] == "A.CATProduct"


def test_a_restore_accepts_what_a_capture_wrote():
    tools = _asm()
    table = tools._pose_table("A.CATProduct", [_row("Rib.1", IDENTITY)], "t")
    read, placements = tools._read_pose_file(json.dumps(table), "poses.json")
    assert read["count"] == 1 and placements[0]["component_name"] == "Rib.1"


@pytest.mark.parametrize("text", [
    "{not json",
    "[1, 2, 3]",
    '{"format": "something_else/1", "placements": []}',
    '{"format": "catia_mcp_poses/1"}',
    '{"format": "catia_mcp_poses/1", "placements": [{"component_name": "A"}]}',
    '{"format": "catia_mcp_poses/1", '
    '"placements": [{"component_name": "A", "position_components": [1, 2, 3]}]}',
])
def test_a_file_that_is_not_a_pose_table_is_refused(text):
    """Applying the wrong file moves every instance - refuse instead."""
    with pytest.raises(ArgumentRejected):
        _asm()._read_pose_file(text, "poses.json")


def test_the_refusal_says_nothing_was_moved():
    with pytest.raises(ArgumentRejected) as caught:
        _asm()._read_pose_file('{"format": "x"}', "poses.json")
    assert "Nothing was moved" in str(caught.value)


def test_both_modes_are_offered_and_a_third_is_refused():
    tool = next(tool for tool in _asm().get_tool_definitions()
                if tool["name"] == "catia_freeze_assembly")
    assert tool["inputSchema"]["properties"]["mode"]["enum"] == ["capture",
                                                                "restore"]
    with pytest.raises(ArgumentRejected) as caught:
        _asm()._freeze_assembly({"file_path": "x.json", "mode": "melt"})
    assert "capture" in str(caught.value) and "restore" in str(caught.value)


def test_the_tool_description_says_it_is_not_a_constraint():
    """Updated in v1.1.1: describes pose snapshot accurately and points to Fix tools."""
    text = next(tool for tool in _asm().get_tool_definitions()
                if tool["name"] == "catia_freeze_assembly")["description"]
    assert "pose snapshot" in text.lower()
    assert "without modifying" in text.lower()
    assert "catia_fix_constraint" in text
    assert "catia_add_assembly_constraint" in text


def test_fix_constraint_points_at_the_pose_table():
    text = next(tool for tool in _asm().get_tool_definitions()
                if tool["name"] == "catia_fix_constraint")["description"]
    assert "catia_freeze_assembly" in text
    assert "CreateReferenceFromName" in text


# ── F-6: a translational repeat is a pattern ───────────────────────────


def _pd():
    from catia_mcp.tools.part_design import PartDesignTools

    return PartDesignTools(connection=None)


def test_the_mirror_description_names_the_pattern_route():
    text = next(tool for tool in _pd().get_tool_definitions()
                if tool["name"] == "catia_mirror")["description"]
    assert "4.00 ribs" in text and "6000.0000" in text
    assert "CHIRAL" in text, "the part a pattern cannot do has to be named"


def test_the_pattern_description_names_both_seeds_it_was_measured_on():
    text = next(tool for tool in _pd().get_tool_definitions()
                if tool["name"] == "catia_rect_pattern")["description"]
    assert "A HOLE CAN BE THE SEED" in text
    assert "4.00 ribs" in text and "1500.0000" in text


# ── the trap the pose table walked into ────────────────────────────────


def _placement_double():
    """A component that records what SetComponents was given, and nothing else."""
    class _Position:
        def SetComponents(self, values) -> None:  # noqa: N802 - CATIA spelling
            self.values = list(values)

    component = SimpleNamespace(Name="A.1", Position=_Position())
    tools = _asm()
    tools.conn = SimpleNamespace(get_active_product=lambda: object(),
                                 refresh_display=lambda: None)
    tools._resolve_component = lambda _product, _name: component
    return tools, component


def test_the_twelve_numbers_keep_their_own_translation():
    """A restore from a capture must not put every instance at the origin.

    Measured on B30 2026-12-03: position_components=[... 40, 0, 0] placed the
    instance at x=0, because `translation` defaulted to zeros and overwrote
    values[9:12] - and the read-back agreed, so the reply was green.
    """
    tools, component = _placement_double()
    values = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 40.0, 0.0, 5.0]
    reply = tools._set_component_transform({
        "component_name": "A.1", "position_components": values,
        "verify": False, "refresh": False})["data"]
    assert component.Position.values == values
    assert reply["requested"]["translation"] == [40.0, 0.0, 5.0]


def test_an_explicit_translation_still_wins():
    tools, component = _placement_double()
    values = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 40.0, 0.0, 5.0]
    tools._set_component_transform({
        "component_name": "A.1", "position_components": values,
        "translation": [1.0, 2.0, 3.0], "verify": False, "refresh": False})
    assert component.Position.values[9:12] == [1.0, 2.0, 3.0]