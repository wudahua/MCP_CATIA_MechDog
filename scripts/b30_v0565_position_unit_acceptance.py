"""0.3.186 acceptance: position_unit is usable, and a 1000x cannot be silent.

1. the default path is unchanged (30-degree rotation, exact COG and box);
2. `position_unit='m'` really multiplies every placement by 1000 - proven on a
   part whose pose is known, not by reading the code;
3. an assembly whose instances all sit within 0.05 mm of the origin while their
   parts are millimetres across now answers SUSPECT_UNIT instead of quietly
   producing the report's numbers;
4. a normal assembly does NOT get that warning (the check is one-sided, so it
   cannot cry wolf on correct data).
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
                   "probe1212l_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
asm = AssemblyTools(conn)
RESULTS = []


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def check(label, ok, detail=""):
    RESULTS.append(bool(ok))
    print(("   PASS  " if ok else "   FAIL  ") + label
          + ("" if ok else "   <- " + str(detail)[:260]))


part = os.path.join(RUN, "B.CATPart")
doc.execute("catia_new_part", {"name": "B", "file_path": part})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((0, 0), (20, 0)), line((20, 0), (20, 10)),
    line((20, 10), (0, 10)), line((0, 10), (0, 0))]})
pd.execute("catia_pad", {"height": 4.0})
doc.execute("catia_save_document", {"save": True})

angle = math.radians(30.0)
c, s30 = math.cos(angle), math.sin(angle)
X, Y, Z = [c, s30, 0.0], [-s30, c, 0.0], [0.0, 0.0, 1.0]
O = [-50.0, -40.0, 140.0]


def new_assembly(tag, placements):
    prod = os.path.join(RUN, tag + ".CATProduct")
    doc.execute("catia_new_product", {"name": tag, "file_path": prod})
    for _ in placements:
        asm.execute("catia_add_component", {"file_path": part})
    for index, translation in enumerate(placements, start=1):
        if translation is None:
            continue
        asm.execute("catia_set_component_transform", {
            "component_name": str(index),
            "transform_13": X + Y + Z + list(translation) + [1.0],
            "translation_unit": "mm",
            "rotation_convention": "matrix",
        })
    return prod


print("=" * 78)
print("1  default path: unchanged, and it says which unit it used")
print("=" * 78)
new_assembly("A1", [[0.0, 0.0, 0.0], O])
inertia = json.loads(me.execute("catia_get_inertia", {}))
row = inertia["components"][1]
print("   BLK.2 COG:", row["center_of_gravity_mm"],
      "| placement:", row["placement_mm"])
check("unit echoed", inertia.get("position_unit_used") == "mm",
      inertia.get("position_unit_used"))
expected = [O[i] + X[i] * 10.0 + Y[i] * 5.0 + Z[i] * 2.0 for i in range(3)]
check("COG is O + R*g", all(abs(row["center_of_gravity_mm"][k] - expected[i]) < 1e-3
                            for i, k in enumerate("xyz")),
      (row["center_of_gravity_mm"], expected))
check("no unit warning on correct data", "placement_scale" not in inertia,
      inertia.get("placement_scale"))

print()
print("=" * 78)
print("2  position_unit='m' multiplies every placement by 1000")
print("=" * 78)
metres = json.loads(me.execute("catia_get_inertia", {"position_unit": "m"}))
row_m = metres["components"][1]
print("   BLK.2 placement_mm:", row_m["placement_mm"])
check("unit echoed as m", metres.get("position_unit_used") == "m",
      metres.get("position_unit_used"))
check("placement scaled to 1000x",
      all(abs(row_m["placement_mm"][k] - 1000.0 * O[i]) < 1e-3
          for i, k in enumerate("xyz")),
      row_m["placement_mm"])

box_m = json.loads(me.execute("catia_get_bounding_box", {"position_unit": "m"}))
# The GEOMETRY stays in millimetres - only the placement is in the stated unit -
# so the rotated local extent (-5.0 .. 17.32 about the origin) is added to the
# scaled translation, not scaled with it. 1000 * -50 + (-5.0) = -50005.
check("box route scales the placement, not the geometry",
      abs(box_m["components"][1]["min"]["x"] - (-50005.0)) < 0.01
      and abs(box_m["components"][1]["max"]["z"] - 140004.0) < 0.01,
      box_m["components"][1])

print()
print("=" * 78)
print("3  a 1000x-shaped assembly now says SUSPECT_UNIT")
print("=" * 78)
# placements that are 1/1000 of the real ones: exactly what a metres/millimetres
# mix produces when it is read in the wrong unit
new_assembly("A2", [[0.0, 0.0, 0.0], [O[0] / 1000.0, O[1] / 1000.0, O[2] / 1000.0]])
suspect = json.loads(me.execute("catia_get_inertia", {}))
print("   center_of_gravity_mm:", suspect["center_of_gravity_mm"])
print("   placement_scale:", json.dumps(suspect.get("placement_scale"),
                                          ensure_ascii=False)[:300])
check("verdict SUSPECT_UNIT",
      (suspect.get("placement_scale") or {}).get("verdict") == "SUSPECT_UNIT",
      suspect.get("placement_scale"))
check("the remedy names position_unit='m'",
      "position_unit='m'" in json.dumps(suspect.get("placement_scale"),
                                        ensure_ascii=False),
      suspect.get("placement_scale"))

print()
print("=" * 78)
print("4  a normal assembly at 1 mm apart is NOT flagged")
print("=" * 78)
new_assembly("A3", [[0.0, 0.0, 0.0], [1.5, 0.0, 0.0]])
plain = json.loads(me.execute("catia_get_inertia", {}))
check("no warning at a legitimate 1.5 mm spacing",
      "placement_scale" not in plain, plain.get("placement_scale"))

print()
print("=" * 78)
print(f"RESULT {sum(RESULTS)}/{len(RESULTS)}")
print("=" * 78)
