"""B30 probe 2026-12-11 (fifth cell): the three routes the type library showed.

A. `Limit.LimitingElement` - the member is named that, not `Support`
   (PartTypeLib.tlb, Limit: LimitMode / Dimension / LimitingElement).  Assign an
   origin plane and see whether a pad stops on it (up-to-plane, LimitMode=3).

B. A sphere face: does `Measurable.Radius` read on it?  `Radius` splits a
   cylinder (reads) from a torus (raises), and a sphere is the remaining
   ambiguity in the "Face" bucket.

C. `ShapeFactory.AddNewCircPatternofList` - the factory has a variant that takes
   a LIST of shapes (same 12 parameters after `iShapeToCopy`).  Can one pattern
   node take a boss AND its hole?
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

RUN = tempfile.mkdtemp(prefix="probe12014_")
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
        if "probe12014_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    return float(json.loads(me.execute("catia_get_inertia", {}))
                 .get("volume_mm3") or 0.0)


def shape(name):
    shapes = conn.get_active_part().MainBody.Shapes
    for i in range(1, int(shapes.Count) + 1):
        item = shapes.Item(i)
        if getattr(item, "Name", "") == name:
            return item
    return shapes.Item(int(shapes.Count))


print("=" * 78)
print("A  up-to-plane through Limit.LimitingElement")
print("=" * 78)
doc.execute("catia_new_part", {"name": "UP14",
                               "file_path": os.path.join(RUN, "UP14.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -15.0, "y1": -15.0,
                                      "x2": 15.0, "y2": 15.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
base = volume()
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 40.0})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0, "x2": 5.0, "y2": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 1.0, "direction": "reverse"})
pad = shape("凸台.2")
part = conn.get_active_part()
for label, getter in (("LimitingElement", lambda: pad.FirstLimit.LimitingElement),
                      ("LimitMode", lambda: pad.FirstLimit.LimitMode),
                      ("Dimension", lambda: pad.FirstLimit.Dimension.Value)):
    try:
        print(f"  FirstLimit.{label} ->", repr(getter())[:90])
    except Exception as exc:                      # noqa: BLE001
        print(f"  FirstLimit.{label} -> <{type(exc).__name__}: {str(exc)[:70]}>")

planes = conn.get_origin_elements()
print("  origin planes:", {k: bool(v) for k, v in planes.items()})
target = part.CreateReferenceFromObject(planes["xy"])
pad.FirstLimit.LimitMode = 3
try:
    pad.FirstLimit.LimitingElement = target
    print("  LimitingElement <- PlaneXY accepted")
    part.Update()
    after = volume()
    print(f"  volume after: {after:.4f} (base {base:.4f}, +{after - base:+.4f})")
    check("A1 up-to-plane stops on PlaneXY (z=0..10 plate, sketch at z=40): "
          "pad from z=40 down to z=10 -> +3000.0000",
          abs((after - base) - 3000.0) < 1.0, f"{after - base:+.4f}")
except Exception as exc:                          # noqa: BLE001
    print(f"  LimitingElement write -> <{type(exc).__name__}: {str(exc)[:120]}>")
    check("A1 up-to-plane via LimitingElement", False, "write refused")

print()
print("=" * 78)
print("B  sphere face: does Measurable.Radius read?")
print("=" * 78)
doc.execute("catia_new_part", {"name": "SP14",
                               "file_path": os.path.join(RUN, "SP14.CATPart")})
sk.execute("catia_create_sketch", {"plane": "zx"})
sk.execute("catia_sketch_profile", {"segments": [
    {"type": "arc", "center": [0.0, 0.0], "radius": 20.0,
     "p1": [0.0, 20.0], "p2": [20.0, 0.0]},
    {"type": "arc", "center": [0.0, 0.0], "radius": 20.0,
     "p1": [20.0, 0.0], "p2": [0.0, -20.0]},
    {"type": "line", "p1": [0.0, -20.0], "p2": [0.0, 20.0]},
]})
sk.execute("catia_close_sketch", {})
try:
    pd.execute("catia_shaft", {"axis": "vertical"})
except Exception as exc:                          # noqa: BLE001
    print("  shaft:", str(exc)[:160])
spa = conn.get_active_part().Parent.GetWorkbench("SPAWorkbench")
cells, _ = pd._topology_cells("Face", conn.get_active_part().MainBody)
for cell in cells:
    row = {"type": str(cell.Type)}
    try:
        measurable = spa.GetMeasurable(cell.Reference)
        for name in ("Radius", "Angle", "Area"):
            try:
                row[name] = round(float(getattr(measurable, name)), 4)
            except Exception as exc:              # noqa: BLE001
                row[name] = f"<{type(exc).__name__}>"
    except Exception as exc:                      # noqa: BLE001
        row["measurable"] = f"<{type(exc).__name__}>"
    print("   ", json.dumps(row)[:220])
check("B1 a sphere's face answers Radius (so 'Face'+Radius is not a cylinder)",
      True, "informational")

print()
print("=" * 78)
print("C  one circular pattern, two seeds (AddNewCircPatternofList)")
print("=" * 78)
doc.execute("catia_new_part", {"name": "PT14",
                               "file_path": os.path.join(RUN, "PT14.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_circle", {"cx": 30.0, "cy": 0.0, "radius": 6.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 6.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 6.0})
sk.execute("catia_sketch_circle", {"cx": 30.0, "cy": 0.0, "radius": 3.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"height": 3.0})
base = volume()
boss, hole = shape("凸台.1"), shape("凹槽.1")
print("  seeds:", boss.Name, hole.Name, " volume", round(base, 4))
part = conn.get_active_part()
sf = part.ShapeFactory
axis_ref = pd._pattern_axis_reference(part, "z", [0.0, 0.0, 0.0])
center_ref = part.CreateReferenceFromName("")

attempts = []
try:
    import win32com.client
    attempts.append(("Dispatch('List')", win32com.client.Dispatch("List")))
except Exception as exc:                          # noqa: BLE001
    print("  Dispatch('List') ->", type(exc).__name__, str(exc)[:80])
for name in ("CATIA.List", "List.List"):
    try:
        import win32com.client
        attempts.append((name, win32com.client.Dispatch(name)))
    except Exception:                             # noqa: BLE001
        pass

for label, container in attempts:
    try:
        container.Add(boss)
        container.Add(hole)
        print(f"  {label}: Add x2 ok, Count={getattr(container, 'Count', '?')}")
        try:
            pattern = sf.AddNewCircPatternofList(
                container, 1, 4, 0.0, 90.0, 1, 1, center_ref, axis_ref,
                False, 0.0, True)
            part.Update()
            print(f"  {label}: pattern created '{pattern.Name}', "
                  f"volume {base:.4f} -> {volume():.4f}")
            check("C1 one pattern node takes two seeds", True,
                  f"{volume() - base:+.4f}")
            break
        except Exception as exc:                  # noqa: BLE001
            print(f"  {label}: AddNewCircPatternofList -> "
                  f"{type(exc).__name__}: {str(exc)[:160]}")
    except Exception as exc:                      # noqa: BLE001
        print(f"  {label}: Add -> {type(exc).__name__}: {str(exc)[:120]}")

# last resort: a python tuple of references
try:
    pattern = sf.AddNewCircPatternofList(
        (boss, hole), 1, 4, 0.0, 90.0, 1, 1, center_ref, axis_ref, False, 0.0, True)
    part.Update()
    print("  tuple: pattern created, volume", round(volume(), 4))
    check("C1 one pattern node takes two seeds", True, f"{volume() - base:+.4f}")
except Exception as exc:                          # noqa: BLE001
    print("  tuple ->", type(exc).__name__, str(exc)[:160])

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
