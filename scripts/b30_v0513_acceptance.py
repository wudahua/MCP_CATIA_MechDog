"""B30 acceptance for 0.3.175 - the 2026-12-04 report's A1, A2, A4, A6, A7, A9, A10.

  A. A1: a plan that builds a part and never calls catia_save_document must still
     leave the geometry ON DISK (auto_save), and `expect.saved` must be able to
     assert it. The proof is a close without saving, a reopen, and the volume.
  B. A1b: auto_save=false leaves it unsaved and SAYS so.
  C. A2: rebuilding a part while the assembly that uses it is closed - the reply
     must name the saved assembly it is about to break.
  D. A2b: the repair is one call, and the assembly measures the new part.
  E. A4: catia_new_product(overwrite=true) replaces an existing assembly file.
  F. A6: the bounding box reply carries the exact route.
  G. A7: a plan read from plan_file runs.
  H. A9: a hole sketch with two points is refused, and a pattern names its seed.
  I. A10: open accepts 'path' and close accepts 'name'.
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
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.planner import PlannerTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="acc0513_")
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
         "catia_sketch_circle": sk, "catia_close_sketch": sk,
         "catia_pad": pd, "catia_save_document": doc, "catia_new_product": doc,
         "catia_add_component": asm,
         # The plan measures through the router, so the measurement module has to
         # be there or `expect.volume_mm3` answers KeyError: 'catia_get_inertia'.
         "catia_get_inertia": me, "catia_measure_topology": pd,
         "catia_list_edges": pd, "catia_list_faces": pd})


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
        return f"FAILED({str(exc)[:50]})"


def close_all() -> None:
    listed = json.loads(doc.execute("catia_list_documents", {}))
    if isinstance(listed, dict):
        listed = listed.get("documents") or []
    for entry in sorted(listed, key=lambda e: 0 if str(e.get("type")) == "CATProduct" else 1):
        try:
            doc.execute("catia_close_document", {"document": entry["name"],
                                                 "save": False})
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------- A: the plan saves the part
say(f"=== A: a plan without an explicit save still writes the geometry (P{TAG})")
path = os.path.join(RUN, f"P{TAG}.CATPart")
plan = {"steps": [
    {"tool": "catia_new_part", "args": {"file_path": path, "overwrite": True}},
    {"tool": "catia_create_sketch", "args": {"plane": "xy", "name": "S1"}},
    {"tool": "catia_sketch_circle", "args": {"cx": 0, "cy": 0, "radius": 5}},
    {"tool": "catia_close_sketch", "args": {}},
    {"tool": "catia_pad", "args": {"height": 10}},
], "expect": {"volume_mm3": 785.3982, "saved": True}}
answer = pl.execute("catia_run_plan", plan)
answer = answer if isinstance(answer, dict) else json.loads(answer)
data = answer.get("data") or {}
say("  " + str(answer.get("message"))[:220])
check("A the plan passed, including the new 'saved' assertion",
      answer.get("ok") is True,
      [(row["name"], row["pass"]) for row in data.get("assertions") or []])
saved_block = data.get("saved") or {}
rows = saved_block.get("documents") or []
check("A the reply says which document it saved",
      any(row.get("state") == "saved" and str(row.get("path")).endswith(".CATPart")
          for row in rows), rows)

doc.execute("catia_close_document", {"document": os.path.basename(path), "save": False})
doc.execute("catia_open_document", {"file_path": path})
on_disk = volume()
check("A closing WITHOUT saving and reopening still finds the pad",
      isinstance(on_disk, float) and abs(on_disk - 785.3982) < 0.01, on_disk)

# --------------------------------------------------------- B: auto_save=false
say("")
say(f"=== B: auto_save=false leaves it unsaved and says so (Q{TAG})")
path_b = os.path.join(RUN, f"Q{TAG}.CATPart")
plan_b = {"steps": [
    {"tool": "catia_new_part", "args": {"file_path": path_b, "overwrite": True}},
    {"tool": "catia_create_sketch", "args": {"plane": "xy", "name": "S1"}},
    {"tool": "catia_sketch_circle", "args": {"cx": 0, "cy": 0, "radius": 5}},
    {"tool": "catia_close_sketch", "args": {}},
    {"tool": "catia_pad", "args": {"height": 10}},
], "auto_save": False}
answer_b = pl.execute("catia_run_plan", plan_b)
answer_b = answer_b if isinstance(answer_b, dict) else json.loads(answer_b)
rows_b = ((answer_b.get("data") or {}).get("saved") or {}).get("documents") or []
check("B the document is reported as left unsaved",
      any(row.get("state") == "left_unsaved" for row in rows_b), rows_b)
check("B and the message warns that the disk does not match",
      "WARNING" in str(answer_b.get("message")), str(answer_b.get("message"))[:120])

# ---------------------------------------------------- C/D: the closed assembly (A2)
say("")
say(f"=== C: rebuilding a part a CLOSED assembly still uses (R{TAG})")
part_c = os.path.join(RUN, f"R{TAG}.CATPart")
asm_c = os.path.join(RUN, f"R{TAG}_asm.CATProduct")
doc.execute("catia_new_part", {"file_path": part_c, "overwrite": True})
sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
sk.execute("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 5})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10})
doc.execute("catia_save_document", {})
doc.execute("catia_new_product", {"file_path": asm_c, "name": f"R{TAG}"})
for _ in range(2):
    asm.execute("catia_add_component", {"file_path": part_c})
doc.execute("catia_save_document", {})
close_all()
say("  part and assembly closed")

try:
    rebuilt = doc.execute("catia_new_part", {"file_path": part_c, "overwrite": True})
    refused = ""
except Exception as exc:  # noqa: BLE001
    rebuilt, refused = "", f"{getattr(exc, 'code', '')} {str(exc)[:120]}"
say("  new_part: " + (refused or str(rebuilt)[:200]))
check("C the overwrite is allowed when the assembly is closed", not refused, refused[:80])
check("C and it names the saved assembly it is breaking",
      "SAVED assembly file(s)" in str(rebuilt), str(rebuilt)[-160:])

sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
sk.execute("catia_sketch_circle", {"cx": 0, "cy": 0, "radius": 8})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10})
doc.execute("catia_save_document", {})
close_all()

say("")
say("=== D: the repair is one call (A2b) ===")
doc.execute("catia_open_document", {"file_path": asm_c})
broken = volume()
listed = json.loads(asm.execute("catia_list_components", {}))
names = [row.get("name") for row in (listed.get("components") or [])]
say(f"  reopened: volume {broken}, instances {names}")
repaired = asm.execute("catia_replace_component",
                       {"component_name": names, "file_path": part_c,
                        "keep_name": True})
say("  " + str(repaired)[:200].replace("\n", " "))
after = volume()
check("D the repaired assembly measures the new part",
      isinstance(after, float) and abs(after - 2 * math.pi * 64 * 10) < 1.0, after)

# ------------------------------------------------------------- E: new_product(A4)
say("")
say(f"=== E: catia_new_product(overwrite=true) on an existing file (S{TAG})")
prod_e = os.path.join(RUN, f"S{TAG}.CATProduct")
doc.execute("catia_new_product", {"file_path": prod_e, "name": f"S{TAG}"})
doc.execute("catia_save_document", {})
doc.execute("catia_close_document", {"document": os.path.basename(prod_e),
                                     "save": False})
try:
    again = doc.execute("catia_new_product", {"file_path": prod_e, "name": f"S{TAG}",
                                             "overwrite": True})
    error_e = ""
except Exception as exc:  # noqa: BLE001
    again, error_e = "", f"{getattr(exc, 'code', '')} {str(exc)[:120]}"
check("E an existing assembly file can be replaced in place", not error_e, error_e[:90])

# ---------------------------------------------------------------- F: the box reply
say("")
say("=== F: the bounding box reply names the exact route (A6) ===")
# By NAME, not by activating: the reopened assembly holds this part windowless,
# and activating a component is refused on purpose.
box = json.loads(me.execute("catia_get_bounding_box",
                            {"document": part_c, "method": "mesh"}))
route = box.get("exact_route") or {}
check("F the mesh box carries exact_route",
      route.get("tool") == "catia_get_extreme_point", route.get("tool"))
check("F and it says why (a lower bound cannot prove a fit)",
      "LOWER" in str(route.get("why")).upper(), str(route.get("why"))[:80])

# ------------------------------------------------------------------- G: plan_file
say("")
say(f"=== G: a plan read from a file (A7, T{TAG}) ===")
path_g = os.path.join(RUN, f"T{TAG}.CATPart")
plan_path = os.path.join(RUN, "plan.json")
with open(plan_path, "w", encoding="utf-8") as handle:
    json.dump({"steps": [
        {"tool": "catia_new_part", "args": {"file_path": path_g, "overwrite": True}},
        {"tool": "catia_create_sketch", "args": {"plane": "xy", "name": "S1"}},
        {"tool": "catia_sketch_circle", "args": {"cx": 0, "cy": 0, "radius": 5}},
        {"tool": "catia_close_sketch", "args": {}},
        {"tool": "catia_pad", "args": {"height": 10}},
    ], "expect": {"volume_mm3": 785.3982}}, handle)
answer_g = pl.execute("catia_run_plan", {"plan_file": plan_path})
answer_g = answer_g if isinstance(answer_g, dict) else json.loads(answer_g)
check("G the plan ran from the file",
      answer_g.get("ok") is True, str(answer_g.get("message"))[:120])
check("G and the reply says the file was the source",
      "plan.json" in str((answer_g.get("data") or {}).get("plan_source")),
      (answer_g.get("data") or {}).get("plan_source"))

# --------------------------------------------------------------------- H: the hole
say("")
say(f"=== H: a hole sketch with two points is refused (A9, U{TAG}) ===")
path_h = os.path.join(RUN, f"U{TAG}.CATPart")
doc.execute("catia_new_part", {"file_path": path_h, "overwrite": True})
sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 60, "y2": 40})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10})
sk.execute("catia_create_sketch", {"plane": "xy", "name": "H1", "offset": 10})
sk.execute("catia_sketch_point", {"x": 10, "y": 10})
sk.execute("catia_sketch_circle", {"cx": 10, "cy": 10, "radius": 4.25})
sk.execute("catia_sketch_point", {"x": 30, "y": 30})
sk.execute("catia_close_sketch", {})
hole_code = ""
try:
    answer_h = pd.execute("catia_hole", {"diameter": 8.5, "depth": 12})
    hole_error = ""
except Exception as exc:  # noqa: BLE001
    hole_code = str(getattr(exc, "code", ""))
    # The whole message: the route is named after the diagnosis, past 200 chars,
    # and truncating here is what made this check fail on a correct reply.
    answer_h, hole_error = "", f"{hole_code}: {str(exc)}"
say("  " + hole_error[:200])
check("H two points are refused instead of silently drilling one",
      hole_code == "HOLE_ONE_PER_SKETCH", hole_error[:80])
check("H and the refusal names the pattern route",
      "catia_rect_pattern" in hole_error or "catia_user_pattern" in hole_error,
      hole_error[:100])

sk.execute("catia_sketch_delete_element",
           {"name": "H1", "kind": "point", "index": 2}) if False else None
doc.execute("catia_close_document", {"document": os.path.basename(path_h),
                                     "save": False})

say("")
say(f"=== H2: a pattern reply names its seed (W{TAG}) ===")
path_w = os.path.join(RUN, f"W{TAG}.CATPart")
doc.execute("catia_new_part", {"file_path": path_w, "overwrite": True})
sk.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
sk.execute("catia_sketch_rectangle", {"x1": 0, "y1": 0, "x2": 60, "y2": 40})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10})
sk.execute("catia_create_sketch", {"plane": "xy", "name": "H1", "offset": 10})
sk.execute("catia_sketch_point", {"x": 10, "y": 10})
sk.execute("catia_sketch_circle", {"cx": 10, "cy": 10, "radius": 4.25})
sk.execute("catia_close_sketch", {})
pd.execute("catia_hole", {"diameter": 8.5, "depth": 12})
pattern = pd.execute("catia_rect_pattern", {
    "feature_name": "孔.1", "dir1_count": 4, "dir2_count": 2,
    "dir1_spacing": 10, "dir2_spacing": 20, "dir1_axis": "x", "dir2_axis": "y"})
say("  " + str(pattern)[:220])
check("H2 the pattern reply names the seed", "孔.1" in str(pattern), str(pattern)[:80])
check("H2 and the instance count", "8 instance(s)" in str(pattern),
      str(pattern)[:120])

# ------------------------------------------------------------------ I: the aliases
say("")
say("=== I: open accepts 'path', close accepts 'name' (A10) ===")
try:
    doc.execute("catia_open_document", {"path": path_w})
    opened = True
    error_i = ""
except Exception as exc:  # noqa: BLE001
    opened, error_i = False, str(exc)[:100]
check("I open_document(path=...) works", opened, error_i)
try:
    doc.execute("catia_close_document", {"name": os.path.basename(path_w),
                                         "save": False})
    closed = True
    error_i2 = ""
except Exception as exc:  # noqa: BLE001
    closed, error_i2 = False, str(exc)[:100]
check("I close_document(name=...) works", closed, error_i2)

# ------------------------------------------------------------------------- bill
say("")
passed = sum(1 for _label, ok, _detail in CHECKS if ok)
for label, ok, _detail in CHECKS:
    if not ok:
        say(f"  FAILED: {label}")
say(f"{passed}/{len(CHECKS)} checks passed")
sys.exit(0 if passed == len(CHECKS) else 1)
