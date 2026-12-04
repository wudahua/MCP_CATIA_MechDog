"""B30 measurement for catia_face_loops (0.3.177) - 2026-12-04 report P2-2.

Plate 60 x 40 x 10 with two D10 through holes and one 16 x 8 through slot: the
top face has 4 loops (1 outer + 3 inner), net material 2400 - 2*pi*25 - 128.
Analytic: 2400 - 157.0796 - 128 = 2114.9204 mm2.
Control 1: at_mm = 5 (inside the material, no edges) must REFUSE, not answer 0.
Control 2: a plain plate (no cuts) must answer exactly 1 loop, 2400 mm2.
"""
import json, math, os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe0517_")
conn = CATIAConnection(); doc = DocumentTools(conn); sk = SketcherTools(conn)
pd = PartDesignTools(conn)
CHECKS = []

def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:220]}]")

def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe0517_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass

print("=" * 70)

# ---- control 2: plain plate ------------------------------------------------
doc.execute("catia_new_part", {"name": "FL0", "file_path": os.path.join(RUN, "FL0.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -30.0, "y1": -20.0, "x2": 30.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
t0 = time.perf_counter()
plain = json.loads(pd.execute("catia_face_loops", {"axis": "z", "side": "max"}))
elapsed = (time.perf_counter() - t0) * 1000
print(f"plain plate: {plain['summary']}  ({elapsed:.0f} ms)")
check("C1 plain plate has 1 outer loop", plain["outer_loops"] == 1 and plain["inner_loops"] == 0,
      plain["summary"])
check("C2 its area is 2400.000", abs(plain["outer_area_mm2"] - 2400.0) < 0.01,
      plain["outer_area_mm2"])
check("C3 complete and no chains", plain["complete"] and not plain["open_chains"],
      plain["complete"])

# ---- the part with holes and a slot ----------------------------------------
doc.execute("catia_new_part", {"name": "FL1", "file_path": os.path.join(RUN, "FL1.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -30.0, "y1": -20.0, "x2": 30.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
for cx in (-20.0, 20.0):
    sk.execute("catia_sketch_circle", {"cx": cx, "cy": 0.0, "radius": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"depth": 10.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
sk.execute("catia_sketch_rectangle", {"x1": -8.0, "y1": -4.0, "x2": 8.0, "y2": 4.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"depth": 10.0})

t0 = time.perf_counter()
out = json.loads(pd.execute("catia_face_loops", {"axis": "z", "side": "max"}))
elapsed = (time.perf_counter() - t0) * 1000
print(f"cut plate: {out['summary']}  ({elapsed:.0f} ms)")
print("  loops:", [(l["kind"], l["area_mm2"]) for l in out["loops"]])
analytic = 2400.0 - 2 * math.pi * 25.0 - 128.0
check("A1 four loops: 1 outer + 3 inner",
      out["outer_loops"] == 1 and out["inner_loops"] == 3, out["summary"])
check("A2 outer area 2400", abs(out["outer_area_mm2"] - 2400.0) < 0.01, out["outer_area_mm2"])
areas = sorted(l["area_mm2"] for l in out["loops"] if l["kind"] == "inner")
check("A3 the slot is 128.000", abs(areas[-1] - 128.0) < 0.01, areas)
check("A4 the two holes are 78.54 each",
      all(abs(a - math.pi * 25.0) < 0.05 for a in areas[:2]), areas)
check("A5 net area = 2114.9204", abs(out["net_area_mm2"] - analytic) < 0.05,
      f"{out['net_area_mm2']} vs {analytic:.4f}")
check("A6 complete, no chains", out["complete"] and not out["open_chains"], out["complete"])

# ---- control 1: a plane with no edges must refuse --------------------------
try:
    pd.execute("catia_face_loops", {"axis": "z", "at_mm": 5.0})
    check("C4 a plane through the body refuses", False, "it answered")
except Exception as exc:
    check("C4 a plane through the body refuses", "NO_PLANAR_FACE" in str(exc)
          or "lies within" in str(exc), str(exc)[:180])

print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
