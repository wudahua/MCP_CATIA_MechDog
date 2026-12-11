"""B30 verification 2026-12-11 for 0.3.180: the product path, not COM by hand.

Every number here is analytic:
  * R20 x 40 cylinder, 10x10 profile 40 mm away, padded toward it, up_to_next:
        V = 10 * integral(-5..5) (40 - sqrt(400 - y^2)) dy = 2021.0337
  * 30x30x10 plate, 10x10 profile at z=40, up_to_plane PlaneXY:
        prism 10x10x40 = 4000 minus the 1000 already there = +3000.0000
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

RUN = tempfile.mkdtemp(prefix="probe12016_")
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
        if "probe12016_" in path.lower():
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


def cylinder(name):
    new(name)
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 20.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 40.0})


def air_profile(name, offset=40.0, y1=15.0):
    sk.execute("catia_create_sketch", {"plane": "yz", "offset": offset})
    sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": y1,
                                          "x2": 5.0, "y2": y1 + 10.0})
    sk.execute("catia_close_sketch", {})


def expected_trim():
    step = 1e-5
    total = 0.0
    n = int(10.0 / step)
    for i in range(n):
        y = -5.0 + (i + 0.5) * step
        total += (40.0 - math.sqrt(400.0 - y * y)) * step
    return total * 10.0


print("=" * 78)
print("1  through_all=true on a pad pointed at a curved face")
print("=" * 78)
cylinder("TH16")
base = volume()
air_profile("TH16")
reply = pd.execute("catia_pad", {"through_all": True, "direction": "reverse"})
after = volume()
print("  reply:", str(reply)[:600])
check("1a through_all adds the trimmed prism (2021.0337)",
      abs((after - base) - expected_trim()) < 1.0, f"{after - base:+.4f}")
check("1b the reply names the face and the measured distances",
      "first face" in str(reply) and "could reach at most 60.000000 mm" in str(reply)
      and "travelled 20.210331 mm" in str(reply), str(reply)[:160])

print()
print("=" * 78)
print("2  limit_mode='up_to_next' is the same thing by name")
print("=" * 78)
cylinder("UN16")
base = volume()
air_profile("UN16")
reply = pd.execute("catia_pad", {
    "limit_mode": "up_to_next", "direction": "reverse"})
after = volume()
print("  reply:", str(reply)[:400])
check("2a up_to_next gives the same trimmed prism",
      abs((after - base) - expected_trim()) < 1.0, f"{after - base:+.4f}")

print()
print("=" * 78)
print("3  up_to_plane stops on PlaneXY, through the body")
print("=" * 78)
new("UP16")
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -15.0, "y1": -15.0,
                                      "x2": 15.0, "y2": 15.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
base = volume()
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 40.0})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0, "x2": 5.0, "y2": 5.0})
sk.execute("catia_close_sketch", {})
reply = pd.execute("catia_pad", {
    "limit_mode": "up_to_plane", "limit_plane": "xy", "direction": "reverse"})
after = volume()
print("  reply:", str(reply)[:400])
check("3a up_to_plane adds +3000.0000 (prism to z=0 through the plate)",
      abs((after - base) - 3000.0) < 1.0, f"{after - base:+.4f}")

print()
print("=" * 78)
print("4  through_all pointed at AIR is refused before anything is built")
print("=" * 78)
cylinder("NO16")
base = volume()
air_profile("NO16")
try:
    reply = pd.execute("catia_pad", {"through_all": True})
    print("  NO REFUSAL:", str(reply)[:200])
    check("4a refused as THROUGH_ALL_NO_MATERIAL", False, "built anyway")
except Exception as exc:                          # noqa: BLE001
    text = str(exc)
    print("  refused:", text[:400])
    check("4a refused as THROUGH_ALL_NO_MATERIAL with both distances",
          getattr(exc, "code", None) == "THROUGH_ALL_NO_MATERIAL"
          and "60.000000" in text, getattr(exc, "code", None))
check("4b nothing was created", abs(volume() - base) < 1e-6,
      f"{base:.4f} -> {volume():.4f}")

print()
print("=" * 78)
print("5  a profile that misses the body: built nothing, rolled back")
print("=" * 78)
cylinder("MS16")
base = volume()
air_profile("MS16", y1=100.0)
try:
    reply = pd.execute("catia_pad", {"through_all": True, "direction": "reverse"})
    print("  NO REFUSAL:", str(reply)[:300])
    check("5a refused as UP_TO_NO_MATERIAL", False, "built anyway")
except Exception as exc:                          # noqa: BLE001
    print("  refused:", str(exc)[:300])
    check("5a refused as UP_TO_NO_MATERIAL", getattr(exc, "code", None)
          == "UP_TO_NO_MATERIAL", getattr(exc, "code", None))
check("5b the body is unchanged", abs(volume() - base) < 1e-6,
      f"{base:.4f} -> {volume():.4f}")

print()
print("=" * 78)
print("6  up_to_last is refused by name, with the measured numbers")
print("=" * 78)
try:
    pd.execute("catia_pad", {"limit_mode": "up_to_last"})
    check("6a up_to_last refused", False, "accepted")
except Exception as exc:                          # noqa: BLE001
    print("  refused:", str(exc)[:300])
    check("6a up_to_last refused, naming the measured modes",
          getattr(exc, "code", None) == "BAD_ARGUMENT"
          and "2021.0331" in str(getattr(exc, "data", {})), getattr(exc, "code", None))

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
