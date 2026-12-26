"""Regression tests for v0.6.0 face fingerprints, resolvers & narrow-phase assembly audit."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from catia_mcp.assembly_audit import (
    audit_assembly_records,
    mesh_pair_clearance,
    point_in_closed_mesh,
    render_assembly_audit_markdown,
)
from catia_mcp.results import is_read_only
from catia_mcp.sidecar import _TABLE_NAMES, load_sidecar, save_sidecar
from catia_mcp.topo_search import (
    canonical_normal,
    face_fingerprint,
    is_face_fingerprint,
    match_face_fingerprint,
    parse_face_fingerprint,
)
from tests.test_argument_envelopes import scan_bare_raises
from tests.test_server_gate_offline_tools_2026_12_12 import bare_tools


def _box_mesh(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> list[list[list[float]]]:
    v = [
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (2, 3, 7), (2, 7, 6),
        (0, 4, 7), (0, 7, 3),
        (1, 2, 6), (1, 6, 5),
    ]
    return [[v[a], v[b], v[c]] for a, b, c in faces]


def _l_bracket_mesh() -> list[list[list[float]]]:
    # Union of two non-overlapping boxes: [0..60, 0..20, 0..10] and [0..20, 20..60, 0..10]
    return _box_mesh(0, 0, 0, 60, 20, 10) + _box_mesh(0, 20, 0, 20, 60, 10)


def test_face_fingerprint_roundtrip_and_canonical_normal() -> None:
    assert canonical_normal([0, 0, -2.0]) == [0.0, 0.0, 1.0]
    assert canonical_normal([0, -1, 0]) == [0.0, 1.0, 0.0]

    entry = {
        "kind": "planar",
        "area_mm2": 800.0,
        "normal": [0.0, 0.0, -1.0],
        "centroid": [20.0, 10.0, 10.0],
        "created_by": ["Pad.1"],
    }
    fp = face_fingerprint(entry)
    assert is_face_fingerprint(fp)
    assert fp.startswith("F:planar|A800.000|N0.0000,0.0000,1.0000|C20.000,10.000,10.000|Pad.1")

    spec = parse_face_fingerprint(fp)
    assert spec is not None
    # Opposite normal sign still matches (line, not arrow).
    ok, score = match_face_fingerprint(spec, {**entry, "normal": [0.0, 0.0, 1.0]})
    assert ok is True
    assert score < 0.0

    # Far centroid fails.
    ok_far, _ = match_face_fingerprint(spec, {**entry, "centroid": [20.0, 10.0, 25.0]})
    assert ok_far is False


def test_sidecar_persists_face_aliases(tmp_path: Path) -> None:
    assert "face_aliases" in _TABLE_NAMES
    doc_path = tmp_path / "Bracket.CATPart"
    doc_path.write_bytes(b"fake-catpart")
    conn = SimpleNamespace(
        sketch_outlines={},
        sketch_aliases={},
        owned_points={},
        gsd_shape_notes={},
        face_aliases={"Bracket.CATPart::top": "F:planar|A800.000|N0.0000,0.0000,1.0000|C20.000,10.000,10.000|Pad.1"},
    )
    saved = save_sidecar(conn, str(doc_path), "Bracket.CATPart")
    assert saved["written"] is True

    conn2 = SimpleNamespace(
        sketch_outlines={},
        sketch_aliases={},
        owned_points={},
        gsd_shape_notes={},
        face_aliases={},
    )
    loaded = load_sidecar(conn2, str(doc_path), "Bracket.CATPart")
    assert loaded["loaded"] is True
    assert conn2.face_aliases["Bracket.CATPart::top"].startswith("F:planar|")


def test_narrowphase_eliminates_l_bracket_aabb_false_positive_and_detects_interference() -> None:
    l_tris = _l_bracket_mesh()
    notch_pin = _box_mesh(40, 40, 0, 50, 50, 10)
    wall_pin = _box_mesh(5, 5, 0, 15, 15, 10)  # strictly inside solid wall (enclosure case)
    touch_box = _box_mesh(60, 0, 0, 70, 20, 10)

    # 1. Notch pin: AABB overlaps [0..60, 0..60, 0..10], true mesh is 20 mm clear!
    res_clear = audit_assembly_records([
        {
            "name": "LBracket.1",
            "part_number": "LB",
            "volume_mm3": 20000.0,
            "bbox": {"min": [0, 0, 0], "max": [60, 60, 10]},
            "mesh_triangles": l_tris,
        },
        {
            "name": "Pin.1",
            "part_number": "PIN",
            "volume_mm3": 1000.0,
            "bbox": {"min": [40, 40, 0], "max": [50, 50, 10]},
            "mesh_triangles": notch_pin,
        },
    ])
    assert res_clear["verdict"] == "CLEAR"
    assert res_clear["clearance_summary"]["aabb_false_positives_eliminated"] == 1
    assert res_clear["clearance_summary"]["true_interferences"] == 0

    # 2. Wall pin: strictly enclosed inside solid -> TRUE_INTERFERENCE!
    assert point_in_closed_mesh((10.0, 10.0, 5.0), _box_mesh(0, 0, 0, 60, 20, 10)) is True
    res_hit = audit_assembly_records([
        {
            "name": "LBracket.1",
            "part_number": "LB",
            "volume_mm3": 20000.0,
            "bbox": {"min": [0, 0, 0], "max": [60, 60, 10]},
            "mesh_triangles": _box_mesh(0, 0, 0, 60, 20, 10),
        },
        {
            "name": "Pin.1",
            "part_number": "PIN",
            "volume_mm3": 1000.0,
            "bbox": {"min": [5, 5, 0], "max": [15, 15, 10]},
            "mesh_triangles": wall_pin,
        },
    ])
    assert res_hit["verdict"] == "TRUE_INTERFERENCE"
    assert res_hit["clearance_summary"]["true_interferences"] == 1

    # 3. Touching cubes -> CONTACT.
    touch = mesh_pair_clearance(_box_mesh(0, 0, 0, 60, 20, 10), touch_box)
    assert touch["status"] == "contact"
    assert touch["penetrating"] is False

    # 4. Markdown rendering sanity.
    md = render_assembly_audit_markdown(res_hit)
    assert "# Assembly Audit Report" in md
    assert "TRUE_INTERFERENCE" in md
    assert json.loads(json.dumps(res_hit))["verdict"] == "TRUE_INTERFERENCE"


def test_resolve_tools_read_only_and_zero_baseline_ast_gates() -> None:
    assert is_read_only("catia_resolve_face")
    assert is_read_only("catia_resolve_edge")
    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    assert bare_tools(tools_dir) == set()
    assert scan_bare_raises() == []
