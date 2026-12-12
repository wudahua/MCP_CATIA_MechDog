"""The 2026-12-12 report, measured on the two things it actually claims.

Claim A: `Position.GetComponents()` is METRES on this build, so the assembly
transform adds O/1000 - which is exactly the report's P05 value, (O/1000).
0.3.184 measured "millimetres" from a world box, which cannot separate the unit
from the transform doing the same thing. This writes a known number in and reads
the 12 raw components back, so the unit is the answer and not an inference.

Claim B: the per-instance centre of gravity and box lose the rotation (COG) or the
rotation (box). 0.3.184's check used an IDENTITY rotation, where R = I makes
`R*g + O`, `R*g` and `g + O` the same number - so it could not see either. This
one rotates by 30 degrees about Z, where all three answers differ by 4-9 mm.
"""

import json
import math
import os
import sys
import time

sys.path.insert(0, ".")

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = os.path.join(os.environ.get("TEMP", "."),
                   "probe1212j_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
asm = AssemblyTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


# a 20 x 10 x 4 block: local COG (10, 5, 2), local box 0..20 / 0..10 / 0..4
part = os.path.join(RUN, "BLK.CATPart")
doc.execute("catia_new_part", {"name": "BLK", "file_path": part})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((0, 0), (20, 0)), line((20, 0), (20, 10)),
    line((20, 10), (0, 10)), line((0, 10), (0, 0))]})
pd.execute("catia_pad", {"height": 4.0})
doc.execute("catia_save_document", {"save": True})
local = json.loads(me.execute("catia_get_inertia", {}))
print("part COG (local):", local.get("center_of_gravity_mm"),
      "| volume:", local.get("volume_mm3"))
print("part box (local):",
      json.dumps(json.loads(me.execute("catia_get_bounding_box", {}))
                 .get("min")), "/",
      json.dumps(json.loads(me.execute("catia_get_bounding_box", {}))
                 .get("max")))

prod = os.path.join(RUN, "BLKASM.CATProduct")
doc.execute("catia_new_product", {"name": "BLKASM", "file_path": prod})
for _ in range(2):
    asm.execute("catia_add_component", {"file_path": part})

product = conn.active_document.Product

print()
print("=" * 78)
print("A  what unit does Position actually hold?")
print("=" * 78)
# A 30-degree rotation about Z: local x -> (cos, sin, 0), local y -> (-sin, cos, 0)
angle = math.radians(30.0)
c, s_ = math.cos(angle), math.sin(angle)
X = [c, s_, 0.0]
Y = [-s_, c, 0.0]
Z = [0.0, 0.0, 1.0]
O = [-50.0, -40.0, 140.0]

asm.execute("catia_set_component_transform", {
    "component_name": "2",
    "transform_13": X + Y + Z + O + [1.0],
    "translation_unit": "mm",
    "rotation_convention": "matrix",
})

from catia_mcp.tools.assembly import position_components
raw = position_components(conn.app, product.Products.Item(2).Position)
print("written O (mm):", O)
print("Position.GetComponents()[9:12]:", [round(float(v), 6) for v in raw[9:12]])
print("  -> if that reads", O, "the unit is mm; if it reads",
      [v / 1000.0 for v in O], "the unit is metres")
listed = json.loads(asm.execute("catia_list_components", {}))
for entry in listed["components"]:
    print(f"  list_components[{entry['index']}] name={entry['name']!r} "
          f"position={entry.get('position')} translation={entry.get('translation')}")

print()
print("=" * 78)
print("B  per-instance COG and box with a 30-degree rotation")
print("=" * 78)


def world(p):
    return [O[i] + X[i] * p[0] + Y[i] * p[1] + Z[i] * p[2] for i in range(3)]


g_local = [10.0, 5.0, 2.0]
expected_cog = world(g_local)
corners = [[x, y, z] for x in (0.0, 20.0) for y in (0.0, 10.0) for z in (0.0, 4.0)]
rotated = [world(p) for p in corners]
expected_min = [min(p[i] for p in rotated) for i in range(3)]
expected_max = [max(p[i] for p in rotated) for i in range(3)]
print("expected world COG:", [round(v, 4) for v in expected_cog])
print("expected world box:", [round(v, 4) for v in expected_min], "/",
      [round(v, 4) for v in expected_max])
# the two failure shapes the report names
print("  wrong shape 'R*g only':     ",
      [round(v, 4) for v in
       [sum(X[i] * g_local[0] + Y[i] * g_local[1] + Z[i] * g_local[2]
            for i in range(3))]][0:3])
print("  wrong shape 'g + O':        ",
      [round(g_local[i] + O[i], 4) for i in range(3)])

inertia = json.loads(me.execute("catia_get_inertia", {}))
print()
print("assembly COG:", inertia.get("center_of_gravity_mm"),
      "| expected:", [round(v, 4) for v in
                      [(expected_cog[i] + [10.0, 5.0, 2.0][i]) / 2.0
                       for i in range(3)]])
print("inertia keys:", sorted(inertia.keys()))
for key in ("components", "instances", "leaves", "parts"):
    value = inertia.get(key)
    if isinstance(value, list) and value and isinstance(value[0], dict):
        print(f"{key} ({len(value)} row(s)):")
        for row in value:
            print("  ", json.dumps(row, ensure_ascii=False)[:300])
    elif value is not None:
        print(key, "=", json.dumps(value, ensure_ascii=False)[:200])

box = json.loads(me.execute("catia_get_bounding_box", {}))
print()
print("assembly box:", json.dumps(box.get("min")), "/", json.dumps(box.get("max")))
print("box keys:", sorted(box.keys()))
for key in ("components", "instances", "skipped"):
    value = box.get(key)
    if isinstance(value, list) and value and isinstance(value[0], dict):
        print(f"{key} ({len(value)} row(s)):")
        for row in value:
            print("  ", json.dumps({k: row.get(k) for k in
                                    ("component", "name", "min", "max",
                                     "dimensions", "source", "error")},
                                   ensure_ascii=False)[:320])
    elif value is not None:
        print(key, "=", json.dumps(value, ensure_ascii=False)[:240])

print()
print("done; run dir", RUN)
