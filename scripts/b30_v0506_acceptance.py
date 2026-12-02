"""B30 acceptance for 0.3.168: the four items the second-round report left.

  §3.1  a batch that fails on UpdateObject now says the refusal is not final
  §3.2  a group of mixed signs publishes no ratio, and says why
  §3.3  catia_list_faces(group_by='radius') answers the census in one call
  §3.4  resolve_only returns every row even when one anchor misses
  §4    the "this file is referenced by N instances" reader still finds them

Run: `.venv\\Scripts\\python.exe scripts/b30_v0506_acceptance.py`
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from catia_mcp.connection import CATIAConnection  # noqa: E402
from catia_mcp.tools.document import DocumentTools  # noqa: E402
from catia_mcp.tools.measurement import MeasurementTools  # noqa: E402
from catia_mcp.tools.part_design import PartDesignTools  # noqa: E402
from catia_mcp.tools.sketcher import SketcherTools  # noqa: E402

RUN = tempfile.mkdtemp(prefix="acc0506_")
TAG = time.strftime("%H%M%S")
CHECKS: list[tuple[str, bool, str]] = []

conn = CATIAConnection()
doc = DocumentTools(conn)
me = MeasurementTools(conn)
pd = PartDesignTools(conn)
sk = SketcherTools(conn)


def check(label: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((label, bool(ok), detail))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""),
          flush=True)


def new_part(name, x, y, z, pocket=None):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart"),
                                   "overwrite": True})
    doc.execute("catia_activate_document", {"name": name + ".CATPart"})
    sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
    sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": x, "y2": y,
                                          "name": "S1"})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": z})
    if pocket is not None:
        px, depth = pocket
        sk.execute("catia_create_sketch", {"plane": "xy", "offset": z, "name": "S2"})
        sk.execute("catia_sketch_rectangle", {"x1": (x - px) / 2, "y1": -2,
                                              "x2": (x + px) / 2, "y2": y + 2,
                                              "name": "S2"})
        sk.execute("catia_close_sketch", {})
        pd.execute("catia_pocket", {"depth": depth})


print("=== §3.1 a batch refused on UpdateObject is retryable, and says so")
new_part(f"Acc1{TAG}", 25.0, 45.0, 80.0)
try:
    reply = pd.execute("catia_fillet", {"radius": 2.0})
    check("§3.1 the all-edges fillet did not report plain success",
          "12/12" not in reply, reply[:80])
except Exception as exc:                     # noqa: BLE001
    reply = str(exc)
check("§3.1 the reply names the topology failures as retryable",
      "NOT FINAL" in reply, reply[reply.find("NOT FINAL"):][:90] if "NOT FINAL" in reply else "")
check("§3.1 the advice quotes a fingerprint, not just Edge.N",
      "L" in reply and "|" in reply)

print("\n=== §3.2 a mixed group has no ratio")
new_part(f"Acc2{TAG}", 58.0, 34.0, 20.0, pocket=(20.0, 10.0))
listing = json.loads(pd.execute("catia_list_edges", {"coords": True}))["edges"]
floors = [e for e in listing if "Pocket.1;2" in (e.get("bounded_by") or [])
          and "Sketch.2;4" in (e.get("bounded_by") or [])]
tops = [e for e in listing if "Pad.1;2" in (e.get("bounded_by") or [])
        and "Sketch.1;4" in (e.get("bounded_by") or [])]
group = [e["fingerprint"] for e in (floors + tops)][:4]
try:
    reply = pd.execute("catia_fillet", {"radius": 3, "edge_names": group})
except Exception as exc:                     # noqa: BLE001 - a partial batch is still a reply
    reply = str(exc)
check("§3.2 four edges went in in one call", "4/4" in reply or "3/4" in reply, reply[:70])
check("§3.2 the net is not published as a bare ratio",
      "no ratio" in reply or "MIXED SIGNS" in reply,
      reply[reply.find("[volume:"):][:140])
check("§3.2 it explains that a concave fillet adds material",
      "add" in reply.lower())

print("\n=== §3.3 the census in one call")
census = json.loads(pd.execute("catia_list_faces", {"group_by": "radius"}))
buckets = census.get("buckets") or {}
check("§3.3 the census has buckets with count and area",
      bool(buckets) and all("faces" in b and "area_mm2" in b for b in buckets.values()),
      f"{len(buckets)} buckets")
check("§3.3 the totals are the part's own",
      float(census.get("total_area_mm2") or 0) > 0,
      f"count={census.get('count')} area={census.get('total_area_mm2')}")

print("\n=== §3.4 resolve_only survives a missed anchor")
new_part(f"Acc4{TAG}", 58.0, 34.0, 39.0)
rows = json.loads(pd.execute("catia_fillet", {
    "radius": 3, "resolve_only": True,
    "edge_anchors": [[29.0, 0.0, 39.0], [29.0, 0.0, 49.0]]}))
statuses = [row.get("status") for row in rows.get("resolved") or []]
check("§3.4 both anchors came back instead of raising",
      len(statuses) == 2, f"{statuses}")
check("§3.4 the missed one is labelled", "missed" in statuses, f"{statuses}")

print("\n=== §4 the reader that warns before an overwrite")
# _referenced_assemblies takes the PART's path and answers the open assemblies
# whose components use it - the fact catia_new_part prints over an overwrite.
found = None
whole = 0
for row in json.loads(doc.execute("catia_list_documents", {})):
    part_path = row.get("path")
    if row.get("type") != "CATPart" or not part_path:
        continue
    uses = doc._referenced_assemblies(part_path, conn.documents)
    if uses and uses.get("total"):
        whole += 1
        if found is None:
            found = (row["name"], uses)
check("§4 the reader finds instances of an open assembly",
      found is not None,
      "" if not found else f"{found[0]}: {found[1].get('total')} instance(s) in "
                           f"{[a['document'] for a in found[1].get('assemblies', [])]}")

for name in (f"Acc1{TAG}", f"Acc2{TAG}", f"Acc4{TAG}"):
    try:
        doc.execute("catia_close_document", {"document": name + ".CATPart",
                                             "save": False})
    except Exception:                         # noqa: BLE001
        pass

passed = sum(1 for _label, ok, _detail in CHECKS if ok)
print(f"\n  (scratch documents in {RUN})")
print(f"{passed}/{len(CHECKS)} checks passed")
sys.exit(0 if passed == len(CHECKS) else 1)
