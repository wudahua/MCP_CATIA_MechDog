"""Unit tests for pure-Python AABB-BVH narrow-phase, BOM CSV, and screenshot upgrades."""

from __future__ import annotations

import csv
import io
import math
import struct
import time
from pathlib import Path

import pytest

from catia_mcp.assembly_audit import (
    audit_assembly_records,
    mesh_pair_clearance,
    render_assembly_bom_csv,
)
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.export import ExportTools


def _box_tris(
    x0: float, y0: float, z0: float,
    x1: float, y1: float, z1: float,
) -> list[list[list[float]]]:
    p000 = [x0, y0, z0]
    p100 = [x1, y0, z0]
    p110 = [x1, y1, z0]
    p010 = [x0, y1, z0]
    p001 = [x0, y0, z1]
    p101 = [x1, y0, z1]
    p111 = [x1, y1, z1]
    p011 = [x0, y1, z1]
    return [
        [p000, p010, p110], [p000, p110, p100],
        [p001, p101, p111], [p001, p111, p011],
        [p000, p100, p101], [p000, p101, p001],
        [p010, p011, p111], [p010, p111, p110],
        [p000, p001, p011], [p000, p011, p010],
        [p100, p110, p111], [p100, p111, p101],
    ]


def _box_record(
    name: str,
    pn: str,
    bounds: tuple[float, float, float, float, float, float],
    *,
    tris: list | None = None,
    vol: float = 100.0,
    mass: float | None = 0.1,
) -> dict:
    x0, y0, z0, x1, y1, z1 = bounds
    return {
        "name": name,
        "part_number": pn,
        "volume_mm3": vol,
        "mass_kg": mass,
        "bbox": {"min": [x0, y0, z0], "max": [x1, y1, z1]},
        "mesh_triangles": _box_tris(x0, y0, z0, x1, y1, z1) if tris is None else tris,
    }


def _cylinder_tris(cx: float, cy: float, z0: float, z1: float, r: float, segs: int = 96) -> list[list[list[float]]]:
    """Generate a high-triangle closed cylinder mesh (~384 tris at segs=96)."""
    tris: list[list[list[float]]] = []
    cb = [cx, cy, z0]
    ct = [cx, cy, z1]
    for i in range(segs):
        a0 = 2.0 * math.pi * i / segs
        a1 = 2.0 * math.pi * (i + 1) / segs
        b0 = [cx + r * math.cos(a0), cy + r * math.sin(a0), z0]
        b1 = [cx + r * math.cos(a1), cy + r * math.sin(a1), z0]
        t0 = [cx + r * math.cos(a0), cy + r * math.sin(a0), z1]
        t1 = [cx + r * math.cos(a1), cy + r * math.sin(a1), z1]
        tris.append([cb, b1, b0])
        tris.append([ct, t0, t1])
        tris.append([b0, b1, t1])
        tris.append([b0, t1, t0])
    return tris


def test_bvh_narrowphase_matches_all_canonical_cases() -> None:
    a = _box_tris(0, 0, 0, 10, 10, 10)
    # Separated (clear)
    r_clear = mesh_pair_clearance(a, _box_tris(12, 0, 0, 22, 10, 10), touch_tol_mm=0.05, clearance_threshold_mm=1.0)
    assert r_clear["status"] == "clear"
    assert r_clear["engine"] == "bvh"
    assert r_clear["exact_clearance_mm"] == pytest.approx(2.0, abs=1e-3)
    # Near
    r_near = mesh_pair_clearance(a, _box_tris(10.5, 0, 0, 20.5, 10, 10), touch_tol_mm=0.05, clearance_threshold_mm=1.0)
    assert r_near["status"] == "near"
    assert r_near["exact_clearance_mm"] == pytest.approx(0.5, abs=1e-3)
    # Contact
    r_touch = mesh_pair_clearance(a, _box_tris(10.0, 0, 0, 20.0, 10, 10), touch_tol_mm=0.05, clearance_threshold_mm=1.0)
    assert r_touch["status"] == "contact"
    assert r_touch["exact_clearance_mm"] == pytest.approx(0.0, abs=1e-3)
    # Nominal fit (0.03 mm overlap <= 0.05 tol)
    r_fit = mesh_pair_clearance(a, _box_tris(9.97, 0, 0, 19.97, 10, 10), interference_tol_mm=0.05)
    assert r_fit["status"] == "nominal_fit"
    assert r_fit["penetrating"] is False
    assert r_fit["penetration_depth_mm"] == pytest.approx(0.03, abs=5e-3)
    # Deep true interference (2.0 mm > 0.05 tol)
    r_clash = mesh_pair_clearance(a, _box_tris(8.0, 0, 0, 18.0, 10, 10), interference_tol_mm=0.05)
    assert r_clash["status"] == "true_interference"
    assert r_clash["penetrating"] is True
    assert r_clash["penetration_depth_mm"] >= 1.9
    # Enclosed solid
    r_enc = mesh_pair_clearance(a, _box_tris(2, 2, 2, 8, 8, 8), interference_tol_mm=0.05)
    assert r_enc["status"] == "true_interference"
    assert r_enc["reason"] == "enclosed_b_in_a"
    assert r_enc["penetration_depth_mm"] >= 1.9
    # Empty mesh
    r_empty = mesh_pair_clearance(a, [])
    assert r_empty["status"] == "unverified"
    assert r_empty["engine"] == "bvh"


