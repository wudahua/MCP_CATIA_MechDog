"""B30 probe 2026-12-12: are the assembly aggregates in WORLD coordinates?

The 2026-12-11 report's P0-1 and P0-2 say the aggregated centre of gravity and the
aggregated box both lost each instance's translation. Both routes now call a world
transform (`_to_world`, `_world_extent`), so this asks the question the report
asked - with two cubes whose answer can be computed by hand.

    cube A: 20 mm cube at the origin      -> COG (10, 10, 10),     box 0..20
    cube B: the same part moved +147.2638 in x
                                          -> COG (157.26, 10, 10),  box 147.26..167.26
    assembly                              -> COG (83.63, 10, 10),  box 0..167.26
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = os.path.join(os.environ.get("TEMP", "."), "probe12024_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
asm = AssemblyTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


part_path = os.path.join(RUN, "A20.CATPart")
doc.execute("catia_new_part", {"name": "A20", "file_path": part_path})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile",
           {"segments": [line((0, 0), (20, 0)), line((20, 0), (20, 20)),
                         line((20, 20), (0, 20)), line((0, 20), (0, 0))]})
pd.execute("catia_pad", {"height": 20.0})
doc.execute("catia_save_document", {"save": True})

product_path = os.path.join(RUN, "A20ASM.CATProduct")
doc.execute("catia_new_product", {"name": "A20ASM", "file_path": product_path})
asm.execute("catia_add_component", {"file_path": part_path})
asm.execute("catia_add_component", {"file_path": part_path})
print("assembled:", product_path)

print("=" * 78)
print("1  one instance moved, the other left at the origin")
print("=" * 78)
asm.execute("catia_set_component_transform",
            {"component_name": "2",
             "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
             "translation": [147.2638, 0.0, 0.0],
             "rotation_convention": "matrix"})
payload = json.loads(asm.execute("catia_list_components",
                                 {"document": product_path}))
print("  positions:", json.dumps(payload.get("components"))[:400])

print("=" * 78)
print("2  the aggregated centre of gravity")
print("=" * 78)
payload = json.loads(me.execute("catia_get_inertia", {"document": product_path}))
cog = payload.get("center_of_gravity_mm")
print("  center_of_gravity_mm:", cog)
print("  leaves:")
for leaf in (payload.get("components") or payload.get("parts") or [])[:4]:
    if isinstance(leaf, dict):
        print("   ", {k: leaf.get(k) for k in
                      ("component", "name", "center_of_gravity_mm", "volume_mm3")})
print("  expected: (83.6319, 10.0000, 10.0000);  local-only would be (10,10,10)")

print("=" * 78)
print("3  the aggregated world box")
print("=" * 78)
payload = json.loads(me.execute("catia_get_bounding_box",
                                {"document": product_path, "method": "mesh"}))
print("  min:", payload.get("min"), " max:", payload.get("max"))
print("  dimensions:", payload.get("dimensions"))
print("  expected: x 0..167.2638 (length 167.2638), y 0..20, z 0..20")
print("  local-only would be x 0..20")
