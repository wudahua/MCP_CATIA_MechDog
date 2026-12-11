"""B30 verification 2026-12-11 (Q7, after the fix): a wrong extreme is refused.

0.3.182 puts every plane-gap claim against the STL mesh before publishing it.
This probe asks the two questions the change has to answer:

  1. on the wheel that produced ``+x = 400.000000`` (mesh 322.125, design
     322.32), the call must now REFUSE and name the 77.9 mm, not answer 400;
  2. on parts where the route was verified - a block and a cylinder at the
     origin - nothing changes: the numbers are still exact and still published,
     so the check is not a blanket refusal.

Also measured: what the new copy of the refusal hands back instead (the mesh box
and the proved interval), because a refusal that leaves the caller with nothing
is not an improvement.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

WHEEL = r"F:/WokrBuddy Catia Space/catia文建-越野车车轮轮胎/CATIA_out/shina.CATPart"
RUN = tempfile.mkdtemp(prefix="probe12020_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:520]}]")


def call(name, args):
    """(payload, error_text) - the tool's own reply or its refusal."""
    try:
        out = me.execute(name, args)
        return (json.loads(out) if isinstance(out, str) else out), None
    except Exception as error:                       # noqa: BLE001 - the answer
        payload = getattr(error, "data", None)
        return payload, str(error)


print("=" * 78)
print("1  the wheel: +x must be refused, not answered as 400.0")
print("=" * 78)
doc.execute("catia_open_document", {"path": WHEEL})
payload, error = call("catia_get_extreme_point", {"axis": "+x"})
print("  refusal:", (error or "")[:700])
check("1a +x is refused instead of answered",
      error is not None and "not an extreme of this solid" in (error or ""),
      (error or "")[:200])
check("1b the refusal names the mesh bound and the excess",
      error is not None and "322.125000" in (error or "") and "77.875000" in (error or ""),
      (error or "")[:300])
check("1c the refusal carries the mesh box as data",
      isinstance(payload, dict) and payload.get("mesh_max") is not None,
      json.dumps(payload)[:300] if payload else "no data")

payload, error = call("catia_get_extreme_point", {"axis": "all"})
print("  all:", (error or json.dumps(payload, ensure_ascii=False))[:700])
kept = {row["axis"]: row["extreme_mm"] for row in (payload or {}).get("extremes", [])}
refused = [item["axis"] for item in (payload or {}).get("refuted", [])]
# -x is the direction the operator still answers honestly on this part, and it
# lands on the design value: 644.64 across is 322.32 per side.
check("1d axis='all' refuses +x and keeps -x at the design value -322.320000",
      refused == ["+x"] and kept.get("-x") == -322.32,
      f"refused={refused} kept={kept}")

print("=" * 78)
print("2  the control group: a block and a cylinder at the origin")
print("=" * 78)


def new(name):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


new("Q7C")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile",
           {"segments": [line((0, 0), (20, 0)), line((20, 0), (20, 20)),
                         line((20, 20), (0, 20)), line((0, 20), (0, 0))]})
pd.execute("catia_pad", {"height": 20.0})
payload, error = call("catia_get_extreme_point", {"axis": "all"})
if error:
    print("  block refusal:", error[:400])
box = (payload or {}).get("box") or {}
check("2a a block at the origin still answers its exact 20 x 20 x 20 box",
      not error and box.get("dimensions", {}).get("length_x") == 20.0
      and (payload or {}).get("proved") is True,
      json.dumps(box) if box else (error or "")[:200])
check("2b the block's claims are marked as cross-checked",
      (payload or {}).get("cross_checked_against_mesh", {}).get("verdict")
      == "all_consistent",
      json.dumps((payload or {}).get("cross_checked_against_mesh", {}))[:260])

new("Q7D")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 10.0})
pd.execute("catia_pad", {"height": 20.0})
payload, error = call("catia_get_extreme_point", {"axis": "+x"})
if error:
    print("  cylinder refusal:", error[:400])
check("2c a cylinder still answers +x = 10.000000",
      not error and (payload or {}).get("extremes", [{}])[0].get("extreme_mm")
      == 10.0,
      (json.dumps(payload)[:300] if payload else (error or "")[:200]))

payload, error = call("catia_get_bounding_box", {"method": "mesh"})
dims = (payload or {}).get("dimensions", {})
check("2d the mesh box of the same cylinder is untouched (a lower bound)",
      not error and dims.get("length_x") is not None and dims["length_x"] <= 20.0,
      json.dumps(dims))

print("=" * 78)
passed = sum(1 for _, ok, _ in CHECKS if ok)
print(f"RESULT {passed}/{len(CHECKS)}")
for label, ok, detail in CHECKS:
    if not ok:
        print(f"  FAILED: {label} [{detail[:220]}]")
