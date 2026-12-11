"""B30 verification 2026-12-11 (Q7): which route still answers an extreme.

The 2026-12-11 report's Q7 is a fully curved solid (a revolved wheel) whose
`catia_get_extreme_point(axis='all')` failed with "the solid still surrounds
every plane tried along +y out to 8192 mm", while the mesh box came back
0.39 mm short of the 644.64 it had to prove. Two things are open:

  1. does the plane-to-solid distance still answer on a body that does NOT
     straddle the datum planes (the documented broken mode)?
  2. does a POINT-to-solid distance answer there - i.e. is there a second
     exact route that does not ride on the same operator?

So this probe builds bodies at a 500 mm offset (exactly the 2026-12-03 shape
that broke the plane route) and asks BOTH operators the same question, whose
answer is known by construction:

  A. block 20 x 20 x 20, sketch on PlaneXY offset +500  ->  x 0..20, z 500..520
     the true +x extreme is 20.000000
  B. cylinder r=10 h=20, sketch on PlaneXY offset +500  ->  x -10..10, z 500..520
     fully curved: no vertices at all, the report's Q7 shape; true +x is 10.0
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

RUN = tempfile.mkdtemp(prefix="probe12019_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:420]}]")


def new(name):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def raw_gap(offset_x):
    """Plane on PlaneYZ moved to x=offset_x, distance to the solid (raw COM)."""
    part = conn.get_active_part()
    spa = part.Parent.GetWorkbench("SPAWorkbench")
    body = conn.get_active_part_body()
    body_ref = part.CreateReferenceFromObject(body)
    hs = part.HybridShapeFactory
    base = part.CreateReferenceFromObject(part.OriginElements.PlaneYZ)
    plane = hs.AddNewPlaneOffset(base, float(offset_x), False)
    part.UpdateObject(plane)
    m = spa.GetMeasurable(part.CreateReferenceFromObject(plane))
    return float(m.GetMinimumDistance(body_ref))


def raw_point(x, y, z):
    """Distance from a bare point to the solid (raw COM)."""
    part = conn.get_active_part()
    spa = part.Parent.GetWorkbench("SPAWorkbench")
    body = conn.get_active_part_body()
    body_ref = part.CreateReferenceFromObject(body)
    hs = part.HybridShapeFactory
    pt = hs.AddNewPointCoord(float(x), float(y), float(z))
    part.UpdateObject(pt)
    m = spa.GetMeasurable(part.CreateReferenceFromObject(pt))
    return float(m.GetMinimumDistance(body_ref))


def safe(fn, *a):
    try:
        return fn(*a), None
    except Exception as error:                       # noqa: BLE001 - the answer
        return None, f"{type(error).__name__}: {str(error).splitlines()[0][:160]}"


print("=" * 78)
print("A  a block whose material sits 500 mm above PlaneXY")
print("=" * 78)
new("Q7A")
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 500.0})
sk.execute("catia_sketch_profile",
           {"segments": [line((0, 0), (20, 0)), line((20, 0), (20, 20)),
                         line((20, 20), (0, 20)), line((0, 20), (0, 0))]})
pad = pd.execute("catia_pad", {"height": 20.0})
print("  pad:", str(pad)[:160])

gap_25, gap_25_err = safe(raw_gap, 25.0)
gap_0, gap_0_err = safe(raw_gap, 0.0)
print(f"  plane-to-solid: x=25 -> {gap_25} {gap_25_err or ''}; "
      f"x=0 (datum) -> {gap_0} {gap_0_err or ''}")
check("A1 the plane operator answers a 5 mm gap at x=25 (true x max is 20)",
      gap_25 is not None and abs(gap_25 - 5.0) < 1e-3,
      f"gap={gap_25} expected 5.000000")

pt_far, pt_far_err = safe(raw_point, 1000.0, 10.0, 510.0)
print(f"  point-to-solid at (1000,10,510) -> {pt_far} {pt_far_err or ''}")
check("A2 the point operator answers 980 mm from (1000,10,510)",
      pt_far is not None and abs(pt_far - 980.0) < 1e-2,
      f"distance={pt_far} expected 980.000000")

for axis in ("+x", "-x", "+z", "all"):
    out, err = safe(me.execute, "catia_get_extreme_point", {"axis": axis})
    print(f"  get_extreme_point {axis}:", (str(out)[:300] if out else err))

m, e = safe(me.execute, "catia_get_bounding_box", {"method": "mesh"})
print("  mesh box:", (str(m)[:400] if m else e))
v, ve = safe(me.execute, "catia_get_bounding_box", {"method": "vertices"})
print("  vertices box:", (str(v)[:300] if v else ve))

print("=" * 78)
print("B  a cylinder r=10 h=20 at the same 500 mm offset (fully curved, 0 vertices)")
print("=" * 78)
new("Q7B")
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 500.0})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 10.0})
pad = pd.execute("catia_pad", {"height": 20.0})
print("  pad:", str(pad)[:160])

gap_25, gap_25_err = safe(raw_gap, 25.0)
pt_far, pt_far_err = safe(raw_point, 1000.0, 0.0, 510.0)
print(f"  plane x=25 -> {gap_25} {gap_25_err or ''} (true 15.0)")
print(f"  point (1000,0,510) -> {pt_far} {pt_far_err or ''} (true 990.0)")
for axis in ("+x", "all"):
    out, err = safe(me.execute, "catia_get_extreme_point", {"axis": axis})
    print(f"  get_extreme_point {axis}:", (str(out)[:300] if out else err))
v, ve = safe(me.execute, "catia_get_bounding_box", {"method": "vertices"})
print("  vertices box:", (str(v)[:300] if v else ve))
m, e = safe(me.execute, "catia_get_bounding_box", {"method": "mesh"})
print("  mesh box:", (str(m)[:400] if m else e))

print("=" * 78)
passed = sum(1 for _, ok, _ in CHECKS if ok)
print(f"RESULT {passed}/{len(CHECKS)}")
for label, ok, detail in CHECKS:
    if not ok:
        print(f"  FAILED: {label} [{detail[:200]}]")
