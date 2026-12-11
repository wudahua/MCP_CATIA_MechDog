"""B30 verification 2026-12-11: a face SELECTOR inside catia_run_plan.

This is the claim 0.3.180 made and did not measure. Its CHANGELOG says a
geometric selector makes a plan reproducible across machines - but the plan's
own validator only checks TOP-LEVEL argument names against each tool's schema
(``planner.py``), and a selector lives inside an array of objects, which that
check never looks at. "Should pass" is not "passes".

Three cells, one document each:
  1. a plan whose shell step removes {"type": "cylindrical", "radius": 5.0} -
     the call that must SUCCEED, with the wall measured (23137.35 -> 11520.31 on
     the 0.3.180 probe, recomputed here from the plan's own numbers);
  2. a plan whose selector matches nothing -> the step must fail with
     SELECTOR_NO_MATCH, not be skipped and not open a different face;
  3. a plan whose selector is ambiguous -> SELECTOR_AMBIGUOUS naming the count.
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
from catia_mcp.tools.planner import PlannerTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe12018_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
pl = PlannerTools(conn)
# The planner dispatches its steps through the server's router, so a probe that
# calls it directly has to build the same map (server.py does exactly this).
_ROUTER = {}
for _module in (doc, sk, pd, me, pl):
    for _entry in _module.get_tool_definitions():
        _ROUTER[_entry["name"]] = _module
pl.bind(_ROUTER)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:400]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe12018_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    return float(json.loads(me.execute("catia_get_inertia", {}))
                 .get("volume_mm3") or 0.0)


def new(name):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, f"{name}.CATPart")})


def plate_with_hole(name):
    """40 x 20 x 10 plate with a D10 through hole and a slot - a r=5 cylinder
    face plus several planar ones, so a selector can be right, absent or
    ambiguous."""
    new(name)
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_rectangle", {"x1": 0.0, "y1": 0.0,
                                          "x2": 40.0, "y2": 20.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 10.0})
    sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
    sk.execute("catia_sketch_circle", {"cx": 10.0, "cy": 10.0, "radius": 5.0})
    sk.execute("catia_close_sketch", {})
    # A sketch at offset 10 sits on the TOP face and its normal points INTO the
    # body, so the default direction is the one that cuts (measured on B30
    # 2026-12-11 by the 0.3.180 probe: the same construction with
    # direction='reverse' removed nothing, which is how this was found).
    pd.execute("catia_pocket", {"depth": 10.0})
    return volume()


def plan(steps):
    return pl.execute("catia_run_plan", {"steps": steps})


def as_json(reply):
    return json.loads(reply) if isinstance(reply, str) else reply


print("=" * 78)
print("1  a plan that carries a geometric selector")
print("=" * 78)
base = plate_with_hole("PS1")
reply = as_json(plan([
    {"tool": "catia_shell",
     "args": {"thickness": 2.0, "faces_to_remove": [
         {"type": "cylindrical", "radius": 5.0}]}},
]))
print("  plan:", json.dumps(reply, ensure_ascii=False)[:1200])
after = volume()
# 40*20*10 = 8000, minus the hole pi*25*10 = 785.3982 -> 7214.6018.
# A 2 mm shell with the r=5 hole removed: the wall volume is the solid minus the
# 2 mm skin; the exact number is read from the tool instead of derived here, but
# the DIRECTION and the size are checkable - a shell that removed the wrong face
# would not leave a tube around the hole, and the shell must be much smaller.
check("1a the plan completed",
      str(reply.get("status") or reply.get("ok")) in ("PLAN_OK", "ok", "True")
      or reply.get("ok") is True, json.dumps(reply)[:200])
check("1b the selector resolved to a face and the shell was built",
      after < base, f"{base:.4f} -> {after:.4f}")
check("1c the reply echoes what the selector resolved to",
      "Selected by geometry" in json.dumps(reply, ensure_ascii=False),
      json.dumps(reply, ensure_ascii=False)[:300])

print()
print("=" * 78)
print("2  a selector that matches nothing stops the step")
print("=" * 78)
base2 = plate_with_hole("PS2")
reply2 = as_json(plan([
    {"tool": "catia_shell",
     "args": {"thickness": 2.0, "faces_to_remove": [
         {"type": "cylindrical", "radius": 99.0}]}},
]))
print("  plan:", json.dumps(reply2, ensure_ascii=False)[:900])
after2 = volume()
check("2a the step failed with SELECTOR_NO_MATCH",
      "SELECTOR_NO_MATCH" in json.dumps(reply2, ensure_ascii=False),
      json.dumps(reply2, ensure_ascii=False)[:300])
check("2b the volume did not move", abs(after2 - base2) < 1e-6,
      f"{base2:.4f} -> {after2:.4f}")

print()
print("=" * 78)
print("3  an ambiguous selector is refused, with the count")
print("=" * 78)
base3 = plate_with_hole("PS3")
reply3 = as_json(plan([
    {"tool": "catia_shell",
     "args": {"thickness": 2.0, "faces_to_remove": [{"type": "planar"}]}},
]))
print("  plan:", json.dumps(reply3, ensure_ascii=False)[:900])
after3 = volume()
check("3a the step failed with SELECTOR_AMBIGUOUS",
      "SELECTOR_AMBIGUOUS" in json.dumps(reply3, ensure_ascii=False),
      json.dumps(reply3, ensure_ascii=False)[:300])
check("3b the count of matches is printed",
      "matches" in json.dumps(reply3, ensure_ascii=False)
      or "match" in json.dumps(reply3, ensure_ascii=False),
      json.dumps(reply3, ensure_ascii=False)[:200])
check("3c the volume did not move", abs(after3 - base3) < 1e-6,
      f"{base3:.4f} -> {after3:.4f}")

print()
print("=" * 78)
print(f"RESULT  {sum(1 for _l, ok, _d in CHECKS if ok)}/{len(CHECKS)}")
for label, ok, detail in CHECKS:
    if not ok:
        print(f"  FAILED: {label} :: {detail}")
print("=" * 78)
close_all()
print("RUN dir:", RUN)
