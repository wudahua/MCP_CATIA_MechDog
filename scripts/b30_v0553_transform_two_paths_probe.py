"""B30 probe 2026-12-12 (P0-3): do the two transform paths agree?

CATIA's `Product.Position` is in MILLIMETRES - measured: writing 20 into the
twelfth number moved a 20 mm cube's world box to x 20..40, not to 20 000.

So the report's finding has to be reproduced end to end rather than reasoned
about: the same absolute pose, written through `transform_13 + translation_unit`
and through `rotation_rows + translation`, on one component, with the world box
as the judge (the box is measured from the mesh, which does not consult the
Position property at all).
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

RUN = os.path.join(os.environ.get("TEMP", "."), "probe12023_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)
conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
me = MeasurementTools(conn)
asm = AssemblyTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def box_min_x(product_path):
    payload = json.loads(me.execute("catia_get_bounding_box",
                                    {"document": product_path, "method": "mesh"}))
    return payload.get("min", {}).get("x"), payload.get("dimensions", {})


def position_of(product_path):
    payload = json.loads(asm.execute("catia_list_components",
                                     {"document": product_path}))
    items = payload.get("components") or payload.get("items") or []
    return items[0] if items else payload


part_path = os.path.join(RUN, "T20.CATPart")
doc.execute("catia_new_part", {"name": "T20", "file_path": part_path})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile",
           {"segments": [line((0, 0), (20, 0)), line((20, 0), (20, 20)),
                         line((20, 20), (0, 20)), line((0, 20), (0, 0))]})
pd.execute("catia_pad", {"height": 20.0})
doc.execute("catia_save_document", {"save": True})

product_path = os.path.join(RUN, "T20ASM.CATProduct")
doc.execute("catia_new_product", {"name": "T20ASM", "file_path": product_path})
asm.execute("catia_add_component", {"file_path": part_path})
print("assembled:", product_path)

print("=" * 78)
print("1  transform_13 + translation_unit='m' (the report's path A)")
print("=" * 78)
reply = asm.execute("catia_set_component_transform",
                    {"component_name": "1",
                     "transform_13": [1, 0, 0, 0, 1, 0, 0, 0, 1,
                                      0.147263798, 0.0, 0.0, 1.0],
                     "translation_unit": "m"})
print("  reply:", str(reply)[:400])
print("  list_components:", json.dumps(position_of(product_path))[:400])
print("  world box min x:", box_min_x(product_path))

print("=" * 78)
print("2  rotation_rows + translation (mm) (the report's path B)")
print("=" * 78)
reply = asm.execute("catia_set_component_transform",
                    {"component_name": "1",
                     "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                     "translation": [147.263798, 0.0, 0.0],
                     "rotation_convention": "matrix"})
print("  reply:", str(reply)[:400])
print("  list_components:", json.dumps(position_of(product_path))[:400])
print("  world box min x:", box_min_x(product_path))

print("=" * 78)
print("3  verdict")
print("=" * 78)
print("  both paths must put the cube at x 147.263798..167.263798 mm")
