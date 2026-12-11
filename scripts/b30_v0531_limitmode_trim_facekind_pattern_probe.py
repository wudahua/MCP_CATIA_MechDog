"""B30 probe 2026-12-11 (third cell) for the 2026-12-11 report.

Four questions, each with its own control:

A. up-to-next / up-to-last on a CURVED target.  The 2026-12-06 refusal was
   measured on a pad that had no material ahead of it; this probe puts the pad
   in AIR pointing at a cylinder, where the answer is a number:
       cylinder r=20, z 0..40; sketch on yz offset 40 (x=40, normal +X);
       profile 10x10 at y -5..5, z 15..25; pad reverse (-X).
       blind 5      -> 10*10*5                     =    500.0000
       up_to_next   -> 10 * int(40 - sqrt(400-y^2)) =  2021.0337  (trimmed to the
                        near half of the cylinder: the end face is CURVED)
       up_to_last   -> 10 * int(40 + sqrt(400-y^2)) =  5978.9663  (through it)
   If up_to_next answers ~2021 the end face followed the cylinder, which is the
   "extrude to a surface" the report's tread blocks needed.

B. What a face answers when Face.Type says plain "Face": candidate members on
   the Measurable, on a cone (shaft of a trapezoid), a torus (fillet on a
   cylinder's rim), and a cylinder + plane as controls.

C. Can one circular pattern take two seed features?  Candidate methods on the
   pattern object (AddObject / ObjectsToPattern / ...), asked through
   GetIDsOfNames - the object's own name table, not a guess.

D. catia_get_extreme_point on a body that sits far from the datum planes (the
   state measured 2026-12-03), per axis and as 'all': does 'all' fail because
   ONE axis fails, or because every axis does?
"""
import json
import math
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe12012_")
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
        if "probe12012_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    data = json.loads(me.execute("catia_get_inertia", {}))
    return float(data.get("volume_mm3") or 0.0)


def last_shape():
    part = conn.get_active_part()
    shapes = part.MainBody.Shapes
    return shapes.Item(int(shapes.Count))


def cylinder(name, radius=20.0, height=40.0):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": radius})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": height})


# expected volumes, numeric integration of the cylinder's section
def expected(trim):
    step = 1e-5
    total = 0.0
    n = int(10.0 / step)
    for i in range(n):
        y = -5.0 + (i + 0.5) * step
        half = math.sqrt(400.0 - y * y)
        total += (40.0 - half if trim == "next" else 40.0 + half) * step
    return total * 10.0


print("=" * 78)
print("A  up-to-next / up-to-last on a cylinder (sketch in air at x=40)")
print("=" * 78)
results = {}
for mode, label in ((0, "blind"), (1, "up_to_next"), (2, "up_to_last")):
    cylinder(f"LM{label}")
    base = volume()
    sk.execute("catia_create_sketch", {"plane": "yz", "offset": 40.0})
    sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": 15.0,
                                          "x2": 5.0, "y2": 25.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 1.0, "direction": "reverse"})
    after_blind = volume()
    pad = last_shape()
    pad.FirstLimit.LimitMode = mode
    try:
        conn.get_active_part().Update()
    except Exception as exc:                     # noqa: BLE001
        print(f"  update raised: {exc}")
    after = volume()
    results[mode] = after - base
    print(f"  mode={mode} ({label}): blind +{after_blind - base:+.4f}  "
          f"after mode +{after - base:+.4f}")

check("A1 control: blind 1 mm adds 100.0000", abs(results[0] - 100.0) < 0.5,
      f"{results[0]:.4f}")
check("A2 up-to-next trims to the cylinder (2021.0337)",
      abs(results[1] - expected("next")) < 1.0,
      f"{results[1]:.4f} vs {expected('next'):.4f}")
check("A3 up-to-last goes through it (5978.9663)",
      abs(results[2] - expected("last")) < 1.0,
      f"{results[2]:.4f} vs {expected('last'):.4f}")

print()
print("=" * 78)
print("B  face kind when Face.Type says plain 'Face'")
print("=" * 78)

CANDIDATES = ("Radius", "Curvature", "MinRadius", "MaxRadius", "GetAxis", "Axis",
              "Angle", "HalfAngle", "Torus", "Cone", "Sphere", "Cylinder",
              "GetTorus", "GetCone", "GetSphere", "GetCylinder", "Direction",
              "GetPoint", "GetCenter", "Area", "Length")


