"""0.3.185 acceptance: the tolerant one-feature build, and what must not regress.

1. the stadium plate that answered 0/12 -> 8/12 in ONE feature, 703.2006 mm3,
   which is the number a hand-built accumulation measured;
2. the shapes that already worked (12 straight edges, 84 edges, a 4-edge loop)
   must answer exactly as they did;
3. an impossible radius must still REFUSE - a tolerant accumulation is not a
   licence to report success for edges that are not rounded;
4. the prose must name the edges it did not add, so a caller is never told
   "8/12 done" without being told what the other four are.
"""

import json
import os
import sys
import time

sys.path.insert(0, ".")

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = os.path.join(os.environ.get("TEMP", "."),
                   "probe1212g_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)

RESULTS = []


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def check(label, ok, detail=""):
    RESULTS.append(bool(ok))
    print(("   PASS  " if ok else "   FAIL  ") + label
          + ("" if ok else "   <- " + str(detail)[:300]))


def volume():
    try:
        return json.loads(me.execute("catia_get_inertia", {})).get("volume_mm3")
    except Exception as error:                     # noqa: BLE001
        return None


def faces():
    try:
        return json.loads(pd.execute("catia_list_faces", {})).get("count")
    except Exception:                              # noqa: BLE001
        return None


def edges():
    return json.loads(pd.execute("catia_list_edges", {})).get("edges") or []


def new_part(tag, segments, height):
    path = os.path.join(RUN, tag + ".CATPart")
    doc.execute("catia_new_part", {"name": tag, "file_path": path})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_profile", {"segments": segments})
    pd.execute("catia_pad", {"height": height})
    return path


box = [line((0, 0), (40, 0)), line((40, 0), (40, 20)),
       line((40, 20), (0, 20)), line((0, 20), (0, 0))]
stadium = [line((10, 0), (30, 0)),
           {"type": "arc", "center": [30, 10], "radius": 10.0,
            "start_angle": -90.0, "end_angle": 90.0},
           line((30, 20), (10, 20)),
           {"type": "arc", "center": [10, 10], "radius": 10.0,
            "start_angle": 90.0, "end_angle": 270.0}]


def fillet(radius, names, **kwargs):
    try:
        return str(pd.execute("catia_fillet",
                              dict({"radius": radius, "edge_names": names},
                                   **kwargs))), None, None
    except Exception as error:                     # noqa: BLE001
        return None, getattr(error, "code", None), getattr(error, "data", None)


print("=" * 78)
print("1  stadium, 1 mm, R0.5 on all 12 - the case that answered 0/12")
print("=" * 78)
new_part("A1", stadium, 1.0)
names = [row["name"] for row in edges()]
check("12 edges enumerated", len(names) == 12, names)
text, code, data = fillet(0.5, names)
print("   reply:", (text or str(code))[:700])
check("answers instead of refusing", text is not None, code)
check("the eight long edges are the ones built", "8/12" in (text or ""), text)
check("volume 703.2006 (hand-built reference)", abs((volume() or 0) - 703.2006) < 0.002,
      volume())
check("one fillet in the tree, 10 faces", faces() == 10, faces())
check("the prose names the edges it did not add",
      "refused by AddObjectToFillet" in (text or ""), text)
check("and names at least one of the four seam edges",
      any(f"Edge.{n}" in (text or "") for n in (4, 7, 10, 12)), text)

print()
print("=" * 78)
print("2  an impossible radius on a 1 mm plate must still REFUSE")
print("=" * 78)
new_part("A2", box, 1.0)
names2 = [row["name"] for row in edges()]
text2, code2, data2 = fillet(2.0, names2)
print("   reply:", (text2 or str(code2))[:400])
check("refuses", text2 is None, text2)
check("with a code", code2 in ("EDGES_REJECTED", "PARTIAL_EDGES_FAILED"), code2)
check("and names a leftover feature when the tree changed",
      (data2 or {}).get("features_left") is not None, data2)

print()
print("=" * 78)
print("3  the twelve straight edges of a 1 mm plate: 787.2198, as in 0.3.184")
print("=" * 78)
new_part("A3", box, 1.0)
names3 = [row["name"] for row in edges()]
text3, code3, data3 = fillet(0.5, names3)
print("   reply:", (text3 or str(code3))[:300])
check("built", text3 is not None, code3)
check("volume 787.2198", abs((volume() or 0) - 787.2198) < 0.002, volume())
check("10 faces", faces() == 10, faces())

print()
print("=" * 78)
print("4  the 84-edge comb: every edge built, 759.4578, as in 0.3.184")
print("=" * 78)
new_part("A4", box, 1.0)
x = 8.0
for _ in range(6):
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_profile", {"segments": [
        line((x, 9), (x + 2, 9)), line((x + 2, 9), (x + 2, 11)),
        line((x + 2, 11), (x, 11)), line((x, 11), (x, 9))]})
    pd.execute("catia_pocket", {"depth": 1.0})
    x += 5.0
names4 = [row["name"] for row in edges()]
text4, code4, data4 = fillet(0.5, names4)
print("   reply:", (text4 or str(code4))[:220])
check("84 edges enumerated", len(names4) == 84, len(names4))
check("all of them built", f"{len(names4)}/{len(names4)}" in (text4 or ""), text4)
check("volume 759.4578", abs((volume() or 0) - 759.4578) < 0.002, volume())

print()
print("=" * 78)
print("5  a 30 mm block, R3 on its four bottom edges: one feature, 10 faces")
print("=" * 78)
new_part("A5", [line((0, 0), (30, 0)), line((30, 0), (30, 30)),
                line((30, 30), (0, 30)), line((0, 30), (0, 0))], 30.0)
bottom = [row["name"] for row in edges() if abs((row.get("length_mm") or 0) - 30) < 0.01]
text5, code5, data5 = fillet(3.0, bottom[:4])
print("   reply:", (text5 or str(code5))[:220])
check("built on the edges given", text5 is not None, code5)
check("10 faces", faces() == 10, faces())

print()
print("=" * 78)
print(f"RESULT {sum(RESULTS)}/{len(RESULTS)}")
print("=" * 78)
