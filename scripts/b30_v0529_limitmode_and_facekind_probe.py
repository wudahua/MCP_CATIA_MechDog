"""B30 probe 2026-12-11 (for the 2026-12-11 report): two questions only.

A. Does a PAD's up-to-last / up-to-next actually build material on this build?
   The 0.3.178 refusal was based on a probe whose sketch sat INSIDE the material
   (a pad sweeping into existing material adds nothing whatever its limit mode),
   so that probe could not tell "the mode is ignored" from "there was nothing to
   add". The valid cell is a pad that starts in AIR and has a wall below it:

       plate 30x30x10 (z 0..10), sketch 10x10 on plane z=20, pad reverse,
       height=1  -> a 10x10x1 block at z 19..20, +100.0000
       then FirstLimit.LimitMode = 1 / 2 and UpdateObject:
         up-to-next / up-to-last should extend it DOWN to the plate's top face
         at z=10, i.e. +100 -> +1000 (900 more). Mode 0 is the control.

   One document per cell, because a pad's geometry is history.

B. Is a face's analytic kind readable when Face.Type answers plain "Face"?
   Report's part: two faces that are toroidal came back as {"other": {"Face": 2}}.
   This builds a fillet (torus) and a shaft of a trapezoid (cone) and prints, per
   face: Face.Type, Face.Surface's own type name, and whether a Measurable exposes
   Torus/Cone/Sphere/Cylinder members.
"""
import json
import math
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.gsd import GSDTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe12011_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
CHECKS = []


def check(label, ok, detail=""):
    CHECKS.append((label, bool(ok), str(detail)))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}  [{str(detail)[:300]}]")


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe12011_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def volume():
    data = json.loads(me.execute("catia_get_inertia", {}))
    return float(data.get("volume_mm3") or 0.0)


def last_shape():
    part = conn.get_active_part()
    body = part.MainBody
    shapes = body.Shapes
    return shapes.Item(int(shapes.Count))


def plate(name):
    path = os.path.join(RUN, f"{name}.CATPart")
    doc.execute("catia_new_part", {"name": name, "file_path": path})
    sk.execute("catia_create_sketch", {"plane": "xy"})
    sk.execute("catia_sketch_rectangle", {"x1": -15.0, "y1": -15.0,
                                          "x2": 15.0, "y2": 15.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 10.0})


print("=" * 78)
print("A  pad FirstLimit.LimitMode: up-to-next (1) and up-to-last (2)")
print("=" * 78)

results = {}
for mode in (0, 1, 2):
    plate(f"LM{mode}")
    base = volume()
    sk.execute("catia_create_sketch", {"plane": "xy", "offset": 20.0})
    sk.execute("catia_sketch_rectangle", {"x1": -5.0, "y1": -5.0,
                                          "x2": 5.0, "y2": 5.0})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": 1.0, "direction": "reverse"})
    after_blind = volume()
    pad = last_shape()
    mode_before = None
    support = None
    try:
        mode_before = int(pad.FirstLimit.LimitMode)
    except Exception as exc:                      # noqa: BLE001
        print(f"  mode unreadable: {exc}")
    try:
        support = pad.FirstLimit.Support
    except Exception:                             # noqa: BLE001
        support = "no Support member"
    pad.FirstLimit.LimitMode = mode
    conn.get_active_part().Update()
    after_mode = volume()
    readback = None
    try:
        readback = int(pad.FirstLimit.LimitMode)
    except Exception:                             # noqa: BLE001
        pass
    results[mode] = after_mode
    print(f"  mode={mode}: blind +{after_blind - base:+.4f}  "
          f"after mode +{after_mode - base:+.4f}  "
          f"(readback {readback}, default {mode_before}, support {support})")

check("A1 control mode=0 keeps the blind height (+100.0000)",
      abs(results[0] - 9100.0) < 0.5, f"{results[0]:.4f}")
