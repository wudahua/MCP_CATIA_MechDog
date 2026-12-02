"""0.3.170: the 2026-12-02 report from the grabber project, F-1 / F-2 / F-3.

The three P0s all come from the same place: a fillet was one feature per edge, so
a closed loop of four edges only half built; the over-cut budget assumed a 90
degree edge, so a 37 degree tip was refused at 8.22x; and `propagation='tangency'`
switched the guard off entirely, so a 7.44x removal answered `ok: true`.

Measured on B30 the same day, on scratch documents:

* a 30x30 bottom loop at R3 as ONE feature: 4/4, 10 faces (6 + 4 fillets, no
  corner patches), removal 221.4160 against the four edges' 231.7700 = 0.96x;
* a 37 degree wedge, R4 on a 40 mm apex edge: removed 1114.0957 against a
  90-degree budget of 137.3452 (8.11x, refused) and a 37-degree budget of
  1113.9271 -> kept at 1.00x.
"""

from __future__ import annotations

import pytest

from catia_mcp.results import CodedError

ROUND = 1 - 3.141592653589793 / 4


def _tools():
    from catia_mcp.tools.part_design import PartDesignTools

    return PartDesignTools(connection=None)


class _Part:
    def __init__(self) -> None:
        self.updates = 0
        self.objects = 0

    def Update(self) -> None:
        self.updates += 1

    def UpdateObject(self, feature) -> None:      # noqa: ANN001 - test double
        self.objects += 1


class _Feature:
    def __init__(self, name: str = "倒圆角.1") -> None:
        self.Name = name


# ── F-2: the section is a function of the dihedral ─────────────────────


def test_the_90_degree_section_is_the_report_formula():
    assert _tools()._round_removal_mm3(3.0, 19.0) == pytest.approx(36.6969, abs=1e-4)


def test_a_37_degree_tip_takes_the_section_the_report_computed():
    """R^2 (cot(t/2) - (pi-t)/2) at 37 degrees = 1.677 R^2, 7.8x the 90 case.

    The report's own arithmetic: 16 x (2.925 - 1.248) = 26.83 mm2/mm, x20 = 536.6
    mm3 for the 20 mm edge it measured 564.4 on. Here on 40 mm: 1113.93.
    """
    tools = _tools()
    ninety = tools._round_removal_mm3(4.0, 40.0)
    measured = tools._round_removal_mm3(4.0, 40.0, 37.0)
    assert ninety == pytest.approx(137.3452, abs=1e-4)
    # 1.7407745 x 16 x 40 = 1114.0957 - CATIA's own removal on that wedge was
    # 1114.0957 mm3, so the section is not a fit, it is the geometry.
    assert measured == pytest.approx(1114.0957, abs=0.01)
    assert measured / ninety == pytest.approx(8.11, abs=0.01)


def test_a_seam_edge_has_no_section_and_a_flat_one_has_none_either():
    """180 degrees (coplanar faces) removes nothing - cot(90) = 0 and (pi-pi)/2 = 0."""
    assert abs(_tools()._round_removal_mm3(3.0, 10.0, 180.0)) < 1e-3


def test_the_face_labels_come_out_of_an_edge_label():
    assert _tools()._edge_faces(
        "Edge.9 (L40.0000|Sketch.1;1|Sketch.1;3)") == ["Sketch.1;1", "Sketch.1;3"]
    assert _tools()._edge_faces("Edge.9") == []


def test_without_an_angle_the_budget_is_the_90_degree_one():
    tools = _tools()
    tools._edge_dihedral_deg = lambda part, label: None      # type: ignore[assignment]
    budget, angle = tools._refined_budget_mm3(
        object(), "Edge.9 (L40.0000|Sketch.1;1|Sketch.1;3)", 4.0)
    assert budget == pytest.approx(137.3452, abs=1e-4)
    assert angle is None


# ── F-1: one feature for the whole set ─────────────────────────────────


