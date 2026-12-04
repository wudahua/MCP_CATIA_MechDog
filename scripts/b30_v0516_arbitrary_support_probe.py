"""Is the exact support along an ARBITRARY direction measurable? (2026-12-04 P3-2)

The assembly-level exact envelope needs, per instance and per world axis d, the
part's support point along d_local = R^T d. The released tool only does the three
datum axes. This asks whether a plane of arbitrary normal can be built (three
points) and whether the plane-to-solid minimum distance still answers
``plane_position - support`` with slope 1.

Analytic control: a 40 x 30 x 20 box (x -20..20, y -15..15, z 0..20) and
n = (1,1,0)/sqrt(2). Support = (20 + 15)/sqrt(2) = 24.748737. A plane through
200*n therefore reports a gap of 175.251263, and a plane at 250*n one of 225.251263.
"""
import json, math, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe0516_")
conn = CATIAConnection(); doc = DocumentTools(conn); sk = SketcherTools(conn)
pd = PartDesignTools(conn); me = MeasurementTools(conn)

path = os.path.join(RUN, "SUP.CATPart")
doc.execute("catia_new_part", {"name": "SUP", "file_path": path})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -20.0, "y1": -15.0, "x2": 20.0, "y2": 15.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 20.0})
print("volume", json.loads(me.execute("catia_get_inertia", {})).get("volume_mm3"), "expect 24000")

part = conn.get_active_part()
body = conn.get_active_part_body()
hs = part.HybridShapeFactory
spa = part.Parent.GetWorkbench("SPAWorkbench")
body_ref = part.CreateReferenceFromObject(body)

def ref_point(x, y, z):
    p = hs.AddNewPointCoord(float(x), float(y), float(z))
    part.UpdateObject(p)
    return part.CreateReferenceFromObject(p)

n = (1 / math.sqrt(2), 1 / math.sqrt(2), 0.0)
u = (1 / math.sqrt(2), -1 / math.sqrt(2), 0.0)
v = (0.0, 0.0, 1.0)
analytic = (20.0 + 15.0) / math.sqrt(2)

results = []
for distance in (200.0, 250.0):
    base_pt = [distance * c for c in n]
    p1 = ref_point(*base_pt)
    p2 = ref_point(*[base_pt[i] + 10 * u[i] for i in range(3)])
    p3 = ref_point(*[base_pt[i] + 10 * v[i] for i in range(3)])
    plane = hs.AddNewPlane3Points(p1, p2, p3)
    part.UpdateObject(plane)
    meas = spa.GetMeasurable(part.CreateReferenceFromObject(plane))
    gap = float(meas.GetMinimumDistance(body_ref))
    support = distance - gap
    results.append((distance, gap, support, support - analytic))
    print(f"plane at {distance:.1f} n: gap {gap:.6f}  support {support:.6f}  "
          f"error {support - analytic:+.6f}  (analytic {analytic:.6f})")
    # Move it 25 mm along its own normal and re-read. The normal of a
    # three-point plane can point either way, so the direction is measured, not
    # assumed: whatever it did, the gap must change by exactly 25 (slope 1).
    off = hs.AddNewPlaneOffset(part.CreateReferenceFromObject(plane), 25.0, False)
    part.UpdateObject(off)
    meas2 = spa.GetMeasurable(part.CreateReferenceFromObject(off))
    gap2 = float(meas2.GetMinimumDistance(body_ref))
    moved = gap - gap2
    print(f"   +25 mm along the plane's normal: gap {gap2:.6f} "
          f"(changed by {moved:+.6f} mm - slope 1 means it moved "
          f"{'away from' if moved < 0 else 'toward'} the body by 25)")

ok = all(abs(r[3]) < 1e-4 for r in results)
print("RESULT", "PASS" if ok else "FAIL")

raw = doc.execute("catia_list_documents", {})
if isinstance(raw, str):
    raw = json.loads(raw)
if isinstance(raw, dict):
    raw = raw.get("documents") or []
for entry in raw:
    name = entry.get("name") if isinstance(entry, dict) else str(entry)
    path_text = (entry.get("path") if isinstance(entry, dict) else str(entry)) or ""
    if "probe0516_" in str(path_text).lower():
        try:
            doc.execute("catia_close_document", {"document": name, "save": False})
        except Exception as exc:
            print("close failed", exc)
