"""P1-1, third shape: an outline with ARCS, which is what a rod looks like.

The three straight-edge shapes (12, 24 and 84 edges at R = half thickness) all
built, so "half thickness cannot be built" is already false as a general rule.
What none of them had is a tangent edge between a line and an arc - the place
CATIA's fillet actually propagates, and the mechanism the report names
(chain 15.19 mm against edges 0.89..4.62 mm).

A stadium plate (two 40 mm lines + two R10 arcs) at 1 mm, R0.5 on every edge, is
that geometry with nothing else in it. The single-edge tangency case is measured
in the same run, because that is the report's fifth attempt.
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
                   "probe1212e_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def volume():
    try:
        return json.loads(me.execute("catia_get_inertia", {})).get("volume_mm3")
    except Exception as error:                     # noqa: BLE001
        return "no volume: " + str(error)[:60]


def report(title, radius, names, **kwargs):
    print()
    print(f"-- {title}: R{radius}, {len(names)} edges, {kwargs or 'guard on'}")
    before = volume()
    try:
        out = pd.execute("catia_fillet",
                         dict({"radius": radius, "edge_names": names}, **kwargs))
        text = str(out)
        print("   RETURNED:", text[:420])
    except Exception as error:                     # noqa: BLE001
        data = getattr(error, "data", None) or {}
        print("   REFUSED", getattr(error, "code", None),
              "| modified:", getattr(error, "modified", None))
        print("   first line:", str(error).splitlines()[0][:280])
        if data:
            print("   done:", data.get("done"), "/", data.get("requested"),
                  "| features_left:", data.get("features_left"))
    print(f"   volume {before} -> {volume()}")


def stadium(tag):
    path = os.path.join(RUN, tag + ".CATPart")
    doc.execute("catia_new_part", {"name": tag, "file_path": path})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    # stadium: straight 40 mm sides, R10 semicircular ends, centred at (20, 10)
    sk.execute("catia_sketch_profile", {"segments": [
        line((10, 0), (30, 0)),
        {"type": "arc", "center": [30, 10], "radius": 10.0,
         "start_angle": -90.0, "end_angle": 90.0},
        line((30, 20), (10, 20)),
        {"type": "arc", "center": [10, 10], "radius": 10.0,
         "start_angle": 90.0, "end_angle": 270.0},
    ]})
    pd.execute("catia_pad", {"height": 1.0})
    return path


print("=" * 78)
print("1  stadium plate, 1 mm thick, R0.5 on EVERY edge (arcs included)")
print("=" * 78)
stadium("ST")
table = json.loads(pd.execute("catia_list_edges", {})).get("edges") or []
for row in table:
    print(f"   {row['name']:>8}  L={row.get('length_mm')}")
print("   volume before:", volume())
report("every edge", 0.5, [row["name"] for row in table])

print()
print("=" * 78)
print("2  one straight edge with propagation='tangency' (report attempt 5)")
print("=" * 78)
stadium("ST2")
table = json.loads(pd.execute("catia_list_edges", {})).get("edges") or []
straight = [row["name"] for row in table if (row.get("length_mm") or 0) > 20]
print("   straight edges:", straight)
if straight:
    report("one edge, tangency", 0.5, straight[:1], propagation="tangency")
    if straight:
        report("one edge, tangency, overcut allowed", 0.5, straight[:1],
               propagation="tangency", allow_overcut=True)

print()
print("=" * 78)
print("3  stadium again, guard off, all edges")
print("=" * 78)
stadium("ST3")
table = json.loads(pd.execute("catia_list_edges", {})).get("edges") or []
report("every edge, guard off", 0.5, [row["name"] for row in table],
       allow_overcut=True)

print()
print("done; run dir", RUN)
