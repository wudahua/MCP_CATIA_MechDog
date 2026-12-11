"""B30 probe 2026-12-11 (fourth cell): the three facts the last cell left open.

A. `Limit.Support` for up-to-plane / up-to-surface: does the property exist, and
   can it be written, when LimitMode is 3?  (Read first: the 0.3.179 probe saw
   "no Support member" on a pad whose mode was 0.)

B. `Measurable.Angle` on the four face kinds. `Radius` splits cylinder (reads)
   from cone and torus (both raise), so Angle is the only candidate left for the
   cone - and a torus must not answer it too.

C. up_to_next with NO material ahead: does CATIA build the blind dimension
   (silently turning "to the next face" into "1 mm"), or nothing?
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

RUN = tempfile.mkdtemp(prefix="probe12013_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:300]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe12013_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    data = json.loads(me.execute("catia_get_inertia", {}))
    return float(data.get("volume_mm3") or 0.0)


def last_shape():
    shapes = conn.get_active_part().MainBody.Shapes
    return shapes.Item(int(shapes.Count))


def cylinder(name, radius=20.0, height=40.0):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": radius})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": height})


print("=" * 78)
print("A  Limit.Support when LimitMode=3 (up to plane)")
print("=" * 78)
cylinder("SP3")
sk.execute("catia_create_sketch", {"plane": "yz", "offset": 40.0})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": 15.0, "x2": 5.0, "y2": 25.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 1.0, "direction": "reverse"})
pad = last_shape()
print("  pad:", pad.Name, "mode", int(pad.FirstLimit.LimitMode))
for label, member in (("Support", "Support"), ("Mode", "LimitMode")):
    try:
        print(f"  FirstLimit.{member} ->", repr(getattr(pad.FirstLimit, member))[:80])
    except Exception as exc:                      # noqa: BLE001
        print(f"  FirstLimit.{member} -> <{type(exc).__name__}: {str(exc)[:70]}>")
pad.FirstLimit.LimitMode = 3
part = conn.get_active_part()
try:
    planes = part.Parent.OriginElements
    ref = part.CreateReferenceFromObject(planes.PlaneZX)
    try:
        pad.FirstLimit.Support = ref
        print("  Support write -> accepted")
        part.Update()
        print("  volume after mode 3 with PlaneZX support:", round(volume(), 4))
    except Exception as exc:                      # noqa: BLE001
        print(f"  Support write -> <{type(exc).__name__}: {str(exc)[:90]}>")
except Exception as exc:                          # noqa: BLE001
    print("  no OriginElements:", exc)

print()
print("=" * 78)
print("B  Measurable.Angle / Radius / Area per face kind")
print("=" * 78)


def dump(title):
    part = conn.get_active_part()
    spa = part.Parent.GetWorkbench("SPAWorkbench")
    cells, _ = pd._topology_cells("Face", part.MainBody)
    print(f"\n-- {title}: {len(cells)} face(s)")
    for cell in cells:
        row = {"type": str(cell.Type)}
        try:
            measurable = spa.GetMeasurable(cell.Reference)
        except Exception as exc:                  # noqa: BLE001
            print("   ", row, "no measurable:", exc)
            continue
        for name in ("Radius", "Angle", "Area", "Length"):
            try:
                row[name] = round(float(getattr(measurable, name)), 6)
            except Exception as exc:              # noqa: BLE001
                row[name] = f"<{type(exc).__name__}>"
        try:
            center = measurable.GetCenter()
            row["center"] = [round(float(v), 4) for v in center]
        except Exception as exc:                  # noqa: BLE001
            row["center"] = f"<{type(exc).__name__}>"
        print("   ", json.dumps(row, ensure_ascii=False)[:300])


# cone
doc.execute("catia_new_part", {"name": "CN4",
                               "file_path": os.path.join(RUN, "CN4.CATPart")})
sk.execute("catia_create_sketch", {"plane": "zx"})
sk.execute("catia_sketch_profile", {"segments": [
    {"type": "line", "p1": [0.0, 0.0], "p2": [20.0, 0.0]},
    {"type": "line", "p1": [20.0, 0.0], "p2": [10.0, 30.0]},
    {"type": "line", "p1": [10.0, 30.0], "p2": [0.0, 30.0]},
    {"type": "line", "p1": [0.0, 30.0], "p2": [0.0, 0.0]},
]})
sk.execute("catia_close_sketch", {})
pd.execute("catia_shaft", {"axis": "vertical"})
dump("cone (expect conical: does Angle read?)")

# torus
cylinder("TR4")
try:
    pd.execute("catia_fillet", {"radius": 3.0, "edge_anchors": [[20.0, 0.0, 40.0]]})
except Exception as exc:                          # noqa: BLE001
    print("  fillet refused:", str(exc)[:160])
dump("cylinder + fillet (the 'Face' here is the torus)")

print()
print("=" * 78)
print("C  up_to_next with NO material ahead")
print("=" * 78)
cylinder("NA4")
base = volume()
sk.execute("catia_create_sketch", {"plane": "yz", "offset": 100.0})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": 15.0, "x2": 5.0, "y2": 25.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 1.0})
after_blind = volume()
pad = last_shape()
pad.FirstLimit.LimitMode = 1
conn.get_active_part().Update()
after = volume()
print(f"  blind +{after_blind - base:+.4f}   after mode=1 +{after - base:+.4f}")
check("C1 no face ahead: up_to_next does NOT quietly build the blind dimension",
      abs(after - base) < 1e-3, f"{after - base:+.4f} (blind was {after_blind - base:+.4f})")

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
