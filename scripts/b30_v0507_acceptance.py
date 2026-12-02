"""B30 acceptance for 0.3.169 - the 2026-12-02 report, §3.1/§3.2/§3.3.

Every check here is a measurement made in this run, on scratch documents, in a
directory of their own; the reporter's parts are only ever read from a copy.

  A. one built edge is measured against ITS OWN allowance (the 0.33x defect):
     plate 58x34x39, pocket 38x26 x14, one call at R5 over two convex rim edges
     and one concave floor edge. The rim pair refuses on UpdateObject after the
     floor edge builds, so the reading used to be "added 203.8717 ... 0.33x"
     against three edges' 611.6152 - and it then blamed MIXED SIGNS.
  B. the reply's shape: the volume note before the prose, one period before the
     retry advice, and the fingerprints in the raised message.
  C. the census adds up to the area the part reports, and buckets by radius.
  D. resolve_only is a parse: a missed anchor does not throw away the rows that
     matched, and nothing is built.
"""

from __future__ import annotations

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

RUN = tempfile.mkdtemp(prefix="acc0507_")
TAG = time.strftime("%H%M%S")
CHECKS: list[tuple[str, bool, str]] = []

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)


def say(text: str) -> None:
    print(text, flush=True)


def check(label: str, ok: bool, detail: object = "") -> None:
    text = "" if detail is None else str(detail)
    CHECKS.append((label, bool(ok), text))
    say(f"  {'PASS' if ok else 'FAIL'}  {label}{('  [' + text + ']') if text else ''}")


def volume() -> float | None:
    try:
        return json.loads(me.execute("catia_get_inertia", {})).get("volume_mm3")
    except Exception:                       # noqa: BLE001 - a reading, not a step
        return None


def payload(text: str) -> dict:
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return {}


def plate(name: str) -> None:
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart"),
                                   "overwrite": True})
    doc.execute("catia_activate_document", {"name": name + ".CATPart"})
    sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
    sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 58, "y2": 34, "name": "S1"})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 39})
    sk.execute("catia_create_sketch", {"plane": "xy", "name": "S2"})
    sk.execute("catia_sketch_rectangle", {"x1": 10, "y1": 4, "x2": 48, "y2": 30, "name": "S2"})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pocket", {"depth": 14})


def edges() -> list[dict]:
    return payload(pd.execute("catia_list_edges", {"coords": True})).get("edges") or []


def pick(listing: list[dict], wall: str, kind: str) -> dict | None:
    for edge in listing:
        bound = edge.get("bounded_by") or []
        if wall not in bound or (edge.get("length_mm") or 0) < 37.9:
            continue
        if kind == "rim" and "Pad.1;1" in bound:
            return edge
        if kind == "floor" and "Pocket.1;2" in bound:
            return edge
    return None


CELL = f"Acc169{TAG}"

say(f"=== A/B: one call, 2 convex rim edges + 1 concave floor edge ({CELL})")
plate(CELL)
v0 = volume()
listing = edges()
wanted = [(pick(listing, "Sketch.2;1", "rim"), "rim"),
          (pick(listing, "Sketch.2;3", "rim"), "rim"),
          (pick(listing, "Sketch.2;3", "floor"), "floor")]
wanted = [edge for edge, _kind in wanted if edge]
check("A the three edges exist", len(wanted) == 3,
      f"{[(e['name'], e['bounded_by']) for e in wanted]}")

reply, code = "", ""
if len(wanted) == 3:
    try:
        reply = pd.execute("catia_fillet",
                           {"radius": 5,
                            "edge_names": [e["fingerprint"] for e in wanted]})
    except Exception as exc:                # noqa: BLE001 - a partial batch is a refusal
        reply, code = str(exc), getattr(exc, "code", "") or ""

say("  " + reply[:260].replace("\n", " "))

check("A the batch is reported as partial", "1/3 edge(s) done" in reply,
      reply[:60])
check("A the reading uses the BUILT edge's allowance", "account for 203.8717" in reply,
      [part for part in reply.split() if part.endswith("x")][:3])
check("A the ratio is 1.00x, not 0.33x", "1.00x" in reply and "0.33x" not in reply)
check("A one sign is not called MIXED SIGNS", "MIXED SIGNS" not in reply)
check("B the volume note comes before the rejection prose",
      "[volume:" in reply and reply.index("[volume:") < reply.index("Rejected:"),
      f"volume at {reply.find('[volume:')}, rejected at {reply.find('Rejected:')}")
check("B the retry advice follows one period, not two", "for.. NOT FINAL" not in reply)
check("B the retry advice names the fingerprints",
      "NOT FINAL" in reply and "L38.0000" in reply.split("NOT FINAL")[1])
check("B the refusal travels as a coded error",
      code == "PARTIAL_EDGES_FAILED", code)

say("\n=== C: the census adds up")
census = payload(pd.execute("catia_list_faces", {"group_by": "radius"}))
buckets = census.get("buckets") or {}
bucket_area = sum(float(b.get("area_mm2") or 0) for b in buckets.values())
bucket_faces = sum(int(b.get("faces") or 0) for b in buckets.values())
inertia = payload(me.execute("catia_get_inertia", {}))
check("C the buckets account for every face", bucket_faces == census.get("count"),
      f"{bucket_faces} of {census.get('count')}")
check("C the buckets add up to the total area",
      abs(bucket_area - float(census.get("total_area_mm2") or 0)) < 0.01,
      f"{bucket_area:.3f} vs {census.get('total_area_mm2')}")
check("C the census matches the part's own area reading",
      abs(float(census.get("total_area_mm2") or 0) - float(inertia.get("area_mm2") or 0)) < 1.0,
      f"{census.get('total_area_mm2')} vs {inertia.get('area_mm2')}")
r5 = [key for key in buckets if key.startswith("cylindrical r=5")]
check("C the R5 fillet is its own bucket", bool(r5) and buckets[r5[0]]["faces"] == 1,
      str({k: v for k, v in buckets.items() if "r=5" in k}))

say("\n=== D: resolve_only is a parse, not a batch")
v_before = volume()
# The middle of the plate's y=0 top edge (0..58 at z=39): an interior point, so
# it belongs to one edge. (An edge's own point_on_edge is a VERTEX, shared by
# three edges - "equally close to Edge.1, Edge.12, Edge.14" is what that gives.)
rows = payload(pd.execute("catia_fillet",
                          {"radius": 3, "resolve_only": True,
                           "edge_anchors": [[29.0, 0.0, 39.0], [0.0, 0.0, 500.0]]}))
resolved = rows.get("resolved") or []
statuses = [row.get("status") for row in resolved]
check("D both rows come back", len(resolved) == 2, str(statuses))
check("D the missed anchor is marked and not fatal", "missed" in statuses, str(statuses))
check("D nothing was built", abs((volume() or 0) - (v_before or 0)) < 1e-6,
      f"{v_before} -> {volume()}")

try:
    doc.execute("catia_close_document", {"document": CELL + ".CATPart", "save": False})
except Exception:                          # noqa: BLE001
    pass

passed = sum(1 for _label, ok, _detail in CHECKS if ok)
say(f"\n  (scratch documents in {RUN})")
say(f"{passed}/{len(CHECKS)} checks passed")
sys.exit(0 if passed == len(CHECKS) else 1)
