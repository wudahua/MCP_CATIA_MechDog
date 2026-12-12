"""2026-12-11 report P1-1: one refused reference must not lose the whole fillet.

Until 0.3.185 `build_all` added every reference in a bare loop, so the first
`AddObjectToFillet` CATIA refused aborted the feature - and the batch then fell
back to one feature per edge, which on a 1 mm plate at R = half thickness is the
one shape that cannot work. Measured on B30 2026-12-12 on a stadium plate: 0/12
before, 8/12 after, and the eight removed 10.9587 mm3 against 11.0340 mm3 of
estimate (0.99x), i.e. the refusal was never the geometry's.

What is pinned here, offline:

  * an edge listed in `batch_skipped` is neither "done" nor "failed";
  * a shortfall fully explained that way does not raise, even under `strict`;
  * the prose names the edges it did not add, so "8/12 done" is never bare;
  * a real failure still raises, so tolerance cannot turn into silent success.
"""
from __future__ import annotations

import pytest

from catia_mcp.results import CodedError


class _Part:
    """Enough of a Part for _apply_fillets with a single feature."""

    def __init__(self, rebuild_fails: bool = False):
        self.rebuild_fails = rebuild_fails
        self.updated = []

    def UpdateObject(self, feature):
        self.updated.append(feature)
        if self.rebuild_fails:
            raise RuntimeError("(0, 'CATIAPart', '方法 UpdateObject 失败', ...)")

    def Update(self):
        pass


class _Feature:
    """Stands in for a CATIAConstRadEdgeFillet with several edges on it."""

    def __init__(self):
        self.added = []


class _Selection:
    """The four members the rollback path touches, and nothing else."""

    def __init__(self):
        self.taken = []

    def Clear(self):
        self.taken = []

    def Add(self, item):
        self.taken.append(item)

    def Delete(self):
        self.taken = []


class _Conn:
    def __init__(self):
        self.hso = _Selection()


def _tools():
    """A tools object whose rollback path can run: it deletes through `hso`."""
    from catia_mcp.tools.part_design import PartDesignTools

    return PartDesignTools(connection=_Conn())


def test_edges_the_chain_covers_are_not_done_and_not_failed():
    tools = _tools()
    feature = _Feature()

    report = tools._apply_fillets(
        0.5, [f"Edge.{index}" for index in range(1, 13)], [object()] * 12,
        add=None, part=_Part(),
        build_all=lambda refs: feature, batch_skipped=[3, 6, 9, 11])

    assert "8/12 edge(s) done" in report
    assert "refused by AddObjectToFillet" in report
    # The four that were not added are NAMED, not counted only.
    for index in (4, 7, 10, 12):
        assert f"Edge.{index}" in report
    # And they are not claimed as done: the applied list stops at eight.
    assert "Edge.4@R0.5" not in report


def test_a_shortfall_explained_by_the_chain_does_not_raise_even_under_strict():
    """`strict` means "all the edges I named", and a chain-covered edge counts.

    Raising here is what a caller cannot act on: re-sending it builds nothing new
    (a second fillet on a covered edge fails and takes the tree with it).
    """
    tools = _tools()

    report = tools._apply_fillets(
        0.5, ["Edge.1", "Edge.2", "Edge.3", "Edge.4"], [object()] * 4,
        add=None, part=_Part(), strict=True,
        build_all=lambda refs: _Feature(), batch_skipped=[3])

    assert "3/4 edge(s) done" in report
    assert "Edge.4" in report


def test_a_real_failure_still_raises():
    """Tolerance must not swallow a refusal that is about the edge itself."""
    tools = _tools()

    def build_all(refs):
        raise RuntimeError("(0, 'CATIAConstRadEdgeFillet', '方法 "
                           "AddObjectToFillet 失败', ...)")

    def add(ref):
        raise RuntimeError("(0, 'CATIAPart', '方法 UpdateObject 失败', ...)")

    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(2.0, ["Edge.1", "Edge.2"], ["a", "b"],
                             add=add, part=_Part(), build_all=build_all)

    error = caught.value
    assert error.code in ("EDGES_REJECTED", "PARTIAL_EDGES_FAILED")
    assert error.data["done"] == 0
    assert error.data["requested"] == 2


def test_a_feature_that_will_not_rebuild_still_falls_back():
    """The tolerant accumulation is not allowed to hide a failed rebuild."""
    tools = _tools()
    calls = []

    def add(ref):
        calls.append(ref)
        raise RuntimeError("(0, 'CATIAPart', '方法 UpdateObject 失败', ...)")

    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(2.0, ["Edge.1"], ["a"], add=add,
                             part=_Part(rebuild_fails=True), sequential_retry=True)

    assert calls == ["a"], "the batch was rolled back and the edge retried once"
    assert caught.value.data["done"] == 0


def test_the_skip_list_is_only_read_on_the_single_feature_path():
    """A per-edge path has no single feature to skip a reference from.

    Without this, a stale `batch_skipped` from a previous call could mark edges as
    chain-covered in a call that never built a batch at all.
    """
    tools = _tools()

    report = tools._apply_fillets(
        1.0, ["Edge.1", "Edge.2"], ["a", "b"],
        add=lambda ref: _Feature(), part=_Part(), build_all=None,
        batch_skipped=[0, 1])

    assert "2/2 edge(s) done" in report
    assert "refused by AddObjectToFillet" not in report
