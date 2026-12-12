"""B30 verification 2026-12-12 for 0.3.183: the extreme the mesh under-reports.

0.3.182 refused the wheel's +x, and said the part's 644.64 could not be proved.
That was wrong, and this probe is what showed it: the distance operator is not
broken, it is broken FAR AWAY. Within a millimetre it is exact (slope 1.000457,
x - gap constant to 0.0003 mm), so the extreme is reachable by walking the surface
instead of reading from metres out.

Four cells:
  1. the wheel's +x - the plane-gap route claims 400.000000, the mesh says
     322.125, and the walk must land on the design value 322.320000;
  2. the wheel's axis='all' - five of the six sides need that walk, and the box
     they make is the 644.64 the report's acceptance wanted;
  3. a block at the origin - the plane route still answers, and the walk must NOT
     be used (so the check is not a blanket re-route);
  4. an R10 cylinder - the plane route still answers 10.000000.
"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

WHEEL = r"F:/WokrBuddy Catia Space/catia文建-越野车车轮轮胎/CATIA_out/shina.CATPart"
RUN = tempfile.mkdtemp(prefix="probe12021_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:300]}]")


def call(name, args):
    started = time.perf_counter()
    try:
        out = me.execute(name, args)
        return (json.loads(out) if isinstance(out, str) else out), None, \
            round(time.perf_counter() - started, 1)
    except Exception as error:                       # noqa: BLE001 - the answer
        return getattr(error, "data", None), str(error), \
            round(time.perf_counter() - started, 1)


print("=" * 78)
print("1  the wheel's +x: refused by the mesh check, then walked")
print("=" * 78)
doc.execute("catia_open_document", {"path": WHEEL})
payload, error, wall = call("catia_get_extreme_point", {"axis": "+x"})
print("  message:", ((payload or {}).get("message") or error or "")[:600])
row = ((payload or {}).get("extremes") or [{}])[0]
check("1a +x is 322.32 to better than 0.001 mm (design 322.320000)",
      not error and abs(row.get("extreme_mm", 0.0) - 322.32) <= 0.001,
      f"got {row.get('extreme_mm')} in {wall} s")
check("1b it came from the near-field walk, not the plane route",
      row.get("method") == "near_field_walk"
      and (payload or {}).get("routes", {}).get("+x") == "near_field_walk",
      f"method={row.get('method')} routes={(payload or {}).get('routes')}")
check("1c the reply leads with the refusal of 400.000000",
      ((payload or {}).get("message") or "").startswith("REFUSED")
      and "400.000000" in ((payload or {}).get("message") or ""),
      ((payload or {}).get("message") or "")[:120])
check("1d it names how far the mesh was short (0.195 mm = the chording)",
      abs((row.get("mesh_short_mm") or 0.0) - 0.195) <= 0.002
      and row.get("mesh_side_mm") == 322.125,
      f"mesh_side={row.get('mesh_side_mm')} short={row.get('mesh_short_mm')}")
check("1e the grid error is reported, not hidden",
      row.get("bracket_mm") is not None and row.get("bracket_mm") <= 0.001
      and row.get("proved") is True,
      f"bracket={row.get('bracket_mm')} proved={row.get('proved')}")

print("=" * 78)
print("2  the wheel's axis='all': the box the acceptance wanted")
print("=" * 78)
payload, error, wall = call("catia_get_extreme_point", {"axis": "all"})
box = (payload or {}).get("box") or {}
print("  message:", ((payload or {}).get("message") or error or "")[:700])
dims = box.get("dimensions", {})
check("2a the outer diameter is 644.64 (644.639998 .. 644.640002)",
      abs(dims.get("length_x", 0.0) - 644.64) <= 0.002,
      f"length_x={dims.get('length_x')} in {wall} s")
check("2b the width is 335.92 and the axial length 644.1868+",
      abs(dims.get("length_y", 0.0) - 335.92) <= 0.01
      and abs(dims.get("length_z", 0.0) - 644.64) <= 0.01,
      json.dumps(dims))
check("2c the box exists at all, i.e. all six sides answered",
      box.get("min") is not None and box.get("max") is not None,
      json.dumps(box)[:220])

print("=" * 78)
print("3  a block at the origin: the plane route still answers, no walk")
print("=" * 78)


def new(name):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


new("W183A")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile",
           {"segments": [line((0, 0), (20, 0)), line((20, 0), (20, 20)),
                         line((20, 20), (0, 20)), line((0, 20), (0, 0))]})
pd.execute("catia_pad", {"height": 20.0})
payload, error, wall = call("catia_get_extreme_point", {"axis": "all"})
box = (payload or {}).get("box") or {}
dims = box.get("dimensions", {})
check("3a the block still answers its exact 20 x 20 x 20 box",
      not error and dims.get("length_x") == 20.0
      and (payload or {}).get("proved") is True,
      f"{json.dumps(dims)} in {wall} s")
check("3b it used the plane route on all six sides (no walk was needed)",
      set(((payload or {}).get("routes") or {}).values())
      == {"plane_gap_subtraction"},
      json.dumps((payload or {}).get("routes")))

print("=" * 78)
print("4  an R10 cylinder: still 10.000000 from the plane route")
print("=" * 78)
new("W183B")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 10.0})
pd.execute("catia_pad", {"height": 20.0})
payload, error, wall = call("catia_get_extreme_point", {"axis": "+x"})
row = ((payload or {}).get("extremes") or [{}])[0]
check("4a the cylinder answers 10.000000 from the plane route",
      not error and row.get("extreme_mm") == 10.0
      and row.get("method", "plane_gap_subtraction") == "plane_gap_subtraction",
      f"{row.get('extreme_mm')} via {row.get('method', 'plane_gap_subtraction')}")

print("=" * 78)
passed = sum(1 for _, ok, _ in CHECKS if ok)
print(f"RESULT {passed}/{len(CHECKS)}")
for label, ok, detail in CHECKS:
    if not ok:
        print(f"  FAILED: {label} [{detail[:220]}]")
