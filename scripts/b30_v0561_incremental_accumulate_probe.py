"""P1-1: which AddObjectToFillet kills the batch, and can the rest survive?

The stadium plate answered 0/12 with `AddObjectToFillet 失败` and left a fillet in
the tree. One failing reference aborting the whole one-feature build would explain
it, and it would be OUR bug rather than CATIA's: the CATIA UI selects all the
edges and says nothing when one of them is already covered by the chain another
one started.

So this builds ONE feature by hand, adds each remaining reference separately, and
records which ones CATIA accepts - then updates the feature with whatever
survived. If 8 of 12 are accepted and the update succeeds, the fix is tolerance in
the accumulation, not a new geometry route.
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
                   "probe1212f_" + str(int(time.time()))[-6:])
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


path = os.path.join(RUN, "STAD.CATPart")
doc.execute("catia_new_part", {"name": "STAD", "file_path": path})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((10, 0), (30, 0)),
    {"type": "arc", "center": [30, 10], "radius": 10.0,
     "start_angle": -90.0, "end_angle": 90.0},
    line((30, 20), (10, 20)),
    {"type": "arc", "center": [10, 10], "radius": 10.0,
     "start_angle": 90.0, "end_angle": 270.0},
]})
pd.execute("catia_pad", {"height": 1.0})

part = conn.get_active_part()
body = conn.get_active_part_body()
sf = part.ShapeFactory

rows = json.loads(pd.execute("catia_list_edges", {})).get("edges") or []
print("edges:", [(row["name"], row.get("length_mm")) for row in rows])

# Resolve every reference by name, through the tool's OWN edge enumeration:
# a Body has no `.Edges` collection on this build, and the cells it does expose
# are what `_edge_table` reads (measured here, not assumed).
table = pd._edge_table(body, lengths=False)
refs = {f"Edge.{row['index']}": row["cell"] for row in table}
names = [f"Edge.{row['index']}" for row in table]
print("resolved", len(names), "edge cells")
print("volume before:", volume(), "| faces:",
      json.loads(pd.execute("catia_list_faces", {})).get("count"))

print()
print("=" * 78)
print("ONE feature, references added one at a time, failures recorded")
print("=" * 78)
first = names[0]
reference = refs[first].Reference
feature = sf.AddNewSolidEdgeFilletWithConstantRadius(reference, 0, 0.5)
print("started the feature from", first)

accepted = [first]
rejected = []
for name in names[1:]:
    try:
        feature.AddObjectToFillet(refs[name].Reference)
        accepted.append(name)
        print(f"   {name:>8} accepted")
    except Exception as error:                     # noqa: BLE001
        rejected.append((name, str(error).splitlines()[0][:90]))
        print(f"   {name:>8} REJECTED: {str(error).splitlines()[0][:80]}")

print()
print(f"accepted {len(accepted)}/{len(names)}:", accepted)
print(f"rejected {len(rejected)}:", [name for name, _ in rejected])
print()
try:
    part.UpdateObject(feature)
    print("UpdateObject: ok")
except Exception as error:                         # noqa: BLE001
    print("UpdateObject REFUSED:", str(error).splitlines()[0][:200])

print("volume after:", volume(), "| faces:",
      json.loads(pd.execute("catia_list_faces", {})).get("count"))
print("features:", json.loads(pd.execute("catia_list_features", {})).get("features"))

# And what is left in the edge table after that partial build?
rows2 = json.loads(pd.execute("catia_list_edges", {})).get("edges") or []
print("edges now:", len(rows2), "| lengths:",
      sorted(round(row.get("length_mm") or 0, 3) for row in rows2))

print()
print("done; run dir", RUN)
