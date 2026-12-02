"""B30 acceptance for 0.3.170 - the 2026-12-02 report's three P0s.

  A. F-1: a 30x30 block, R3 on all four bottom edges in ONE call. Before this
     release the same call answered 2/4, because each edge became its own feature
     and the second had to close on the first one's surface.
  B. F-2: a 37 degree wedge, R4 on the 40 mm apex edge. The 90 degree budget is
     137.3452; the geometry takes 1114.0957. Before this release: refused at
     8.11x. Now: kept, 1.00x, and the reply names the angle.
  C. no regression: one ordinary R3 edge on a block still answers 1/1.
  D. no regression: propagation='tangency' on an ordinary edge still builds -
     the guard now runs in that mode, so a false positive here would be a
     regression of its own.
"""

from __future__ import annotations

import json
import math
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

RUN = tempfile.mkdtemp(prefix="acc0508_")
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
    except Exception:                        # noqa: BLE001
        return None


def block(name: str, width: float = 30.0, depth: float = 30.0,
          height: float = 20.0) -> None:
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart"),
                                   "overwrite": True})
    doc.execute("catia_activate_document", {"name": name + ".CATPart"})
    sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
    sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": width, "y2": depth,
                                          "name": "S1"})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": height})


def edges() -> list[dict]:
    return json.loads(pd.execute("catia_list_edges", {"coords": True}))["edges"]


def at(z: float, length: float) -> list[dict]:
    out = []
    for row in edges():
        point = row.get("point_on_edge") or {}
        if isinstance(point, list):
            point = dict(zip("xyz", point))
        if abs(float(point.get("z") or 0.0) - z) > 1e-6:
            continue
        if abs(float(row.get("length_mm") or 0.0) - length) < 0.05:
            out.append(row)
    return out


say(f"=== A: F-1, four bottom edges in ONE call (AccA{TAG})")
block(f"AccA{TAG}")
before = volume()
picked = at(0.0, 30.0)
check("A the block has its four bottom edges", len(picked) == 4,
      [(row["name"], row["length_mm"]) for row in picked])
reply, error = "", ""
if len(picked) == 4:
    try:
        reply = pd.execute("catia_fillet",
                           {"radius": 3,
                            "edge_names": [row["fingerprint"] for row in picked]})
    except Exception as exc:                 # noqa: BLE001 - a refusal is data
        error = f"{getattr(exc, 'code', '')}: {exc}"
        reply = error
removed = (before or 0) - (volume() or 0)
feature_names = [row.get("name") for row in
                 (json.loads(pd.execute("catia_list_features", {})).get("features") or [])]
faces = len(json.loads(pd.execute("catia_list_faces", {}))["faces"])
say("  " + reply[:200])
check("A all four edges built", "4/4 edge(s) done" in reply, reply[:60] or error)
check("A it is ONE fillet feature", len(feature_names) == 2, feature_names)
check("A ten faces (6 + 4 fillets, no corner patches)", faces == 10, faces)
expected = 4 * (1 - math.pi / 4) * 9 * 30
check("A the removal is 0.96x the four edges",
      abs(removed - 221.4160) < 0.01 and abs(removed / expected - 0.955) < 0.01,
      f"{removed:.4f} vs {expected:.4f}")

say(f"\n=== B: F-2, a 37 degree wedge, R4 on the apex (AccB{TAG})")
block(f"AccB{TAG}", 30.0, 30.0, 10.0)
doc.execute("catia_activate_document", {"name": f"AccB{TAG}.CATPart"})
# replace the block with a wedge: new part, triangle on YZ, symmetric pad
wedge = f"AccW{TAG}"
doc.execute("catia_new_part", {"name": wedge,
                               "file_path": os.path.join(RUN, wedge + ".CATPart"),
                               "overwrite": True})
doc.execute("catia_activate_document", {"name": wedge + ".CATPart"})
sk.execute("catia_create_sketch", {"plane": "yz", "name": "W1"})
rise = 30.0 * math.tan(math.radians(37.0))
sk.execute("catia_sketch_line", {"x1": 0.0, "y1": 0.0, "x2": 30.0, "y2": 0.0})
sk.execute("catia_sketch_line", {"x1": 30.0, "y1": 0.0, "x2": 30.0, "y2": rise})
sk.execute("catia_sketch_line", {"x1": 30.0, "y1": rise, "x2": 0.0, "y2": 0.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 40, "symmetric": True})
apex = None
for row in edges():
    point = row.get("point_on_edge") or {}
    if isinstance(point, list):
        point = dict(zip("xyz", point))
    if (abs(float(point.get("y") or 0.0)) < 1e-6
            and abs(float(point.get("z") or 0.0)) < 1e-6
            and abs(float(row.get("length_mm") or 0.0) - 40.0) < 0.05):
        apex = row
        break
check("B the apex edge is 40 mm long", apex is not None, apex and apex["name"])
if apex:
    before = volume()
    try:
        reply = pd.execute("catia_fillet", {"radius": 4,
                                            "edge_name": apex["fingerprint"]})
    except Exception as exc:                 # noqa: BLE001
        reply = f"{getattr(exc, 'code', '')}: {exc}"
    say("  " + reply[:260])
    removed = (before or 0) - (volume() or 0)
    check("B the fillet was KEPT, not refused", "Fillet created" in reply, reply[:60])
    check("B the removal is the measured 1114.0957", abs(removed - 1114.0957) < 0.05,
          f"{removed:.4f}")
    check("B the reply says the edge is 37 degrees", "37.0°" in reply)
    check("B and that 90 degrees would have refused it", "90°" in reply)

say(f"\n=== C/D: an ordinary edge, minimal and tangency (AccC/AccD{TAG})")
# one block per mode: the minimal fillet replaces the sharp edge with two tangent
# ones that carry the same fingerprint, so a second call on it is ambiguous - which
# is correct behaviour and would only test this script's bookkeeping.
for mode, name in (("minimal", f"AccC{TAG}"), ("tangency", f"AccD{TAG}")):
    block(name)
    plain = at(0.0, 30.0)[0]
    try:
        reply = pd.execute("catia_fillet",
                           {"radius": 2, "edge_name": plain["fingerprint"],
                            "propagation": mode})
    except Exception as exc:                 # noqa: BLE001
        reply = f"{getattr(exc, 'code', '')}: {exc}"
    say(f"  {mode}: {reply[:150]}")
    check(f"{mode.upper()} the ordinary edge still builds", "Fillet created" in reply
          or "1/1 edge(s) done" in reply, reply[:60])

for name in (f"AccA{TAG}.CATPart", f"AccB{TAG}.CATPart", f"AccW{TAG}.CATPart",
             f"AccC{TAG}.CATPart", f"AccD{TAG}.CATPart"):
    try:
        doc.execute("catia_close_document", {"document": name, "save": False})
    except Exception:                        # noqa: BLE001
        pass

passed = sum(1 for _label, ok, _detail in CHECKS if ok)
say(f"\n  (scratch documents in {RUN})")
say(f"{passed}/{len(CHECKS)} checks passed")
sys.exit(0 if passed == len(CHECKS) else 1)
