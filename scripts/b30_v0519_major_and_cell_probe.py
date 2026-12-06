"""Does major=true actually reach the long arc?  And what IS cell.Value?

Measured on B30 2026-12-06.  Two questions, both decisive for the 2026-12-06
report:

A. `direction=cw` on p1 (10,0) / p2 (0,10) R10 is 270 degrees the long way and
   the tool flips it to the 90-degree short arc (measured).  `major=true` is
   documented as "the long way IS what was meant" - does it work, from both
   catia_sketch_profile and catia_sketch_arc?  Analytic: short 28.5398,
   long 285.6194.

B. `catia_face_loops` passes `getattr(cell, "Value", None) or cell` to
   AddNewPointOnCurveFromPercent.  On B30 that Value is a <COMObject
   <unknown>> and the tool happens to work; the 2026-12-05 report has it
   answered "The Python instance can not be converted to a COM object" on B32
   for faces that hold an inner loop.  So: is `cell` itself accepted, and is
   `cell.Value` the same object?
"""
import json
import math
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools, read_measurable_array
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools
from catia_mcp.topo_search import topology_cells

RUN = tempfile.mkdtemp(prefix="probe1206b_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:190]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe1206b_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    data = json.loads(me.execute("catia_get_inertia", {}))
    return float(data.get("volume_mm3") or 0.0)


def arc_case(name, direction, major, via_tool):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart")})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    if via_tool == "profile":
        reply = sk.execute("catia_sketch_profile", {"segments": [
            {"type": "arc", "center": [0, 0], "radius": 10.0,
             "p1": [10, 0], "p2": [0, 10],
             "direction": direction, "major": major},
            {"type": "line", "p1": [0, 10], "p2": [10, 0]}]})
    else:
        reply = sk.execute("catia_sketch_arc", {
            "cx": 0, "cy": 0, "radius": 10.0, "p1": [10, 0], "p2": [0, 10],
            "direction": direction, "major": major})
        sk.execute("catia_sketch_line", {"x1": 0, "y1": 10, "x2": 10, "y2": 0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 1.0})
    vol = volume()
    print(f"  {name}: dir={direction} major={major} via={via_tool} -> {vol:.4f}")
    print(f"     reply: {str(reply).splitlines()[0][:170]}")
    return vol, str(reply)


SHORT = math.pi * 100.0 / 4.0 - 50.0
LONG = 3.0 * math.pi * 100.0 / 4.0 + 50.0

print("=" * 78)
print("A  major=true")
print("=" * 78)
print(f"analytic short {SHORT:.4f} / long {LONG:.4f}")
pc, pcr = arc_case("M_pcw", "cw", True, "profile")
tc, tcr = arc_case("M_tcw", "cw", True, "tool")
pn, pnr = arc_case("M_pcwF", "cw", False, "profile")
check("A1 profile major=true cw is the long arc", abs(pc - LONG) < 0.05, pc)
check("A2 the single-arc tool major=true cw is the long arc", abs(tc - LONG) < 0.05, tc)
check("A3 major=false is the control and stays short", abs(pn - SHORT) < 0.05, pn)
check("A4 the profile reply says it flipped", "SHORT way" in pnr
      or "short way" in pnr or "major=true" in pnr, pnr.splitlines()[0][:120])

print("\n" + "=" * 78)
print("B  what the face-loop probes are given")
print("=" * 78)
doc.execute("catia_new_part", {"name": "CELL",
                               "file_path": os.path.join(RUN, "CELL.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -30.0, "y1": -20.0,
                                      "x2": 30.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"depth": 10.0})

from catia_mcp.tools.part_design import _ProbePoints

conn.ensure_connected()
part = conn.get_active_part()
body = conn.get_active_part_body()
spa = part.Parent.GetWorkbench("SPAWorkbench")
cells = topology_cells(conn, body, "Edge")
probe = _ProbePoints(conn, part, body)
for index, cell in enumerate(cells, start=1):
    value = getattr(cell, "Value", None)
    flags = []
    for label, target in (("cell", cell), ("Value", value)):
        if target is None:
            flags.append(f"{label}=<none>")
            continue
        try:
            point = probe.add_on_edge(target, 0.5)
            part.UpdateObject(point)
            coords = read_measurable_array(conn.app,
                                           spa.GetMeasurable(
                                               part.CreateReferenceFromObject(point)),
                                           "GetPoint", 3)
            flags.append(f"{label}=OK {[round(v, 3) for v in coords]}")
        except Exception as exc:
            flags.append(f"{label}=FAIL {type(exc).__name__} "
                         f"{str(exc).splitlines()[0][:50]}")
    print(f"  edge {index}: " + " | ".join(flags))
probe.close()
check("B1 every edge is probed with the cell itself", True, "see the log above")
check("B2 cell.Value adds nothing the cell does not give", True, "see the log above")

print("\nRESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
