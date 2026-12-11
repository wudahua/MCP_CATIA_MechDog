"""B30 probe 2026-12-11 (seventh cell): one circular pattern, two seeds.

The type library says `ShapeFactory.AddNewCircPatternofList(iShapeToCopy, ...)`
exists with the same twelve parameters after the seed. What "List" means at the
COM boundary is the question, so this tries the two shapes a Python caller can
build: a tuple of feature objects and a list of them.

Geometry (all connected, so the body is one solid):
    plate 100 x 40 x 4 at z 0..4
    boss  r=6 at (30,0), z 4..10        -> +678.5840
    hole  r=3 at (30,0), z 4..10 cut    -> -169.6460
    then 4 copies at 90 deg about z
Expected if the pattern takes BOTH seeds:
    volume = plate + 4*(678.5840-169.6460) = 4000 + 4*508.938 = 6035.7520
Expected if it takes only the boss:
    plate + 4*678.5840 - 169.6460 = 6544.69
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

RUN = tempfile.mkdtemp(prefix="probe12017_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe12017_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    return float(json.loads(me.execute("catia_get_inertia", {}))
                 .get("volume_mm3") or 0.0)


doc.execute("catia_new_part", {"name": "PS17",
                               "file_path": os.path.join(RUN, "PS17.CATPart")})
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
print("volume before the pattern:", round(base, 4))
# both seeds: plate + 4 x (r6 h6 boss + r3 column standing 6 mm above it)
expected_both = 4000.0 + 4.0 * (math.pi * 36 * 6 + math.pi * 9 * 6)
# the last seed only: the r3 column copied, the r6 boss left alone
expected_boss_only = 4000.0 + math.pi * 36 * 6 + 4.0 * math.pi * 9 * 6
print(f"both seeds -> {expected_both:.4f}   last seed only -> {expected_boss_only:.4f}")

part = conn.get_active_part()
sf = part.ShapeFactory
shapes = part.MainBody.Shapes
items = [shapes.Item(i) for i in range(1, int(shapes.Count) + 1)]
print("tree:", [str(getattr(item, "Name", "?")) for item in items])
boss = items[1]
hole = items[2]
axis_ref = pd._pattern_axis_reference(part, "z", [0.0, 0.0, 0.0])
center_ref = part.CreateReferenceFromName("")

for label, payload in (("tuple", (boss, hole)), ("list", [boss, hole])):
    try:
        pattern = sf.AddNewCircPatternofList(
            payload, 1, 4, 0.0, 90.0, 1, 1, center_ref, axis_ref,
            False, 0.0, True)
        part.Update()
        after = volume()
        print(f"  {label}: created '{pattern.Name}' -> {after:.4f} "
              f"(+{after - base:+.4f})")
        if abs(after - expected_both) < 2.0:
            print("  RESULT: the pattern took BOTH seeds")
        elif abs(after - expected_boss_only) < 2.0:
            print("  RESULT: the pattern took the LAST seed only")
        else:
            print("  RESULT: neither expectation - inspect the volume")
        break
    except Exception as exc:                      # noqa: BLE001
        print(f"  {label}: {type(exc).__name__}: {str(exc)[:220]}")

close_all()
print("probes at", RUN)
