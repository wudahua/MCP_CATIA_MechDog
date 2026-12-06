"""Two things at once, measured on B30 2026-12-06.

A. 2026-12-06 report P0-1: does catia_sketch_profile honour direction on an arc
   given as center + radius + p1 + p2?  Control: the same arc drawn with
   catia_sketch_arc.  Analytic expectation for R10, p1 (10,0), p2 (0,10):

     ccw short (the quarter disc, bulging +y)   = pi*100/4 - 50  =  28.5398
     cw  long  (three quarters, bulging -y/+x)  = 3*pi*100/4 + 50 = 285.6194

   so the two directions are 28.5 vs 285.6 - a factor of ten, impossible to
   confuse, and the COG y sign says which side the bulge is on.

B. 2026-12-05 report P0: catia_face_loops on a face WITH inner loops.  Plate
   60x40x10, one D10 through hole -> 1 outer + 1 inner, analytic net
   2400 - 78.5398 = 2321.4602.  The probe also prints what the HSO cells
   actually are and what getattr(cell, "Value", None) answers, because the
   tool passes `getattr(cell, "Value", None) or cell` to the factory.
"""
import json
import math
import os
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe1206a_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)

CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:200]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe1206a_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume_and_cog():
    data = json.loads(me.execute("catia_get_inertia", {}))
    cog = data.get("center_of_gravity_mm") or {}
    if isinstance(cog, dict):
        cog = [cog.get("x"), cog.get("y"), cog.get("z")]
    return float(data.get("volume_mm3") or 0.0), [float(v) for v in cog]


def one_arc(name, direction, via_tool):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart")})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    if via_tool == "profile":
        reply = sk.execute("catia_sketch_profile", {"segments": [
            {"type": "arc", "center": [0, 0], "radius": 10.0,
             "p1": [10, 0], "p2": [0, 10], "direction": direction},
            {"type": "line", "p1": [0, 10], "p2": [10, 0]}]})
    else:
        reply = sk.execute("catia_sketch_arc", {
            "cx": 0, "cy": 0, "radius": 10.0, "p1": [10, 0], "p2": [0, 10],
            "direction": direction})
        sk.execute("catia_sketch_line", {"x1": 0, "y1": 10, "x2": 10, "y2": 0})
    sk.execute("catia_close_sketch", {})
    pad = pd.execute("catia_pad", {"height": 1.0})
    volume, cog = volume_and_cog()
    print(f"\n{name}: direction={direction} via={via_tool}")
    print(f"  volume {volume:.4f}  cog {[round(v, 4) for v in cog]}")
    print(f"  arc reply: {str(reply).splitlines()[0][:170]}")
    return volume, cog, str(reply)


print("=" * 78)
print("A  ARC DIRECTION")
print("=" * 78)
SHORT = math.pi * 100.0 / 4.0 - 50.0
LONG = 3.0 * math.pi * 100.0 / 4.0 + 50.0

p_ccw = one_arc("A_ccw", "ccw", "profile")
p_cw = one_arc("A_cw", "cw", "profile")
t_ccw = one_arc("T_ccw", "ccw", "tool")
t_cw = one_arc("T_cw", "cw", "tool")

print("\nanalytic: ccw short = %.4f, cw long = %.4f" % (SHORT, LONG))
check("A1 profile ccw is the short quarter", abs(p_ccw[0] - SHORT) < 0.05, p_ccw[0])
check("A2 profile cw is the LONG three quarters",
      abs(p_cw[0] - LONG) < 0.05, f"{p_cw[0]} (short would be {SHORT:.4f})")
check("A3 profile cw bulges to -y", not p_cw[1] or p_cw[1][1] < 0, p_cw[1])
check("A4 the single-arc tool does honour cw", abs(t_cw[0] - LONG) < 0.05, t_cw[0])

print("\n" + "=" * 78)
print("B  FACE LOOPS WITH AN INNER LOOP")
print("=" * 78)
doc.execute("catia_new_part", {"name": "FL1",
                               "file_path": os.path.join(RUN, "FL1.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -30.0, "y1": -20.0,
                                     "x2": 30.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"depth": 10.0})

from catia_mcp.topo_search import topology_cells

body = conn.get_active_part_body()
cells = topology_cells(conn, body, "Edge")
print(f"edges {len(cells)}; first cell type {type(cells[0]).__name__}")
try:
    print("  cell.Value ->", repr(getattr(cells[0], "Value", "<no attr>")))
    print("  bool(cell.Value) ->", bool(getattr(cells[0], "Value", None)))
except Exception as exc:
    print("  cell.Value raised", type(exc).__name__, str(exc).splitlines()[0][:80])

try:
    raw = pd.execute("catia_face_loops", {"axis": "z", "side": "max"})
    out = json.loads(raw)
    print("REPLY:", json.dumps({k: out.get(k) for k in (
        "summary", "outer_loops", "inner_loops", "net_area_mm2",
        "edges_total", "edges_in_plane", "complete", "unreadable_edges")},
        ensure_ascii=False)[:700])
    check("B1 one outer and one inner", out.get("outer_loops") == 1
          and out.get("inner_loops") == 1, out.get("summary"))
    check("B2 net area 2321.4602",
          abs(float(out.get("net_area_mm2") or 0) - 2321.4602) < 0.05,
          out.get("net_area_mm2"))
except Exception as exc:
    print("REPLY: FAILED", type(exc).__name__, str(exc)[:400])
    traceback.print_exc()
    check("B1 one outer and one inner", False, f"{type(exc).__name__}: {str(exc)[:120]}")

print("\nRESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("closed; probes at", RUN)
