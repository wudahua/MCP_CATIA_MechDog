"""B30 probe 2026-12-12: continue the meridian sweep until the surface stops growing.

b30_v0549 found the surface climbing with y - 322.147 at y=-9.2, 322.242 at
y=-5.2 - and stopped there because its window was centred on a tessellation
vertex instead of on the peak. The design value is 322.32; the reading is 0.078
short of it and still rising, so the peak is further along.

This probe walks y from -8 to +20 at 0.25 mm, takes the best meridian, refines
around it at 0.05 mm, and then checks the z direction on that meridian (a surface
of revolution has its extreme at z = 0, and this says whether this one does).
Near-field readings only: two points outside, slope 1, never a far-field number.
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


def point_gap(x, y, z):
    pt = hs.AddNewPointCoord(float(x), float(y), float(z))
    part.UpdateObject(pt)
    return float(spa.GetMeasurable(
        part.CreateReferenceFromObject(pt)).GetMinimumDistance(body_ref))


def surface_x(y, z=0.0):
    """The surface's x on the line (., y, z): two near-field readings, slope 1."""
    seed = 322.4
    first = point_gap(seed, y, z)
    second = point_gap(seed + 0.2, y, z)
    if first <= 0.0 or second <= 0.0 or second == first:
        return None
    return seed - first * (0.2 / (second - first))


print("=" * 78)
print("1  a coarse sweep of y, 0.25 mm steps, z = 0")
print("=" * 78)
best = None
rows = []
y = -8.0
while y <= 20.0 + 1e-9:
    x = surface_x(y)
    if x is not None:
        rows.append((y, x))
        if best is None or x > best[1]:
            best = (y, x)
    y += 0.25
print(f"  {len(rows)} meridians read; the largest is x = {best[1]:.6f} at "
      f"y = {best[0]:.2f}")
for y, x in rows[::8]:
    print(f"  y={y:8.2f}  x={x:10.6f}")

print("=" * 78)
print("2  refine around the best meridian, 0.05 mm steps")
print("=" * 78)
finest = best
for k in range(-10, 11):
    y = best[0] + 0.05 * k
    x = surface_x(y)
    if x is None:
        continue
    if x > finest[1]:
        finest = (y, x)
    print(f"  y={y:9.3f}  x={x:10.6f}")
print(f"  -> the peak of this meridian: x = {finest[1]:.6f} at y = "
      f"{finest[0]:.3f}")

print("=" * 78)
print("3  does the extreme sit at z = 0 on that meridian? (is it a revolution?)")
print("=" * 78)
for z in (0.0, 0.5, 1.0, 2.0, -0.5, -1.0):
    x = surface_x(finest[0], z)
    print(f"  z={z:6.2f}  x={x if x is None else round(x, 6)}")

print("=" * 78)
print("4  the three numbers, side by side")
print("=" * 78)
print(f"  mesh (lower bound)          {hi[0]:.6f}")
print(f"  near-field peak             {finest[1]:.6f}")
print(f"  report's design value       {322.320000:.6f}")
print(f"  peak - mesh                 {finest[1] - hi[0]:+.6f} mm")
print(f"  peak - design               {finest[1] - 322.32:+.6f} mm")
print(f"  doubled: mesh {2*hi[0]:.4f}, peak {2*finest[1]:.4f}, design 644.6400")
