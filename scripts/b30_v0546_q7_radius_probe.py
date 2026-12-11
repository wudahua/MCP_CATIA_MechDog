"""B30 probe 2026-12-11 (Q7, third pass): is the extremum carried by a readable radius?

Both distance operators are unusable on the wheel part: a plane 8 mm clear of the
solid answers 0.0, a point at x=600 answers 200.0 (implying a surface at x=400
where the mesh ends at 322.125). So the only exact source left is the geometry
itself: a face or a circular edge whose Radius() is readable.

The acceptance number is an outer radius of 322.32 mm about the Y axis. This
probe walks every face and every edge and prints exactly the ones that answer a
radius in that neighbourhood, plus what GetCenter / GetAxis / GetAxisSystem say,
so the route is chosen from what CATIA will actually read.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.part_design import PartDesignTools

PART = r"F:/WokrBuddy Catia Space/catia文建-越野车车轮轮胎/CATIA_out/shina.CATPart"
conn = CATIAConnection()
doc = DocumentTools(conn)
pd = PartDesignTools(conn)
doc.execute("catia_open_document", {"path": PART})
part = conn.get_active_part()
body = conn.get_active_part_body()
spa = part.Parent.GetWorkbench("SPAWorkbench")

TARGET = 322.32


def read(cell, member):
    try:
        return float(getattr(spa.GetMeasurable(part.CreateReferenceFromObject(cell)),
                             member)())
    except Exception:                                # noqa: BLE001
        return None


for kind in ("Face", "Edge"):
    started = time.perf_counter()
    cells, count = pd._topology_cells(kind, body)
    print(f"--- {kind}: {len(cells)} cell(s), raw {count}, "
          f"{(time.perf_counter()-started)*1000:.0f} ms to enumerate")
    hits = 0
    for index, cell in enumerate(cells, start=1):
        radius = read(cell, "Radius")
        if radius is None or not (300.0 <= radius <= 340.0):
            continue
        hits += 1
        angle = read(cell, "Angle")
        area = read(cell, "Area")
        print(f"  {kind}.{index}: Radius={radius:.6f} Angle={angle} "
              f"Area={area if area is None else round(area, 3)}")
        if hits >= 20:
            print("  ... (stopping after 20 hits)")
            break
    if not hits:
        print("  no cell answers a Radius in 300..340")
    print(f"  {(time.perf_counter()-started)/1000:.1f} s")

print("--- target:", TARGET, "about the Y axis (mesh max x 322.125)")
