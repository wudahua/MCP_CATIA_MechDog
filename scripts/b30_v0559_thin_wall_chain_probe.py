"""P1-1, second shape: thin walls, where the two half-thickness rounds MEET.

The report's edges are 0.89..4.62 mm and its chain is 15.19 mm while the plate is
1 mm thick. A 2 mm wide slot in a 1 mm plate is the smallest case where both
sides' R0.5 rounds arrive at the same mid-plane point - the degenerate geometry
the report names. Six such slots with 3 mm walls put many of them next to each
other, which is what a tangent chain needs.

The batch is the single feature holding every edge (what the CATIA UI builds).
Whether the batch or the per-edge fallback failed is decided by reading the reply
verbatim: the tool reports a batch rebuild failure through `rebuild_error`, and 40
per-edge `UpdateObject` lines only appear after that.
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
                   "probe1212d_" + str(int(time.time()))[-6:])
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


def build_comb(tag, slot_width, wall, count):
    path = os.path.join(RUN, tag + ".CATPart")
    doc.execute("catia_new_part", {"name": tag, "file_path": path})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_profile", {"segments": [
        line((0, 0), (40, 0)), line((40, 0), (40, 20)),
        line((40, 20), (0, 20)), line((0, 20), (0, 0))]})
    pd.execute("catia_pad", {"height": 1.0})
    x = 8.0
    for _ in range(count):
        sk.execute("catia_create_sketch", {"plane": "xy"})
        sk.execute("catia_sketch_profile", {"segments": [
            line((x, 9), (x + slot_width, 9)),
            line((x + slot_width, 9), (x + slot_width, 9 + slot_width)),
            line((x + slot_width, 9 + slot_width), (x, 9 + slot_width)),
            line((x, 9 + slot_width), (x, 9))]})
        pd.execute("catia_pocket", {"depth": 1.0})
        x += slot_width + wall
    return path


def show_edges(limit=40):
    table = json.loads(pd.execute("catia_list_edges", {})).get("edges") or []
    lengths = sorted(row.get("length_mm") or 0 for row in table)
    print(f"   {len(table)} edge(s), lengths {lengths[0]:.3f}..{lengths[-1]:.3f} mm")
    return [row["name"] for row in table]


def attempt(title, radius, names, **kwargs):
    print()
    print(f"-- {title}: R{radius}, {len(names)} edges, {kwargs or 'guard on'}")
    before = volume()
    try:
        out = pd.execute("catia_fillet",
                         dict({"radius": radius, "edge_names": names}, **kwargs))
        print("   RETURNED (raw):", str(out)[:600])
    except Exception as error:                     # noqa: BLE001
        data = getattr(error, "data", None) or {}
        print("   REFUSED", getattr(error, "code", None),
              "| modified:", getattr(error, "modified", None))
        print("   first line:", str(error).splitlines()[0][:260])
        if data:
            print("   done:", data.get("done"), "/", data.get("requested"),
                  "| features_left:", data.get("features_left"))
            detail = data.get("rejected_detail") or []
            print(f"   rejected_detail: {len(detail)} row(s)")
            for row in detail[:3]:
                print("     -", json.dumps(row, ensure_ascii=False)[:260])
    print(f"   volume {before} -> {volume()}")


print("=" * 78)
print("1  six 2 mm slots, 3 mm walls, 1 mm plate, R0.5 on EVERY edge")
print("=" * 78)
build_comb("C2", 2.0, 3.0, 6)
names = show_edges()
print("   volume before:", volume())
attempt("every edge", 0.5, names)

print()
print("=" * 78)
print("2  same shape, guard OFF - does the batch build when the guard is out?")
print("=" * 78)
build_comb("C2B", 2.0, 3.0, 6)
names = show_edges()
print("   volume before:", volume())
attempt("every edge, guard off", 0.5, names, allow_overcut=True)

print()
print("=" * 78)
print("3  a 1.2 mm slot (0.2 mm of wall left between the two rounds) - less "
      "degenerate, same chain")
print("=" * 78)
build_comb("C12", 1.2, 4.0, 6)
names = show_edges()
print("   volume before:", volume())
attempt("every edge", 0.5, names)

print()
print("=" * 78)
print("4  and the same at R0.45 (report ③: 0/50)")
print("=" * 78)
build_comb("C2D", 2.0, 3.0, 6)
names = show_edges()
print("   volume before:", volume())
attempt("every edge at 0.45", 0.45, names)

print()
print("done; run dir", RUN)
