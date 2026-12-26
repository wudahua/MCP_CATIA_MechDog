"""0.3.166: the 2026-12-02 (0.3.165) report, item by item.

The core finding is not a wrong number in a field - it is a reply that says the
fillet was made. On the reporter's own P01_fork, R3 on a 10 mm edge whose upper
end lands on an R15 tangency seam removed **165.5690 mm3** where the edge can
account for **19.3142** (8.57x, i.e. 85.7 mm of edge), and the tool answered
`Fillet created` with `isError=false`. The reporter only found it by subtracting
volumes by hand.

What is pinned here, in the order the report raised it:

* §2 the two propagation values CATIA actually has (PartTypeLib.tlb:
  catMinimalFilletEdgePropagation = 0, catTangencyFilletEdgePropagation = 1),
  neither of which means "this edge only" - and the measured guard that rolls an
  over-cut back instead of reporting it;
* §3 the anchor reply quotes the fingerprint and explains a gap that equals a
  fillet radius instead of leaving the caller to guess;
* §5 a vertex box that cannot hold the solid is not an envelope;
* §6 the face-type census the report asked for, as a fingerprint that survives a
  kernel change;
* §7.1 the messages name the argument that was actually in the call;
* §1 the entry point says which interpreter it is, before importing anything.
"""

from __future__ import annotations

import json

import pytest

from catia_mcp.results import ArgumentRejected, CodedError


def _tools():
    from catia_mcp.tools.part_design import PartDesignTools

    return PartDesignTools(connection=None)


class _Part:
    """Enough of a Part for _apply_fillets: one rebuild, no topology."""

    def __init__(self) -> None:
        self.updates = 0

    def Update(self) -> None:
        self.updates += 1

    def UpdateObject(self, feature) -> None:  # noqa: ANN001 - test double
        self.updates += 1


# ── §2: the propagation enum, told the truth ────────────────────────────


def test_propagation_none_is_minimal_and_tangency_is_one():
    """0.3.165's docstring said 0 = "only the given edges". It does not.

    Read from PartTypeLib.tlb on B30 2026-12-02: the enum has exactly two
    values, 0 = catMinimalFilletEdgePropagation and 1 =
    catTangencyFilletEdgePropagation. 'none' survives as an alias so no script
    starts failing over a name, but it no longer promises a mode the API lacks.
    """
    tools = _tools()
    assert tools._propagation({"propagation": "minimal"}) == 0
    assert tools._propagation({"propagation": "none"}) == 0
    assert tools._propagation({"propagation": "tangency"}) == 1
    assert tools._propagation({}) == 0


def test_the_chamfer_enum_is_the_other_way_round_and_says_so():
    """catTangencyChamfer = 0, catMinimalChamfer = 1 - the code comment that
    claimed tangency for its argument 1 was reading its own parameter backwards.
    """
    tools = _tools()
    assert tools._propagation({"propagation": "minimal"}, kind="chamfer") == 1
    assert tools._propagation({"propagation": "tangency"}, kind="chamfer") == 0


def test_an_invented_propagation_refuses_instead_of_choosing_a_mode():
    tools = _tools()
    with pytest.raises(ArgumentRejected) as caught:
        tools._propagation({"propagation": "nope"})
    assert caught.value.stage == "validate"
    assert "this edge only" in str(caught.value)


def test_the_analytic_removal_is_the_report_formula():
    """(1 - pi/4) * R^2 * L, the column the report computed by hand."""
    tools = _tools()
    assert tools._round_removal_mm3(3.0, 10.0) == pytest.approx(19.3142, abs=1e-4)
    assert tools._round_removal_mm3(3.0, 19.0) == pytest.approx(36.6969, abs=1e-4)
    assert tools._round_removal_mm3(3.0, None) is None


