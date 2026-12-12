"""Is the unit of `Position` readable at all?

Measured 2026-12-12 on this machine: writing (-50, -40, 140) into a component's
Position and reading the 12 components back gives (-50, -40, 140), i.e.
millimetres. The 2026-12-12 report's own numbers say metres on ITS machine: its
P05 instance has a local COG of (0,0,0) and came back as (-0.0527, -0.0378,
0.0855), which is exactly its origin divided by 1000.

CATIA's length unit is a global option, so the unit is a property of the SESSION,
not of this build. If it can be read, every placement can be converted and the
1000x cannot happen. If it cannot, that has to be said instead of assumed - and
one cheap consistency check can catch it.
"""

import os
import sys
import time

sys.path.insert(0, ".")

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.assembly import AssemblyTools, position_components
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = os.path.join(os.environ.get("TEMP", "."),
                   "probe1212k_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
asm = AssemblyTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


part = os.path.join(RUN, "U.CATPart")
doc.execute("catia_new_part", {"name": "U", "file_path": part})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((0, 0), (20, 0)), line((20, 0), (20, 10)),
    line((20, 10), (0, 10)), line((0, 10), (0, 0))]})
pd.execute("catia_pad", {"height": 4.0})
doc.execute("catia_save_document", {"save": True})
part_obj = conn.get_active_part()          # read BEFORE the product takes over

prod = os.path.join(RUN, "UASM.CATProduct")
doc.execute("catia_new_product", {"name": "UASM", "file_path": prod})
asm.execute("catia_add_component", {"file_path": part})

app = conn.app
active = conn.active_document
product = active.Product

print("=" * 78)
print("1  attributes that might name the length unit")
print("=" * 78)
targets = {
    "document": active,
    "part": part_obj,
    "product": product,
    "application": app,
}
for label, target in targets.items():
    for attribute in ("Unit", "Units", "UnitName", "LengthUnit", "GetUnit",
                      "SystemService", "UnitSetting"):
        try:
            value = getattr(target, attribute)
            print(f"   {label}.{attribute} -> {repr(value)[:70]}")
        except Exception as error:               # noqa: BLE001 - the answer
            print(f"   {label}.{attribute} raises: {str(error)[:64]}")

print()
print("=" * 78)
print("2  parameters that look like a unit")
print("=" * 78)
try:
    params = part_obj.Parameters
    count = int(params.Count)
    print("   parameters:", count)
    shown = 0
    for index in range(1, count + 1):
        name = str(params.Item(index).Name)
        if any(word in name for word in ("单位", "Unit", "unit", "mm", "长度")):
            print("   *", name)
            shown += 1
        elif shown < 4 and index <= 12:
            print("   -", name)
    print("   unit-like parameters found:", shown)
except Exception as error:                       # noqa: BLE001
    print("   Parameters raises:", str(error)[:120])

print()
print("=" * 78)
print("3  SettingControllers: any that answers?")
print("=" * 78)
try:
    controllers = app.SettingControllers
    print("   Count ->", controllers.Count)
    for index in range(1, min(6, int(controllers.Count)) + 1):
        try:
            item = controllers.Item(index)
            print("   ", repr(item)[:80])
        except Exception as error:               # noqa: BLE001
            print("    Item raises:", str(error)[:70])
except Exception as error:                       # noqa: BLE001
    print("   SettingControllers raises:", str(error)[:120])

print()
print("=" * 78)
print("4  the cheapest consistency check: |Position| against the part's own size")
print("=" * 78)
# Place the instance far away and look at the ratio of the read translation to the
# part's local diagonal. A 1000x unit mix-up cannot be hidden by this ratio, and a
# legitimate far placement only makes it bigger - so the check has to be one-sided
# in the other direction: it flags a translation that is HUGE compared with every
# other instance, not one that is merely large.
asm.execute("catia_set_component_transform", {
    "component_name": "1",
    "rotation_rows": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
    "translation": [-50.0, -40.0, 140.0],
    "translation_unit": "mm",
    "rotation_convention": "matrix",
})
components = json.loads(asm.execute("catia_list_components", {}))["components"]
for entry in components:
    print("  ", json.dumps({k: entry.get(k) for k in
                            ("index", "name", "position", "translation",
                             "translation_mm")}, ensure_ascii=False)[:240])
print()
print("   Position components read directly:",
      [round(float(v), 6) for v in
       position_components(app, product.Products.Item(1).Position)][9:12])

print()
print("done; run dir", RUN)
