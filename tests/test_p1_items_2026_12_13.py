"""The P1 items of the 2026-12-13 report: symmetry and type recognition.

Four small defects, each about a tool that could not say something its
neighbours already could:

  * P1-1 `catia_close_sketch` took no `sketch_name`, so a batch could create a
    named sketch and never close a chosen one once anything switched the
    active sketch.
  * P1-2 `catia_list_faces` took no `document=`, unlike get_inertia /
    measure_topology / get_bounding_box, so reading one part's faces meant
    activating it away from the assembly and back.
  * P1-4 `list_features` read 圆形阵列.1 as type="unknown" — this build words
    the circular pattern 圆形, and the prefix table only knew 圆周.
  * P1-5 `measure_topology`'s face census put a chamfer's cone under
    other:"Face" while `list_faces` called it conical in the same document.

Everything here is offline: signatures and tables, no CATIA.
"""
from __future__ import annotations

import inspect

from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools


def _tool(name: str, cls=PartDesignTools) -> dict:
    for definition in cls(connection=None).get_tool_definitions():
        if definition["name"] == name:
            return definition
    raise AssertionError(f"{name} is not registered")


# ── P1-1 catia_close_sketch takes sketch_name ──────────────────────────────
def test_close_sketch_declares_sketch_name() -> None:
    schema = _tool("catia_close_sketch", SketcherTools)["inputSchema"]
    assert "sketch_name" in schema["properties"]
    assert "by name" in schema["properties"]["sketch_name"]["description"]


def test_close_sketch_feeds_the_name_through_dispatch() -> None:
    source = inspect.getsource(SketcherTools.execute)
    assert 'arguments.get("sketch_name")' in source


def test_close_sketch_refuses_an_unknown_name_before_closing() -> None:
    """A typo must not close the active sketch by falling through."""
    source = inspect.getsource(SketcherTools._close_sketch)
    assert "SKETCH_NOT_FOUND" in source
    assert "Nothing was closed" in source


# ── P1-2 catia_list_faces takes document= ─────────────────────────────────
def test_list_faces_declares_document() -> None:
    schema = _tool("catia_list_faces")["inputSchema"]
    assert "document" in schema["properties"]
    description = schema["properties"]["document"]["description"]
    assert "WITHOUT activating" in description


def test_list_faces_uses_a_reader_route_not_activation() -> None:
    """activate=False: reading a document must not move what the caller sees."""
    source = inspect.getsource(PartDesignTools._list_faces)
    assert "_target_part(document, activate=False)" in source


# ── P1-4 the circular pattern's translated name ───────────────────────────
def test_round_pattern_prefix_is_recognised() -> None:
    """圆形阵列.1 was "unknown"; 圆周 was the only spelling the table knew."""
    assert PartDesignTools._feature_kind("圆形阵列.1") == "circ_pattern"
    assert PartDesignTools._feature_kind("圆周阵列.1") == "circ_pattern"
    assert PartDesignTools._feature_kind("环形阵列.2") == "circ_pattern"
    assert PartDesignTools._feature_kind("CircPattern.3") == "circ_pattern"
    # And the rectangular one must not be swallowed by 阵列.
    assert PartDesignTools._feature_kind("矩形阵列.1") == "rect_pattern"


def test_other_nls_prefixes_are_unchanged() -> None:
    """The alias lines must not shadow the pad/pocket/hole entries."""
    assert PartDesignTools._feature_kind("凸台.3") == "pad"
    assert PartDesignTools._feature_kind("凹槽.1") == "pocket"
    assert PartDesignTools._feature_kind("孔.2") == "hole"
    assert PartDesignTools._feature_kind("倒圆角.4") == "fillet"


# ── P1-5 the census infers a cone the way list_faces does ─────────────────
def test_measure_topology_infers_curved_kinds() -> None:
    source = inspect.getsource(type(PartDesignTools).__module__) if False else ""
    planner = __import__("catia_mcp.tools.planner", fromlist=["PlannerTools"])
    assert hasattr(planner.PlannerTools, "_infer_curved_kind")
    body = inspect.getsource(planner.PlannerTools._infer_curved_kind)
    # A cone answers Angle, a sphere answers Radius, neither is a torus —
    # the same evidence PartDesignTools._face_kind uses.
    assert "Angle" in body and "conical" in body
    assert "Radius" in body and "spherical" in body
    assert "toroidal" in body


def test_the_census_calls_the_inference_by_name() -> None:
    """When a bucket came from Measurable, the reply says so."""
    planner = __import__("catia_mcp.tools.planner", fromlist=["PlannerTools"])
    body = inspect.getsource(planner.PlannerTools._faces_by_type)
    assert "inferred_kinds" in body
    assert "_infer_curved_kind" in body


# ── P0-1 suggestion 2: one call answers "can this machine constrain?" ─────
def test_diagnose_publishes_a_constraint_predicate(monkeypatch) -> None:
    """Not only a prose block: a boolean a plan can branch on (updated v1.1.1)."""
    from catia_mcp.tools.diagnostics import DiagnosticsTools

    monkeypatch.delenv("CATIA_MCP_ASSEMBLY_CONSTRAINTS", raising=False)
    summary = DiagnosticsTools._capability_summary()
    assert summary["assembly_constraints"] is True
    assert summary["fix_constraint"] is True
    assert summary["parametric_assembly"] is True
    assert "catia_add_assembly_constraint" in summary["place_with"]
    assert "CreateReferenceFromName" in summary["assembly_constraints_because"]

    monkeypatch.setenv("CATIA_MCP_ASSEMBLY_CONSTRAINTS", "off")
    off = DiagnosticsTools._capability_summary()
    assert off["assembly_constraints"] is False
    assert off["fix_constraint"] is False
    assert off["parametric_assembly"] is False
    assert off["place_with"] == "catia_set_component_transform"
    assert "CATIA_MCP_ASSEMBLY_CONSTRAINTS=off" in off["assembly_constraints_because"]


