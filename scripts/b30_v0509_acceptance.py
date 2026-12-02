"""B30 acceptance for 0.3.171 - the rest of the 2026-12-02 report.

  A. F-4: a 100x100x10 plate with a 16x6x10 boss in the far corner. Every 16 mm
     edge answers point_on_edge on an END and point_at_mid at its real middle
     (x=88), and an anchor taken from point_at_mid fillets without being called
     ambiguous - the exact loop the report had to do by hand for eight ribs.
  B. F-4, the other half: a padded circle's two rims have no middle, so they
     carry point_at_mid_unknown and still carry point_on_edge.
  C. F-7: a 40x20 pad, 40 mm symmetric. 30 mm clear of the body the reply has to
     say 32000 mm3 / 100 % / new material; straddling it, less than 100 % and
     "overlapped".
  D. F-9: an arc given as centre + p1 + p2 with NO radius draws, pads, and the
     reply says where the radius came from.
  E. F-10: a plan that fails after building a sketch answers with data.orphans
     and a data.orphans_call that actually deletes them.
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
from catia_mcp.tools.planner import PlannerTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="acc0509_")
TAG = time.strftime("%H%M%S")
CHECKS: list[tuple[str, bool, str]] = []

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
pl = PlannerTools(conn)


def sweep_leftovers() -> None:
    """Close anything a previous crashed run of this script left open."""
    try:
        listed = json.loads(doc.execute("catia_list_documents", {}))
    except Exception:                        # noqa: BLE001 - best effort
        return
    if isinstance(listed, dict):
        listed = listed.get("documents") or []
    for entry in listed:
        name = entry if isinstance(entry, str) else str(entry.get("name") or "")
        if not name.startswith("Acc"):
            continue
        try:
            doc.execute("catia_close_document", {"document": name})
        except Exception:                    # noqa: BLE001 - not ours to argue
            pass


sweep_leftovers()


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


def rect_pad(x1: float, y1: float, x2: float, y2: float, *, plane: str = "xy",
             offset: float = 0.0, height: float = 10.0,
             symmetric: bool = False, sketch: str = "S1") -> str:
    args: dict[str, object] = {"plane": plane, "name": sketch}
    if offset:
        args["offset"] = offset
    sk.execute("catia_create_sketch", args)
    sk.execute("catia_sketch_rectangle", {"x1": x1, "y1": y1, "x2": x2, "y2": y2,
                                          "name": sketch})
    sk.execute("catia_close_sketch", {})
    pad: dict[str, object] = {"height": height}
    if symmetric:
        pad["symmetric"] = True
    return pd.execute("catia_pad", pad)


def edges() -> list[dict]:
    return json.loads(pd.execute("catia_list_edges", {"coords": True}))["edges"]


def xyz(value: object) -> dict[str, float]:
    if isinstance(value, dict):
        return {k: float(v) for k, v in value.items()}
    return dict(zip("xyz", [float(v) for v in value]))  # type: ignore[arg-type]


say(f"=== A: F-4, point_at_mid on a 16 mm boss edge (AccA{TAG})")
na = f"AccA{TAG}"
new_part(na)
rect_pad(0, 0, 100, 100, height=10)
rect_pad(80, 90, 96, 96, offset=10, height=10, sketch="S2")
rows = edges()
boss = [row for row in rows if abs(float(row.get("length_mm") or 0) - 16.0) < 0.05]
check("A the boss has four 16 mm edges", len(boss) == 4, len(boss))
mids_ok = all(abs(xyz(row.get("point_at_mid") or {})["x"] - 88.0) < 1e-3
              for row in boss if row.get("point_at_mid"))
ends = [round(xyz(row["point_on_edge"])["x"], 3) for row in boss]
check("A point_on_edge lands on an END of the short edge",
      all(min(abs(x - 80.0), abs(x - 96.0)) < 1e-3 for x in ends), ends)
check("A point_at_mid is the middle of every one of them",
      mids_ok and all(row.get("point_at_mid") for row in boss),
      [row.get("point_at_mid") for row in boss][:2])
before = volume()
reply, error = "", ""
if boss and boss[0].get("point_at_mid"):
    try:
        reply = pd.execute("catia_fillet",
                           {"radius": 2, "edge_anchors": [boss[0]["point_at_mid"]]})
    except Exception as exc:                # noqa: BLE001 - a refusal is data
        error = f"{getattr(exc, 'code', '')}: {exc}"
        reply = error
say("  " + reply[:220])
check("A an anchor taken from point_at_mid fillets without ambiguity",
      "1/1 edge(s) done" in reply, reply[:80])
# The boss's root edge is CONCAVE, so the fillet ADDS material: 13.7345 mm3 =
# (1 - pi/4) x 4 x 16, the same section on the same 16 mm edge.
check("A it changed the body by what R2 on 16 mm can change",
      abs(abs((volume() or 0) - (before or 0))
          - (1 - math.pi / 4) * 4 * 16) < 0.5,
      f"{(volume() or 0) - (before or 0):+.4f}")

say(f"\n=== B: F-4, a closed rim has no middle (AccB{TAG})")
nb = f"AccB{TAG}"
new_part(nb)
sk.execute("catia_create_sketch", {"plane": "xy", "name": "C1"})
sk.execute("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 20, "name": "C1"})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10})
rims = edges()
check("B both rims carry point_at_mid_unknown",
      len(rims) == 2 and all("point_at_mid_unknown" in row for row in rims),
      [(row["name"], row.get("point_at_mid_unknown")) for row in rims])
check("B and both still carry point_on_edge",
      all(row.get("point_on_edge") for row in rims),
      [row.get("point_on_edge") for row in rims])

say(f"\n=== C: F-7, what the pad's prism could hold (AccC{TAG})")
nc = f"AccC{TAG}"
new_part(nc)
rect_pad(0, 0, 40, 20, height=40, plane="xy")
base = volume()
away = rect_pad(0, 0, 40, 20, plane="yz", offset=-30, height=40,
                symmetric=True, sketch="S2")
say("  " + away[:260])
check("C a pad clear of the body says 100 % and names new material",
      "at most 32000.0 mm3" in away and "100%" in away
      and "WHOLE prism is new material" in away, away[80:200])
check("C and the volume agrees with the prism",
      abs(((volume() or 0) - (base or 0)) - 32000.0) < 0.01,
      f"{(volume() or 0) - (base or 0):.4f}")
merged = rect_pad(0, 0, 40, 20, plane="yz", offset=0, height=40,
                  symmetric=True, sketch="S3")
say("  " + merged[:260])
check("C a pad that merges does not claim 100 %",
      "WHOLE prism" not in merged and "overlapped material" in merged, merged[80:220])

say(f"\n=== D: F-9, an arc with no radius (AccD{TAG})")
nd = f"AccD{TAG}"
new_part(nd)
sk.execute("catia_create_sketch", {"plane": "xy", "name": "D1"})
drawn = sk.execute("catia_sketch_profile", {"segments": [
    {"type": "arc", "center": [0.0, 0.0], "p1": [10.0, 0.0], "p2": [-10.0, 0.0],
     "direction": "ccw"},
    {"type": "line", "p1": [-10.0, 0.0], "p2": [10.0, 0.0]},
]})
say("  " + str(drawn)[:260])
check("D the arc drew without a radius and the reply says where it came from",
      "no radius was given" in str(drawn) and "R10.000000" in str(drawn),
      str(drawn)[:120])
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 5})
expected = math.pi * 100 / 2 * 5
check("D the half disc is the half disc",
      abs((volume() or 0) - expected) < 0.5,
      f"{volume()} vs {expected:.3f}")

say(f"\n=== E: F-10, a failed plan names its orphans and the call (AccE{TAG})")
ne = f"AccE{TAG}"
new_part(ne)
base_features = [row.get("name") for row in
                 json.loads(pd.execute("catia_list_features", {})).get("features") or []]
plan = {"steps": [
    {"tool": "catia_create_sketch", "args": {"plane": "xy", "name": "P1"}},
    {"tool": "catia_sketch_rectangle",
     "args": {"x1": 0, "y1": 0, "x2": 20, "y2": 20}},
    {"tool": "catia_close_sketch", "args": {}},
    # No solid exists yet, so the fillet is refused AFTER the sketch is built -
    # which is the state data.orphans has to describe.
    {"tool": "catia_fillet", "args": {"radius": 2}},
]}
# The planner executes through the server's router, so bind the modules a bare
# call would go through.
pl.bind({"catia_create_sketch": sk, "catia_sketch_rectangle": sk,
         "catia_close_sketch": sk, "catia_pad": pd, "catia_fillet": pd,
         "catia_delete_feature": pd})
raw = pl.execute("catia_run_plan", plan)
answer = raw if isinstance(raw, dict) else json.loads(raw)
data = answer.get("data") or {}
say("  " + str(answer.get("message"))[:300])
check("E the plan failed at the fillet", answer.get("ok") is False,
      answer.get("message", "")[:80])
check("E data.orphans lists what it built",
      "P1" in (data.get("orphans") or []), data.get("orphans"))
call = str(data.get("orphans_call") or "")
check("E data.orphans_call is a real call with the names in it",
      call.startswith("catia_delete_feature(names=[") and "'P1'" in call, call)
check("E and the message repeats that call",
      bool(call) and call in str(answer.get("message")), call)
if call.startswith("catia_delete_feature("):
    arguments = call[len("catia_delete_feature("):-1]
    name_list = arguments.split("=", 1)[1]
    pd.execute("catia_delete_feature", {"names": eval(name_list)})  # noqa: S307
after = [row.get("name") for row in
         json.loads(pd.execute("catia_list_features", {})).get("features") or []]
check("E running it leaves the tree as it was", after == base_features,
      f"{base_features} -> {after}")

say(f"\n=== F: a delete for a name that is not there is not a deletion (AccF{TAG})")
nf = f"AccF{TAG}"
new_part(nf)
rect_pad(0, 0, 30, 30, height=10)
features_before = [row.get("name") for row in
                   json.loads(pd.execute("catia_list_features", {})).get("features") or []]
reply = pd.execute("catia_delete_feature", {"names": ["NoSuchFeature"]})
say("  " + reply[:240])
check("F a name that was never there deletes nothing",
      reply.startswith("Deleted 0 element(s)"), reply[:60])
check("F and the reply says why",
      "not in the tree before this call" in reply, reply[:160])
features_after = [row.get("name") for row in
                  json.loads(pd.execute("catia_list_features", {})).get("features") or []]
check("F the part is untouched", features_after == features_before,
      f"{features_before} -> {features_after}")

for name in (na, nb, nc, nd, ne, nf):
    try:
        doc.execute("catia_close_document", {"document": name + ".CATPart"})
    except Exception as exc:                # noqa: BLE001
        say(f"  could not close {name}: {exc}")

say("")
failed = [label for label, ok, _detail in CHECKS if not ok]
say(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
for label in failed:
    say(f"  FAILED: {label}")
sys.exit(0 if not failed else 1)
