"""B30 probe 2026-12-12: does 322.32 exist on this solid at all?

The near-field probe (b30_v0548) settled two things: the point-to-solid distance
is EXACT within a millimetre (slope 1.000457, x - gap constant to 0.0003 mm), and
on the line through the mesh's own +x extreme vertex it reads the surface at
322.125 - the mesh value, not the report's 322.32.

That line passes through a tessellation VERTEX, and a vertex lies on the surface,
so 322.125 is a real point of the solid. The question is whether some other
meridian reaches further out: a wheel is a surface of revolution about Y, its
largest circle sits at some y, and the tessellation chording hides the peak
BETWEEN vertices - which is exactly the 0.195 mm the report's 644.64 is wider
than the mesh.

So this probe walks the y direction, and on each meridian line finds the surface
by near-field readings only (two points outside, slope 1). The largest x it finds
is the real +x extreme of the solid, whatever the drawings say.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools

WHEEL = r"F:/WokrBuddy Catia Space/catia文建-越野车车轮轮胎/CATIA_out/shina.CATPart"
conn = CATIAConnection()
doc = DocumentTools(conn)
me = MeasurementTools(conn)
doc.execute("catia_open_document", {"path": WHEEL})
part = conn.get_active_part()
spa = part.Parent.GetWorkbench("SPAWorkbench")
body_ref = part.CreateReferenceFromObject(conn.get_active_part_body())
hs = part.HybridShapeFactory

lo, hi, cloud, seen, note = me._mesh_export(part, 300000)
print(f"mesh: {seen} triangles, x {lo[0]:.4f}..{hi[0]:.4f}, "
      f"y {lo[1]:.4f}..{hi[1]:.4f}, z {lo[2]:.4f}..{hi[2]:.4f}")

# Where the tessellation thinks the outer band is: every vertex within 1 mm of
# the mesh maximum. Their y values say which meridians to test.
near_top = [(cloud[i], cloud[i + 1], cloud[i + 2])
            for i in range(0, len(cloud) - 2, 3)
            if cloud[i] > hi[0] - 1.0]
ys = sorted({round(p[1], 1) for p in near_top})
print(f"{len(near_top)} vertex(es) within 1 mm of the mesh max, "
      f"{len(ys)} distinct y: {ys[:12]}{' ...' if len(ys) > 12 else ''}")


def point_gap(x, y, z):
    pt = hs.AddNewPointCoord(float(x), float(y), float(z))
    part.UpdateObject(pt)
    return float(spa.GetMeasurable(
        part.CreateReferenceFromObject(pt)).GetMinimumDistance(body_ref))


def surface_x(y, z=0.0, seed=322.4):
    """The surface's x on the line (·, y, z), by two near-field readings."""
    first = point_gap(seed, y, z)
    second = point_gap(seed + 0.2, y, z)
    if first <= 0.0 or second <= 0.0 or second == first:
        return None, (first, second)
    slope = 0.2 / (second - first)
    return seed - first * slope, (first, second)


print("=" * 78)
print("1  the surface on each of those meridians, at z = 0")
print("=" * 78)
best = None
for y in ys:
    x, gaps = surface_x(y)
    if x is None:
        print(f"  y={y:8.1f}  no reading ({gaps})")
        continue
    if best is None or x > best[0]:
        best = (x, y)
    print(f"  y={y:8.1f}  surface x = {x:10.6f}  (gaps {gaps[0]:.6f} / "
          f"{gaps[1]:.6f})")
print(f"  -> the largest of those meridians reaches x = "
      f"{best[0]:.6f} at y = {best[1]:.1f}" if best else "  -> nothing read")

print("=" * 78)
print("2  a fine sweep around that meridian (0.25 mm in y)")
print("=" * 78)
if best is not None:
    y0 = best[1]
    finest = None
    for k in range(-8, 9):
        y = y0 + 0.25 * k
        x, gaps = surface_x(y)
        if x is None:
            continue
        if finest is None or x > finest[0]:
            finest = (x, y)
        print(f"  y={y:9.4f}  surface x = {x:10.6f}")
    if finest:
        print(f"  -> x_max = {finest[0]:.6f} at y = {finest[1]:.4f}")
        print(f"     mesh said             {hi[0]:.6f}")
        print(f"     report's design value 322.320000")
        print(f"     this reading - design  {finest[0] - 322.32:+.6f} mm")
        print(f"     this reading - mesh    {finest[0] - hi[0]:+.6f} mm")
