"""0.3.179 measurements on B30 (2026-12-06) - the 2026-12-06 report's two silent
geometry routes.

1. catia_sketch_profile refuses an arc whose `direction` cannot be drawn as asked
   (the long way round), before anything is drawn, and names major=true.
   Grid: cw 270 deg refused; major=true draws it (sweep 270); control: a cw arc
   that is ALREADY the short way (120 deg) is drawn without complaint.
2. catia_pad(through_all) is still refused, and the refusal now carries the
   MEASURED distance. Grid on one 30x30x10 plate (volume 9000):
      sketch at z=0,   normal  -> 10.000000 (the far side is z=10)
      sketch at z=10,  normal  -> no material (air above), refused with numbers
      sketch at z=5,   normal  -> 5.000000
      sketch at z=20,  normal  -> no material both sides, refused
   Control that 10 mm is the right unit: pad(direction='reverse', height=10) on
   the z=0 sketch adds +1000.0000 mm3. Every refusal must leave the volume and
   the tree as they were.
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
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe0527_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:260]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe0527_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    data = json.loads(me.execute("catia_get_inertia", {}))
    return float(data.get("volume_mm3") or 0.0)


def refusal(fn, name, args):
    try:
        out = fn.execute(name, args)
        return None, out if isinstance(out, str) else json.dumps(out)
    except Exception as exc:  # noqa: BLE001
        return exc, ""


CIRCLE_AREA = 3.14159265358979 * 10.0 ** 2


def seg_arc_cw(major=False):
    return {"type": "arc", "center": [0.0, 0.0], "radius": 10.0,
            "p1": [10.0, 0.0], "p2": [0.0, 10.0],
            "direction": "cw", "major": major}


def seg_line():
    return {"type": "line", "p1": [0.0, 10.0], "p2": [10.0, 0.0]}


print("=" * 78)
print("1  profile: an arc that cannot be drawn as asked")
print("=" * 78)
path = os.path.join(RUN, "PF.CATPart")
doc.execute("catia_new_part", {"name": "PF", "file_path": path})
sk.execute("catia_create_sketch", {"plane": "xy"})
before = sk.execute("catia_sketch_get_geometry", {})
before_n = len(json.loads(before).get("elements") or []) \
    if str(before).strip().startswith("{") else None
err, text = refusal(sk, "catia_sketch_profile", {"segments": [seg_arc_cw(False), seg_line()]})
print(f"  refused: {type(err).__name__ if err else 'NO REFUSAL'}: {str(err or text)[:200]}")
check("1a a 270 deg cw arc is refused",
      getattr(err, "code", None) == "ARC_DIRECTION_REVERSED",
      f"{type(err).__name__}/{getattr(err, 'code', None)}")
check("1b the refusal names major=true and the segment",
      "major" in str(err) and "segment 1" in str(err), str(err)[:160] if err else "")
after = sk.execute("catia_sketch_get_geometry", {})
after_n = len(json.loads(after).get("elements") or []) \
    if str(after).strip().startswith("{") else None
check("1c nothing was drawn by the refusal",
      before_n is not None and after_n is not None and before_n == after_n,
      f"{before_n} -> {after_n}")

sk.execute("catia_sketch_profile", {"segments": [seg_arc_cw(True), seg_line()]})
geom = sk.execute("catia_sketch_get_geometry", {})
count = len(json.loads(geom).get("elements") or [])
print(f"  major=true drew {count} element(s)")
check("1d major=true draws the arc (2 elements)", count >= 2, count)
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 1.0})
# 270 deg of R10 + the 10x10 right triangle the chord cuts off: the pad's area is
# the major sector minus the triangle, which is the mirror of the short-arc area.
vol = volume()
major_area = 3.0 / 4.0 * CIRCLE_AREA + 50.0
short_area = 1.0 / 4.0 * CIRCLE_AREA - 50.0
print(f"  pad volume {vol:.4f}  (major arc area {major_area:.4f}, short {short_area:.4f})")
check("1e the drawn arc is the MAJOR one, by volume",
      abs(vol - major_area) < 0.5, f"{vol:.4f} vs {major_area:.4f}")

# control: a cw arc that is already the short way must draw without a murmur
doc.execute("catia_new_part", {"name": "PF2",
                               "file_path": os.path.join(RUN, "PF2.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
import math
short_arc = {"type": "arc", "center": [0.0, 0.0], "radius": 20.0,
             "p1": [20 * math.cos(math.radians(10)),
                    20 * math.sin(math.radians(10))],
             "p2": [20 * math.cos(math.radians(250)),
                    20 * math.sin(math.radians(250))],
             "direction": "cw"}
err2, text2 = refusal(sk, "catia_sketch_profile", {"segments": [short_arc]})
check("1f a short cw arc is NOT refused", err2 is None, str(err2 or text2)[:160])

doc.execute("catia_new_part", {"name": "PF3",
                               "file_path": os.path.join(RUN, "PF3.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
out = sk.execute("catia_sketch_profile", {"segments": [seg_arc_cw(False), seg_line()],
                                          "allow_reversed_arcs": True})
check("1g allow_reversed_arcs draws it and still names the reversal",
      "OTHER side" in str(out) or "other side" in str(out), str(out)[-240:])

print()
print("=" * 78)
print("2  pad through_all: measured distance beside the refusal")
print("=" * 78)
path2 = os.path.join(RUN, "PT.CATPart")
doc.execute("catia_new_part", {"name": "PT", "file_path": path2})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -15.0, "y1": -15.0,
                                      "x2": 15.0, "y2": 15.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
plate = volume()
check("2a control: the plate is 9000 mm3", abs(plate - 9000.0) < 0.5, f"{plate:.4f}")

sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0,
                                      "x2": 5.0, "y2": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0, "direction": "reverse"})
dropped = volume()
check("2b control: 10 mm down from z=0 adds +1000.0000",
      abs(dropped - plate - 1000.0) < 0.5, f"{plate:.4f} -> {dropped:.4f}")

sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0,
                                      "x2": 5.0, "y2": 5.0})
sk.execute("catia_close_sketch", {})
err3, text3 = refusal(pd, "catia_pad", {"through_all": True})
message = str(err3 or text3)
print(f"  refused: {message[:300]}")
check("2c through_all is still refused, naming THROUGH_ALL_UNAVAILABLE",
      getattr(err3, "code", None) == "THROUGH_ALL_UNAVAILABLE",
      f"{type(err3).__name__}/{getattr(err3, 'code', None)}")
check("2d the refusal prints the MEASURED 10.000000 mm",
      "10.000000" in message, message[:200])
data = getattr(err3, "data", {}) or {}
check("2e the measurement is in data.measured_mm",
      abs(float(data.get("measured_mm") or 0.0) - 10.0) < 1e-6, data)
check("2f nothing was created by the refusal",
      abs(volume() - dropped) < 0.01, f"{dropped:.4f} -> {volume():.4f}")

# mid-plane sketch: half the plate each way
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 5.0})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0,
                                      "x2": 5.0, "y2": 5.0})
sk.execute("catia_close_sketch", {})
err4, text4 = refusal(pd, "catia_pad", {"through_all": True})
m4 = str(err4 or text4)
data4 = getattr(err4, "data", {}) or {}
check("2g a mid-plane sketch measures 5.000000 to the top",
      abs(float(data4.get("measured_mm") or 0.0) - 5.0) < 1e-6,
      f"{data4.get('measured_mm')}  {m4[:120]}")
err4b, text4b = refusal(pd, "catia_pad", {"through_all": True, "direction": "reverse"})
data4b = getattr(err4b, "data", {}) or {}
# 15, not 5: the 2b control left a 10 mm boss BELOW z=0, so the body spans
# z -10..10 - the reverse side from a z=5 plane is 5 - (-10). The number follows
# the body, which is the point of measuring it rather than assuming the plate.
check("2h the reverse side measures to the body's other end (5 -> -10 = 15)",
      abs(float(data4b.get("measured_mm") or 0.0) - 15.0) < 1e-6,
      data4b.get("measured_mm"))

# above the plate: air in the requested direction
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 20.0})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0,
                                      "x2": 5.0, "y2": 5.0})
sk.execute("catia_close_sketch", {})
err5, text5 = refusal(pd, "catia_pad", {"through_all": True})
m5 = str(err5 or text5)
print(f"  air above: {m5[:260]}")
check("2i a sketch with air above is refused as NO_MATERIAL, with both numbers",
      getattr(err5, "code", None) == "THROUGH_ALL_NO_MATERIAL"
      and "30.000000" in m5,
      f"{type(err5).__name__}/{getattr(err5, 'code', None)}")
check("2j and it says which way the material is",
      "other side" in m5 or "reverse" in m5, m5[:200])

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
