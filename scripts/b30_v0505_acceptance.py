"""B30 acceptance for 0.3.167: the concave over-cut, and the order that works.

Two cells, one fresh document each, scratch directory per run:

  A  gap cut UP from the bottom -> R15 x2 -> R3 on the 10.0000 mm edge
     the R15s must ADD material and say so; the R3 must be rolled back at 7.72x
  B  R3 on the four 25.0000 mm corner edges -> R15 x2
     both must build, the R3 faces must be trimmed to 47.124 mm2 and the R15
     faces must come out at 659.734 mm2 (= the 28 mm between two R3s)

Run with the venv's python: `.venv\\Scripts\\python.exe scripts/b30_v0505_acceptance.py`
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from catia_mcp.connection import CATIAConnection  # noqa: E402
from catia_mcp.tools.document import DocumentTools  # noqa: E402
from catia_mcp.tools.measurement import MeasurementTools  # noqa: E402
from catia_mcp.tools.part_design import PartDesignTools  # noqa: E402
from catia_mcp.tools.sketcher import SketcherTools  # noqa: E402

RUN = tempfile.mkdtemp(prefix="acc0505_")
CHECKS: list[tuple[str, bool, str]] = []
X1, Y1, Z1, GAP = 58.0, 34.0, 39.0, 25.0

conn = CATIAConnection()
doc = DocumentTools(conn)
me = MeasurementTools(conn)
pd = PartDesignTools(conn)
sk = SketcherTools(conn)


def say(text: str) -> None:
    print(text, flush=True)


def check(label: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((label, bool(ok), detail))
    say(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  [{detail}]" if detail else ""))


def volume() -> float | None:
    try:
        return json.loads(me.execute("catia_get_inertia", {})).get("volume_mm3")
    except Exception:                      # noqa: BLE001
        return None


def edges():
    return json.loads(pd.execute("catia_list_edges", {"coords": True}))["edges"]


def plate(name: str) -> None:
    doc.execute("catia_new_part", {"name": name,
                                   "file_path": os.path.join(RUN, name + ".CATPart"),
                                   "overwrite": True})
    doc.execute("catia_activate_document", {"name": name + ".CATPart"})
    sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
    sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": X1, "y2": Y1,
                                          "name": "S1"})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pad", {"height": Z1})
    sk.execute("catia_create_sketch", {"plane": "xy", "name": "S2"})
    sk.execute("catia_sketch_rectangle", {"x1": 10, "y1": -2, "x2": 48, "y2": Y1 + 2,
                                          "name": "S2"})
    sk.execute("catia_close_sketch", {})
    pd.execute("catia_pocket", {"depth": GAP})


def ceiling(listing):
    return [e for e in listing
            if any(str(n).startswith("Pocket.1;2") for n in (e.get("bounded_by") or []))
            and any(str(n) in ("Sketch.2;2", "Sketch.2;4")
                    for n in (e.get("bounded_by") or []))
            and (e.get("length_mm") or 0) > 20]


def corners(listing, length):
    return [e for e in listing
            if abs((e.get("length_mm") or 0) - length) < 0.05
            and any(str(n).startswith("Sketch.2;") for n in (e.get("bounded_by") or []))
            and any(str(n).startswith("Sketch.1;") for n in (e.get("bounded_by") or []))]


def face_areas(radius: float) -> list[float]:
    data = json.loads(pd.execute("catia_list_faces", {"geometry": True}))
    return sorted(round(float(f["area_mm2"]), 3) for f in data["faces"]
                  if f.get("radius_mm") == radius)


say("=== A: R15 first, then R3 on the truncated edge")
plate("AccA0505")
v0 = volume()
check("A base volume is the plate minus the gap",
      v0 is not None and abs(v0 - (X1 * Y1 * Z1 - 38 * Y1 * GAP)) < 1e-6, f"V0={v0}")

replies = []
for edge in ceiling(edges()):
    replies.append(pd.execute("catia_fillet", {"radius": 15,
                                               "edge_name": edge["fingerprint"]}))
check("A both R15s were created", len(replies) == 2, f"{len(replies)} edges")
check("A the R15 reply says material was ADDED",
      all("added" in reply for reply in replies) and "removed -" not in "".join(replies),
      replies[0][:120] if replies else "no reply")
check("A the R15 ratio is 1.00x",
      all("1.00x" in reply for reply in replies),
      replies[0].split("[volume:")[-1][:60] if replies else "")

v_after_r15 = volume()
check("A the R15s grew the body",
      v_after_r15 is not None and v_after_r15 > (v0 or 0),
      f"{v0} -> {v_after_r15}")

listing = edges()
# The seam edge is bounded by exactly the wall and the end face. A second 10 mm
# edge lives at the same corner (bottom face + wall + end face, 4 bounds) and
# fillets normally - picking it made this cell pass or fail by enumeration order.
truncated = [e for e in corners(listing, 10.0)
             if sorted(e.get("bounded_by") or []) == ["Sketch.1;1", "Sketch.2;4"]]
check("A a 10.0000 mm edge now ends on the seam", bool(truncated),
      f"{[(e['name'], e['length_mm']) for e in truncated]}")

if truncated:
    try:
        pd.execute("catia_fillet", {"radius": 3,
                                    "edge_name": truncated[0]["fingerprint"]})
        check("A the R3 was refused", False, "it was reported as created")
    except Exception as exc:               # noqa: BLE001
        text = str(exc)
        # the code lives on the exception, not in its sentence (0.3.166 shape)
        code = getattr(exc, "code", "") or ""
        check("A the R3 over-cut is refused",
              code == "FILLET_OVERCUT" and "OVER-CUT" in text, f"{code}: {text[:70]}")
        check("A the ratio is the measured 7.72x", "7.72x" in text,
              [part for part in text.split() if part.endswith("x")][:3])
        check("A the volume is back where it was",
              abs((volume() or 0) - (v_after_r15 or 0)) < 1e-6,
              f"{volume()} vs {v_after_r15}")

say("\n=== B: R3 on the 25 mm corners first, then R15")
plate("AccB0505")
v0 = volume()
corners_b = corners(edges(), 25.0)
check("B four 25.0000 mm corner edges", len(corners_b) == 4,
      f"{[e['name'] for e in corners_b]}")
for edge in corners_b:
    pd.execute("catia_fillet", {"radius": 3, "edge_name": edge["fingerprint"]})
v_after_r3 = volume()
check("B the four R3s took 4 x 48.2854",
      v_after_r3 is not None and abs((v0 - v_after_r3) - 4 * 48.2854) < 0.01,
      f"removed {(v0 or 0) - (v_after_r3 or 0):.4f}")

replies = []
for edge in ceiling(edges()):
    replies.append(pd.execute("catia_fillet", {"radius": 15,
                                               "edge_name": edge["fingerprint"]}))
check("B both R15s built ON TOP of the R3s", len(replies) == 2,
      replies[0][:100] if replies else "none")
v_final = volume()
check("B the final volume is the measured 47751.8534",
      v_final is not None and abs(v_final - 47751.8534) < 0.01, f"V={v_final}")
check("B the R3 faces are trimmed to 10 mm of arc (47.124 mm2)",
      face_areas(3.0) == [47.124, 47.124, 47.124, 47.124], f"{face_areas(3.0)}")
check("B the R15 faces stop between the R3s (659.734 mm2)",
      face_areas(15.0) == [659.734, 659.734], f"{face_areas(15.0)}")

for name in ("AccA0505.CATPart", "AccB0505.CATPart"):
    try:
        doc.execute("catia_close_document", {"document": name, "save": False})
    except Exception:                      # noqa: BLE001
        pass

passed = sum(1 for _label, ok, _detail in CHECKS if ok)
say(f"\n  (scratch documents in {RUN})")
say(f"{passed}/{len(CHECKS)} checks passed")
sys.exit(0 if passed == len(CHECKS) else 1)
