"""B30 acceptance, 0.3.166: the 2026-12-02 (0.3.165) report.

The report's core finding is a reply, not a number: `catia_fillet` took 8.57x the
material its edge supports and answered `Fillet created`. This checks the state
after the fix, on the reporter's own geometry where it needs it:

  A. the propagation map matches `PartTypeLib.tlb` (offline);
  B. the analytic removal is the report's own column, and the threshold sits
     between its 1.34x (legitimate) and its 8.57x (runaway) (offline);
  C. `resolve_only` maps a coordinate to a fingerprint and builds NOTHING;
  D. the over-cut is ROLLED BACK: `FILLET_OVERCUT`, ratio ~8.57, chain ~85.7 mm,
     and the body volume is exactly what it was before the call;
  E. `allow_overcut=true` builds it anyway and reports 165.5690 mm3;
  F. the same coordinate afterwards is 3.0 mm from every edge, and the reply says
     the radius is why (the report's §3 mystery);
  G. a legitimate fillet still passes (a 100 mm rim edge at R5: 1.00x);
  H. a vertex box that cannot hold the solid falls back to the mesh (P06);
  I. `faces_by_type` gives the 12 R3 faces the volume already implied;
  J/K/L offline: the start line, `--doctor`, and the messages that name the
     argument.

Cells D-F need the reporter's `P01_fork.CATPart` - the file they delivered on
this machine. Without it those three cells print SKIP; everything else stays.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from catia_mcp.connection import CATIAConnection  # noqa: E402
from catia_mcp.results import CodedError  # noqa: E402
from catia_mcp.tools.document import DocumentTools  # noqa: E402
from catia_mcp.tools.measurement import MeasurementTools  # noqa: E402
from catia_mcp.tools.part_design import PartDesignTools  # noqa: E402
from catia_mcp.tools.planner import PlannerTools  # noqa: E402
from catia_mcp.tools.sketcher import SketcherTools  # noqa: E402

REPORTED_P01 = (r"F:\WokrBuddy Catia Space\catia文建-十字接头万向节\CATIA实建"
                r"\P01_fork.CATPart")
REPORTED_P06 = (r"F:\WokrBuddy Catia Space\catia文建-十字接头万向节\CATIA实建"
                r"\P06_bigshaft.CATPart")

CHECKS: list[tuple[str, bool, str]] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((label, bool(ok), str(detail)[:240]))
    print(("  PASS " if ok else "  FAIL ") + label
          + ("" if ok else f"   <- {str(detail)[:240]}"), flush=True)


def say(text: str = "") -> None:
    print(text, flush=True)


def payload(text):
    try:
        return json.loads(text)
    except Exception:                     # noqa: BLE001 - some tools answer prose
        return None


#: One directory per run: a second run of this script must not have to explain
#: itself to `catia_new_part`, which (correctly) refuses to overwrite a file that
#: is not the open document's own.
RUN_DIR = tempfile.mkdtemp(prefix="acc0504_")


class Cell:
    """One fresh document, removed again on the way out."""

    def __init__(self, conn, name: str, source: str | None = None) -> None:
        self.conn = conn
        self.name = name
        self.path = os.path.join(RUN_DIR, f"{name}.CATPart")
        self.doc = DocumentTools(conn)
        self.me = MeasurementTools(conn)
        self.design = PartDesignTools(conn)
        self.sketch = SketcherTools(conn)
        self.own = source is None
        if source:
            shutil.copyfile(source, self.path)

    def open(self) -> str:
        if self.own:
            self.doc.execute("catia_new_part", {"name": self.name,
                                                "file_path": self.path,
                                                "overwrite": True})
        else:
            self.doc.execute("catia_open_document", {"file_path": self.path})
        self.doc.execute("catia_activate_document",
                         {"name": f"{self.name}.CATPart"})
        return self.path

    def volume(self) -> float:
        return json.loads(
            self.me.execute("catia_get_inertia", {}))["volume_mm3"]

    def close(self) -> None:
        try:
            self.doc.execute("catia_close_document",
                             {"name": f"{self.name}.CATPart", "save": False})
        except Exception:                 # noqa: BLE001 - best effort
            pass


def main() -> int:
    conn = CATIAConnection()
    conn.ensure_connected()
    tools = PartDesignTools(conn)
    planner = PlannerTools(conn)

    # ── A: the enum ────────────────────────────────────────────────────
    say("A. the propagation enum, against PartTypeLib.tlb")
    ok = (tools._propagation({"propagation": "minimal"}) == 0
          and tools._propagation({"propagation": "none"}) == 0
          and tools._propagation({"propagation": "tangency"}) == 1
          and tools._propagation({"propagation": "tangency"}, "chamfer") == 0)
    check("A catMinimalFillet=0 / catTangencyFillet=1, chamfer the other way",
          ok)

    # ── B: the arithmetic ──────────────────────────────────────────────
    say("B. the analytic removal and the threshold")
    budget = tools._round_removal_mm3(3.0, 10.0)
    check("B R3 on a 10 mm edge is 19.3142 mm3",
          abs(budget - 19.3142) < 1e-3, f"{budget!r}")
    check("B 165.5690 is an over-cut, 1.34x is not",
          tools._is_overcut(165.5690, budget)
          and not tools._is_overcut(1.34 * budget, budget))

    # ── C-F: the reporter's own part ───────────────────────────────────
    have_p01 = os.path.exists(REPORTED_P01)
    if have_p01:
        say("C. resolve_only on P01_fork, the coordinate the report used")
        cell = Cell(conn, "Acc0504C", REPORTED_P01)
        cell.open()
        anchor = [-19, 17, -34]
        data = payload(cell.design.execute(
            "catia_fillet", {"radius": 3, "edge_anchors": [anchor],
                             "resolve_only": True}))
        rows = (data or {}).get("resolved") or []
        row = rows[0] if rows else {}
        say(f"  {row}")
        check("C resolve_only names the edge and its fingerprint, builds nothing",
              row.get("status") == "matched"
              and abs((row.get("length_mm") or 0) - 10.0) < 0.01
              and "L10.0000" in str(row.get("fingerprint")),
              str(row))
        listing = payload(cell.design.execute("catia_list_features", {}))
        count = len(listing.get("features") or [])
        check("C no feature was created",
              count == 23,
              f"{count} features in the tree (this part has 23)")
        cell.close()

        say("D. the over-cut is rolled back")
        cell = Cell(conn, "Acc0504D", REPORTED_P01)
        cell.open()
        before = cell.volume()
        code, detail, record = None, "", {}
        try:
            cell.design.execute("catia_fillet",
                                {"radius": 3, "edge_anchors": [anchor]})
        except CodedError as error:
            code = error.code
            detail = str(error)
            record = (error.data or {}).get("overcut", [{}])[0]
        say("  " + detail[:400].replace("\n", " | "))
        check("D the call fails with FILLET_OVERCUT", code == "FILLET_OVERCUT", code)
        check("D ratio ~8.57 and chain ~85.7 mm",
              abs((record.get("ratio") or 0) - 8.572) < 0.02
              and abs((record.get("chain_mm") or 0) - 85.7) < 0.5, str(record))
        after = cell.volume()
        check("D the body is unchanged",
              abs(after - before) < 1e-6, f"{before} -> {after}")
        cell.close()

        say("E. allow_overcut builds it and says how much")
        cell = Cell(conn, "Acc0504E", REPORTED_P01)
        cell.open()
        before = cell.volume()
        answer = cell.design.execute("catia_fillet",
                                     {"radius": 3, "edge_anchors": [anchor],
                                      "allow_overcut": True})
        after = cell.volume()
        say(f"  V {before} -> {after}  ({before - after:+.4f})")
        check("E built, and the removal is 165.5690 mm3",
              abs((before - after) - 165.5690) < 0.01, str(answer)[:200])
        cell.close()

        say("F. the same coordinate afterwards, and why it moved")
        cell = Cell(conn, "Acc0504F", REPORTED_P01)
        cell.open()
        cell.design.execute("catia_fillet", {"radius": 3, "edge_anchors": [anchor],
                                             "allow_overcut": True})
        code, detail = None, ""
        try:
            cell.design.execute("catia_fillet", {"radius": 3,
                                                 "edge_anchors": [anchor],
                                                 "resolve_only": True})
        except CodedError as error:
            code, detail = error.code, str(error)
        say("  " + detail[:300].replace("\n", " | "))
        check("F the gap is 3.0000 mm and the reply names the R3 fillet",
              code == "ANCHORS_NOT_MATCHED" and "3.0000 mm" in detail
              and "at R3" in detail, detail[:160])
        cell.close()
    else:
        say("C-F. SKIP: the reporter's P01_fork.CATPart is not at "
            f"{REPORTED_P01}")

    # ── G: a legitimate fillet still passes ────────────────────────────
    say("G. a 100x100x10 plate at R5 on one rim edge is 1.00x")
    cell = Cell(conn, "Acc0504G")
    cell.open()
    cell.sketch.execute("catia_create_sketch", {"plane": "xy", "name": "S1"})
    cell.sketch.execute("catia_sketch_rectangle",
                        {"x1": 0, "y1": 0, "x2": 100, "y2": 100, "name": "S1"})
    cell.sketch.execute("catia_close_sketch", {})
    cell.design.execute("catia_pad", {"height": 10})
    before = cell.volume()
    answer = cell.design.execute("catia_fillet", {"radius": 5,
                                                  "edge_name": "Edge.1"})
    after = cell.volume()
    say(f"  {before} -> {after}  removed {before - after:.4f}")
    check("G accepted, ratio 1.00x in the reply",
          "1.00x" in answer and abs((before - after) - 536.5046) < 0.01,
          str(answer)[:200])
    cell.close()

    # ── H: the box that cannot hold the solid ──────────────────────────
    say("H. P06_bigshaft, method='vertices'")
    if os.path.exists(REPORTED_P06):
        cell = Cell(conn, "Acc0504H", REPORTED_P06)
        cell.open()
        data = payload(cell.me.execute("catia_get_bounding_box",
                                       {"method": "vertices"})) or {}
        dims = data.get("dimensions") or {}
        say(f"  {dims}  bounds_code={data.get('bounds_code')}")
        check("H falls back to the mesh and says why",
              data.get("bounds_code") == "mesh_vertex_box_short"
              and abs((dims.get("length_x") or 0) - 130.0) < 0.5
              and abs((dims.get("length_z") or 0) - 25.0) < 1.0, str(dims))
        cell.close()
    else:
        say(f"H. SKIP: {REPORTED_P06} is not there")

    # ── I: the face census ─────────────────────────────────────────────
    say("I. faces_by_type on P01_fork")
    if have_p01:
        cell = Cell(conn, "Acc0504I", REPORTED_P01)
        cell.open()
        data = planner._count_topology(f"Acc0504I.CATPart")
        census = data.get("faces_by_type") or {}
        say(f"  {json.dumps(census, ensure_ascii=False)[:240]}")
        check("I 12 faces at r=3 and 11 planar, and it adds up to 36",
              (census.get("cylindrical") or {}).get("r=3") == 12
              and census.get("planar") == 11
              and census.get("total") == 36, str(census)[:200])
        cell.close()

    # ── J/K/L: the offline promises ────────────────────────────────────
    say("J. the start line and --doctor")
    import catia_mcp.cli as cli

    from catia_mcp.results import ArgumentRejected
    from catia_mcp.server import CATIAMCPServer
    from jsonschema import ValidationError

    line = " | ".join(cli.environment_lines("0.3.166")[:3])
    check("J the environment line names the interpreter",
          "executable" in line and sys.executable in line, line)
    check("J --doctor exits 0 on this installation", cli.doctor("0.3.166") == 0)
    try:
        tools._propagation({"propagation": "nope"})
    except ArgumentRejected as error:
        check("K an invented propagation refuses and says why",
              "this edge only" in str(error))
    error = ValidationError("'iso' is not one of ['front', 'isometric']")
    message = CATIAMCPServer._invalid_argument_message(error)
    check("L an enum failure leads with the argument name",
          message.startswith("'iso'") or "view: " in message, message)

    say(f"  (scratch documents in {RUN_DIR})")
    passed = sum(1 for _label, ok, _detail in CHECKS if ok)
    say()
    say(f"{passed}/{len(CHECKS)} checks passed")
    for label, ok, detail in CHECKS:
        if not ok:
            say(f"  FAILED: {label}  <- {detail}")
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
