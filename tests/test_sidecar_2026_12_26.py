# -*- coding: utf-8 -*-
"""Offline unit tests for optional session metadata sidecar persistence."""
from __future__ import annotations

import os
import time

from catia_mcp import sidecar
from catia_mcp.connection import CATIAConnection


def test_sidecar_disabled_by_default(monkeypatch):
    monkeypatch.delenv("CATIA_MCP_SIDECAR", raising=False)
    assert sidecar.enabled() is False
    monkeypatch.setenv("CATIA_MCP_SIDECAR", "1")
    assert sidecar.enabled() is True
    monkeypatch.setenv("CATIA_MCP_SIDECAR", "false")
    assert sidecar.enabled() is False


def test_sidecar_roundtrip_restores_all_four_tables(tmp_path):
    doc_path = tmp_path / "Bracket.CATPart"
    doc_path.write_bytes(b"CATIA-PART-PAYLOAD-V1")

    conn = CATIAConnection()
    conn.sketch_outlines["Bracket.CATPart::Sk1"] = {
        "placement": {"base": "xy", "distance": 0.0},
        "elements": [{"kind": "rectangle", "x1": 0, "y1": 0, "x2": 10, "y2": 5}],
    }
    conn.sketch_aliases["Bracket.CATPart::OldSk"] = "Sk1"
    conn.owned_points["Bracket.CATPart::Spline1"] = ["Pt.1", "Pt.2"]
    conn.gsd_shape_notes = {
        "Bracket.CATPart::Ext1": {"kind": "extrude", "profile_closed": True, "profile_convex": False}
    }
    # Another document's data must not be written into Bracket's sidecar
    conn.sketch_outlines["Other.CATPart::Sk9"] = {"elements": []}

    saved = sidecar.save_sidecar(conn, str(doc_path), "Bracket.CATPart")
    assert saved["written"] is True
    assert os.path.isfile(sidecar.sidecar_path(str(doc_path)))
    assert saved["counts"] == {
        "sketch_outlines": 1,
        "sketch_aliases": 1,
        "owned_points": 1,
        "gsd_shape_notes": 1,
        "face_aliases": 0,
    }

    fresh = CATIAConnection()
    loaded = sidecar.load_sidecar(fresh, str(doc_path), "Bracket.CATPart")
    assert loaded["loaded"] is True
    assert loaded["stale"] is False
    assert fresh.sketch_outlines["Bracket.CATPart::Sk1"]["elements"][0]["x2"] == 10
    assert fresh.sketch_aliases["Bracket.CATPart::OldSk"] == "Sk1"
    assert fresh.owned_points["Bracket.CATPart::Spline1"] == ["Pt.1", "Pt.2"]
    assert fresh.gsd_shape_notes["Bracket.CATPart::Ext1"]["profile_convex"] is False
    assert "Other.CATPart::Sk9" not in fresh.sketch_outlines


def test_sidecar_rejects_stale_file_without_touching_connection(tmp_path):
    doc_path = tmp_path / "Lens.CATPart"
    doc_path.write_bytes(b"v1")

    conn = CATIAConnection()
    conn.sketch_outlines["Lens.CATPart::Sk1"] = {"elements": [{"kind": "circle"}]}
    saved = sidecar.save_sidecar(conn, str(doc_path), "Lens.CATPart")
    assert saved["written"] is True

    # Simulate external modification (different size + mtime)
    time.sleep(0.02)
    doc_path.write_bytes(b"v2-modified-externally")

    fresh = CATIAConnection()
    loaded = sidecar.load_sidecar(fresh, str(doc_path), "Lens.CATPart")
    assert loaded["loaded"] is False
    assert loaded["stale"] is True
    assert fresh.sketch_outlines == {}


def test_sidecar_writes_nothing_when_empty(tmp_path):
    doc_path = tmp_path / "Empty.CATPart"
    doc_path.write_bytes(b"empty")
    conn = CATIAConnection()
    res = sidecar.save_sidecar(conn, str(doc_path), "Empty.CATPart")
    assert res == {"written": False, "reason": "empty"}
    assert not os.path.exists(sidecar.sidecar_path(str(doc_path)))


def test_rename_document_entries_migrates_before_sidecar_save(tmp_path):
    doc_path = tmp_path / "Saved.CATPart"
    doc_path.write_bytes(b"CATIA-SAVED")

    conn = CATIAConnection()
    conn.sketch_outlines["Part1.CATPart::Sk1"] = {
        "placement": {"base": "xy", "distance": 0.0},
        "elements": [{"kind": "rectangle", "x1": 0, "y1": 0, "x2": 15, "y2": 8}],
    }
    conn.sketch_aliases["Part1.CATPart::Old"] = "Sk1"
    conn.owned_points["Part1.CATPart::Sp1"] = ["Pt.1"]
    conn.gsd_shape_notes = {"Part1.CATPart::Ext1": {"kind": "extrude", "profile_closed": True, "profile_convex": False}}
    conn.sketch_outlines["Other.CATPart::Sk2"] = {"elements": []}

    moved = sidecar.rename_document_entries(conn, "Part1.CATPart", "Saved.CATPart")
    assert moved == 4
    assert "Part1.CATPart::Sk1" not in conn.sketch_outlines
    assert "Saved.CATPart::Sk1" in conn.sketch_outlines
    assert "Other.CATPart::Sk2" in conn.sketch_outlines

    saved = sidecar.save_sidecar(conn, str(doc_path), "Saved.CATPart")
    assert saved["written"] is True
    fresh = CATIAConnection()
    loaded = sidecar.load_sidecar(fresh, str(doc_path), "Saved.CATPart")
    assert loaded["loaded"] is True
    assert fresh.sketch_outlines["Saved.CATPart::Sk1"]["elements"][0]["x2"] == 15
