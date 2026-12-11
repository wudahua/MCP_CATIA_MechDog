"""B30 verification 2026-12-11 for 0.3.181: the wall around a profile, revolved.

Case 1 is the anchor, because its solid has a closed form and no corners at all:

    a 3 mm wall around the vertical line x = 20, y = 0..30, revolved about the
    sketch's V axis, is a tube:  pi * 30 * (23^2 - 17^2) = 22619.4692 mm3

Everything else is compared against the Pappus volume the tool's own reply
prints (2*pi*first moment of the area), which case 1 pins to that formula. A
wrong offset cannot pass case 1: the tube's radii are the offset's radii.

The refusals are checked twice - the code, and that the sketch is still empty.
An offset that refuses AFTER drawing would leave the caller with a sketch to
clean up, which is the 0.3.178 report's complaint about `new_part`.
"""
import json
import math
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe12017_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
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
        if "probe12017_" in path.lower():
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


def elements():
    raw = sk.execute("catia_sketch_get_geometry", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        return raw.get("elements") or []
    return raw or []


def refusal(name, args):
    try:
        out = sk.execute(name, args)
        return None, out
    except Exception as error:                    # noqa: BLE001 - the point
        return error, str(error)


def band(segments, distance, side="left"):
    return sk.execute("catia_sketch_profile",
                      {"segments": segments,
                       "offset": {"distance": distance, "side": side}})


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def arc(center, radius, p1, p2, direction):
    return {"type": "arc", "center": list(center), "radius": radius,
            "p1": list(p1), "p2": list(p2), "direction": direction}


print("=" * 78)
print("1  a 3 mm wall around a straight section, revolved: closed form")
print("=" * 78)
new("OF1")
sk.execute("catia_create_sketch", {"plane": "xy"})
reply = band([line((20.0, 0.0), (20.0, 30.0))], 3.0)
print("  reply:", str(reply)[:520])
expected_tube = math.pi * 30.0 * (23.0 ** 2 - 17.0 ** 2)
check("1a the wall is 4 segments and 180.0000 mm2",
      "1 segment(s) in, 4 out" in str(reply) and "180.0000 mm2" in str(reply),
      str(reply)[:200])
check("1b it is closed (no loose ends)", "closed loop" in str(reply),
      str(reply)[:200])
check("1c the reply predicts the tube (22619.4692)",
      "22619.4" in str(reply), str(reply)[str(reply).find("Pappus"):][:120])
sk.execute("catia_close_sketch", {})
pd.execute("catia_shaft", {"axis": "vertical"})
measured = volume()
check("1d the revolved wall is exactly the tube",
      abs(measured - expected_tube) < 1.0,
      f"{measured:.4f} vs {expected_tube:.4f} ({(measured / expected_tube - 1) * 100:+.4f} %)")

print()
print("=" * 78)
print("2  an L section: round corner outside, sharp corner inside")
print("=" * 78)
new("OF2")
sk.execute("catia_create_sketch", {"plane": "xy"})
reply = band([line((20.0, 0.0), (20.0, 10.0)),
              line((20.0, 10.0), (30.0, 10.0))], 3.0)
print("  reply:", str(reply)[:700])
# 2*t*L - t^2*(1 - pi/4) per rounded 90 deg corner, L = 20.
expected_area = 2 * 3.0 * 20.0 - 9.0 * (1.0 - math.pi / 4.0)
check("2a the area is 2tL minus the round corner",
      f"{expected_area:.4f}" in str(reply), f"{expected_area:.4f}")
check("2b the reply counts 2 segments in, 7 out",
      "2 segment(s) in, 7 out" in str(reply), str(reply)[:120])
def pappus_of(text):
    """The first '<number> mm3' in the reply - the V-axis Pappus line."""
    import re
    match = re.search(r"([-0-9.]+) mm3", str(text))
    return float(match.group(1)) if match else None


pappus = pappus_of(reply)
sk.execute("catia_close_sketch", {})
pd.execute("catia_shaft", {"axis": "vertical"})
measured = volume()
check("2c the revolved wall matches its own Pappus volume",
      pappus is not None and abs(measured / pappus - 1.0) < 0.005,
      f"{measured:.4f} vs {pappus} ({(measured / pappus - 1.0) * 100:+.4f} %)"
      if pappus else "no Pappus number found")

print()
print("=" * 78)
print("3  an R3 arc in a 3 mm wall: it collapses, neighbours intersect")
print("=" * 78)
new("OF3")
sk.execute("catia_create_sketch", {"plane": "xy"})
reply = band([line((20.0, 0.0), (20.0, 10.0)),
              arc((23.0, 10.0), 3.0, (20.0, 10.0), (23.0, 13.0), "cw"),
              line((23.0, 13.0), (33.0, 13.0))], 3.0)
print("  reply:", str(reply)[:700])
check("3a the R3 arc on the collapsing side is named",
      "COLLAPSED" in str(reply) and "Segment(s) 2" in str(reply),
      str(reply)[:240])
# 2n+2 = 8 assumes the arc survives on both sides. It collapses on ONE, so the
# band is 3 + 2 + 2 caps = 7 - the count is the check that the other side kept
# its arc.
check("3b 3 segments in, 7 out (one side lost its arc, the other kept it)",
      "3 segment(s) in, 7 out" in str(reply), str(reply)[:120])
pappus3 = pappus_of(reply)
sk.execute("catia_close_sketch", {})
pd.execute("catia_shaft", {"axis": "vertical"})
measured = volume()
check("3c the revolved wall matches its Pappus volume",
      pappus3 is not None and abs(measured / pappus3 - 1.0) < 0.005,
      f"{measured:.4f} vs {pappus3} ({(measured / pappus3 - 1.0) * 100:+.4f} %)"
      if pappus3 else "no Pappus number found")

print()
print("=" * 78)
print("4  a slot narrower than the wall is refused, sketch left empty")
print("=" * 78)
new("OF4")
sk.execute("catia_create_sketch", {"plane": "xy"})
before = len(elements())
err, message = refusal("catia_sketch_profile", {
    "segments": [line((0.0, 0.0), (20.0, 0.0)),
                 line((20.0, 0.0), (20.0, 2.0)),
                 line((20.0, 2.0), (0.0, 2.0))],
    "offset": {"distance": 3.0}})
after = len(elements())
check("4a refused as OFFSET_OVERRUNS_PROFILE",
      getattr(err, "code", None) == "OFFSET_OVERRUNS_PROFILE",
      f"{type(err).__name__}/{getattr(err, 'code', None)}")
check("4b the point where it overruns is named",
      "where" in message and "crosses" in message, message[:200])
check("4c nothing was added to the sketch", before == after, f"{before} -> {after}")

print()
print("=" * 78)
print("5  an arc that would pass through its own centre is refused")
print("=" * 78)
new("OF5")
sk.execute("catia_create_sketch", {"plane": "xy"})
err, message = refusal("catia_sketch_profile", {
    "segments": [line((20.0, 0.0), (20.0, 10.0)),
                 arc((23.0, 10.0), 3.0, (20.0, 10.0), (23.0, 13.0), "cw"),
                 line((23.0, 13.0), (33.0, 13.0))],
    "offset": {"distance": 5.0}})
check("5a refused as OFFSET_ARC_COLLAPSES",
      getattr(err, "code", None) == "OFFSET_ARC_COLLAPSES",
      f"{type(err).__name__}/{getattr(err, 'code', None)}")
check("5b it names the radii that clash", "R3.000000" in message,
      message[:160])

print()
print("=" * 78)
print("6  a closed profile is refused with the reason, not two loops")
print("=" * 78)
new("OF6")
sk.execute("catia_create_sketch", {"plane": "xy"})
err, message = refusal("catia_sketch_profile", {
    "segments": [line((20.0, 0.0), (20.0, 10.0)),
                 line((20.0, 10.0), (30.0, 10.0)),
                 line((30.0, 10.0), (20.0, 0.0))],
    "offset": {"distance": 3.0}})
check("6a refused as OFFSET_CLOSED_PROFILE",
      getattr(err, "code", None) == "OFFSET_CLOSED_PROFILE",
      f"{type(err).__name__}/{getattr(err, 'code', None)}")

print()
print("=" * 78)
print("7  the profile without an offset is unchanged")
print("=" * 78)
new("OF7")
sk.execute("catia_create_sketch", {"plane": "xy"})
plain = sk.execute("catia_sketch_profile",
                   {"segments": [line((0.0, 0.0), (60.0, 0.0)),
                                 line((60.0, 0.0), (60.0, 40.0)),
                                 line((60.0, 40.0), (0.0, 40.0)),
                                 line((0.0, 40.0), (0.0, 0.0))]})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
measured = volume()
check("7a no offset means no band: 24000.0000",
      abs(measured - 24000.0) < 1.0, f"{measured:.4f}")
check("7b and the reply says nothing about a wall", "OFFSET" not in str(plain),
      str(plain)[:120])

print()
print("=" * 78)
print(f"RESULT  {sum(1 for _l, ok, _d in CHECKS if ok)}/{len(CHECKS)}")
for label, ok, detail in CHECKS:
    if not ok:
        print(f"  FAILED: {label} :: {detail}")
print("=" * 78)
close_all()
print("RUN dir:", RUN)
