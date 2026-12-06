"""catia_run_plan(skip_on_no_material=true) - B30 2026-12-06.

A pocket 30 mm above the material removes nothing.  With the flag off the plan
stops there (control); with it on the step is skipped and the remaining steps
run.  Two separate parts, so neither run can collide with the other's file.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.planner import PlannerTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe0526_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
pl = PlannerTools(conn)
pl.bind({
    "catia_new_part": doc, "catia_create_sketch": sk,
    "catia_sketch_rectangle": sk, "catia_sketch_circle": sk,
    "catia_close_sketch": sk, "catia_pad": pd, "catia_pocket": pd,
    "catia_list_features": pd, "catia_save_document": doc,
    "catia_activate_document": doc, "catia_close_document": doc,
})
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:220]}]")


def steps(name, path):
    return [
        {"tool": "catia_new_part", "args": {"name": name, "file_path": path}},
        {"tool": "catia_create_sketch", "args": {"plane": "xy"}},
        {"tool": "catia_sketch_rectangle", "args": {"x1": -20.0, "y1": -10.0,
                                                    "x2": 20.0, "y2": 10.0}},
        {"tool": "catia_close_sketch", "args": {}},
        {"tool": "catia_pad", "args": {"height": 5.0}},
        {"tool": "catia_create_sketch", "args": {"plane": "xy", "offset": 35.0}},
        {"tool": "catia_sketch_circle", "args": {"cx": 0.0, "cy": 0.0, "radius": 3.0}},
        {"tool": "catia_close_sketch", "args": {}},
        {"tool": "catia_pocket", "args": {"depth": 20.0}},
        {"tool": "catia_list_features", "args": {}},
    ]


def run(name, path, skip):
    out = pl.execute("catia_run_plan", {"steps": steps(name, path),
                                        "skip_on_no_material": skip,
                                        "stop_on_error": True,
                                        "measure": False})
    data = out if isinstance(out, dict) else json.loads(out)
    payload = data.get("data") or data
    print(f"  {name} skip={skip}: executed {payload.get('executed')} of 10, "
          f"skipped {payload.get('skipped_steps')}, code {data.get('code')}")
    print(f"    saved: {json.dumps(payload.get('saved'), ensure_ascii=False)[:700]}")
    print(f"    {str(data.get('message'))[:260]}")
    return payload, data


p_off, d_off = run("SKOFF", os.path.join(RUN, "SKOFF.CATPart"), False)
check("1 control: without the flag the plan stops at the empty cut",
      p_off.get("executed") == 9, p_off.get("executed"))
check("2 and it says which step failed", "pocket" in str(d_off.get("message")),
      str(d_off.get("message"))[:120])

p_on, d_on = run("SKON", os.path.join(RUN, "SKON.CATPart"), True)
check("3 with the flag the plan runs to the end", p_on.get("executed") == 10,
      p_on.get("executed"))
check("4 the skipped step is named in data", p_on.get("skipped_steps") == [9],
      p_on.get("skipped_steps"))
check("5 the reply says it was skipped",
      "skipped" in str(d_on.get("message")), str(d_on.get("message"))[:200])

print("\nRESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))

raw = doc.execute("catia_list_documents", {})
if isinstance(raw, str):
    raw = json.loads(raw)
if isinstance(raw, dict):
    raw = raw.get("documents") or []
for entry in raw:
    path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
    if "probe0526_" in path.lower():
        try:
            doc.execute("catia_close_document",
                        {"document": entry.get("name"), "save": False})
        except Exception:
            pass
print("probes at", RUN)
