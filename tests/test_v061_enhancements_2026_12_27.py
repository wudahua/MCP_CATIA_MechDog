"""Regression tests for v0.6.1 enhancements (alias reuse, mesh cache, assembly example)."""

from __future__ import annotations

import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from catia_mcp.connection import CATIAConnection
from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.topo_search import is_face_alias, resolve_face_alias
from tests.test_argument_envelopes import scan_bare_raises
from tests.test_server_gate_offline_tools_2026_12_12 import bare_tools

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_dummy_binary_stl(path: Path, n_tris: int = 4) -> None:
    header = b"catia_mcp_test_stl".ljust(80, b"\x00")
    buf = bytearray(header + struct.pack("<I", n_tris))
    for i in range(n_tris):
        x = float(i)
        buf += struct.pack("<12fH", 0, 0, 1, x, 0, 0, x + 1, 0, 0, x, 1, 0, 0)
    path.write_bytes(bytes(buf))


def test_resolve_face_alias_lookup_order_and_errors() -> None:
    assert is_face_alias("@top_face") is True
    assert is_face_alias("@") is False
    assert is_face_alias("F:planar|A100") is False

    fp_a = "F:planar|A100.000|N0.0000,0.0000,1.0000|C0.000,0.000,10.000|Pad.1"
    fp_b = "F:planar|A200.000|N0.0000,0.0000,1.0000|C0.000,0.000,20.000|Pad.2"
    conn = SimpleNamespace(
        active_document=SimpleNamespace(Name="A.CATPart"),
        face_aliases={
            "A.CATPart::top": fp_a,
            "B.CATPart::top": fp_b,
            "B.CATPart::unique_face": fp_b,
        },
    )

    assert resolve_face_alias(conn, "@top", document_name="B.CATPart") == ("top", fp_b)
    assert resolve_face_alias(conn, "@top") == ("top", fp_a)
    assert resolve_face_alias(conn, "@unique_face") == ("unique_face", fp_b)

    with pytest.raises(ArgumentRejected) as exc_nf:
        resolve_face_alias(conn, "@missing")
    assert exc_nf.value.code == "ALIAS_NOT_FOUND"

    conn_no_active = SimpleNamespace(
        active_document=None,
        face_aliases={"A.CATPart::top": fp_a, "B.CATPart::top": fp_b},
    )
    with pytest.raises(ArgumentRejected) as exc_amb:
        resolve_face_alias(conn_no_active, "@top")
    assert exc_amb.value.code == "ALIAS_AMBIGUOUS"


def test_connection_clears_face_aliases_and_audit_mesh_cache() -> None:
    conn = CATIAConnection()
    conn.face_aliases["P.CATPart::top"] = "F:planar|A100.000|N0,0,1|C0,0,10"
    conn.audit_mesh_cache[("p", 1, 2, 4000)] = [((0, 0, 1), [(0, 0, 0), (1, 0, 0), (0, 1, 0)])]
    cleared = conn.clear_session_handles()
    assert cleared["face_aliases"] == 1
    assert cleared["audit_mesh_cache"] == 1
    assert conn.face_aliases == {}
    assert conn.audit_mesh_cache == {}


def test_assembly_audit_mesh_cache_hits_and_dirty_bypass(tmp_path: Path) -> None:
    part_file = tmp_path / "Pin.CATPart"
    part_file.write_bytes(b"catpart-v1")

    doc = SimpleNamespace(FullName=str(part_file), Name="Pin.CATPart", Saved=True)
    child = SimpleNamespace(
        Name="Pin.1",
        ReferenceProduct=SimpleNamespace(Parent=doc),
        Position=object(),
        Products=SimpleNamespace(Count=0),
    )
    product = SimpleNamespace(Products=SimpleNamespace(Count=1, Item=lambda _i: child))

    conn = CATIAConnection()
    asm = AssemblyTools(conn)
    asm._collect_leaf_poses = lambda _p, _r, _t, _px, out: out.update(
        {"Pin.1": (child, [[1, 0, 0], [0, 1, 0], [0, 0, 1]], [0, 0, 0])}
    )

    export_calls = 0

    def fake_export(_doc, out_path: str) -> None:
        nonlocal export_calls
        export_calls += 1
        _write_dummy_binary_stl(Path(out_path))

    meas = SimpleNamespace(_export_stl=fake_export)

    rec1 = [{"name": "Pin.1", "path": "Pin.1"}]
    st1 = asm._attach_narrowphase_meshes(None, product, meas, rec1, {"Pin.1"})
    assert st1["misses"] == 1 and st1["hits"] == 0
    assert export_calls == 1
    assert len(rec1[0]["mesh_triangles"]) == 4

    # Second call with unchanged saved file must hit session cache (0 extra exports).
    rec2 = [{"name": "Pin.1", "path": "Pin.1"}]
    st2 = asm._attach_narrowphase_meshes(None, product, meas, rec2, {"Pin.1"})
    assert st2["hits"] == 1 and st2["misses"] == 0
    assert export_calls == 1
    assert len(rec2[0]["mesh_triangles"]) == 4

    # Unsaved/dirty document bypasses cache and exports fresh.
    doc.Saved = False
    rec3 = [{"name": "Pin.1", "path": "Pin.1"}]
    st3 = asm._attach_narrowphase_meshes(None, product, meas, rec3, {"Pin.1"})
    assert st3["misses"] == 1 and st3["hits"] == 0
    assert export_calls == 2


def test_assembly_example_info_and_zero_baseline_gates() -> None:
    ex_path = REPO_ROOT / "examples" / "04_assembly_align_and_audit.py"
    assert ex_path.is_file()
    assert "04_assembly_align_and_audit.py" in (REPO_ROOT / "examples" / "README.md").read_text(
        encoding="utf-8"
    )
    proc = subprocess.run(
        [sys.executable, str(ex_path), "--info"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "04_assembly_align_and_audit.py" in proc.stdout
    assert bare_tools(REPO_ROOT / "catia_mcp" / "tools") == set()
    assert scan_bare_raises() == []
