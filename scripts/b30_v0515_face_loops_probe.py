"""Is a face's loop count reachable? 2026-12-04 report P2-2 - measured first.

A 60x40x10 plate with two D10 holes: the top face has 3 loops (1 outer + 2 inner).
The question is whether any Automation member on Face/Edge exposes them. This asks
the OBJECT'S OWN name table (GetIDsOfNames), because getattr/dir() both lie on
CATIA objects that carry no type info (measured 2026-12-03).
"""
import json, os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools
from catia_mcp.topo_search import topology_cells

RUN = tempfile.mkdtemp(prefix="probe0515_")
conn = CATIAConnection(); doc = DocumentTools(conn); sk = SketcherTools(conn)
pd = PartDesignTools(conn); me = MeasurementTools(conn)

def names(obj):
    try:
        info = obj._oleobj_.GetTypeInfo()
        ti = info.GetTypeAttr()
        out = []
        for i in range(ti.cFuncs):
            fd = info.GetFuncDesc(i)
            out.extend(info.GetNames(fd.memid)[:1])
        return out
    except Exception as exc:
        return ["<no typeinfo: %s>" % type(exc).__name__]

path = os.path.join(RUN, "FL.CATPart")
doc.execute("catia_new_part", {"name": "FL", "file_path": path})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    {"type": "line", "p1": [0, 0], "p2": [60, 0]},
    {"type": "line", "p1": [60, 0], "p2": [60, 40]},
    {"type": "line", "p1": [60, 40], "p2": [0, 40]},
    {"type": "line", "p1": [0, 40], "p2": [0, 0]}]})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pad", {"height": 10})
sk.execute("catia_create_sketch", {"plane": "xy", "offset": 10.0})
for cx in (15.0, 45.0):
    sk.execute("catia_sketch_circle", {"cx": cx, "cy": 20.0, "radius": 5.0})
sk.execute("catia_close_sketch", {})
pd.execute("catia_pocket", {"depth": 10.0})

part = conn.get_active_part()
body = conn.get_active_part_body()
faces = topology_cells(conn, body, "Face")
edges = topology_cells(conn, body, "Edge")
nf, ne = len(faces), len(edges)
print("faces:", nf, "edges:", ne)
face = faces[0]
print("Face names:", json.dumps(names(face)[:40], ensure_ascii=False))
for attr in ("Edges", "Loops", "Wires", "Boundary"):
    try:
        value = getattr(face, attr)
        print(f"Face.{attr} ->", getattr(value, "Count", value))
    except Exception as exc:
        print(f"Face.{attr} -> FAILED", type(exc).__name__)
edge = edges[0]
print("Edge names:", json.dumps(names(edge)[:30], ensure_ascii=False))
for attr in ("Faces", "Face", "Loops"):
    try:
        value = getattr(edge, attr)
        print(f"Edge.{attr} ->", getattr(value, "Count", value))
    except Exception as exc:
        print(f"Edge.{attr} -> FAILED", type(exc).__name__)
for entry in json.loads(doc.execute("catia_list_documents", {})).get("documents", []):
    if "probe0515_" in str(entry.get("path") or "").lower():
        try:
            doc.execute("catia_close_document",
                        {"document": entry.get("name"), "save": False})
        except Exception as exc:
            print("close failed", exc)
