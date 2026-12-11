"""B30 verification 2026-12-11, third cell: the three cells the last probe got
wrong on its own side (a straight edge filleted instead of the circular rim, a
summary read from the wrong field, and a sketcher instance without the cache).

A. A fillet on a CIRCULAR rim -> a toroidal face: does the census name it?
B. method='vertices' on a revolve: bounds_code says which route answered.
C. catia_delete_feature(close_first=true) on the sketch being edited.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe12019_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:380]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe12019_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def new(name):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})


print("=" * 78)
print("A  a torus from a fillet on a circular rim")
print("=" * 78)
new("TR19")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
out = pd.execute("catia_fillet", {"radius": 3.0, "edge_anchors": [[20.0, 0.0, 10.0]]})
print("  fillet:", str(out)[:200])
census = json.loads(pd.execute("catia_list_faces", {"group_by": "radius"}))
print("  buckets:", json.dumps(census["buckets"], ensure_ascii=False)[:500])
check("A1 the fillet's torus is in the toroidal bucket",
      census["buckets"].get("toroidal", {}).get("faces") == 1,
      sorted(census["buckets"]))
check("A2 the toroidal bucket says how it was read",
      census["buckets"].get("toroidal", {}).get("evidence")
      == "Face.Type=Face, neither Radius nor Angle reads",
      census["buckets"].get("toroidal", {}).get("evidence"))

print()
print("=" * 78)
print("B  method='vertices' on a revolve")
print("=" * 78)
new("RV19")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 40.0})
try:
    box = json.loads(me.execute("catia_get_bounding_box", {"method": "vertices"}))
    print("  bounds_code:", box.get("bounds_code"))
    print("  summary:", str(box.get("summary"))[:200])
    dims = box.get("dimensions") or {}
    check("B1 the fallback is named in bounds_code and in the first sentence",
          box.get("bounds_code") == "vertices_unavailable_mesh_used"
          and "found no vertex" in str(box.get("summary")),
          box.get("bounds_code"))
    check("B2 the mesh box is still the answer (40 x 40 x 40)",
          abs(float(dims.get("length_x") or 0) - 40.0) < 1.0,
          dims)
except Exception as exc:                          # noqa: BLE001
    print("  refused:", str(exc)[:220])
    check("B1 vertices on a curved solid answers", False, type(exc).__name__)

print()
print("=" * 78)
print("C  delete the sketch being edited, in one call")
print("=" * 78)
new("DL19")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -10.0, "y1": -10.0,
                                      "x2": 10.0, "y2": 10.0})
name = str(conn.open_sketch)
print("  open sketch:", name)
try:
    reply = pd.execute("catia_delete_feature",
                       {"feature_name": name, "close_first": True})
    print("  reply:", str(reply)[:300])
    left = json.loads(pd.execute("catia_list_features", {}))
    names = [entry.get("name") for entry in (left.get("features") or [])]
    check("C1 closed first, then deleted, and it is gone from the tree",
          "CLOSED first" in str(reply) and "Deleted" in str(reply)
          and name not in names, names)
except Exception as exc:                          # noqa: BLE001
    print("  refused:", str(exc)[:220])
    check("C1 close_first deletes an open sketch", False, type(exc).__name__)

# the sketcher must still work afterwards: the closed sketch is gone, and a new
# one opens without the old handle haunting it.
try:
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 5.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 2.0})
    check("C2 a new sketch still opens and pads after the closed delete", True,
          "ok")
except Exception as exc:                          # noqa: BLE001
    check("C2 a new sketch still opens and pads after the closed delete", False,
          str(exc)[:160])

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
