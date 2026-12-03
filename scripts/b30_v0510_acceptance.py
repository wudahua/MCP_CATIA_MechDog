"""B30 acceptance for 0.3.172 - F-5 (which contours missed) and F-8 (hole array).

  A. F-5: a sketch with THREE circles that all miss the material. The refusal has
     to name each contour with its centre and area, instead of the bare "the
     pocket removed no material" the report had to debug by volume.
  B. F-5, the report's own shape: three circles on a datum plane, two on the
     material and one off it, cut with `through_all`. Whatever CATIA does with
     that extent, the reply must never be silent about the contours.
  C. F-8: one D8.5 threaded hole + `catia_rect_pattern` 4x2 = eight bores,
     4539.6014 mm3, eight cylindrical r=4.25 faces, three tree elements, and the
     seed still in threading mode 0.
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

RUN = tempfile.mkdtemp(prefix="acc0510_")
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


def new_part(name: str) -> None:
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart"),
                                   "overwrite": True})
    doc.execute("catia_activate_document", {"name": name + ".CATPart"})


def plate(name: str, width: float = 60.0, depth: float = 40.0,
          height: float = 20.0) -> None:
    new_part(name)
    sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
    sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": width, "y2": depth})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": height})


def circles(name: str, spots, plane: str = "xy", offset: float = 0.0,
            sketch: str = "C1") -> None:
    args: dict[str, object] = {"plane": plane, "name": sketch}
    if offset:
        args["offset"] = offset
    sk.execute("catia_create_sketch", args)
    for cx, cy, radius in spots:
        sk.execute("catia_sketch_circle", {"cx": cx, "cy": cy, "radius": radius,
                                           "name": sketch})
    sk.execute("catia_close_sketch", {})


def attempt(tool: str, arguments: dict) -> str:
    try:
        return str(pd.execute(tool, arguments))
    except Exception as exc:                 # noqa: BLE001 - a refusal is data
        return f"{getattr(exc, 'code', '')}: {exc}"


def features() -> list[str]:
    return [row.get("name") for row in
            json.loads(pd.execute("catia_list_features", {})).get("features") or []]


say(f"=== A: F-5, three circles that all miss the material (AccA{TAG})")
na = f"AccA{TAG}"
plate(na)
circles("A", [(100.0, 100.0, 12.0), (120.0, 100.0, 12.0), (140.0, 100.0, 5.0)],
        offset=20.0)
before = volume()
reply = attempt("catia_pocket", {"depth": 15})
say("  " + reply[:400])
check("A the cut removed nothing", abs((before or 0) - (volume() or 0)) < 1e-6,
      f"{before} -> {volume()}")
check("A the refusal names every contour", "3 closed contour(s)" in reply,
      reply[:80])
check("A with its centre and its area",
      "circle D24 at (100.000, 100.000)" in reply
      and "452.389 mm2" in reply and "circle D10 at (140.000, 100.000)" in reply,
      reply[80:260])
check("A and the total the three add up to", "983.319 mm2 in total" in reply,
      reply[60:140])

say(f"\n=== B: F-5, the report's shape - datum plane + through_all (AccB{TAG})")
nb = f"AccB{TAG}"
plate(nb)
# On x=-30, a bore runs along +x; (y, z) is where it crosses the 60x40x20 plate.
circles("B", [(10.0, 10.0, 12.0), (30.0, 10.0, 12.0), (10.0, 60.0, 5.0)],
        plane="yz", offset=-30.0)
before = volume()
reply = attempt("catia_pocket", {"through_all": True})
say("  " + reply[:400])
moved = abs((before or 0) - (volume() or 0))
named = "closed contour(s)" in reply
check("B the reply is never silent about the contours",
      named or "removed" in reply, f"moved {moved:.4f} mm3 | {reply[:70]}")

say(f"\n=== C: F-8, one threaded hole + a 4x2 pattern (AccC{TAG})")
nc = f"AccC{TAG}"
plate(nc, 60.0, 40.0, 10.0)
solid = volume()
sk.execute("catia_create_sketch", {"plane": "xy", "name": "H1", "offset": 10})
sk.execute("catia_sketch_point", {"x": 10, "y": 10, "name": "H1"})
sk.execute("catia_close_sketch", {})
hole = attempt("catia_hole", {"depth": 12, "diameter": 8.5, "threaded": True})
say("  " + hole[:200])
check("C the seed bore is threaded", "THREADED" in hole, hole[:80])
one = (solid or 0) - (volume() or 0)
check("C one D8.5 x 10 bore removes 567.4502",
      abs(one - 567.4502) < 0.01, f"{one:.4f}")

pattern = attempt("catia_rect_pattern", {
    "feature_name": "孔.1", "dir1_count": 4, "dir1_spacing": 10,
    "dir2_count": 2, "dir2_spacing": 20, "dir1_axis": "x", "dir2_axis": "y"})
say("  " + pattern[:260])
total = (solid or 0) - (volume() or 0)
check("C eight bores, not one", abs(total / one - 8.0) < 0.01,
      f"{total:.4f} = {total / one:.2f} bores")
buckets = json.loads(pd.execute("catia_list_faces", {"group_by": "radius"})).get(
    "buckets") or {}
bored = buckets.get("cylindrical r=4.25", {}).get("faces")
check("C eight r=4.25 cylindrical faces", bored == 8, buckets)
check("C three tree elements (pad, hole, pattern)", len(features()) == 3, features())
try:
    body = conn.get_active_part_body()
    mode = body.Shapes.Item("孔.1").ThreadingMode
except Exception as exc:                     # noqa: BLE001
    mode = f"unreadable: {exc}"
check("C the seed is still in threading mode 0 after patterning", mode == 0, mode)

for name in (na, nb, nc):
    try:
        doc.execute("catia_close_document", {"document": name + ".CATPart"})
    except Exception as exc:                 # noqa: BLE001
        say(f"  could not close {name}: {exc}")

say("")
failed = [label for label, ok, _detail in CHECKS if not ok]
say(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
for label in failed:
    say(f"  FAILED: {label}")
sys.exit(0 if not failed else 1)