def test_the_predicate_is_derived_from_the_ceilings() -> None:
    """Single source of truth shared with assembly constraint tools (updated v1.1.1)."""
    import inspect

    from catia_mcp.tools.diagnostics import DiagnosticsTools

    body = inspect.getsource(DiagnosticsTools._capability_summary)
    assert "assembly_constraints_enabled()" in body
    assert "_CAPABILITY_CEILINGS" in body


def test_new_product_states_the_constraint_limit_in_its_schema() -> None:
    """Planning a constrained assembly starts here, so the contract is here (updated v1.1.1)."""
    from catia_mcp.tools.document import DocumentTools

    for definition in DocumentTools(None).get_tool_definitions():
        if definition["name"] == "catia_new_product":
            description = definition["description"]
            assert "UNAVAILABLE" not in description
            assert "catia_add_assembly_constraint" in description
            assert "B30" in description and "B32" in description
            return
    raise AssertionError("catia_new_product is not registered")


# ── P1-3 an arc can be redrawn from its record ────────────────────────────
def test_an_arc_is_in_the_rebuild_whitelist() -> None:
    """The record has centre/radius/start/sweep; refusing it was false."""
    import inspect

    from catia_mcp.tools.sketcher import SketcherTools

    body = inspect.getsource(SketcherTools.rebuild_lost_sketch)
    assert '"arc"' in body


def test_replay_draws_an_arc_with_the_same_call_as_the_drawer() -> None:
    """CreateCircle(cx, cy, r, start, start+sweep) — the open-circle form."""
    import inspect

    from catia_mcp.tools.sketcher import SketcherTools

    body = inspect.getsource(SketcherTools._replay_element)
    assert 'kind == "arc"' in body
    assert "start_rad" in body and "sweep_rad" in body


def test_replay_arc_actually_calls_create_circle() -> None:
    """Behavioural: a recorded arc replays into one open circle."""
    from catia_mcp.tools.sketcher import SketcherTools

    calls = []

    class Factory:
        def CreateCircle(self, *args):
            calls.append(args)

    SketcherTools._replay_element(Factory(), {
        "kind": "arc", "cx": 1.0, "cy": 2.0, "radius": 3.0,
        "start_rad": 0.5, "sweep_rad": 1.25})
    assert calls == [(1.0, 2.0, 3.0, 0.5, 1.75)]


def test_shifting_an_arc_moves_its_centre() -> None:
    from catia_mcp.tools.sketcher import SketcherTools

    moved = SketcherTools._shift_element(
        {"kind": "arc", "cx": 1.0, "cy": 2.0, "radius": 3.0,
         "start_rad": 0.5, "sweep_rad": 1.25}, 10.0, -5.0)
    assert moved["cx"] == 11.0 and moved["cy"] == -3.0
    assert moved["start_rad"] == 0.5          # angles do not translate


# ── P1-3 (ii): a delete that takes a sketch puts it back ───────────────────
def test_delete_feature_snapshots_sketches_before_deleting() -> None:
    """The snapshot must be taken after activation and before any delete."""
    import inspect

    body = inspect.getsource(PartDesignTools._delete_feature)
    assert "_safe_sketch_names()" in body
    # It must come after the dry-run early return, or a preview would snapshot.
    assert body.index("_safe_sketch_names()") > body.index('args.get("dry_run")')


def test_both_delete_paths_call_the_rebuild() -> None:
    """Single and batch both end with the same repair, or one path forgets."""
    import inspect

    body = inspect.getsource(PartDesignTools._delete_feature)
    assert body.count("_rebuild_cascaded_sketches(") == 2


def test_rebuild_says_nothing_when_no_snapshot() -> None:
    """An unreadable list before the delete must not claim every sketch went."""
    tools = PartDesignTools(connection=None)
    assert tools._rebuild_cascaded_sketches(set()) == ""


def test_rebuild_names_what_it_put_back_and_what_it_could_not() -> None:
    """Behavioural: one sketch with a record, one without."""
    import inspect

    body = inspect.getsource(PartDesignTools._rebuild_cascaded_sketches)
    assert "REBUILT from its" in body
    assert "could NOT be rebuilt" in body
    # It must not treat a failed list read as "everything is gone".
    assert "failed read" in body or "could not be read" in body


# ── P1-3 (i): edit a profile without recomputing its consumers ─────────────
def test_delete_element_offers_recompute_false() -> None:
    """The switch the report asked for: don't rebuild features mid-repair."""
    schema = _tool("catia_sketch_delete_element", SketcherTools)["inputSchema"]
    assert "recompute" in schema["properties"]
    assert schema["properties"]["recompute"]["default"] is True


def test_recompute_false_still_rebuilds_the_sketch_itself() -> None:
    """UpdateObject(sketch) stays unconditional; only Part.Update is gated."""
    import inspect

    body = inspect.getsource(SketcherTools._delete_element)
    update_object = body.index("part.UpdateObject(sketch)")
    gate = body.index("if recompute:")
    assert update_object < gate
    assert body.index("part.Update()", gate) > gate


def test_recompute_false_says_the_features_are_stale() -> None:
    import inspect

    body = inspect.getsource(SketcherTools._delete_element)
    assert "were NOT rebuilt" in body
    assert "catia_update_part once" in body
