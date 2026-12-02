"""0.3.131 - the 2026-11-13 report's two remaining items (P1-5, P2-3).

P1-5 asked for `list_edges(coords=true, samples=N)`. What was on file here said
"a topological edge cannot be sampled"; measured on B30 2026-11-15 that is true
only of a CLOSED rim, so the tool now does it and the tests below hold the part
that is answerable without CATIA: the arguments are refused before a session is
opened, and the rule the reply states is the rule the code implements.

P2-3 asked for `crop=`. There is no capture region on this build and no image
decoder in this server, so what exists is `zoom=` - and a zoom that cannot work
is refused before anything is captured.
"""

from __future__ import annotations

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.export import ExportTools
from catia_mcp.tools.part_design import PartDesignTools


class _Conn:
    """A connection that fails loudly if anything tries to reach CATIA."""

    def __init__(self) -> None:
        self.touched = False

    def ensure_connected(self):
        self.touched = True
        raise AssertionError("ensure_connected was called before the argument check")

    @property
    def active_document(self):
        self.touched = True
        raise AssertionError("the document was touched before the argument check")


def _edges() -> tuple[PartDesignTools, _Conn]:
    conn = _Conn()
    tools = PartDesignTools.__new__(PartDesignTools)
    tools.conn = conn
    return tools, conn


def _export() -> tuple[ExportTools, _Conn]:
    conn = _Conn()
    tools = ExportTools.__new__(ExportTools)
    tools.conn = conn
    return tools, conn


# ── P1-5: samples ────────────────────────────────────────────────────────────


def test_two_points_is_the_smallest_sample_and_one_is_refused():
    """One point describes nothing - it is not "the edge in less detail"."""
    tools, conn = _edges()
    with pytest.raises(ArgumentRejected) as error:
        tools.execute("catia_list_edges", {"samples": 1})
    assert error.value.code == "BAD_ARGUMENT"
    assert "two points" in str(error.value)
    assert conn.touched is False, "a typo must not need a session"


def test_a_sample_count_that_is_not_a_number_is_refused_by_name():
    tools, conn = _edges()
    with pytest.raises(ArgumentRejected) as error:
        tools.execute("catia_list_edges", {"samples": "every"})
    assert "samples" in str(error.value)
    assert conn.touched is False


def test_more_than_fifty_points_per_edge_is_refused_before_reading():
    """Every point is a real object and a rebuild of its own."""
    tools, conn = _edges()
    with pytest.raises(ArgumentRejected) as error:
        tools.execute("catia_list_edges", {"samples": 51})
    assert "50" in str(error.value)
    assert conn.touched is False


def test_zero_samples_is_the_default_and_still_means_no_samples():
    """samples=0 must reach the listing, not be mistaken for a bad argument."""
    tools, conn = _edges()

    seen: dict[str, object] = {}

    def _capture(*args):
        seen["args"] = args
        raise RuntimeError("reached the listing")

    tools._list_edges = _capture  # type: ignore[assignment]
    with pytest.raises(RuntimeError):
        tools.execute("catia_list_edges", {"samples": 0})
    assert seen["args"][-1] == 0, "samples=0 must arrive as 0, not be dropped"


def test_the_sample_schema_says_which_edges_refuse_and_where_it_was_measured():
    tools, _conn = _edges()
    definition = [tool for tool in tools.get_tool_definitions()
                  if tool["name"] == "catia_list_edges"][0]
    samples = definition["inputSchema"]["properties"]["samples"]
    text = samples["description"]
    assert samples["maximum"] == 50
    assert "samples_unavailable" in text, "the refusal has to be announced"
    assert "0/2" in text and "18/18" in text, "the measurement is the claim"


def test_coords_and_samples_are_two_different_questions():
    """Points that LOCATE an edge, versus points that REBUILD it.

    Since 0.3.171 `coords` answers two points per edge (the one nearest the body
    and the edge's own middle), because one of them can land on a shared vertex.
    `samples` is the N-point rebuild and stays a different question.
    """
    tools, _conn = _edges()
    definition = [tool for tool in tools.get_tool_definitions()
                  if tool["name"] == "catia_list_edges"][0]
    props = definition["inputSchema"]["properties"]
    assert "point_at_mid" in props["coords"]["description"]
    assert "samples" in props["coords"]["description"]
    assert "rebuild" in props["samples"]["description"]