def test_eight_point_five_times_is_an_over_cut_and_one_point_three_is_not():
    tools = _tools()
    budget = tools._round_removal_mm3(3.0, 10.0)
    assert tools._is_overcut(165.5690, budget) is True
    # 1.34x is the legitimate "the fillet ran into its own end face" measured on
    # the same part, and refusing it would be as expensive as letting 8.6x pass.
    assert tools._is_overcut(1.34 * budget, budget) is False
    # Nothing to compare against, or nothing big enough to tell apart from noise.
    assert tools._is_overcut(1000.0, None) is False
    assert tools._is_overcut(0.2, budget) is False


def test_a_concave_fillet_that_adds_material_is_checked_by_size_not_sign():
    """A concave fillet ADDS material, and an over-cut there is still one.

    Measured on a plate 2026-12-02: R15 on a ceiling corner answered -1668.4975
    mm3, i.e. material put back. The guard compared the SIGNED difference, so
    ``removed > 3 x budget`` was false for every concave fillet - one that added
    ten times what its edges could explain would have been reported as done. The
    same defect as the 8.57x over-cut, on the other sign.
    """
    tools = _tools()
    budget = tools._round_removal_mm3(15.0, 28.0)
    assert tools._is_overcut(-1668.4975, budget) is False   # 1.23x, legitimate
    assert tools._is_overcut(-10 * budget, budget) is True  # the hole, closed
    assert tools._is_overcut(-0.2, budget) is False         # under the floor


def test_a_fillet_that_adds_material_says_added_not_removed():
    tools = _tools()
    volumes = [44608.0, 46276.4975]      # the body GREW: a concave R15
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]

    reply = tools._apply_fillets(
        15.0, ["Edge.1 (L28.0000|Pocket.1;2|Sketch.2;4)"], ["ref"],
        add=lambda ref: "feature", part=_Part(), body=object(),
        estimates=[1351.9916])

    assert "1/1 edge(s) done" in reply
    assert "added 1668.4975 mm3" in reply
    assert "1.23x" in reply
    assert "removed -" not in reply, "a signed number is not a sentence"


def test_a_concave_over_cut_is_rolled_back_like_any_other():
    tools = _tools()
    removed: list = []
    tools._remove_created = lambda features: removed.extend(features)  # type: ignore[assignment]
    budget = 1351.9916
    volumes = [44608.0, 44608.0 + 10 * budget, 44608.0, 44608.0 + 10 * budget]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]

    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(
            15.0, ["Edge.1 (L28.0000|Pocket.1;2|Sketch.2;4)"], ["ref"],
            add=lambda ref: "feature", part=_Part(), body=object(),
            estimates=[budget])

    error = caught.value
    assert error.code == "FILLET_OVERCUT"
    assert error.modified is False
    assert error.data["overcut"][0]["ratio"] == pytest.approx(10.0, abs=0.01)
    assert "added 13519.9160 mm3" in str(error)


def test_an_over_cut_batch_is_rolled_back_and_the_offending_edge_named():
    """The reporter's exact shape: one edge, 8.57x, and the body must not move."""
    tools = _tools()
    removed: list = []
    tools._remove_created = lambda features: removed.extend(features)  # type: ignore[assignment]
    # before, after-the-batch, then after-the-single-edge retry
    volumes = [75132.7352, 74967.1662, 75132.7352, 74967.1662]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]

    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(
            3.0, ["Edge.9 (L10.0000|Sketch.1;6|Pad.1;2)"], ["ref"],
            add=lambda ref: "feature", part=_Part(),
            body=object(), estimates=[19.3142])

    error = caught.value
    assert error.code == "FILLET_OVERCUT"
    assert error.modified is False, "the only feature was rolled back"
    record = error.data["overcut"][0]
    assert record["removed_mm3"] == pytest.approx(165.5690, abs=1e-3)
    assert record["predicted_mm3"] == pytest.approx(19.3142, abs=1e-3)
    assert record["ratio"] == pytest.approx(8.572, abs=1e-3)
    assert record["chain_mm"] == pytest.approx(85.7, abs=0.1)
    assert record["edge_length_mm"] == pytest.approx(10.0)
    # Two features were created (the batch, then the retry) and both had to
    # leave the tree: the guard rolls back the one it refused.
    assert removed == ["feature", "feature"]
    assert "85.7 mm of edge" in str(error)
    assert "the edge is 10.0000 mm long" in str(error)


