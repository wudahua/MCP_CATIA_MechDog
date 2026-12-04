"""B30 measurement for 0.3.176 - the 2026-12-04 B32 report's P1-1 and P1-2.

Everything below is measured on this machine's CATIA (B30), one fresh document
per case, and every number printed is read back from the model:

  A. P1-2: a half disc whose arc has NO radius and whose two ends disagree by
     0.0006 mm on R10 (6e-5 relative - the old 1e-6 guard refused this) must be
     DRAWN, and the pad must come out at the analytic half-cylinder volume.
  A2. P1-2 control: the same arc with a 5 % split must STILL be refused.
  A3. P1-2: the reporter's exact P11 S001 arc (centre 9.8930/39.6460, radii
     16.362212 and 16.362105) must be drawn inside a closed lens.
  B. P1-1 control: a U-shaped profile alone must still warn NOT CLOSED.
  B2. P1-1: the same profile with pending_curves=1 must NOT warn; the closing
     spline drawn next, then close + pad, must give 40x30x10 = 12000 mm3.
  B3. P1-1: the spline drawn FIRST must make the profile report closed with no
     pending_curves at all - the check now pairs against existing geometry.
  C. P3-4: four assertions naming a document that is not open must print the
     open list ONCE.
  D. P2-1: a count=3 insert must name each instance with its index.
  E. P3-1: sketch geometry must say which FILE the record came from.
  F. P3-2: the assembly box method must say point_cloud, not box-of-boxes.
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
from catia_mcp.tools.planner import PlannerTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe0514_")
TAG = time.strftime("%H%M%S")
CHECKS: list[tuple[str, bool, str]] = []

conn = CATIAConnection()
doc = DocumentTools(conn)
asm = AssemblyTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
pl = PlannerTools(conn)
pl.bind({"catia_new_part": doc, "catia_create_sketch": sk,
         "catia_sketch_profile": sk, "catia_sketch_spline": sk,
         "catia_close_sketch": sk, "catia_pad": pd,
         "catia_save_document": doc, "catia_get_inertia": me,
         "catia_measure_topology": pd, "catia_list_edges": pd,
         "catia_list_faces": pd, "catia_new_product": doc,
         "catia_add_component": asm})


def say(text: str) -> None:
    print(text, flush=True)


def check(label: str, ok: bool, detail: object = "") -> None:
    text = "" if detail is None else str(detail)
    CHECKS.append((label, bool(ok), text))
    say(f"  {'PASS' if ok else 'FAIL'}  {label}{('  [' + text + ']') if text else ''}")


def volume(document: str | None = None) -> object:
    try:
        target = {"document": document} if document else {}
        return json.loads(me.execute("catia_get_inertia", target)).get("volume_mm3")
    except Exception as exc:  # noqa: BLE001
        return f"FAILED({str(exc)[:60]})"


def fresh(name: str) -> str:
    path = os.path.join(RUN, f"{name}_{TAG}.CATPart")
    doc.execute("catia_new_part", {"name": name, "file_path": path})
    return name


def new_sketch(plane: str = "xy") -> None:
    sk.execute("catia_create_sketch", {"plane": plane})


def close_all() -> None:
    try:
        listed = json.loads(doc.execute("catia_list_documents", {}))
    except Exception:  # noqa: BLE001
        return
    if isinstance(listed, dict):
        listed = listed.get("documents") or []
    for entry in sorted(listed, key=lambda e: 0 if str(e.get("type")) == "CATProduct" else 1):
        path = str(entry.get("path") or "")
        if "probe0514_" not in path.replace("\\", "/").lower():
            continue
        try:
            doc.execute("catia_close_document",
                        {"document": entry.get("name"), "save": False})
        except Exception:  # noqa: BLE001
            pass


say("=" * 78)
say("0.3.176 probe - 2026-12-04 B32 report P1-1 / P1-2 on B30")
say(f"run dir {RUN}")
say("=" * 78)

# ── A. P1-2: radius-less arc with 0.0006 mm of split ─────────────────────────
say("\nA  P1-2 a radius-less arc whose ends disagree by 0.0006 mm on R10")
fresh(f"P1_2_{TAG}")
new_sketch()
arc_profile = [
    {"type": "line", "p1": [0.0, 10.0], "p2": [0.0, -10.0006]},
    {"type": "arc", "center": [0.0, 0.0], "p1": [0.0, 10.0],
     "p2": [0.0, -10.0006], "direction": "ccw"},
]
try:
    reply = sk.execute("catia_sketch_profile", {"segments": arc_profile})
    check("A1 the 0.0006 mm split is drawn (was ARC_RADIUS_UNDERDETERMINED)",
          "Profile drawn" in reply, reply[:120])
    check("A2 the reply names the split it accepted",
          "0.000600" in reply and "mean" in reply,
          [line for line in reply.split(".") if "mean" in line][:1])
finally:
    pass
close = sk.execute("catia_close_sketch", {})
check("A3 close_sketch sees the arc and the line", "1 arc" in close and "1 line" in close,
      close[:140])
pad = pd.execute("catia_pad", {"height": 10.0})
vol = volume()
expected = 3.141592653589793 * ((10.0 + 10.0006) / 2.0) ** 2 / 2.0 * 10.0
check("A4 the half disc pads to the analytic volume",
      isinstance(vol, (int, float)) and abs(vol - expected) / expected < 0.005,
      f"{vol} against {expected:.4f} ({'%.4f' % (100 * (vol - expected) / expected) if isinstance(vol, (int, float)) else '?'} %)")

# ── A2. control: 5 % split still refused ─────────────────────────────────────
say("\nA2 control - the same call with a 5 % split")
fresh(f"P1_2c_{TAG}")
new_sketch()
wide = [
    {"type": "line", "p1": [0.0, 10.0], "p2": [0.0, -10.5]},
    {"type": "arc", "center": [0.0, 0.0], "p1": [0.0, 10.0],
     "p2": [0.0, -10.5], "direction": "ccw"},
]
try:
    sk.execute("catia_sketch_profile", {"segments": wide})
    check("A5 a 5 % split is refused", False, "it was drawn")
except Exception as exc:  # noqa: BLE001
    text = str(exc)
    check("A5 a 5 % split is refused, naming radius_tolerance_mm",
          "radius_tolerance_mm" in text, text[:160])

# ── A3. the reporter's own P11 S001 arc ──────────────────────────────────────
say("\nA3 the reporter's P11 S001 arc (16.362212 / 16.362105 around 9.8930,39.6460)")
fresh(f"P11S001_{TAG}")
new_sketch()
cx, cy = 9.8930, 39.6460
r1, r2 = 16.362212, 16.362105
p1 = [cx + r1, cy]
p2 = [cx, cy + r2]
lens = [
    {"type": "line", "p1": p1, "p2": p2},
    {"type": "arc", "center": [cx, cy], "p1": p1, "p2": p2,
     "direction": "cw"},
]
try:
    reply = sk.execute("catia_sketch_profile", {"segments": lens})
    check("A6 the reporter's arc is drawn", "Profile drawn" in reply, reply[:120])
    check("A7 its split is reported as 0.000107", "0.000107" in reply,
          [line for line in reply.split(".") if "0.000107" in line][:1])
    sk.execute("catia_close_sketch", {})
    p = pd.execute("catia_pad", {"height": 5.0})
    v = volume()
    check("A8 the lens pads (volume > 0)", isinstance(v, (int, float)) and v > 0, v)
except Exception as exc:  # noqa: BLE001
    check("A6 the reporter's arc is drawn", False, str(exc)[:200])

# ── B / B2 / B3. P1-1 ────────────────────────────────────────────────────────
U = [
    {"type": "line", "p1": [0.0, 0.0], "p2": [40.0, 0.0]},
    {"type": "line", "p1": [40.0, 0.0], "p2": [40.0, 30.0]},
    {"type": "line", "p1": [40.0, 30.0], "p2": [0.0, 30.0]},
    {"type": "line", "p1": [0.0, 30.0], "p2": [0.0, 0.0]},
]

say("\nB  P1-1 control - the three-line U with no pending_curves")
fresh(f"U_ctl_{TAG}")
new_sketch()
reply = sk.execute("catia_sketch_profile", {"segments": U[:3]})
check("B1 without pending_curves the U reports NOT CLOSED",
      "WARNING: NOT CLOSED" in reply, reply[:160])
sk.execute("catia_close_sketch", {})

say("\nB2 P1-1 - a three-line U with pending_curves=1, spline drawn next")
fresh(f"U_pend_{TAG}")
new_sketch()
u3 = U[:3]
reply = sk.execute("catia_sketch_profile",
                   {"segments": u3, "pending_curves": 1})
check("B3 pending_curves=1 keeps the WARNING out",
      "WARNING" not in reply and "NOT a closure verdict" in reply, reply[:200])
sk.execute("catia_sketch_spline",
           {"points": [[0.0, 30.0], [0.0, 15.0], [0.0, 0.0]]})
close = sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
vol = volume()
check("B4 the finished profile pads to 40x30x10 = 12000",
      isinstance(vol, (int, float)) and abs(vol - 12000.0) < 1.0,
      f"{vol} (closed: {close[:60]})")

say("\nB3 P1-1 - the spline drawn FIRST, no pending_curves")
fresh(f"U_first_{TAG}")
new_sketch()
sk.execute("catia_sketch_spline",
           {"points": [[0.0, 30.0], [0.0, 15.0], [0.0, 0.0]]})
reply = sk.execute("catia_sketch_profile", {"segments": u3})
check("B5 existing spline ends make the profile closed",
      "WARNING" not in reply and "closed loop" in reply, reply[:200])
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
vol = volume()
check("B6 and it pads to 12000 as well",
      isinstance(vol, (int, float)) and abs(vol - 12000.0) < 1.0, vol)

# ── C. P3-4 ──────────────────────────────────────────────────────────────────
say("\nC  P3-4 - four assertions naming a document that is not open")
plan_path = os.path.join(RUN, f"P34_{TAG}.CATPart")
plan = {"steps": [{"tool": "catia_new_part",
                   "args": {"name": f"P34_{TAG}", "file_path": plan_path}},
                  {"tool": "catia_create_sketch", "args": {"plane": "xy"}},
                  {"tool": "catia_sketch_profile",
                   "args": {"segments": U}},
                  {"tool": "catia_close_sketch", "args": {}},
                  {"tool": "catia_pad", "args": {"height": 10.0}}],
        "expect": [{"document": "NoSuchDoc", "volume_mm3": 12000.0}] * 4}
try:
    out = pl.execute("catia_run_plan", plan)
except Exception as exc:  # noqa: BLE001
    out = str(exc)
text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
count = text.count("Open right now")
check("C1 the open list is printed once, not once per assertion",
      count == 1, f"{count} time(s), {len(text)} chars")
check("C2 the reason is short", "is not open" in text, text[-220:])

# ── D. P2-1 ──────────────────────────────────────────────────────────────────
say("\nD  P2-1 - count=3 insert names each instance with its index")
part_path = os.path.join(RUN, f"P21_{TAG}.CATPart")
doc.execute("catia_new_part", {"name": f"P21_{TAG}", "file_path": part_path})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": U})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
doc.execute("catia_save_document", {})
asm_path = os.path.join(RUN, f"Asm_{TAG}.CATProduct")
doc.execute("catia_new_product", {"name": f"Asm_{TAG}", "file_path": asm_path})
try:
    reply = asm.execute("catia_add_component",
                        {"file_path": part_path, "count": 3})
    check("D1 the reply lists 1:, 2:, 3:", "1: " in reply and "3: " in reply,
          reply[:200])
except Exception as exc:  # noqa: BLE001
    check("D1 the reply lists 1:, 2:, 3:", False, str(exc)[:160])

# ── E. P3-1 ──────────────────────────────────────────────────────────────────
say("\nE  P3-1 - sketch geometry says which file the record came from")
doc.execute("catia_activate_document", {"name": f"P21_{TAG}"})
geom = sk.execute("catia_sketch_get_geometry", {})
check("E1 drawn_from_path is present", "drawn_from_path" in geom,
      [line for line in geom.splitlines() if "drawn_from_path" in line][:1])
check("E2 the path is the file this session created",
      os.path.basename(part_path) in geom, os.path.basename(part_path))

# ── F. P3-2 ──────────────────────────────────────────────────────────────────
say("\nF  P3-2 - the assembly box says how it was aggregated")
doc.execute("catia_activate_document", {"name": f"Asm_{TAG}"})
try:
    box = me.execute("catia_get_bounding_box", {})
    check("F1 method names the point cloud", "point_cloud" in box,
          [line for line in box.splitlines() if "point_cloud" in line][:1])
    check("F2 it no longer says box-of-boxes",
          "local box transformed by its placement, then aggregated" not in box)
except Exception as exc:  # noqa: BLE001
    check("F1 method names the point cloud", False, str(exc)[:160])

say("\n" + "=" * 78)
passed = sum(1 for _label, ok, _text in CHECKS if ok)
for label, ok, text in CHECKS:
    if not ok:
        say(f"FAIL  {label}  [{text}]")
say(f"RESULT {passed}/{len(CHECKS)}")
close_all()
say("documents closed")
