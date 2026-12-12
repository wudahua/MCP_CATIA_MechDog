"""B30 probe 2026-12-12: what unit does CATIA's Product Position store?

The 2026-12-11 report's P0-3 says the same absolute pose written two ways landed
1000x apart: `transform_13` + translation_unit='m' put a part at 0.147 (correct),
while `rotation_rows` + translation=[-47.809, -39.58, 147.313] (mm) put it at
-47.809 in the SAME property. One of those two paths is converting and the other
is not; which one is right depends on what `Position.SetComponents` expects.

So this asks CATIA directly, without any tool in the way:

    SetComponents([1,0,0, 0,1,0, 0,0,1, 20, 0, 0])

and then reads back both the raw components and the world position of the
component's geometry (from the assembly box, which is measured independently).
If the raw read-back is 20 and the geometry moved 20 mm, the property is in mm.
If the geometry moved 20 000 mm, it is in metres.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

import time
RUN = os.path.join(os.environ.get("TEMP", "."), "probe12022_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
asm = AssemblyTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


part_path = os.path.join(RUN, "U20.CATPart")
doc.execute("catia_new_part", {"name": "U20", "file_path": part_path})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile",
           {"segments": [line((0, 0), (20, 0)), line((20, 0), (20, 20)),
                         line((20, 20), (0, 20)), line((0, 20), (0, 0))]})
pd.execute("catia_pad", {"height": 20.0})
doc.execute("catia_save_document", {"save": True})

product_path = os.path.join(RUN, "U20ASM.CATProduct")
doc.execute("catia_new_product", {"name": "U20ASM", "file_path": product_path})
asm.execute("catia_add_component", {"file_path": part_path})
print("assembled:", product_path)

product = conn.get_active_product()
component = product.Products.Item(1)
def read_components(comp):
    """The tool's own reader, so the probe and the tool cannot disagree."""
    return [round(float(v), 9) for v in asm._position_components(comp.Position)]


print("=" * 78)
print("1  the property as it arrives from the assembly")
print("=" * 78)
print("  before:", read_components(component))

print("=" * 78)
print("2  write 20 into the twelfth number and see where the geometry goes")
print("=" * 78)
values = [1, 0, 0, 0, 1, 0, 0, 0, 1, 20.0, 0.0, 0.0]
component.Position.SetComponents(values)
conn.refresh_display()
print("  read back:", read_components(component))
payload = json.loads(me.execute("catia_get_bounding_box",
                               {"document": product_path, "method": "mesh"}))
print("  assembly box:", payload.get("min"), payload.get("max"),
      payload.get("dimensions"))
print("  -> if box min x is 20 the property is mm; if 20000 it is metres")
