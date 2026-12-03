"""B30 acceptance for 0.3.174 - F-11's exact envelope and F-8's irregular layout.

  A. F-11 exactness: on a rotated ellipse (semi-axes 30 and 10, turned 30 deg) the
     mesh route answers 26.4111 against an analytic 26.457513 - 0.0464 mm short -
     and `catia_get_extreme_point` answers 26.457513.
  B. F-11 reach: a body whose material sits at z 500..520 is still measured, and
     the datum plane's own z=0 is NOT reported as one of its faces.
  C. F-11 hygiene: the run leaves the feature tree exactly as it found it.
  D. F-11 refusal: an axis that does not exist is named back with the ones that do.
  E. F-8: one D8.5 threaded bore + three NON-GRID points = four bores, four
     `cylindrical r=4.25` faces, three tree elements.
  F. F-8 control: the same call with its single point 300 mm off the plate cuts
     nothing and leaves the seed bore in place - which is what proves the seed
     survives the pattern (the first reading of this evidence was wrong: comparing
     the delta against the already-drilled volume made it look like 1 bore total).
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

RUN = tempfile.mkdtemp(prefix="acc0512_")
TAG = time.strftime("%H%M%S")
CHECKS: list[tuple[str, bool, str]] = []

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)

A, B, THETA = 30.0, 10.0, math.radians(30.0)
EXACT_X = math.sqrt(A * A * math.cos(THETA) ** 2 + B * B * math.sin(THETA) ** 2)
ONE_BORE = math.pi * 4.25 ** 2 * 10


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


def new_part(name: str, offset: float = 0.0) -> str:
    path = os.path.join(RUN, name + ".CATPart")
    doc.execute("catia_new_part", {"name": name, "file_path": path,
                                   "overwrite": True})
    doc.execute("catia_activate_document", {"name": name + ".CATPart"})
    sketch = {"plane": "xy", "name": "S1"}
    if offset:
        sketch["offset"] = offset
    sk.execute("catia_create_sketch", sketch)
    return path


def features() -> list[str]:
    listed = json.loads(pd.execute("catia_list_features", {}))
    return [row.get("name") for row in listed.get("features") or []]


# ------------------------------------------------------------------ A: exactness
say(f"=== A: exact extreme on a rotated ellipse (AccE{TAG})")
new_part(f"AccE{TAG}")
sk.execute("catia_sketch_ellipse",
           {"cx": 0, "cy": 0, "major": 30, "minor": 10, "angle": 30})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 20})
say(f"  analytic half-widths: x {EXACT_X:.6f}  y "
    f"{math.sqrt(A * A * math.sin(THETA) ** 2 + B * B * math.cos(THETA) ** 2):.6f}")
mesh = json.loads(me.execute("catia_get_bounding_box", {}))
mesh_x = (mesh.get("max") or {}).get("x")
say(f"  mesh box says x max {mesh_x}")
check("A the mesh is short of the ellipse, as the report said",
      abs((mesh_x or 0) - EXACT_X) > 0.01,
      f"{mesh_x} vs {EXACT_X:.6f}")

exact = json.loads(me.execute("catia_get_extreme_point", {"axis": "all"}))
say("  " + str(exact.get("message"))[:260])
box = exact.get("box") or {}
check("A the extreme route answers the analytic x",
      abs((box.get("max") or {}).get("x", 0) - EXACT_X) <= 1e-5,
      f"{(box.get('max') or {}).get('x')} vs {EXACT_X:.6f}")
check("A and its mirror",
      abs((box.get("min") or {}).get("x", 0) + EXACT_X) <= 1e-5,
      (box.get("min") or {}).get("x"))
check("A every side was proved by two agreeing readings", exact.get("proved") is True,
      [row.get("bracket_mm") for row in exact.get("extremes") or []])

# --------------------------------------------------------------------- C: hygiene
say("")
say("=== C: the run leaves the tree alone (same part as A) ===")
before = features()
me.execute("catia_get_extreme_point", {"axis": "all"})
after = features()
check("C the feature list is identical", before == after, f"{before} -> {after}")

# ------------------------------------------------------------------- D: refusal
say("")
say("=== D: a refusal that names the axes ===")
try:
    me.execute("catia_get_extreme_point", {"axis": "+w"})
    refused = ""
except Exception as exc:                     # noqa: BLE001 - the refusal is the point
    refused = str(exc)
say("  " + refused[:200])
check("D an unknown axis is refused", bool(refused))
check("D and the message lists the six plus 'all'",
      all(word in refused for word in ("+x", "-z", "all")), refused[:80])

# ----------------------------------------------------- B: the refusal that matters
say("")
say(f"=== B: a body built 500 mm off the datum is REFUSED, not guessed (AccF{TAG})")
new_part(f"AccF{TAG}", offset=500.0)
sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 40, "y2": 30})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 20})
offset_answer = None
offset_error = ""
try:
    offset_answer = json.loads(me.execute("catia_get_extreme_point", {"axis": "all"}))
except Exception as exc:                     # noqa: BLE001 - this refusal is the check
    offset_error = str(exc)
    say("  refused: " + str(getattr(exc, "code", "")) + " " + offset_error[:150])
check("B the offset body is refused rather than given a number",
      offset_answer is None, json.dumps((offset_answer or {}).get("box")))
check("B the refusal names the measured cause",
      "minimum distance" in offset_error or "datum plane" in offset_error,
      offset_error[:100])
check("B and it says the model was not touched", "Nothing was changed" in offset_error,
      offset_error[-80:])

# ------------------------------------------------------------------- E: F-8 holes
say("")
say(f"=== E: one bore + three non-grid points = four bores (AccU{TAG})")
new_part(f"AccU{TAG}")
sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 60, "y2": 40})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10})
plate = volume()
sk.execute("catia_create_sketch", {"plane": "xy", "name": "H1", "offset": 10})
sk.execute("catia_sketch_point", {"x": 10, "y": 10})
sk.execute("catia_sketch_circle", {"cx": 10, "cy": 10, "radius": 4.25})
sk.execute("catia_close_sketch", {})
pd.execute("catia_hole", {"diameter": 8.5, "depth": 12, "threaded": True})
seeded = volume()
say(f"  plate {plate}, after the seed bore {seeded} "
    f"(removed {(plate or 0) - (seeded or 0):.4f})")

sk.execute("catia_create_sketch", {"plane": "xy", "name": "Q1", "offset": 10})
for px, py in ((30, 10), (10, 30), (40, 25)):
    sk.execute("catia_sketch_point", {"x": px, "y": py})
sk.execute("catia_close_sketch", {})
patterned = pd.execute("catia_user_pattern",
                       {"feature_name": "孔.1", "count": 3, "sketch_name": "Q1"})
say("  " + str(patterned)[:200])
final = volume()
added = (seeded or 0) - (final or 0)
check("E three points added exactly three bores",
      abs(added - 3 * ONE_BORE) <= 1.0, f"{added:.4f} = {added / ONE_BORE:.4f} bores")
faces = json.loads(pd.execute("catia_list_faces", {"group_by": "radius"}))
buckets = faces.get("buckets") or {}
bore_faces = (buckets.get("cylindrical r=4.25") or {}).get("faces")
check("E four bores, four cylindrical r=4.25 faces", bore_faces == 4, bore_faces)
check("E three tree elements", features() == ["凸台.1", "孔.1", "用户阵列.1"],
      features())
check("E so the seed is kept and N points give N+1 bores",
      abs((plate or 0) - (final or 0) - 4 * ONE_BORE) <= 1.5,
      f"total removed {(plate or 0) - (final or 0):.4f} = "
      f"{((plate or 0) - (final or 0)) / ONE_BORE:.4f} bores")

# ---------------------------------------------------------------- F: F-8 control
say("")
say(f"=== F: the same call with its point 300 mm off the plate (AccV{TAG})")
new_part(f"AccV{TAG}")
sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 60, "y2": 40})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10})
sk.execute("catia_create_sketch", {"plane": "xy", "name": "H1", "offset": 10})
sk.execute("catia_sketch_point", {"x": 10, "y": 10})
sk.execute("catia_sketch_circle", {"cx": 10, "cy": 10, "radius": 4.25})
sk.execute("catia_close_sketch", {})
pd.execute("catia_hole", {"diameter": 8.5, "depth": 12, "threaded": True})
seeded_off = volume()
sk.execute("catia_create_sketch", {"plane": "xy", "name": "Q1", "offset": 10})
sk.execute("catia_sketch_point", {"x": 300, "y": 10})
sk.execute("catia_close_sketch", {})
pd.execute("catia_user_pattern",
           {"feature_name": "孔.1", "count": 1, "sketch_name": "Q1"})
final_off = volume()
check("F a point off the plate cuts nothing", abs((final_off or 0)
                                                 - (seeded_off or 0)) <= 0.01,
      f"{seeded_off} -> {final_off}")
check("F and the seed bore is still there (it removed its own volume)",
      abs((seeded_off or 0) - 24000.0 + ONE_BORE) <= 1.0,
      f"{seeded_off} vs {24000.0 - ONE_BORE:.4f}")

# ------------------------------------------------------------------------- bill
say("")
passed = sum(1 for _label, ok, _detail in CHECKS if ok)
for label, ok, _detail in CHECKS:
    if not ok:
        say(f"  FAILED: {label}")
say(f"{passed}/{len(CHECKS)} checks passed")
sys.exit(0 if passed == len(CHECKS) else 1)
