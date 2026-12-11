"""B30 verification 2026-12-11 for 0.3.180, second half: the tools whose change
is about WHAT THEY ANSWER, not about geometry alone.

A. catia_list_faces(group_by='radius') on a part with a fillet: the "other Face"
   bucket must be gone and the torus named.
B. catia_shell with a GEOMETRIC SELECTOR ("the cylindrical face r=5"), and the
   ambiguity refusal for a selector that matches many faces.
C. catia_get_bounding_box(method='vertices') on a revolve part: a mesh box with a
   sentence, not UNSUPPORTED_CAPABILITY.
D. catia_get_extreme_point(axis='all') on a body far from the datum planes:
   the axes that answered are kept and the rest are named.
E. catia_circ_pattern(feature_names=[...]) : one node per seed, said out loud.
F. catia_delete_feature(close_first=true) on the sketch being edited.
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

RUN = tempfile.mkdtemp(prefix="probe12018_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:340]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe12018_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    return float(json.loads(me.execute("catia_get_inertia", {}))
                 .get("volume_mm3") or 0.0)


def new(name):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})


print("=" * 78)
print("A+B  face census and a shell driven by a SELECTOR")
print("=" * 78)
new("SH18")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -30.0, "y1": -20.0,
                                      "x2": 30.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"height": 10.0, "direction": "reverse", "through_all": True})
try:
    pd.execute("catia_fillet", {"radius": 3.0, "edge_anchors": [[30.0, 0.0, 10.0]]})
except Exception as exc:                          # noqa: BLE001
    print("  fillet:", str(exc)[:160])
census = json.loads(pd.execute("catia_list_faces", {"group_by": "radius"}))
print("  buckets:", json.dumps(census["buckets"], ensure_ascii=False)[:400])
check("A1 no 'other' bucket; a torus bucket exists",
      not any(key.startswith("other") for key in census["buckets"])
      and "toroidal" in census["buckets"], sorted(census["buckets"]))
check("A2 the hole's cylinder is bucketed by radius (r=5)",
      any(key.startswith("cylindrical r=5") for key in census["buckets"]),
      sorted(census["buckets"]))

base = volume()
reply = pd.execute("catia_shell", {
    "thickness": 2.0,
    "faces_to_remove": [{"type": "cylinder", "radius": 5.0}]})
after = volume()
print("  shell:", str(reply)[:400])
check("B1 the selector resolved to a face and the shell removed it",
      "Selected by geometry" in str(reply) and "Face." in str(reply)
      and after < base, f"{base:.2f} -> {after:.2f}")

try:
    pd.execute("catia_shell", {"thickness": 2.0,
                               "faces_to_remove": [{"type": "planar"}]})
    check("B2 many matches are refused", False, "accepted")
except Exception as exc:                          # noqa: BLE001
    print("  ambiguous:", str(exc)[:220])
    check("B2 many matches are refused as SELECTOR_AMBIGUOUS",
          getattr(exc, "code", None) == "SELECTOR_AMBIGUOUS",
          getattr(exc, "code", None))

try:
    pd.execute("catia_shell", {"thickness": 2.0,
                               "faces_to_remove": [{"type": "cylinder",
                                                    "radius": 99.0}]})
    check("B3 no match is refused", False, "accepted")
except Exception as exc:                          # noqa: BLE001
    print("  no match:", str(exc)[:200])
    check("B3 no match is refused as SELECTOR_NO_MATCH",
          getattr(exc, "code", None) == "SELECTOR_NO_MATCH",
          getattr(exc, "code", None))

print()
print("=" * 78)
print("C  a revolve part, method='vertices'")
print("=" * 78)
new("RV18")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 40.0})
try:
    box = json.loads(me.execute("catia_get_bounding_box",
                                {"method": "vertices"}))
    print("  box:", json.dumps({k: box.get(k) for k in
                               ("summary", "dimensions", "bounds_code")},
                              ensure_ascii=False)[:400])
    dims = box.get("dimensions") or {}
    check("C1 vertices falls back to the mesh and says so",
          "found no vertex at all" in str(box.get("summary") or "")
          and abs(float(dims.get("length_x") or 0) - 40.0) < 1.0,
          f"{dims}")
except Exception as exc:                          # noqa: BLE001
    print("  refused:", str(exc)[:200])
    check("C1 vertices on a curved solid answers", False, type(exc).__name__)

print()
print("=" * 78)
print("D  six extremes on a body 500 mm off the datum planes")
print("=" * 78)
new("FR18")
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 500.0})
sk.execute("catia_sketch_rectangle", {"x1": 500.0, "y1": 500.0,
                                      "x2": 520.0, "y2": 520.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 20.0})
try:
    data = json.loads(me.execute("catia_get_extreme_point", {"axis": "all"}))
    print("  axes measured:", data.get("axes_measured"),
          " unavailable:", [item["axis"] for item in
                            (data.get("unavailable") or [])])
    check("D1 'all' keeps the axes that answered",
          len(data.get("axes_measured") or []) >= 2
          and len(data.get("unavailable") or []) >= 1
          and data.get("exact_envelope") is False,
          data.get("axes_measured"))
except Exception as exc:                          # noqa: BLE001
    print("  refused:", str(exc)[:220])
    check("D1 'all' answers partially", False, type(exc).__name__)

print()
print("=" * 78)
print("E  one call, two seeds")
print("=" * 78)
new("PT18")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -50.0, "y1": -20.0,
                                      "x2": 50.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 4.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 4.0})
sk.execute("catia_sketch_circle", {"cx": 30.0, "cy": 0.0, "radius": 6.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 6.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 4.0})
sk.execute("catia_sketch_circle", {"cx": 30.0, "cy": 0.0, "radius": 3.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 12.0})
base = volume()
reply = pd.execute("catia_circ_pattern", {
    "count": 4, "axis": "z", "center": [0.0, 0.0, 0.0],
    "feature_names": ["凸台.2", "凸台.3"]})
after = volume()
print("  reply:", str(reply)[:600])
check("E1 both seeds were patterned, one node each",
      "2 NODE(S)" in str(reply) and after > base, f"{base:.2f} -> {after:.2f}")

print()
print("=" * 78)
print("F  delete the sketch being edited, in one call")
print("=" * 78)
new("DL18")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -10.0, "y1": -10.0,
                                      "x2": 10.0, "y2": 10.0})
name = None
try:
    name = str(conn.open_sketch)
except Exception:                                 # noqa: BLE001
    pass
print("  open sketch:", name)
try:
    reply = pd.execute("catia_delete_feature",
                       {"feature_name": name, "close_first": True})
    print("  reply:", str(reply)[:300])
    check("F1 closed first, then deleted", "CLOSED first" in str(reply)
          and "Deleted" in str(reply), str(reply)[:120])
except Exception as exc:                          # noqa: BLE001
    print("  refused:", str(exc)[:220])
    check("F1 close_first deletes an open sketch", False, type(exc).__name__)

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