def test_the_batch_builds_one_feature_and_updates_it_once():
    tools = _tools()
    tools._solid_volume_mm3 = lambda part, body=None: 18000.0   # type: ignore[assignment]
    part = _Part()
    done: list = []

    def build_all(refs):                    # noqa: ANN001 - test double
        done.append(len(refs))
        return _Feature()

    names = [f"Edge.{i} (L30.0000|Sketch.1;{i}|Pad.1;1)" for i in (2, 5, 8, 11)]
    reply = tools._apply_fillets(
        3.0, names, ["r"] * 4, part=part, body=object(),
        estimates=[57.94] * 4, build_all=build_all)

    assert "4/4 edge(s) done" in reply
    assert done == [4], "all four references go into ONE feature"
    assert part.objects == 1 and part.updates == 0, \
        "one feature is updated by object, not a whole-document rebuild"


def test_a_failed_single_feature_falls_back_to_one_edge_at_a_time():
    tools = _tools()
    tools._solid_volume_mm3 = lambda part, body=None: 18000.0   # type: ignore[assignment]
    tools._remove_created = lambda features: None               # type: ignore[assignment]
    part = _Part()
    built: list = []

    def build_all(refs):                    # noqa: ANN001 - test double
        raise RuntimeError("方法 UpdateObject 失败")

    def add(ref):                           # noqa: ANN001 - test double
        built.append(ref)
        return _Feature()

    names = ["Edge.2 (L30.0000|Sketch.1;4|Pad.1;1)",
             "Edge.5 (L30.0000|Sketch.1;3|Pad.1;1)"]
    reply = tools._apply_fillets(
        3.0, names, ["r1", "r2"], add=add, part=part, body=object(),
        estimates=[57.94, 57.94], sequential_retry=True, build_all=build_all)

    assert built == ["r1", "r2"], "the per-edge route is the fallback"
    assert "2/2 edge(s) done after a one-at-a-time retry" in reply


# ── F-3: tangency no longer answers ok:true to a runaway ───────────────


def test_a_tangency_chain_that_runs_away_is_refused_with_its_own_code():
    """7.44x answered `ok: true` before this: the caller broke a part unknowingly."""
    tools = _tools()
    # before, the batch's after, then the retry's before/after
    volumes = [590169.3, 588572.6, 590169.3, 588572.6]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]
    tools._remove_created = lambda features: None                     # type: ignore[assignment]
    tools._refined_budget_mm3 = lambda part, label, radius: (214.6018, None)  # type: ignore[assignment]

    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(
            10.0, ["Edge.105 (L10.0000|Pad.1;1|Sketch.1;3)"], ["ref"],
            add=lambda ref: _Feature(), part=_Part(), body=object(),
            estimates=[214.6018], chain_mode=True)

    assert caught.value.code == "CHAIN_PROPAGATED"
    assert caught.value.modified is False
    assert "7.44x" in str(caught.value)


def test_a_minimal_overcut_keeps_its_own_code():
    tools = _tools()
    volumes = [1000.0, 100.0, 1000.0, 100.0]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]
    tools._remove_created = lambda features: None                     # type: ignore[assignment]
    tools._refined_budget_mm3 = lambda part, label, radius: (19.3142, None)  # type: ignore[assignment]

    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(
            3.0, ["Edge.9 (L10.0000|Sketch.1;1|Pad.1;1)"], ["ref"],
            add=lambda ref: _Feature(), part=_Part(), body=object(),
            estimates=[19.3142])

    assert caught.value.code == "FILLET_OVERCUT"


def test_the_angle_that_saved_the_call_is_published():
    tools = _tools()
    volumes = [13563.9729, 12449.8772]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]
    tools._refined_budget_mm3 = lambda part, label, radius: (1113.9271, 37.0034)  # type: ignore[assignment]

    reply = tools._apply_fillets(
        4.0, ["Edge.9 (L40.0000|Sketch.1;1|Sketch.1;3)"], ["ref"],
        add=lambda ref: _Feature(), part=_Part(), body=object(),
        estimates=[137.3452], sequential_retry=False)

    assert "1/1 edge(s) done" in reply
    assert "1.00x" in reply
    assert "37.0°" in reply, "the reply has to say which angle it used"
    assert "90°" in reply, "and that the 90 degree estimate would have refused"
