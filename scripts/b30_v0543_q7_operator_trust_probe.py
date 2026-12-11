"""B30 probe 2026-12-11 (Q7, second pass): is ANY distance operator honest here?

The wheel part answered +x = 400.000000 by subtracting a plane's gap, while the
STL mesh ends at 322.125 and the report's own acceptance figure is 644.64 across,
i.e. 322.32. The plane-to-solid operator therefore does not merely refuse on this
part - it answers a number, and it is 77.7 mm too large.

So the question this probe settles is: which distance operator still tells the
truth on THIS part, where the answer is known within 0.5 mm?
  - plane  -> solid      (the route that answered 400.0)
  - point  -> solid      (a bare hybrid-shape point)
  - solid  -> solid      (a thin slab whose near face sits at a known x)
  - surface-> solid      (a face of that slab)

Nothing is saved; the temporary slab body is deleted again.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools

PART = r"F:/WokrBuddy Catia Space/catia文建-越野车车轮轮胎/CATIA_out/shina.CATPart"
conn = CATIAConnection()
doc = DocumentTools(conn)
doc.execute("catia_open_document", {"path": PART})
part = conn.get_active_part()
spa = part.Parent.GetWorkbench("SPAWorkbench")
body = conn.get_active_part_body()
body_ref = part.CreateReferenceFromObject(body)
hs = part.HybridShapeFactory
print("part:", part.Name, "bodies:", part.Bodies.Count)


def timed(label, fn):
    started = time.perf_counter()
    try:
        out = fn()
        print(f"  {label}: {out}  [{(time.perf_counter()-started)*1000:.0f} ms]")
        return out
    except Exception as error:                       # noqa: BLE001 - the answer
        print(f"  {label}: ERROR {type(error).__name__}: "
              f"{str(error).splitlines()[0][:180]}  "
              f"[{(time.perf_counter()-started)*1000:.0f} ms]")
        return None


# ---------------------------------------------------------------- plane route
def plane_gap(name, offset):
    base = part.CreateReferenceFromObject(getattr(part.OriginElements, name))
    plane = hs.AddNewPlaneOffset(base, float(offset), False)
    part.UpdateObject(plane)
    return float(spa.GetMeasurable(
        part.CreateReferenceFromObject(plane)).GetMinimumDistance(body_ref))


print("=" * 78)
print("1  plane -> solid, the route that answered 400.0 (true 322.32)")
print("=" * 78)
for offset in (322.0, 322.5, 330.0, 400.0, 401.0):
    timed(f"PlaneYZ at x={offset}", lambda o=offset: plane_gap("PlaneYZ", o))

print("=" * 78)
print("2  point -> solid")
print("=" * 78)
for xyz in ((322.4, 0.0, 0.0), (400.0, 0.0, 0.0), (600.0, 0.0, 0.0),
            (0.0, 170.0, 0.0)):
    def pt(xyz=xyz):
        p = hs.AddNewPointCoord(*xyz)
        part.UpdateObject(p)
        return float(spa.GetMeasurable(
            part.CreateReferenceFromObject(p)).GetMinimumDistance(body_ref))
    timed(f"point {xyz}", pt)

print("(slab route not attempted in this pass)")
