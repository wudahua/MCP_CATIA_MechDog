"""B30 acceptance for 0.3.173 - F-6 by pattern, F-12 by pose table.

  A. F-6: one 10x15x20 rib pad + `catia_rect_pattern` 2x2 at 20/20 = four ribs in
     three tree elements, and the volume says 4.00 of one rib.
  B. F-12 capture: two instances at known poses, `catia_freeze_assembly` writes one
     JSON that names both, in the batch form `catia_set_component_transform` takes.
  C. F-12 restore: move an instance 59 mm, restore from the file, and read the pose
     back - the bill is the deviation, not the promise.
  D. F-12 truth: `catia_fix_constraint(force=true)` still refuses on this machine,
     so the pose table is the freeze and the reply has to say so.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="acc0511_")
TAG = time.strftime("%H%M%S")
CHECKS: list[tuple[str, bool, str]] = []

conn = CATIAConnection()
doc = DocumentTools(conn)
asm = AssemblyTools(conn)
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


def part(name: str) -> str:
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart"),
                                   "overwrite": True})
    doc.execute("catia_activate_document", {"name": name + ".CATPart"})
    sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
    sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 60, "y2": 40})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 10})
    return os.path.join(RUN, name + ".CATPart")


def translation(name: str) -> list[float]:
    data = json.loads(asm.execute("catia_get_component_transform",
                                  {"component_name": name}))
    return data["translation"]


say(f"=== A: F-6, one rib patterned is four ribs (AccR{TAG})")
nr = f"AccR{TAG}"
part(nr)
plate = volume()
sk.execute("catia_create_sketch", {"plane": "xy", "name": "S2"})
sk.execute("catia_sketch_rectangle", {"x1": 10, "y1": 5, "x2": 20, "y2": 20})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 20})
one = (volume() or 0) - (plate or 0)
pattern = pd.execute("catia_rect_pattern", {
    "feature_name": "凸台.2", "dir1_count": 2, "dir1_spacing": 20,
    "dir2_count": 2, "dir2_spacing": 20, "dir1_axis": "x", "dir2_axis": "y"})
say("  " + str(pattern)[:200])
total = (volume() or 0) - (plate or 0)
features = [row.get("name") for row in
            json.loads(pd.execute("catia_list_features", {})).get("features") or []]
check("A one rib adds 1500.0000 mm3", abs(one - 1500.0) < 0.01, f"{one:.4f}")
check("A four ribs, not three and not five", abs(total / one - 4.0) < 0.01,
      f"{total:.4f} = {total / one:.2f} ribs")
check("A three tree elements", len(features) == 3, features)

say(f"\n=== B: F-12, capture every pose in one call (AccP{TAG})")
p1 = part(f"Pb1{TAG}")
p2 = part(f"Pb2{TAG}")
product = f"AccP{TAG}"
doc.execute("catia_new_product", {"name": product,
                                 "file_path": os.path.join(RUN, product + ".CATProduct"),
                                 "overwrite": True})
doc.execute("catia_activate_document", {"name": product + ".CATProduct"})
asm.execute("catia_add_component", {"file_path": p1})
asm.execute("catia_add_component", {"file_path": p2})
c1 = f"Pb1{TAG}.1"
c2 = f"Pb2{TAG}.1"
asm.execute("catia_set_component_transform", {
    "component_name": c2,
    "transform_13": [1, 0, 0, 0, 1, 0, 0, 0, 1, 40, 0, 0, 1]})
poses = os.path.join(RUN, "poses.json")
capture = asm.execute("catia_freeze_assembly", {"file_path": poses})
say("  " + str(capture)[:220])
table = json.load(open(poses, encoding="utf-8"))
check("B the file names the format and the count",
      table.get("format") == "catia_mcp_poses/1" and table.get("count") == 2,
      f"{table.get('format')} / {table.get('count')}")
placements = {entry["component_name"]: entry["position_components"]
              for entry in table.get("placements") or []}
check("B both instances are in it, in the batch form",
      set(placements) == {c1, c2} and len(placements[c2]) == 12,
      sorted(placements))
check("B and the moved instance's pose is the 40 mm one",
      abs(placements[c2][9] - 40.0) < 1e-9, placements[c2][9])
check("B the reply says nothing was marked fixed", "NOTHING IN THE CATIA MODEL" in capture,
      capture[:80])

say(f"\n=== C: F-12, move it 59 mm, then restore (AccP{TAG})")
asm.execute("catia_move_component", {"component_name": c2, "tx": 59})
moved = translation(c2)[0]
check("C the instance really moved", abs(moved - 99.0) < 1e-6, moved)
restore = asm.execute("catia_freeze_assembly", {"file_path": poses,
                                               "mode": "restore"})
data = json.loads(restore) if isinstance(restore, str) else restore
say("  " + json.dumps({k: data.get(k) for k in ("placed", "failed",
                                                "worst_max_deviation")})[:200])
back = translation(c2)[0]
check("C restore put it back where the file says", abs(back - 40.0) < 1e-6, back)
check("C the batch reports two placed and none failed",
      data.get("placed") == 2 and data.get("failed") == 0,
      f"{data.get('placed')}/{data.get('failed')}")
worst = data.get("worst_max_deviation")
check("C and the worst deviation is under the tolerance",
      worst is not None and worst <= 0.001, worst)
check("C the reply says a restore is not a constraint",
      "not constraints" in str(data.get("freeze_note", "")),
      str(data.get("freeze_note"))[:70])

say(f"\n=== D: F-12, the Fix constraint is still refused (force=true) ===")
try:
    answer = asm.execute("catia_fix_constraint", {"component_name": c1, "force": True})
    say("  fix answered: " + str(answer)[:160])
    refused = False
    text = str(answer)
except Exception as exc:                     # noqa: BLE001 - a refusal is the point
    refused = True
    text = str(exc)
    say(f"  refused: {getattr(exc, 'code', '')} {text[:120]}")
check("D a Fix constraint is still refused on this machine", refused)
check("D and the refusal names the measurement",
      "E_FAIL" in text or "AddMonoEltCst" in text, text[:90])

for name, suffix in ((f"AccR{TAG}", ".CATPart"), (f"Pb1{TAG}", ".CATPart"),
                     (f"Pb2{TAG}", ".CATPart"), (product, ".CATProduct")):
    try:
        doc.execute("catia_close_document", {"document": name + suffix})
    except Exception as exc:                 # noqa: BLE001
        say(f"  could not close {name}: {exc}")

say("")
failed = [label for label, ok, _detail in CHECKS if not ok]
say(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
for label in failed:
    say(f"  FAILED: {label}")
sys.exit(0 if not failed else 1)
