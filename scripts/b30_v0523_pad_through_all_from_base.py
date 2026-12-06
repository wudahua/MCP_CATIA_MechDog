"""pad through_all from a sketch on the BOTTOM face - the boss/through_all case.

B30 2026-12-06.  Block 30x30, z 0..10.  A 10x10 profile on the bottom face
(z=0), padded toward +z with through_all: CATIA's UpToLast should stop at the top
face, giving +100x10 = +1000 mm3.  The 2026-12-06 report's part had exactly this
one feature ("boss / through_all") and had to guess a height.

Control in the same run: the same profile with height=10 (must give the same
+1000), so a difference is attributable to through_all and not to the profile.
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

RUN = tempfile.mkdtemp(prefix="probe0523_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe0523_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    data = json.loads(me.execute("catia_get_inertia", {}))
    return float(data.get("volume_mm3") or 0.0)


def build(name, mode):
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart")})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_rectangle", {"x1": -15.0, "y1": -15.0,
                                          "x2": 15.0, "y2": 15.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 10.0})
    before = volume()
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0,
                                          "x2": 5.0, "y2": 5.0})
    sk.execute("catia_close_sketch", {})
    try:
        if mode == "through":
            reply = pd.execute("catia_pad", {"through_all": True})
        else:
            reply = pd.execute("catia_pad", {"height": 10.0})
        after = volume()
        print(f"  {mode}: {before:.4f} -> {after:.4f} (delta {after - before:+.4f})")
        print(f"    {str(reply)[:240]}")
        return after - before
    except Exception as exc:
        print(f"  {mode}: FAIL {type(exc).__name__}: {str(exc)[:260]}")
        return None


through = build("TA", "through")
control = build("TB", "control")
print("analytic +1000.0000")
print("RESULT through=%.4f control=%.4f" % (
    through if through is not None else float("nan"),
    control if control is not None else float("nan")))
close_all()