def dump(title):
    part = conn.get_active_part()
    spa = part.Parent.GetWorkbench("SPAWorkbench")
    cells, _ = pd._topology_cells("Face", part.MainBody)
    print(f"\n-- {title}: {len(cells)} face(s)")
    for cell in cells:
        row = {"type": str(cell.Type) if hasattr(cell, "Type") else "?"}
        try:
            measurable = spa.GetMeasurable(cell.Reference)
        except Exception as exc:                  # noqa: BLE001
            print("   ", row, "no measurable:", exc)
            continue
        for name in CANDIDATES:
            try:
                value = measurable._oleobj_.GetIDsOfNames(name)
                row[name] = f"dispid {value}"
            except Exception:                     # noqa: BLE001
                continue
        for name in ("Radius", "Curvature", "MinRadius", "MaxRadius"):
            try:
                row[name + "="] = round(float(getattr(measurable, name)), 4)
            except Exception:                     # noqa: BLE001
                pass
        try:
            axis = measurable.GetAxis()
            row["GetAxis->"] = type(axis).__name__
        except Exception as exc:                  # noqa: BLE001
            row["GetAxis->"] = f"<{type(exc).__name__}>"
        print("   ", json.dumps(row, ensure_ascii=False)[:420])


# B1 cone
doc.execute("catia_new_part", {"name": "CN3",
                               "file_path": os.path.join(RUN, "CN3.CATPart")})
sk.execute("catia_create_sketch", {"plane": "zx"})
sk.execute("catia_sketch_profile", {"segments": [
    {"type": "line", "p1": [0.0, 0.0], "p2": [20.0, 0.0]},
    {"type": "line", "p1": [20.0, 0.0], "p2": [10.0, 30.0]},
    {"type": "line", "p1": [10.0, 30.0], "p2": [0.0, 30.0]},
    {"type": "line", "p1": [0.0, 30.0], "p2": [0.0, 0.0]},
]})
sk.execute("catia_close_sketch", {})
pd.execute("catia_shaft", {"axis": "vertical"})
dump("cone (shaft of a trapezoid): expect 1 conical")

# B2 torus: fillet the top rim of a cylinder, anchored by a point on the rim
cylinder("TR3")
try:
    out = pd.execute("catia_fillet", {"radius": 3.0,
                                      "edge_anchors": [[20.0, 0.0, 40.0]]})
    print("  fillet:", str(out)[:160])
except Exception as exc:                          # noqa: BLE001
    print("  fillet refused:", str(exc)[:240])
dump("cylinder + filleted rim: expect 1 toroidal")

print()
print("=" * 78)
print("C  can one circular pattern take two seeds?")
print("=" * 78)
doc.execute("catia_new_part", {"name": "PT3",
                               "file_path": os.path.join(RUN, "PT3.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_circle", {"cx": 30.0, "cy": 0.0, "radius": 4.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 5.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 5.0})
sk.execute("catia_sketch_circle", {"cx": 30.0, "cy": 0.0, "radius": 2.0})
sk.execute("catia_close_sketch", {})
try:
    pd.execute("catia_pocket", {"height": 5.0})
except Exception as exc:                          # noqa: BLE001
    print("  pocket:", str(exc)[:160])
try:
    out = pd.execute("catia_circ_pattern", {"feature_name": "凸台.1", "count": 4})
    print("  pattern:", str(out)[:200])
except Exception as exc:                          # noqa: BLE001
    print("  pattern refused:", str(exc)[:200])
pattern = last_shape()
print("  pattern object:", type(pattern).__name__, "name", getattr(pattern, "Name", "?"))
for name in ("AddObject", "Add", "AddObjectToPattern", "ObjectsToPattern",
             "Item", "Count", "Seed", "Objects"):
    try:
        got = pattern._oleobj_.GetIDsOfNames(name)
        print(f"    {name}: known ({got})")
    except Exception as exc:                      # noqa: BLE001
        print(f"    {name}: <{type(exc).__name__}>")
for getter in ("ObjectsToPattern", "Objects"):
    try:
        value = getattr(pattern, getter)
        print(f"    {getter} ->", type(value).__name__,
              getattr(value, "Count", "?"))
    except Exception:                             # noqa: BLE001
        pass

print()
print("=" * 78)
print("D  extreme_point on a body 500 mm off the datum planes")
print("=" * 78)
doc.execute("catia_new_part", {"name": "FAR3",
                               "file_path": os.path.join(RUN, "FAR3.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 500.0})
sk.execute("catia_sketch_rectangle", {"x1": 500.0, "y1": 500.0,
                                      "x2": 520.0, "y2": 520.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 20.0})
print("  volume:", round(volume(), 4))
for axis in ("+x", "-x", "+y", "-y", "+z", "-z"):
    try:
        out = json.loads(me.execute("catia_get_extreme_point", {"axis": axis}))
        print(f"  {axis}: {out.get('extreme_mm')} (proved {out.get('proved')})")
    except Exception as exc:                      # noqa: BLE001
        print(f"  {axis}: <{type(exc).__name__}: {str(exc).splitlines()[0][:90]}>")
try:
    out = json.loads(me.execute("catia_get_extreme_point", {"axis": "all"}))
    print("  all:", json.dumps(out)[:300])
except Exception as exc:                          # noqa: BLE001
    print(f"  all: <{type(exc).__name__}: {str(exc).splitlines()[0][:120]}>")

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