def test_a_fillet_that_stays_within_its_estimate_is_reported_with_the_ratio():
    tools = _tools()
    volumes = [100000.0, 99463.4954]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]

    reply = tools._apply_fillets(
        5.0, ["Edge.1 (L100.0000|Sketch.1;4|Pad.1;2)"], ["ref"],
        add=lambda ref: "feature", part=_Part(),
        body=object(), estimates=[536.5046])

    assert "1/1 edge(s) done" in reply
    assert "removed 536.5046 mm3" in reply
    assert "1.00x" in reply


def test_without_estimates_nothing_is_measured_at_all():
    """The default call keeps its old shape - and its old cost.

    A test double with no Parent would explode the moment a volume were read, so
    this is also the pin that the check is opt-in per path.
    """
    tools = _tools()
    reply = tools._apply_fillets(2.0, ["Edge.1"], ["ref"],
                                add=lambda ref: "feature", part=_Part())
    assert "volume:" not in reply


def test_tangency_is_measured_but_not_refused():
    """propagation='tangency' IS a request for the chain: 25.7x is the answer.

    Measured on the report's part, the same 10 mm edge removed 496.4937 mm3 under
    tangency against 165.5690 under minimal. A guard that refused that would
    refuse the mode itself - so the ratio is published and the feature stays.
    """
    tools = _tools()
    volumes = [75132.7352, 74636.2415]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]

    reply = tools._apply_fillets(
        3.0, ["Edge.9 (L10.0000|Sketch.1;6|Pad.1;2)"], ["ref"],
        add=lambda ref: "feature", part=_Part(), body=object(),
        estimates=[19.3142], enforce=False)

    assert "1/1 edge(s) done" in reply
    assert "496.4937" in reply
    assert "25.71x" in reply


def test_allow_overcut_skips_the_check():
    tools = _tools()
    reply = tools._apply_fillets(
        3.0, ["Edge.9"], ["ref"], add=lambda ref: "feature", part=_Part(),
        body=object(), estimates=[19.3142], allow_overcut=True)
    assert "1/1 edge(s) done" in reply
    assert "volume:" not in reply


def test_allow_overcut_is_only_passed_when_it_is_true():
    """A new keyword breaks every stand-in for _fillet_one/_fillet_many.

    The project's rule since 0.3.152: pass it only when it is set, so the default
    call keeps the three-argument shape the test doubles have.
    """
    import inspect

    source = inspect.getsource(_tools().__class__._fillet_impl)
    assert 'extra = {"allow_overcut": True} if args.get("allow_overcut") else {}' in source
    assert "**extra" in source


# ── §3: what the anchor actually matched ────────────────────────────────


def test_the_anchor_report_quotes_the_fingerprint_not_just_the_index():
    import inspect

    source = inspect.getsource(_tools().__class__._anchors_to_edges)
    assert "({entry['fingerprint']}) @ {best_distance:.4f} mm" in source


def test_a_gap_that_equals_a_fillet_radius_is_explained():
    """§3's 3.0 mm: the sharp edge is gone, the seam is one radius away."""

    class _Shape:
        def __init__(self, name, radius=None):
            self.Name = name
            if radius is not None:
                self.Radius = type("R", (), {"Value": radius})()

    class _Shapes:
        def __init__(self, items):
            self._items = items
            self.Count = len(items)

        def Item(self, i):
            return self._items[i - 1]

    body = type("B", (), {"Shapes": _Shapes([_Shape("倒圆角.18", 3.0),
                                             _Shape("凸台.1")])})()
    hint = _tools()._fillet_gap_hint(
        body, [{"distance_mm": 3.0, "nearest_edge": "Edge.18"}])
    assert "3.0000 mm from every edge" in hint
    assert "'倒圆角.18' at R3" in hint
    assert "in the middle of the round" in hint


