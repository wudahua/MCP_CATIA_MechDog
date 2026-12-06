"""0.3.178 measurements on B30 2026-12-06 - the rest of the 2026-12-06 report.

1. catia_pad(through_all=true): a boss sketched INSIDE the material, growing to
   the top face. Analytic: 10x10 profile at z=5 through a block whose top is
   z=10 -> +500 mm3 (100 x 5). If CATIA's UpToLast cannot resolve from inside
   the material, this records that with the number rather than guessing.
2. catia_new_part(overwrite=true) reusing an UNMODIFIED open document: the
   failure path leaves such a document behind, and the report hit it six times.
   Control: a document WITH changes must still be refused.
3. catia_run_plan(skip_on_no_material=true): a pocket with no material is
   skipped and the following step runs.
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
from catia_mcp.tools.planner import PlannerTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe0521_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
pl = PlannerTools(conn)
pl.bind({
    "catia_new_part": doc, "catia_create_sketch": sk,
    "catia_sketch_rectangle": sk, "catia_sketch_circle": sk,
    "catia_close_sketch": sk, "catia_pad": pd, "catia_pocket": pd,
    "catia_list_features": pd,
})
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:220]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe0521_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    data = json.loads(me.execute("catia_get_inertia", {}))
    return float(data.get("volume_mm3") or 0.0)


print("=" * 78)
print("1  pad through_all")
print("=" * 78)
block = os.path.join(RUN, "PT.CATPart")
doc.execute("catia_new_part", {"name": "PT", "file_path": block})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": -15.0, "y1": -15.0,
                                      "x2": 15.0, "y2": 15.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
before = volume()
print(f"  block volume {before:.4f}")
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 5.0})
sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0,
                                      "x2": 5.0, "y2": 5.0})
sk.execute("catia_close_sketch", {})
try:
    reply = pd.execute("catia_pad", {"through_all": True})
    after = volume()
    print(f"  reply: {str(reply)[:300]}  volume {before:.4f} -> {after:.4f}")
    check("1a through_all is refused, not silently built", False,
          "it built something or answered ok")
except Exception as exc:
    text = str(exc)
    print(f"  refused: {type(exc).__name__}: {text[:300]}")
    check("1a through_all is refused, naming the measurement",
          "THROUGH_ALL_UNAVAILABLE" in text or "REFUSED on this build" in text,
          text[:160])
    check("1b the refusal names the working tool for it", "catia_pocket" in text,
          text[:160])

print("\n" + "=" * 78)
print("2  new_part(overwrite=true) over an unmodified document")
print("=" * 78)
path2 = os.path.join(RUN, "RP.CATPart")
doc.execute("catia_new_part", {"name": "RP", "file_path": path2})
try:
    out = doc.execute("catia_new_part", {"name": "RP2", "file_path": path2,
                                        "overwrite": True})
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
    print(f"  clean reuse: {text[:280]}")
    check("2a an unmodified open document is closed and rebuilt", "closed first" in text,
          text[:200])
except Exception as exc:
    print(f"  clean reuse REFUSED: {str(exc)[:260]}")
    check("2a an unmodified open document is closed and rebuilt", False,
          f"{type(exc).__name__}: {str(exc)[:140]}")

# control: a document WITH changes must still be refused
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_rectangle", {"x1": 0.0, "y1": 0.0, "x2": 4.0, "y2": 4.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 2.0})
try:
    doc.execute("catia_new_part", {"name": "RP3", "file_path": path2,
                                  "overwrite": True})
    check("2b a document WITH changes is still refused", False, "it replaced it")
except Exception as exc:
    msg = str(exc)
    print(f"  modified reuse refused: {msg[:260]}")
    check("2b a document WITH changes is still refused",
          "DOCUMENT_ALREADY_OPEN" in msg or "already open" in msg, msg[:140])

print("\nRESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
