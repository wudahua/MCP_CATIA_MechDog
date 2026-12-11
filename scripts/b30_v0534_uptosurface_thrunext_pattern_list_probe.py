"""B30 probe 2026-12-11 (sixth cell): the last three questions, all on the
same cylinder so A and B are comparable.

A. `LimitMode=4` (catUpToSurface) with `LimitingElement` set to a FACE of the
   body: does the pad end ON that curved face (2021.0331, the analytic trimmed
   volume) or on a plane through it (4000)?

B. `LimitMode=5` (catUpThruNextLimit) on the same sketch: does it pass through
   the first wall and stop at the second (5978.9669), or stop at the first
   (2021.0331), or nothing?

C. `AddNewCircPatternofList` with a boss and its hole (flat 20x20 plate, boss
   r=6 on top, hole r=3 through the boss; the pocket must cut DOWN).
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

RUN = tempfile.mkdtemp(prefix="probe12015_")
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
        if "probe12015_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    return float(json.loads(me.execute("catia_get_inertia", {}))
                 .get("volume_mm3") or 0.0)


def cylinder(name):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 20.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 40.0})


def air_pad():
    """1 mm blind pad at x=40 pointing -X, plus the cylinder face reference."""
    sk.execute("catia_create_sketch", {"plane": "yz", "offset": 40.0})
    sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": 15.0,
                                          "x2": 5.0, "y2": 25.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 1.0, "direction": "reverse"})
    part = conn.get_active_part()
    shapes = part.MainBody.Shapes
    pad = shapes.Item(int(shapes.Count))
    cells, _ = pd._topology_cells("Face", part.MainBody)
    face_ref = None
    for cell in cells:
        try:
            if str(cell.Type) == "CylindricalFace":
                face_ref = cell.Reference
                break
        except Exception:                         # noqa: BLE001
            continue
    return part, pad, face_ref


print("=" * 78)
print("A  up_to_surface (LimitMode=4) with a cylindrical face as LimitingElement")
print("=" * 78)
cylinder("SF15")
base = volume()
part, pad, face_ref = air_pad()
print("  face reference:", "yes" if face_ref is not None else "NONE")
pad.FirstLimit.LimitMode = 4
try:
    pad.FirstLimit.LimitingElement = face_ref
    print("  LimitingElement <- cylindrical face accepted")
    part.Update()
    after = volume()
    print(f"  volume: {base:.4f} -> {after:.4f} (+{after - base:+.4f})")
    check("A1 the pad ends ON the curved face (2021.0331), not on its plane (4000)",
          abs((after - base) - 2021.0331) < 1.0, f"{after - base:+.4f}")
except Exception as exc:                          # noqa: BLE001
    print("  face as LimitingElement ->", type(exc).__name__, str(exc)[:160])
    check("A1 up_to_surface with a face", False, "refused")

print()
print("=" * 78)
print("B  up_thru_next (LimitMode=5)")
print("=" * 78)
cylinder("TN15")
base = volume()
part, pad, _face_ref = air_pad()
pad.FirstLimit.LimitMode = 5
try:
    part.Update()
    after = volume()
    print(f"  volume: {base:.4f} -> {after:.4f} (+{after - base:+.4f})")
    check("B1 up_thru_next goes through the first wall (5978.9669)"
          if abs((after - base) - 5978.9669) < 1.0 else
          "B1 up_thru_next: what it answered",
          True, f"{after - base:+.4f}")
except Exception as exc:                          # noqa: BLE001
    print("  mode 5 ->", type(exc).__name__, str(exc)[:160])

print()
print("=" * 78)
print("C  one circular pattern, two seeds")
print("=" * 78)
doc.execute("catia_new_part", {"name": "PT15",
                               "file_path": os.path.join(RUN, "PT15.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -20.0, "y1": -20.0,
                                      "x2": 20.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 4.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 4.0})
sk.execute("catia_sketch_circle", {"cx": 30.0, "cy": 0.0, "radius": 6.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 6.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
sk.execute("catia_sketch_circle", {"cx": 30.0, "cy": 0.0, "radius": 3.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"height": 6.0, "direction": "reverse"})
base = volume()
print("  volume with one boss + one hole:", round(base, 4))

part = conn.get_active_part()
sf = part.ShapeFactory
shapes = part.MainBody.Shapes
names = [getattr(shapes.Item(i), "Name", "?")
         for i in range(1, int(shapes.Count) + 1)]
print("  tree:", names)
boss = [shapes.Item(i) for i in range(1, int(shapes.Count) + 1)
        if str(getattr(shapes.Item(i), "Name", "")).startswith(("凸台", "Pad"))][-1]
hole = [shapes.Item(i) for i in range(1, int(shapes.Count) + 1)
        if str(getattr(shapes.Item(i), "Name", "")).startswith(("凹槽", "Pocket"))][-1]
print("  seeds:", boss.Name, "+", hole.Name)

axis_ref = pd._pattern_axis_reference(part, "z", [0.0, 0.0, 0.0])
center_ref = part.CreateReferenceFromName("")

done = False
for label, payload in (("tuple", (boss, hole)),):
    try:
        pattern = sf.AddNewCircPatternofList(
            payload, 1, 4, 0.0, 90.0, 1, 1, center_ref, axis_ref,
            False, 0.0, True)
        part.Update()
        after = volume()
        print(f"  {label}: pattern '{pattern.Name}' created, "
              f"volume {base:.4f} -> {after:.4f} (+{after - base:+.4f})")
        check("C1 one pattern node takes a boss and its hole", True,
              f"{after - base:+.4f}")
        done = True
    except Exception as exc:                      # noqa: BLE001
        print(f"  {label}: {type(exc).__name__}: {str(exc)[:200]}")

if not done:
    # a python list of references?  the parameter type is a dispatch list
    try:
        pattern = sf.AddNewCircPatternofList(
            [boss, hole], 1, 4, 0.0, 90.0, 1, 1, center_ref, axis_ref,
            False, 0.0, True)
        part.Update()
        print("  list: created", pattern.Name, "volume", round(volume(), 4))
        check("C1 one pattern node takes a boss and its hole", True,
              f"{volume() - base:+.4f}")
    except Exception as exc:                      # noqa: BLE001
        print("  list:", type(exc).__name__, str(exc)[:200])
        check("C1 one pattern node takes a boss and its hole", False,
              "no list form accepted")

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