# ── P2-3: zoom instead of crop ───────────────────────────────────────────────


@pytest.mark.parametrize("value", [0, -1, 0.01, 25, "close"])
def test_a_zoom_that_cannot_be_a_magnification_is_refused(value):
    tools, conn = _export()
    with pytest.raises(ArgumentRejected) as error:
        tools.execute("catia_screenshot", {"file_path": "x.jpg", "zoom": value})
    assert error.value.code == "BAD_ARGUMENT"
    assert conn.touched is False, "a typo must not open a session"


def test_the_screenshot_schema_states_what_it_cannot_do():
    """0.3.151 turned two of the three "cannot"s into "can"s, and one stands.

    The old assertion here was `"NO 'crop'" in description`, which 0.3.151 made
    false: `crop=[x,y,w,h]` exists now (Pillow is on the box). What survives is
    the part CATIA really does not expose - no switch for the specification tree
    and none for the axis triad - so the schema has to keep saying that, and has
    to say what the crop needs.
    """
    tools, _conn = _export()
    definition = [tool for tool in tools.get_tool_definitions()
                  if tool["name"] == "catia_screenshot"][0]
    description = definition["description"]
    properties = definition["inputSchema"]["properties"]
    assert "crop" in properties, "it exists; the schema has to say so"
    assert "Pillow" in properties["crop"]["description"]
    assert "specification tree" in description
    assert "neither can be suppressed" in description
    assert "zoom" in properties
    zoom = properties["zoom"]
    assert "24 668" in zoom["description"], "the pixel measurement is the evidence"
    assert "RESTORED" in zoom["description"], "the camera has to be put back"
    # The size is no longer advisory-only: it is honoured by resizing the window,
    # and the number that proved it is in the description.
    assert "1600x900" in description

# ── a zero-millisecond reading is a reading (found by CI, 2026-11-15) ────────


def test_a_zero_ms_warm_reading_is_still_a_previous_call():
    """`if previous:` treated 0.0 ms as "there was no previous call".

    CI's Python 3.10 runner returned a warm call faster than the clock could
    resolve, and the reply then said "There is no earlier warm call on this
    document in this session yet" about one that had just happened. The branch is
    now `is None` for absence and a separate sentence for 0 ms, which quotes no
    percentage because it would be a division by zero dressed as a measurement.
    """
    from catia_mcp.regime import SessionBooks

    books = SessionBooks()
    common = {"book": "box", "route": "box.assembly", "measured": True,
              "parts_total": 1, "doc_key": "ASM.CATProduct", "scope": ("all",)}
    # A COLD call does not store its timing - that is the first warm call's whole
    # point ("no earlier warm call"). So the 0 ms reading has to be the SECOND
    # warm call, which is the sequence CI hit.
    books.describe(session_first=1, elapsed_ms=12.5, **common)
    books.describe(session_first=0, elapsed_ms=0.0, **common)
    note = books.describe(session_first=0, elapsed_ms=6.0, **common)["elapsed_note"]
    assert "previous warm call on this document" in note
    assert "no earlier warm call" not in note
    assert "below this timer's resolution" in note
    assert "%" not in note, "a percentage against 0 ms is not a measurement"

    # And the ordinary case still quotes a delta.
    books2 = SessionBooks()
    books2.describe(session_first=1, elapsed_ms=10.0, **common)
    books2.describe(session_first=0, elapsed_ms=4.0, **common)
    delta = books2.describe(session_first=0, elapsed_ms=6.0, **common)["elapsed_note"]
    assert "(+2.0 ms, +50.0 %)" in delta


def test_no_previous_call_is_still_reported_as_no_previous_call():
    from catia_mcp.regime import SessionBooks

    books = SessionBooks()
    books.describe(book="box", route="box.part", measured=True, parts_total=1,
                   session_first=1, doc_key="P.CATPart", elapsed_ms=9.0,
                   scope=("all",))
    note = books.describe(book="box", route="box.part", measured=True,
                          parts_total=1, session_first=0, doc_key="OTHER.CATPart",
                          elapsed_ms=3.0, scope=("all",))["elapsed_note"]
    assert "no earlier warm call on this document" in note
