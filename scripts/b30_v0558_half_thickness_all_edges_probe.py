"""P1-1, the decisive experiment: is R = half thickness buildable at all?

0.3.184 measured the 8 LONG rim edges of a 1 mm plate and called the case closed.
That was the wrong sample: a 40x20x1 box has 12 edges, and the four 1 mm vertical
ones are exactly the "short edge" the report complains about - a round of R0.5 on
a 1 mm edge consumes the whole edge. So the first test here puts ALL 12 in one
feature, and the rest add the shapes the report describes (short edges from a
through slot, 50-ish edges, R0.45).

Every attempt reads the volume before and after, so "it said done" is never the
answer.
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
                   "probe1212c_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)

STATE = {"name": "?"}


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def new_plate(profile, thickness, tag):
    STATE["name"] = tag
    path = os.path.join(RUN, tag + ".CATPart")
    doc.execute("catia_new_part", {"name": tag, "file_path": path})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_profile", {"segments": profile})
    pd.execute("catia_pad", {"height": thickness})
    return path


def volume():
    try:
        payload = json.loads(me.execute("catia_get_inertia", {}))
        return payload.get("volume_mm3")
    except Exception as error:                     # noqa: BLE001
        return "no volume: " + str(error)[:60]


def edges():
    payload = json.loads(pd.execute("catia_list_edges", {"coords": False}))
    return payload.get("edges") or []


def faces():
    try:
        return json.loads(pd.execute("catia_list_faces", {})).get("count")
    except Exception:                              # noqa: BLE001
        return "?"


def attempt(title, radius, names, **kwargs):
    print()
    print(f"-- {title}: R{radius} on {len(names)} edge(s), {kwargs}")
    before = volume()
    try:
        out = pd.execute("catia_fillet",
                         dict({"radius": radius, "edge_names": names}, **kwargs))
        payload = json.loads(out) if isinstance(out, str) and out.lstrip().startswith("{") else {"raw": str(out)[:300]}
        data = payload.get("data") or {}
        print("   RETURNED ok; done:", data.get("done"), "/", data.get("requested"),
              "| features_left:", data.get("features_left"))
        print("   message:", str(payload.get("message"))[:300])
    except Exception as error:                     # noqa: BLE001
        data = getattr(error, "data", None) or {}
        print("   REFUSED", getattr(error, "code", None),
              "| modified:", getattr(error, "modified", None))
        print("   first line:", str(error).splitlines()[0][:220])
        detail = data.get("rejected_detail") or []
        for row in detail[:4]:
            print("     -", json.dumps(row, ensure_ascii=False)[:240])
        if data.get("done") is not None:
            print("   done:", data.get("done"), "/", data.get("requested"))
        print("   features_left:", data.get("features_left"))
    after = volume()
    print(f"   volume {before} -> {after} | faces {faces()}")
    return after


# ---------------------------------------------------------------- 1: all 12
print("=" * 78)
print("1  a 40x20x1 plate, R0.5 on ALL twelve edges (the four 1 mm verticals "
      "included)")
print("=" * 78)
new_plate([line((0, 0), (40, 0)), line((40, 0), (40, 20)),
           line((40, 20), (0, 20)), line((0, 20), (0, 0))], 1.0, "P12")
table = edges()
for row in table:
    print(f"   {row['name']:>10}  {row.get('length_mm')}")
all12 = [row["name"] for row in table]
print("   volume before:", volume(), "| edges:", len(all12), "| faces:", faces())
attempt("all 12, guard on", 0.5, all12)

# ------------------------------------------------------------ 2: a fresh one
print()
print("=" * 78)
print("2  the same twelve on a FRESH plate, guard OFF (is it the guard?)")
print("=" * 78)
new_plate([line((0, 0), (40, 0)), line((40, 0), (40, 20)),
           line((40, 20), (0, 20)), line((0, 20), (0, 0))], 1.0, "P12B")
table = edges()
all12b = [row["name"] for row in table]
print("   volume before:", volume(), "| edges:", len(all12b))
attempt("all 12, guard off", 0.5, all12b, allow_overcut=True)

# ------------------------------------------------- 3: short edges from a slot
print()
print("=" * 78)
print("3  a 1 mm plate with a 3x3 through slot (short edges next to long ones)")
print("=" * 78)
new_plate([line((0, 0), (40, 0)), line((40, 0), (40, 20)),
           line((40, 20), (0, 20)), line((0, 20), (0, 0))], 1.0, "PSLOT")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((10, 10), (13, 10)), line((13, 10), (13, 13)),
    line((13, 13), (10, 13)), line((10, 13), (10, 10))]})
pd.execute("catia_pocket", {"depth": 1.0})
table = edges()
for row in table:
    print(f"   {row['name']:>10}  {row.get('length_mm')}")
print("   volume before:", volume(), "| edges:", len(table), "| faces:", faces())
short = [row["name"] for row in table]
attempt("every edge, guard on", 0.5, short)

# ------------------------------------------------------ 4: R0.45 (report ③)
print()
print("=" * 78)
print("4  a fresh slotted plate at R0.45 (the report's third attempt)")
print("=" * 78)
new_plate([line((0, 0), (40, 0)), line((40, 0), (40, 20)),
           line((40, 20), (0, 20)), line((0, 20), (0, 0))], 1.0, "PSLOT45")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((10, 10), (13, 10)), line((13, 10), (13, 13)),
    line((13, 13), (10, 13)), line((10, 13), (10, 10))]})
pd.execute("catia_pocket", {"depth": 1.0})
table = edges()
print("   volume before:", volume(), "| edges:", len(table))
attempt("every edge at 0.45", 0.45, [row["name"] for row in table])

print()
print("=" * 78)
print("done; run dir", RUN)
