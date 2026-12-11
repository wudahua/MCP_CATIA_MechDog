"""B30 probe 2026-12-11 (Q7): what can actually be measured on the part that failed.

The 2026-12-11 report's acceptance number is a 644.64 mm outer diameter that
`catia_get_bounding_box(method='mesh')` answered as 644.25 (0.39 mm short) and
`catia_get_extreme_point(axis='all')` refused outright. This probe opens that
very part and asks every route the server has, so the fix is chosen from
measurements rather than from an idea of what CATIA ought to answer.

Read-only: the document is opened and left open, never saved.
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

PART = r"F:/WokrBuddy Catia Space/catia文建-越野车车轮轮胎/CATIA_out/shina.CATPart"
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)


def safe(fn, *a, **k):
    started = time.perf_counter()
    try:
        out = fn(*a, **k)
        return out, None, round((time.perf_counter() - started) * 1000, 1)
    except Exception as error:                       # noqa: BLE001 - the answer
        return None, f"{type(error).__name__}: {str(error).splitlines()[0][:200]}", \
            round((time.perf_counter() - started) * 1000, 1)


def show(label, out, err, ms):
    if out is None:
        print(f"  {label} [{ms} ms] ERROR {err}")
        return None
    text = out if isinstance(out, str) else json.dumps(out)
    print(f"  {label} [{ms} ms] {text[:700]}")
    try:
        return json.loads(text)
    except Exception:                                # noqa: BLE001
        return None


print("=" * 78)
print("0  open the part that failed")
print("=" * 78)
show("open", *safe(doc.execute, "catia_open_document", {"path": PART}))
part = conn.get_active_part()
print("  part:", part.Name, "| bodies:", part.Bodies.Count)

print("=" * 78)
print("1  the three routes the report tried")
print("=" * 78)
payload = show("mesh box", *safe(me.execute, "catia_get_bounding_box",
                                 {"method": "mesh"}))
if payload:
    print("    dims:", payload.get("dimensions"), "| min:", payload.get("min"),
          "| max:", payload.get("max"))
show("vertices box", *safe(me.execute, "catia_get_bounding_box",
                           {"method": "vertices"}))
payload = show("extreme all", *safe(me.execute, "catia_get_extreme_point",
                                    {"axis": "all"}))

print("=" * 78)
print("2  topology and volume (the numbers an envelope must agree with)")
print("=" * 78)
show("topology", *safe(me.execute, "catia_measure_topology", {}))
show("inertia", *safe(me.execute, "catia_get_inertia", {}))

print("=" * 78)
print("3  faces: how many, what kind, what Radius/Angle each one answers")
print("=" * 78)
faces, err, ms = safe(pd.execute, "catia_list_faces", {})
if faces is None:
    print("  list_faces ERROR", err)
else:
    payload = json.loads(faces) if isinstance(faces, str) else faces
    rows = payload.get("faces") or payload.get("items") or []
    print(f"  {len(rows)} face(s) in {ms} ms; keys: {sorted(payload.keys())}")
    for row in rows:
        print("   ", {k: row[k] for k in row if k in (
            "index", "name", "type", "kind", "area_mm2", "radius_mm",
            "angle_deg", "evidence")})

print("=" * 78)
print("4  raw operators, asked the question whose answer is known")
print("=" * 78)
spa = part.Parent.GetWorkbench("SPAWorkbench")
body = conn.get_active_part_body()
body_ref = part.CreateReferenceFromObject(body)
hs = part.HybridShapeFactory


def gap_on(plane_name, offset):
    base = part.CreateReferenceFromObject(getattr(part.OriginElements, plane_name))
    plane = hs.AddNewPlaneOffset(base, float(offset), False)
    part.UpdateObject(plane)
    m = spa.GetMeasurable(part.CreateReferenceFromObject(plane))
    return float(m.GetMinimumDistance(body_ref))


def point_gap(x, y, z):
    pt = hs.AddNewPointCoord(float(x), float(y), float(z))
    part.UpdateObject(pt)
    m = spa.GetMeasurable(part.CreateReferenceFromObject(pt))
    return float(m.GetMinimumDistance(body_ref))


for plane_name in ("PlaneYZ", "PlaneZX", "PlaneXY"):
    for offset in (0.0, 400.0, -400.0):
        out, err, ms = safe(gap_on, plane_name, offset)
        print(f"  {plane_name} at {offset:>7.1f} -> gap {out} {err or ''} [{ms} ms]")
out, err, ms = safe(point_gap, 2000.0, 0.0, 0.0)
print(f"  point (2000,0,0) -> distance {out} {err or ''} [{ms} ms]")
out, err, ms = safe(point_gap, 0.0, 0.0, 2000.0)
print(f"  point (0,0,2000) -> distance {out} {err or ''} [{ms} ms]")