check("A2 up-to-next (1) extends down to the plate (+1000.0000)",
      abs(results[1] - 10000.0) < 0.5, f"{results[1]:.4f}")
check("A3 up-to-last (2) extends down to the plate (+1000.0000)",
      abs(results[2] - 10000.0) < 0.5, f"{results[2]:.4f}")

print()
print("=" * 78)
print("B  face kind when Face.Type answers plain 'Face'")
print("=" * 78)

# B1: a fillet -> toroidal faces
plate("FC")
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
sk.execute("catia_sketch_rectangle", {"x1": -10.0, "y1": -10.0,
                                      "x2": 10.0, "y2": 10.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 6.0})
edges = json.loads(pd.execute("catia_list_edges", {}))
top = [entry for entry in (edges.get("edges") or [])
       if abs(float(entry.get("point_at_mid", [0, 0, 0])[2] if entry.get("point_at_mid")
              else 0.0) - 16.0) < 1e-6]
print(f"  edges at z=16: {len(top)}")
if top:
    anchor = top[0].get("fingerprint") or top[0].get("name")
    try:
        out = pd.execute("catia_fillet", {"radius": 3.0, "edge_anchors": [anchor]})
        print(f"  fillet: {str(out)[:160]}")
    except Exception as exc:                      # noqa: BLE001
        print(f"  fillet refused: {str(exc)[:200]}")

# B2: a shaft of a trapezoid -> conical faces
path = os.path.join(RUN, "CN.CATPart")
doc.execute("catia_new_part", {"name": "CN", "file_path": path})
sk.execute("catia_create_sketch", {"plane": "zx"})
sk.execute("catia_sketch_profile", {"segments": [
    {"type": "line", "p1": [0.0, 0.0], "p2": [20.0, 0.0]},
    {"type": "line", "p1": [20.0, 0.0], "p2": [10.0, 30.0]},
    {"type": "line", "p1": [10.0, 30.0], "p2": [0.0, 30.0]},
    {"type": "line", "p1": [0.0, 30.0], "p2": [0.0, 0.0]},
]})
sk.execute("catia_close_sketch", {})
try:
    print(f"  shaft: {str(pd.execute('catia_shaft', {'axis': 'vertical'}))[:140]}")
except Exception as exc:                          # noqa: BLE001
    print(f"  shaft refused: {str(exc)[:200]}")

part = conn.get_active_part()
spa = part.Parent.GetWorkbench("SPAWorkbench")
body = part.MainBody
cells, _count = pd._topology_cells("Face", body)
print(f"  faces: {len(cells)}")
for cell in cells:
    row = {"type": None, "surface": None, "surface_type": None,
           "radius": None, "torus": None, "cone": None}
    try:
        row["type"] = str(cell.Type)
    except Exception as exc:                      # noqa: BLE001
        row["type"] = f"<{type(exc).__name__}>"
    try:
        surface = cell.Surface
        row["surface"] = type(surface).__name__
        for attr in ("Type", "SurfaceType", "Name"):
            try:
                row["surface_type"] = f"{attr}={getattr(surface, attr)!r}"
                break
            except Exception:                     # noqa: BLE001
                continue
    except Exception as exc:                      # noqa: BLE001
        row["surface"] = f"<{type(exc).__name__}: {str(exc)[:40]}>"
    try:
        measurable = spa.GetMeasurable(cell.Reference)
        row["radius"] = round(float(measurable.Radius), 4)
    except Exception:                             # noqa: BLE001
        pass
    for name in ("Torus", "Cone", "Sphere", "Cylinder", "GetTorus", "GetCone",
                 "GetSphere", "GetCylinder"):
        try:
            value = getattr(measurable, name)
            row[name.lower()] = "callable" if callable(value) else repr(value)[:40]
        except Exception:                         # noqa: BLE001
            continue
    print("   ", row)

print()
print("RESULT", sum(1 for _l, ok, _d in CHECKS if ok), "/", len(CHECKS))
close_all()
print("probes at", RUN)