def test_bvh_high_triangle_mesh_is_fast() -> None:
    cyl_a = _cylinder_tris(0.0, 0.0, 0.0, 40.0, 10.0, segs=160)   # 640 tris
    cyl_b = _cylinder_tris(20.5, 0.0, 0.0, 40.0, 10.0, segs=160)  # 640 tris, 0.5 mm gap
    cyl_c = _cylinder_tris(18.0, 0.0, 0.0, 40.0, 10.0, segs=160)  # 640 tris, 2.0 mm clash
    t0 = time.perf_counter()
    report = audit_assembly_records(
        [
            _box_record("A.1", "CYL", (-10, -10, 0, 10, 10, 40), tris=cyl_a),
            _box_record("B.1", "CYL", (10.5, -10, 0, 30.5, 10, 40), tris=cyl_b),
            _box_record("C.1", "CYL", (8.0, -10, 0, 28.0, 10, 40), tris=cyl_c),
        ],
        verify_overlaps=True,
        interference_tol_mm=0.05,
    )
    elapsed = time.perf_counter() - t0
    cs = report["clearance_summary"]
    assert cs["narrowphase_engine"] == "bvh"
    assert cs["true_interferences"] >= 1
    assert elapsed < 3.0, f"BVH audit unexpectedly slow: {elapsed:.2f}s"


def test_bom_csv_export_and_tool_schema(tmp_path: Path) -> None:
    report = audit_assembly_records(
        [
            _box_record("Bolt.1", "M6_BOLT", (0, 0, 0, 6, 6, 12), vol=200.0, mass=0.02),
            _box_record("Bolt.2", "M6_BOLT", (20, 0, 0, 26, 6, 12), vol=200.0, mass=0.02),
            _box_record("Plate.1", "BASE", (0, 20, 0, 40, 60, 10), vol=16000.0, mass=0.45),
        ],
        verify_overlaps=False,
    )
    csv_text = render_assembly_bom_csv(report)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) == 2
    assert rows[0]["part_number"] == "BASE"
    assert rows[0]["quantity"] == "1"
    assert rows[1]["part_number"] == "M6_BOLT"
    assert rows[1]["quantity"] == "2"
    assert rows[1]["instances"] == "Bolt.1;Bolt.2"

    bom_out = tmp_path / "bom.csv"
    tools = AssemblyTools(connection=None)
    payload = tools.execute(
        "catia_assembly_audit",
        {
            "components": [
                _box_record("Bolt.1", "M6_BOLT", (0, 0, 0, 6, 6, 12), vol=200.0, mass=0.02),
                _box_record("Plate.1", "BASE", (0, 20, 0, 40, 60, 10), vol=16000.0, mass=0.45),
            ],
            "verify_overlaps": False,
            "bom_csv_path": str(bom_out),
        },
    )
    assert payload["ok"] is True
    assert Path(payload["data"]["bom_csv_file"]) == bom_out.resolve()
    assert bom_out.is_file()
    assert "M6_BOLT" in bom_out.read_text(encoding="utf-8")


def _write_fake_jpeg(path: Path, width: int, height: int) -> None:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"\x00" * 14
    sof0 = (
        b"\xff\xc0" + struct.pack(">H", 17) + b"\x08"
        + struct.pack(">H", height) + struct.pack(">H", width) + b"\x03"
        + b"\x00" * 9
    )
    path.write_bytes(b"\xff\xd8" + app0 + sof0 + b"\xff\xd9")


