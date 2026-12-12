"""B30 probe 2026-12-12 (P1-1): a 1 mm plate, R = half thickness, all edges at once.

The 2026-12-11 report could build 11 of 50 edges on a 1 mm plate at R0.5, and its
own analysis says why: the tool's over-cut guard budgets each edge as a 90 degree
prism ((1-pi/4)R^2 L), while CATIA's fillet runs along the tangent chain at the
seam - 15.19 mm of removal against edges 0.89..4.62 mm long, i.e. 17x - so the
guard rolls back fillets that are geometrically right. Its report also says the
one-feature path (AddObjectToFillet over every edge, one Update) is how CATIA
itself builds a whole rim.

This probe asks exactly that, on a 40 x 20 x 1 plate:

  1. one feature, every edge, R0.5, guard OFF (allow_overcut=true);
  2. one feature, every edge, R0.5, guard ON  (the shipped default);
  3. one edge at a time, R0.5, guard off.

The analytic target for a full round on a 1 mm plate is that both walls become a
half cylinder: the removed volume is the plate's 4 corners plus the difference
between a square section and a semicircular one along the rim.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = os.path.join(os.environ.get("TEMP", "."), "probe12027_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def new(name):
    path = os.path.join(RUN, f"{name}.CATPart")
    doc.execute("catia_new_part", {"name": name, "file_path": path})
    return path


def volume():
    return json.loads(me.execute("catia_get_inertia", {})).get("volume_mm3")


def edges():
    payload = json.loads(pd.execute("catia_list_edges", {"coords": True}))
    return payload.get("edges") or payload.get("items") or []


def plate(name, w=40.0, d=20.0, t=1.0):
    path = new(name)
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_profile",
               {"segments": [line((0, 0), (w, 0)), line((w, 0), (w, d)),
                             line((w, d), (0, d)), line((0, d), (0, 0))]})
    pd.execute("catia_pad", {"height": t})
    return path


print("=" * 78)
print("0  the plate and its edge table")
print("=" * 78)
plate("P1A")
print(f"  volume {volume():.4f} mm3 (= 40 x 20 x 1)")
table = edges()
print(f"  {len(table)} edge(s):")
for row in table:
    print("   ", {k: row.get(k) for k in ("name", "length_mm", "bounded_by")})

long_edges = [row["name"] for row in table
              if (row.get("length_mm") or 0) > 5.0]
print("=" * 78)
print(f"1  the {len(long_edges)} rim edges in ONE feature, guard OFF")
print("=" * 78)
try:
    out = pd.execute("catia_fillet",
                     {"radius": 0.5, "edge_names": long_edges,
                      "allow_overcut": True})
    payload = json.loads(out) if isinstance(out, str) else out
    print("  message:", str(payload.get("message"))[:420])
    print("  data:", json.dumps(payload.get("data"))[:320])
except Exception as error:                       # noqa: BLE001 - the answer
    print("  REFUSED:", str(error)[:420])
print(f"  volume now {volume():.4f} mm3 (800.0000 before)")
print("  faces:", json.loads(pd.execute("catia_list_faces",
                                        {"with_geometry": False})).get("count"))

print("=" * 78)
print("2  the same set on a fresh plate, guard ON (the shipped default)")
print("=" * 78)
plate("P1B")
try:
    out = pd.execute("catia_fillet",
                     {"radius": 0.5, "edge_names": long_edges})
    payload = json.loads(out) if isinstance(out, str) else out
    print("  message:", str(payload.get("message"))[:420])
    print("  data:", json.dumps(payload.get("data"))[:320])
except Exception as error:                       # noqa: BLE001
    print("  REFUSED:", str(error)[:420])
    data = getattr(error, "data", None) or {}
    print("  features_left:", data.get("features_left"), " done:", data.get("done"))
print(f"  volume now {volume():.4f} mm3 (800.0000 before)")

print("=" * 78)
print("3  a fresh plate, guard ON, measured on THAT part")
print("=" * 78)
path_c = plate("P1C")
doc.execute("catia_open_document", {"path": path_c}) if False else None
print("  active:", conn.active_document.Name, "| volume:", volume())
table_c = [row["name"] for row in edges() if (row.get("length_mm") or 0) > 5.0]
print(f"  {len(table_c)} rim edges:", table_c)
try:
    out = pd.execute("catia_fillet", {"radius": 0.5, "edge_names": table_c})
    payload = json.loads(out) if isinstance(out, str) else {"raw": out}
    print("  ok:", payload.get("ok"), "| data:", json.dumps(payload.get("data"))[:300])
except Exception as error:                       # noqa: BLE001
    data = getattr(error, "data", None) or {}
    print("  REFUSED:", str(error).splitlines()[0][:300])
    print("  data:", json.dumps(data)[:400])
print(f"  volume now {volume():.4f} mm3 (800.0000 before)")
