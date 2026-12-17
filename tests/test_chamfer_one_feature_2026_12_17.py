"""2026-12-17 report, issue 3: a chamfer batch is ONE feature, not one per edge.

The report's P06 wedge key asked for 0.25 chamfers on 13 edges; the batch
retried one edge at a time and built 3/13 - adjacent edges that share a corner
refuse as separate features. The fellet side has known that since 0.3.170
(``AddObjectToFillet``); the chamfer side never called the equivalent
``Chamfer.AddElementToChamfer``.

Measured on B30 2026-12-17 on a 20x20x10 box, 12 edges, 0.25 x 45 deg:
the tool before this change answered 4/12 and left 4 chamfer features; with one
feature (AddNewChamfer on edge 1 + AddElementToChamfer for the other 11) it is
12/12, one 倒角.1 node, and removed 6.1667 mm3 against 6.25 analytic.

Pinned offline here:
  * all edges go into ONE AddNewChamfer feature and the rest are appended;
  * the reply says N/N done with a single feature;
  * when the single-feature build fails, the one-at-a-time retry still runs;
  * a chain-covered edge (refused by AddElementToChamfer) is neither done nor
    failed and the prose names AddElementToChamfer, not AddObjectToFillet.
"""
from __future__ import annotations

import pytest

from catia_mcp.tools.part_design import PartDesignTools


class _Feature:
    def __init__(self, name: str = "倒角.1"):
        self.Name = name
        self.Mode = 1
        self.elements: list[object] = []
        self.refuse: set[int] = set()

    def AddElementToChamfer(self, ref):
        if id(ref) in self.refuse:
            raise RuntimeError("(0, 'CATIAChamfer', '方法 AddElementToChamfer 失败')")
        self.elements.append(ref)


class _ShapeFactory:
    def __init__(self, fail_seed: bool = False):
        self.fail_seed = fail_seed
        self.chamfer_calls: list[tuple] = []
        self.feature = _Feature()

    def AddNewChamfer(self, ref, propagation, mode, orientation, length, sixth):
        if self.fail_seed:
            raise RuntimeError("(0, 'CATIAShapeFactory', '方法 AddNewChamfer 失败')")
        self.chamfer_calls.append((ref, propagation, mode, orientation, length, sixth))
        return self.feature


class _Part:
    def __init__(self, sf: _ShapeFactory):
        self.ShapeFactory = sf
        self.updates: list[object] = []

    def UpdateObject(self, feature):
        self.updates.append(feature)

    def Update(self):
        pass


class _Selection:
    def Clear(self):
        pass


class _Conn:
    def __init__(self, part: _Part):
        self._part = part
        self.hso = _Selection()

    def ensure_connected(self):
        pass

    def get_active_part(self):
        return self._part

    def refresh_display(self):
        pass


def _tools(part: _Part) -> PartDesignTools:
    tools = PartDesignTools(_Conn(part))
    tools._prepare_body = lambda p: "Body"
    tools._mass_probe = lambda p, b: (4000.0, None, None)
    volumes = iter([4000.0, 3993.8333, 4000.0, 3993.8333])
    tools._solid_volume_mm3 = lambda p, b=None: next(volumes, 3993.8333)
    tools._body_feature_names = lambda b: []
    return tools


def _resolve(body, specs, lengths_out=None):
    if lengths_out is not None:
        lengths_out.extend([20.0, 20.0, 10.0][:len(specs)])
    return ["Edge.1", "Edge.2", "Edge.3"], ["r1", "r2", "r3"]


def test_chamfer_batch_builds_one_feature_holding_every_edge():
    sf = _ShapeFactory()
    part = _Part(sf)
    tools = _tools(part)
    tools._resolve_edge_specs = _resolve

    reply = tools._chamfer_many(0.25, 45, ["e1", "e2", "e3"])

    assert len(sf.chamfer_calls) == 1, "one feature, not one per edge"
    assert sf.feature.elements == ["r2", "r3"], "the rest are added to it"
    assert "3/3 edge(s) done" in reply
    assert part.updates == [sf.feature], "one UpdateObject"


def test_a_chain_covered_chamfer_edge_is_named_with_the_right_call():
    sf = _ShapeFactory()
    sf.feature.refuse = {id("r2")}
    part = _Part(sf)
    tools = _tools(part)
    tools._resolve_edge_specs = _resolve

    reply = tools._chamfer_many(0.25, 45, ["e1", "e2", "e3"])

    assert "2/3 edge(s) done" in reply
    assert "AddElementToChamfer" in reply
    assert "AddObjectToFillet" not in reply


def test_when_the_one_feature_cannot_start_the_retry_still_runs(monkeypatch):
    sf = _ShapeFactory(fail_seed=True)
    part = _Part(sf)
    tools = _tools(part)
    tools._resolve_edge_specs = _resolve

    # The fallback calls `add(ref)` per edge, which is AddNewChamfer again -
    # let it succeed on the retry so the fallback is what is being observed.
    state = {"calls": 0}

    def flaky(ref, propagation, mode, orientation, length, sixth):
        state["calls"] += 1
        # the three single-feature seeds all refuse; the one-at-a-time retry
        # that follows succeeds
        if state["calls"] <= 3:
            raise RuntimeError("(0, 'CATIAShapeFactory', '方法 AddNewChamfer 失败')")
        sf.chamfer_calls.append((ref, propagation, mode, orientation, length, sixth))
        return sf.feature

    sf.AddNewChamfer = flaky

    reply = tools._chamfer_many(0.25, 45, ["e1", "e2", "e3"])

    assert "after a one-at-a-time retry" in reply
    assert "3/3 edge(s) done" in reply
