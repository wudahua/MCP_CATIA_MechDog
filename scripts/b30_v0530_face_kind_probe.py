"""B30 probe 2026-12-11 (second cell): read a face's analytic kind when
Face.Type answers plain "Face".

The first cell showed `cell.Surface` does not exist - but the cell is an HSO cell,
not the Face itself (the same distinction that cost 0.3.178 a whole tool: the
factory takes `cell.Value`). So this tries `cell.Value.Surface`, its own type
name, and the Measurable's analytic members, on:

  * a cone (shaft of a trapezoid),
  * a torus (fillet on the circular rim of a cylinder),
  * a cylinder and a plane, as controls.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = tempfile.mkdtemp(prefix="probe12111_")
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)


def close_all():
    raw = doc.execute("catia_list_documents", {})
    if isinstance(raw, str):
        raw = json.loads(raw)
    if isinstance(raw, dict):
        raw = raw.get("documents") or []
    for entry in raw:
        path = str(entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        if "probe12111_" in path.lower():
            try:
                doc.execute("catia_close_document",
                            {"document": entry.get("name"), "save": False})
            except Exception:
                pass


def dump(title):
    part = conn.get_active_part()
    spa = part.Parent.GetWorkbench("SPAWorkbench")
    body = part.MainBody
    cells, _ = pd._topology_cells("Face", body)
    print(f"\n-- {title}: {len(cells)} face(s)")
    for cell in cells:
        row = {}
        try:
            row["cell.Type"] = str(cell.Type)
        except Exception as exc:                       # noqa: BLE001
            row["cell.Type"] = f"<{exc}>"
        for label, getter in (("cell.Value.Type", lambda: cell.Value.Type),
                              ("value.Surface", lambda: cell.Value.Surface),
                              ("value.Surface.Type", lambda: cell.Value.Surface.Type),
                              ("value.Surface.Name", lambda: cell.Value.Surface.Name)):
            try:
                got = getter()
                row[label] = str(got)[:50]
            except Exception as exc:                   # noqa: BLE001
                row[label] = f"<{type(exc).__name__}: {str(exc)[:40]}>"
        try:
            measurable = spa.GetMeasurable(cell.Reference)
            row["Radius"] = round(float(measurable.Radius), 4)
        except Exception as exc:                       # noqa: BLE001
            row["Radius"] = f"<{type(exc).__name__}>"
        for member in ("Cylinder", "Cone", "Sphere", "Torus", "GetCylinder",
                       "GetCone", "GetSphere", "GetTorus", "GetAxis"):
            try:
                value = getattr(measurable, member)
                row[member] = "callable" if callable(value) else str(value)[:40]
            except Exception:                          # noqa: BLE001
                pass
        print("   ", json.dumps(row, ensure_ascii=False)[:400])


# 1. cone: shaft of a trapezoid
doc.execute("catia_new_part", {"name": "CN2",
                               "file_path": os.path.join(RUN, "CN2.CATPart")})
sk.execute("catia_create_sketch", {"plane": "zx"})
sk.execute("catia_sketch_profile", {"segments": [
    {"type": "line", "p1": [0.0, 0.0], "p2": [20.0, 0.0]},
    {"type": "line", "p1": [20.0, 0.0], "p2": [10.0, 30.0]},
    {"type": "line", "p1": [10.0, 30.0], "p2": [0.0, 30.0]},
    {"type": "line", "p1": [0.0, 30.0], "p2": [0.0, 0.0]},
]})
sk.execute("catia_close_sketch", {})
pd.execute("catia_shaft", {"axis": "vertical"})
dump("shaft of a trapezoid (expect 1 conical + 2 planar)")

# 2. torus: fillet the circular rim of a cylinder
doc.execute("catia_new_part", {"name": "TR2",
                               "file_path": os.path.join(RUN, "TR2.CATPart")})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 20.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10.0})
edges = json.loads(pd.execute("catia_list_edges", {"coords": True}))
print("edge keys:", sorted((edges.get("edges") or [{}])[0].keys()))
top = [e for e in (edges.get("edges") or [])
       if abs(float((e.get("point_on_edge") or [0, 0, 0])[2]) - 10.0) < 1e-6
       or abs(float((e.get("point_at_mid") or [0, 0, 0])[2]) - 10.0) < 1e-6]
print("edges at z=10:", len(top))
if top:
    anchor = top[0].get("fingerprint") or top[0].get("name")
    try:
        out = pd.execute("catia_fillet", {"radius": 3.0, "edge_anchors": [anchor]})
        print("fillet:", str(out)[:180])
    except Exception as exc:                           # noqa: BLE001
        print("fillet refused:", str(exc)[:240])
dump("cylinder with a filleted rim (expect 1 toroidal)")

close_all()
print("\nprobes at", RUN)