def test_a_gap_that_is_not_a_radius_gets_no_hint():
    class _Shapes:
        Count = 0

        def Item(self, i):        # pragma: no cover - never reached
            raise IndexError

    body = type("B", (), {"Shapes": _Shapes()})()
    assert _tools()._fillet_gap_hint(body, [{"distance_mm": 7.5}]) == ""


# ── §5: a box that cannot hold the solid ────────────────────────────────


def _measure_tools():
    from catia_mcp.tools.measurement import MeasurementTools

    return MeasurementTools(connection=None)


class _Measurable:
    def __init__(self, volume_m3: float) -> None:
        self.Volume = volume_m3


class _Spa:
    def __init__(self, volume_m3: float) -> None:
        self._volume = volume_m3

    def GetMeasurable(self, reference):   # noqa: ANN001 - test double
        return _Measurable(self._volume)


class _Doc:
    def __init__(self, volume_m3: float) -> None:
        self._volume = volume_m3

    def GetWorkbench(self, name):         # noqa: ANN001 - test double
        return _Spa(self._volume)


class _BoxedPart:
    def __init__(self, volume_mm3: float) -> None:
        self.Parent = _Doc(volume_mm3 / 1e9)

    def CreateReferenceFromObject(self, body):   # noqa: ANN001 - test double
        return "ref"


def test_the_reported_p06_box_is_impossible_and_says_so():
    """9 vertices (a revolve has none) gave 20x3x6 = 360 mm3 for 40 748.7 mm3."""
    tools = _measure_tools()
    points = [[0, 0, 0], [20, 0, 0], [0, 3, 0], [0, 0, 6], [20, 3, 0],
              [20, 0, 6], [0, 3, 6], [20, 3, 6], [10, 1, 3]]
    verdict = tools._box_short_of_solid(_BoxedPart(40748.7123), object(), points)
    assert verdict is not None
    assert verdict["vertex_box_mm3"] == pytest.approx(360.0)
    assert verdict["solid_volume_mm3"] == pytest.approx(40748.7123)
    assert verdict["dimensions"] == {"x": 20.0, "y": 3.0, "z": 6.0}
    assert "cannot be an envelope" in verdict["why"]


def test_a_box_that_can_hold_the_solid_is_left_alone():
    tools = _measure_tools()
    points = [[0, 0, 0], [10, 0, 0], [0, 10, 0], [0, 0, 10], [10, 10, 10]]
    assert tools._box_short_of_solid(_BoxedPart(1000.0), object(), points) is None


# ── §6: the face-type census ────────────────────────────────────────────


def test_the_census_is_grouped_by_type_with_each_radius():
    from catia_mcp.tools.planner import PlannerTools

    class _Cell:
        def __init__(self, kind: str, radius: float | None = None) -> None:
            self.Type = kind
            self.Reference = self      # GetMeasurable reads back the cell
            self._radius = radius

    class _M:
        def __init__(self, cell) -> None:     # noqa: ANN001 - test double
            if cell._radius is None:
                raise AttributeError("Item.Radius")
            self.Radius = cell._radius

    class _Spa:
        def GetMeasurable(self, reference):   # noqa: ANN001 - test double
            return _M(reference)

    part = type("P", (), {"Parent": type("D", (), {
        "GetWorkbench": lambda self, name: _Spa()})()})()
    cells = ([_Cell("PlanarFace")] * 11 + [_Cell("CylindricalFace", 3.0)] * 12
             + [_Cell("CylindricalFace", 17.0)] * 5
             + [_Cell("CylindricalFace", 15.0)] * 4
             + [_Cell("CylindricalFace", 9.5)] + [_Cell("CylindricalFace", 6.0)] * 2
             + [_Cell("Face", None)])
    census = PlannerTools(connection=None)._faces_by_type(part, cells)

    assert census["planar"] == 11
    assert census["cylindrical"] == {"r=3": 12, "r=17": 5, "r=15": 4,
                                     "r=9.5": 1, "r=6": 2}
    assert census["other"] == {"Face": 1}
    assert census["total"] == 36
    assert "CATIA MERGES tangent faces" in census["note"]


