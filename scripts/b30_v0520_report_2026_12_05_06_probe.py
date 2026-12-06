"""0.3.178 measurements, B30 2026-12-06.

1. catia_face_loops on a face WITH an inner loop - the 2026-12-05 report's P0.
   The root cause measured on B30: the factory refuses the HSO cell itself and
   takes cell.Value, and reading Value on a closed rim is what raises on B32.
   That read now happens INSIDE the per-edge try, so one unreadable rim is one
   edge. Plate 60x40x10 with one D10 hole: 1 outer + 1 inner, net 2321.4602.
2. The same on two holes + a slot (the 0.3.177 case, must not regress):
   1 outer + 3 inner, net 2114.9204.
3. The reply is ONE shape - the operation envelope, so a success and a failure
   are read the same way (P2).
4. catia_sketch_profile states what each arc actually is, and names major=true
   when the direction given was reversed (2026-12-06 report, P0-1).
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

RUN = tempfile.mkdtemp(prefix="probe0520_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:230]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe0520_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def loops(call_args):
    """Run the tool and normalise: envelope or bare dict, both understood."""
    raw = pd.execute("catia_face_loops", call_args)
    if isinstance(raw, str):
        raw = json.loads(raw)
    return raw


def volume():
    data = json.loads(me.execute("catia_get_inertia", {}))
    return float(data.get("volume_mm3") or 0.0)


print("=" * 78)
print("1/2  faces with inner loops")
print("=" * 78)
doc.execute("catia_new_part", {"name": "FL1",
                               "file_path": os.path.join(RUN, "FL1.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -30.0, "y1": -20.0,
                                      "x2": 30.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"depth": 10.0})

out = loops({"axis": "z", "side": "max"})
print(json.dumps(out, ensure_ascii=False)[:400])
check("1a the reply is one envelope with ok true", out.get("ok") is True,
      list(out)[:6])
check("1b numbers live under data", isinstance(out.get("data"), dict)
      and "outer_loops" in (out.get("data") or {}), list(out.get("data") or [])[:6])
body = out.get("data") or {}
check("1c one outer + one inner", body.get("outer_loops") == 1
      and body.get("inner_loops") == 1, body.get("summary"))
check("1d net area 2321.4602", abs(float(body.get("net_area_mm2") or 0)
                                  - 2321.4602) < 0.05, body.get("net_area_mm2"))
check("1e complete", body.get("complete") is True, body.get("complete"))

doc.execute("catia_new_part", {"name": "FL2",
                               "file_path": os.path.join(RUN, "FL2.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -30.0, "y1": -20.0,
                                      "x2": 30.0, "y2": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
for cx in (-20.0, 20.0):
    sk.execute("catia_sketch_circle", {"cx": cx, "cy": 0.0, "radius": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"depth": 10.0})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
sk.execute("catia_sketch_rectangle", {"x1": -8.0, "y1": -4.0,
                                      "x2": 8.0, "y2": 4.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"depth": 10.0})

out2 = loops({"axis": "z", "side": "max"})
body2 = out2.get("data") or {}
check("2a four loops: 1 outer + 3 inner",
      body2.get("outer_loops") == 1 and body2.get("inner_loops") == 3,
      body2.get("summary"))
check("2b net 2114.9204", abs(float(body2.get("net_area_mm2") or 0)
                              - 2114.9204) < 0.05, body2.get("net_area_mm2"))

print("\n" + "=" * 78)
print("3  arc direction is stated")
print("=" * 78)
SHORT = math.pi * 100.0 / 4.0 - 50.0
LONG = 3.0 * math.pi * 100.0 / 4.0 + 50.0


def arc_part(name, direction, major):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart")})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    reply = sk.execute("catia_sketch_profile", {"segments": [
        {"type": "arc", "center": [0, 0], "radius": 10.0,
         "p1": [10, 0], "p2": [0, 10],
         "direction": direction, "major": major},
        {"type": "line", "p1": [0, 10], "p2": [10, 0]}]})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 1.0})
    return str(reply), volume()


rev_reply, rev_vol = arc_part("R_cw", "cw", False)
print("  cw, no major ->", rev_reply[-330:])
check("3a reversed cw is the short arc", abs(rev_vol - SHORT) < 0.05, rev_vol)
check("3b the reply NAMES the reversal", "drawn on the OTHER side" in rev_reply,
      rev_reply[-200:])
check("3c and names major=true as the fix", "major=true" in rev_reply,
      rev_reply[-200:])
check("3d it reports the swept angle", "90.0000 deg" in rev_reply, rev_reply[-260:])

ok_reply, ok_vol = arc_part("R_cwM", "cw", True)
print("  cw, major=true ->", ok_reply[-260:])
check("3e major=true draws the long arc", abs(ok_vol - LONG) < 0.05, ok_vol)
check("3f and the reply does NOT claim a reversal",
      "drawn on the OTHER side" not in ok_reply, ok_reply[-160:])
check("3g it says MAJOR and the apex", "MAJOR" in ok_reply and "bulging to" in ok_reply,
      ok_reply[-200:])

print("\nRESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