def test_screenshot_hide_tree_restores_layout_and_warns_on_sliver(tmp_path: Path) -> None:
    class _Viewer:
        def __init__(self, width: int, height: int, fail_capture: bool = False) -> None:
            self._w = width
            self._h = height
            self._fail = fail_capture
            self.updates = 0

        def Update(self) -> None:
            self.updates += 1

        def CaptureToFile(self, _fmt: int, file_path: str) -> None:
            if self._fail:
                raise RuntimeError("capture boom")
            _write_fake_jpeg(Path(file_path), self._w, self._h)

    class _Win:
        def __init__(self, viewer: _Viewer, layout: int = 2) -> None:
            self.ActiveViewer = viewer
            self.Layout = layout
            self.Width = viewer._w
            self.Height = viewer._h
            self.WindowState = 0
            self.history: list[int] = [layout]

        def __setattr__(self, name: str, value) -> None:
            object.__setattr__(self, name, value)
            if name == "Layout" and hasattr(self, "history"):
                self.history.append(value)

    class _Conn:
        def __init__(self, win: _Win) -> None:
            self.active_window = win
            self.active_document = None

        def ensure_connected(self) -> None:
            pass

        def get_active_part(self):
            raise RuntimeError("no part")

        def refresh_display(self) -> None:
            pass

    # 1. Normal capture with hide_tree=True restores Layout=2, flags sliver_warning on 116x877
    win = _Win(_Viewer(116, 877), layout=2)
    out = tmp_path / "sliver.jpg"
    payload = ExportTools(_Conn(win)).execute(
        "catia_screenshot",
        {"file_path": str(out), "hide_tree": True},
    )
    assert payload["ok"] is True
    assert payload["data"]["tree_hidden"] is True
    assert win.Layout == 2
    assert win.history == [2, 1, 2]
    assert "116x877" in (payload["data"]["sliver_warning"] or "")
    assert "WARNING" in payload["message"]

    # 2. Exception during CaptureToFile still restores Layout=2
    win2 = _Win(_Viewer(1200, 800, fail_capture=True), layout=2)
    with pytest.raises(RuntimeError, match="capture boom"):
        ExportTools(_Conn(win2))._screenshot(str(tmp_path / "fail.jpg"), hide_tree=True)
    assert win2.Layout == 2


def test_screenshot_clean_assembly_hides_and_restores_visible_items() -> None:
    class _Item:
        def __init__(self, name: str, show: int = 0) -> None:
            self.Name = name
            self.show = show

    class _SelItem:
        def __init__(self, obj: _Item) -> None:
            self.Value = obj

    class _Vis:
        def __init__(self, sel: _Sel) -> None:
            self._sel = sel

        def GetShow(self) -> tuple[int, int]:
            return (0, self._sel.items[0].show)

        def SetShow(self, state: int) -> None:
            for it in self._sel.items:
                it.show = state

    class _Sel:
        def __init__(self, by_query: dict[str, list[_Item]]) -> None:
            self._by_query = by_query
            self.items: list[_Item] = []
            self.VisProperties = _Vis(self)

        @property
        def Count(self) -> int:
            return len(self.items)

        def Clear(self) -> None:
            self.items = []

        def Search(self, q: str) -> None:
            self.items = list(self._by_query.get(q, []))

        def Item(self, idx: int) -> _SelItem:
            return _SelItem(self.items[idx - 1])

        def Add(self, obj: _Item) -> None:
            self.items.append(obj)

    class _AsmDoc:
        def __init__(self, by_query: dict[str, list[_Item]]) -> None:
            self.Name = "Demo.CATProduct"
            self.Product = object()
            self.Selection = _Sel(by_query)

    class _Conn:
        def __init__(self, doc: _AsmDoc) -> None:
            self.active_document = doc
            self.hso = None

        def get_active_part(self):
            raise RuntimeError("product has no part")

        def refresh_display(self) -> None:
            pass

    vis_line = _Item("Line.1", show=0)
    already_hidden_plane = _Item("Plane.1", show=1)
    vis_sketch = _Item("Sketch.1", show=0)
    doc = _AsmDoc({
        "CATGmoSearch.Line,all": [vis_line],
        "CATGmoSearch.Plane,all": [already_hidden_plane],
        "CATPrtSearch.Sketch,all": [vis_sketch],
    })
    tools = ExportTools(_Conn(doc))
    records, note = tools._clean_view("solid_only")
    assert len(records) == 1
    assert vis_line.show == 1
    assert vis_sketch.show == 1
    assert already_hidden_plane.show == 1
    assert "hid 2 item(s)" in note

    tools._restore_view(records)
    assert vis_line.show == 0
    assert vis_sketch.show == 0
    assert already_hidden_plane.show == 1


def test_zero_baseline_ast_gates_intact() -> None:
    from tests.test_argument_envelopes import scan_bare_raises
    from tests.test_server_gate_offline_tools_2026_12_12 import bare_tools

    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    assert bare_tools(tools_dir) == set()
    assert scan_bare_raises() == []
