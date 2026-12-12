"""B30 probe 2026-12-12: is the distance operator usable in the NEAR field?

0.3.182 concluded that the wheel's 644.64 cannot be proved, on three measurements:
no face or edge answers Radius (593 faces, 1712 edges), the plane-to-solid
operator answers a surface at x=400 (planes 8 mm clear reading 0.0), and a point
at (600,0,0) reading 200.0. All three are about the FAR field.

One reading in that same log does not fit that story, and it was not followed up:
a point at (322.4, 0, 0) answered 0.090129 - a near-field distance, and a
plausible one. So the operator may be wrong only when it is asked from far away.

That matters because ``_extreme_along`` deliberately WALKS OUT until the gap is
wider than a margin (it reached t=512 with a 112 mm gap on this part) and then
subtracts. If the near field is honest, the extreme is obtainable after all - by
reading no further than a millimetre from the surface - and the fix is a local
search instead of a walk.

This probe samples the operator on both sides of the surface at 0.1 mm steps,
starting from the mesh's own extreme vertex, and reports the zero crossing.
Read-only: no body is edited and the document is never saved.
"""
import json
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
body = conn.get_active_part_body()
body_ref = part.CreateReferenceFromObject(body)
hs = part.HybridShapeFactory

# The mesh tells us WHERE to stand: its own +x extreme vertex. A probe placed on
# that line sees the surface straight ahead, so the gap grows with slope 1 and a
# zero crossing is a linear extrapolation rather than a guess.
lo, hi, cloud, seen, note = me._mesh_export(part, 200000)
best = None
for i in range(0, len(cloud or []) - 2, 3):
    if best is None or cloud[i] > best[0]:
        best = (cloud[i], cloud[i + 1], cloud[i + 2])
print(f"mesh: {seen} triangles, box x {lo[0]:.4f}..{hi[0]:.4f}")
print(f"the +x extreme vertex of the mesh is at "
      f"({best[0]:.4f}, {best[1]:.4f}, {best[2]:.4f})")


def point_gap(x, y, z):
    pt = hs.AddNewPointCoord(float(x), float(y), float(z))
    part.UpdateObject(pt)
    return float(spa.GetMeasurable(
        part.CreateReferenceFromObject(pt)).GetMinimumDistance(body_ref))


def plane_gap(offset):
    base = part.CreateReferenceFromObject(part.OriginElements.PlaneYZ)
    plane = hs.AddNewPlaneOffset(base, float(offset), False)
    part.UpdateObject(plane)
    return float(spa.GetMeasurable(
        part.CreateReferenceFromObject(plane)).GetMinimumDistance(body_ref))


Y, Z = best[1], best[2]
print("=" * 78)
print(f"1  point distance along +x at y={Y:.3f}, z={Z:.3f} (0.1 mm steps)")
print("=" * 78)
rows = []
for step in range(-2, 9):
    x = best[0] + step * 0.1
    gap = point_gap(x, Y, Z)
    rows.append((x, gap))
    print(f"  x={x:9.4f}  gap={gap:10.6f}  x-gap={x - gap:9.6f}")

print("=" * 78)
print("2  plane distance on the same side (PlaneYZ offsets), near field only")
print("=" * 78)
for step in range(0, 6):
    offset = best[0] + step * 0.1
    gap = plane_gap(offset)
    print(f"  plane x={offset:9.4f}  gap={gap:10.6f}  x-gap={offset - gap:9.6f}")

print("=" * 78)
print("3  the zero crossing from the two closest in-front samples")
print("=" * 78)
ahead = [(x, g) for x, g in rows if g > 0.0]
if len(ahead) >= 2:
    (x1, g1), (x2, g2) = ahead[0], ahead[1]
    if g2 != g1:
        slope = (x2 - x1) / (g2 - g1)
        zero = x1 - g1 * slope
        print(f"  slope dx/dgap = {slope:.6f} (1.0 means the probe sees the "
              "surface straight ahead)")
        print(f"  zero crossing  x* = {zero:.6f} mm")
        print(f"  design value        = 322.320000 mm, so this route is off by "
              f"{abs(zero - 322.32):.6f} mm")
else:
    print(f"  fewer than two samples read a positive gap: {ahead}")

print("=" * 78)
print("4  the same question on -x, where 0.3.182 already published -322.320000")
print("=" * 78)
lowest = min(cloud[i] for i in range(0, len(cloud or []) - 2, 3))
best_neg = None
for i in range(0, len(cloud or []) - 2, 3):
    if best_neg is None or cloud[i] < best_neg[0]:
        best_neg = (cloud[i], cloud[i + 1], cloud[i + 2])
rows_neg = []
for step in range(-2, 6):
    x = best_neg[0] - step * 0.1
    gap = point_gap(x, best_neg[1], best_neg[2])
    rows_neg.append((x, gap))
    print(f"  x={x:9.4f}  gap={gap:10.6f}  x+gap={x + gap:9.6f}")
