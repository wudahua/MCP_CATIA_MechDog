"""P1-5 of the 2026-12-16 report: a settable joined-gap threshold.

The TXT's arc endpoints are rounded to 3 decimals, so 4 corners of P05 had a
0.001 mm gap: catia_pad answered SKETCH_HAS_OPEN_CURVES, though the report's
P07 (0.0002 mm gap) was closed by CATIA at update by itself. `JUNCTION_TOL`
(1e-3 mm) is the guard's default; `open_tolerance_mm` on catia_pad and
catia_pocket now sets it per call, so a caller with rounded coordinates can
send the profile to CATIA instead of redrawing the sketch by hand.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.results import ArgumentRejected, PreconditionRejected
from catia_mcp.tools.part_design import PartDesignTools


def _tools(elements: list[dict]):
    conn = SimpleNamespace(
        sketch_outlines={"P.CATPart::草图.1": {"elements": elements}},
        active_document=SimpleNamespace(Name="P.CATPart"),
    )
    return PartDesignTools(conn)


def _sketch():
    return SimpleNamespace(Name="草图.1")


def _line(x1, y1, x2, y2):
    return {"kind": "line", "x1": x1, "y1": y1, "x2": x2, "y2": y2}


# ── schema ───────────────────────────────────────────────────────────────
def _schema(name: str) -> dict:
    for d in PartDesignTools(connection=None).get_tool_definitions():
        if d["name"] == name:
            return d["inputSchema"]["properties"]
    raise AssertionError(name)


def test_pad_and_pocket_offer_open_tolerance_mm() -> None:
    for tool in ("catia_pad", "catia_pocket"):
        props = _schema(tool)
        assert "open_tolerance_mm" in props, tool
        assert "0.001" in props["open_tolerance_mm"]["description"]


# ── the threshold actually drives the guard ──────────────────────────────
def _gap_profile(gap: float = 0.0015):
    # a square whose last corner stops `gap` mm short of closing
    return [_line(0, 0, 10, 0), _line(10, 0, 10, 10),
            _line(10, 10, 0, 10), _line(0, 10, 0, gap)]


def test_default_threshold_refuses_a_0015mm_gap() -> None:
    tools = _tools(_gap_profile())
    with pytest.raises(PreconditionRejected) as caught:
        tools._refuse_open_curves(_sketch(), allow=False)
    text = str(caught.value)
    assert "open_tolerance_mm" in text        # the way out is named
    assert "SKETCH_HAS_OPEN_CURVES" in text or "free endpoint" in text


def test_a_raised_threshold_lets_the_same_profile_through() -> None:
    tools = _tools(_gap_profile())
    tools._refuse_open_curves(_sketch(), allow=False, tol=0.002)   # no raise


def test_a_wider_gap_still_refuses_under_the_raised_threshold() -> None:
    tools = _tools(_gap_profile(0.01))
    with pytest.raises(PreconditionRejected):
        tools._refuse_open_curves(_sketch(), allow=False, tol=0.002)


def test_the_message_names_the_threshold_in_use() -> None:
    tools = _tools(_gap_profile())
    with pytest.raises(PreconditionRejected) as caught:
        tools._refuse_open_curves(_sketch(), allow=False, tol=0.0005)
    assert "0.0005 mm or less counts as JOINED" in str(caught.value)


# ── argument parsing ──────────────────────────────────────────────────────
def test_open_tolerance_rejects_a_non_number() -> None:
    with pytest.raises(ArgumentRejected, match="open_tolerance_mm"):
        PartDesignTools._open_tolerance({"open_tolerance_mm": "wide"})


def test_open_tolerance_rejects_zero_or_negative() -> None:
    for value in (0, -1):
        with pytest.raises(ArgumentRejected, match="open_tolerance_mm"):
            PartDesignTools._open_tolerance({"open_tolerance_mm": value})


def test_open_tolerance_defaults_to_none() -> None:
    assert PartDesignTools._open_tolerance({}) is None
    assert PartDesignTools._open_tolerance({"open_tolerance_mm": 0.002}) == 0.002


def test_all_three_call_sites_pass_the_tolerance() -> None:
    from pathlib import Path

    pkg_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools" / "part_design"
    body = "\n".join(p.read_text(encoding="utf-8") for p in sorted(pkg_dir.glob("*.py")))
    assert body.count("self._open_tolerance(args))") == 3
