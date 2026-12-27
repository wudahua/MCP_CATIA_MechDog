"""Offline tests for v0.6.2 polish items: STL audit cache pre-warming & close_sketch default envelope."""

from __future__ import annotations

import os
import struct
from pathlib import Path
from types import SimpleNamespace

from catia_mcp.tools.measurement.mesh_analysis import warm_audit_mesh_cache
from catia_mcp.tools.sketcher import SketcherTools


def _write_binary_stl(path: Path, triangles: int = 4) -> None:
    header = b"catia-v5-test" + b"\x00" * (80 - len(b"catia-v5-test"))
    chunks = [header, struct.pack("<I", triangles)]
    for i in range(triangles):
        x = float(i)
        chunks.append(
            struct.pack(
                "<12fH",
                0.0, 0.0, 1.0,
                x, 0.0, 0.0,
                x + 1.0, 0.0, 0.0,
                x, 1.0, 0.0,
                0,
            )
        )
    path.write_bytes(b"".join(chunks))


def test_warm_audit_mesh_cache_matches_audit_key(tmp_path: Path) -> None:
    part_file = tmp_path / "Sample.CATPart"
    part_file.write_bytes(b"mock-catpart-bytes" * 20)
    stl_file = tmp_path / "Sample.stl"
    _write_binary_stl(stl_file, triangles=4)

    conn = SimpleNamespace(audit_mesh_cache={})
    warmed = warm_audit_mesh_cache(conn, str(part_file), str(stl_file), max_triangles=4000)
    assert warmed is True

    st = os.stat(part_file)
    expected_key = (
        os.path.normcase(os.path.abspath(str(part_file))),
        int(st.st_mtime_ns),
        int(st.st_size),
        4000,
    )
    assert expected_key in conn.audit_mesh_cache
    assert len(conn.audit_mesh_cache[expected_key]) == 4

    # Calling again with identical file/key is a no-op hit
    assert warm_audit_mesh_cache(conn, str(part_file), str(stl_file), max_triangles=4000) is False


def test_close_sketch_defaults_to_structured_envelope() -> None:
    class _FakeSketch:
        Name = "草图.1"

        def CloseEdition(self):
            return None

    class _FakeDoc:
        Name = "Part1.CATPart"

    fake_part = SimpleNamespace(InWorkObject=None, UpdateObject=lambda _o: None)
    conn = SimpleNamespace(
        active_document=_FakeDoc(),
        active_part=fake_part,
        get_active_part=lambda: fake_part,
        sketch_outlines={},
        ensure_connected=lambda: None,
        refresh_display=lambda: None,
    )
    tools = SketcherTools(conn)
    tools._active_sketch = _FakeSketch()
    tools._profile_ends = [(0.0, 0.0), (10.0, 0.0), (10.0, 0.0), (0.0, 0.0)]
    tools._drawn["Part1.CATPart::草图.1"] = [{"kind": "line", "x1": 0, "y1": 0, "x2": 10, "y2": 0}]

    res = tools.execute("catia_close_sketch", {})
    assert isinstance(res, dict)
    assert res["ok"] is True
    assert res["tool"] == "catia_close_sketch"
    assert res["code"] == "SKETCH_CLOSED"
    assert "Sketch '草图.1' closed." in res["message"]
    assert res["data"]["sketch"] == "草图.1"

    # Legacy plain-text opt-out remains supported
    tools._active_sketch = _FakeSketch()
    tools._profile_ends = [(0.0, 0.0), (10.0, 0.0)]
    legacy = tools.execute("catia_close_sketch", {"structured": False})
    assert isinstance(legacy, str)
    assert "Sketch '草图.1' closed." in legacy