def test_the_radius_is_a_length_in_millimetres_not_metres():
    """Measured: 9.5 on the Ø19 face of P06, 17.0 on the report's R17 arcs.

    SPA's Area is in m2 and its Length in mm; Radius follows Length. 0.3.166's
    first draft multiplied by 1000 and published r=17000.
    """
    import inspect

    from catia_mcp.tools.planner import PlannerTools

    source = inspect.getsource(PlannerTools._faces_by_type)
    assert "Radius) * 1000" not in source
    assert "MILLIMETRES" in source


# ── §7.1: the message names the argument that was really wrong ──────────


def test_an_enum_error_leads_with_the_argument_it_is_about():
    from jsonschema import ValidationError

    from catia_mcp.server import CATIAMCPServer

    error = ValidationError("'iso' is not one of ['front', 'isometric']")
    error.path.append("view") if hasattr(error.path, "append") else None
    message = CATIAMCPServer._invalid_argument_message(error)
    assert message.startswith("'iso'") or message.startswith("view: ")


def test_the_unknown_argument_hint_no_longer_always_says_component():
    import inspect

    from catia_mcp.server import CATIAMCPServer

    source = inspect.getsource(CATIAMCPServer._execute_tool)
    assert '"Drop " + ", ".join(repr(key) for key in sorted(unknown))' in source
    assert 'if "component" in unknown else []' in source


# ── §1: the start says which interpreter it is ──────────────────────────


def test_announce_writes_one_line_that_identifies_the_interpreter(tmp_path,
                                                                 monkeypatch):
    import catia_mcp.cli as cli

    target = tmp_path / "catia_mcp.log"
    monkeypatch.setattr(cli, "LOG_PATH", str(target))
    monkeypatch.setattr(cli, "_ANNOUNCED", False)

    cli.announce("9.9.9")

    text = target.read_text(encoding="utf-8")
    assert "catia-mcp 9.9.9" in text
    assert "python " in text
    assert "executable " in text
    assert "venv " in text
    # Idempotent: both entry points call it and a process announces once.
    cli.announce("9.9.9")
    assert target.read_text(encoding="utf-8").count("catia-mcp 9.9.9") == 1


def test_doctor_refuses_a_venv_whose_home_is_not_the_running_base(tmp_path,
                                                                 monkeypatch,
                                                                 capsys):
    import catia_mcp.cli as cli

    cfg = tmp_path / "pyvenv.cfg"
    cfg.write_text("home = F:\\gone\\vendor\\python\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_pyvenv_cfg", lambda: str(cfg))
    code = cli.doctor("9.9.9")
    out = capsys.readouterr().out
    assert code == 1
    assert "MISMATCH" in out
    assert "pyvenv.cfg" in out


def test_the_docstring_of_a_dict_is_not_a_substitute_for_the_field():
    """`catia_fillet` now declares the two arguments this release added."""
    tools = _tools()
    schema = next(d for d in tools.get_tool_definitions()
                  if d["name"] == "catia_fillet")["inputSchema"]["properties"]
    assert "allow_overcut" in schema
    assert "resolve_only" in schema
    assert schema["propagation"]["enum"] == ["minimal", "none", "tangency"]
    assert "NEITHER of them means 'this edge and no other'" in \
        schema["propagation"]["description"]
