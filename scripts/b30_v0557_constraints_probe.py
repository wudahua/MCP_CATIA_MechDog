"""P2-1, second attempt: `Product.Connections` is a METHOD, not a property.

`Connections.Count` raised "'function' object has no attribute 'Count'", which
means the COM wrapper handed back the method itself. The documented CATIA form is
`Product.Connections("CATIAConstraints")` - a call WITH the collection name - so
that is what is tried here, along with what the constraints hold.
"""

import json
import os
import sys
import time

sys.path.insert(0, ".")

from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.document import DocumentTools
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

RUN = os.path.join(os.environ.get("TEMP", "."),
                   "probe1212b_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
asm = AssemblyTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


part = os.path.join(RUN, "G20.CATPart")
doc.execute("catia_new_part", {"name": "G20", "file_path": part})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((0, 0), (20, 0)), line((20, 0), (20, 20)),
    line((20, 20), (0, 20)), line((0, 20), (0, 0))]})
pd.execute("catia_pad", {"height": 20.0})
doc.execute("catia_save_document", {"save": True})

prod_path = os.path.join(RUN, "G20ASM.CATProduct")
doc.execute("catia_new_product", {"name": "G20ASM", "file_path": prod_path})
for _ in range(3):
    asm.execute("catia_add_component", {"file_path": part})

product = conn.active_document.Product
print("root:", product.Name, "| children:", product.Products.Count)

print()
print("-- product.Connections('CATIAConstraints')          <- the documented form")
constraints = None
try:
    constraints = product.Connections("CATIAConstraints")
    print("   answered:", repr(constraints)[:80])
except Exception as error:                       # noqa: BLE001
    print("   raises:", type(error).__name__, str(error)[:200])

if constraints is not None:
    try:
        count = int(constraints.Count)
    except Exception as error:                   # noqa: BLE001
        print("   .Count raises:", str(error)[:120])
        count = 0
    print(f"   {count} constraint(s):")
    for index in range(1, count + 1):
        try:
            constraint = constraints.Item(index)
        except Exception as error:               # noqa: BLE001
            print("    Item raises:", str(error)[:120])
            continue
        row = {"index": index}
        for attribute in ("Name", "Type", "Status", "Value", "Dimension",
                          "Broken", "Activity", "ConstraintName"):
            try:
                row[attribute] = getattr(constraint, attribute)
            except Exception as error:           # noqa: BLE001 - per field
                row[attribute] = "raises:" + str(error)[:36]
        for collection in ("Components", "Component1", "Component2"):
            try:
                got = getattr(constraint, collection)
                row[collection] = (str(got.Name) if hasattr(got, "Name")
                                   else repr(got)[:40])
            except Exception as error:           # noqa: BLE001
                row[collection] = "raises:" + str(error)[:30]
        print("    ", json.dumps(row, ensure_ascii=False, default=str)[:460])

print()
print("-- other connection names, for the record")
for key in ("CATIAParameters", "CATIAPublications", "CATIAConstraints"):
    try:
        got = product.Connections(key)
        try:
            print(f"   {key}: Count={int(got.Count)}")
        except Exception:                          # noqa: BLE001
            print(f"   {key}: {repr(got)[:70]}")
    except Exception as error:                     # noqa: BLE001
        print(f"   {key} raises:", str(error)[:110])

print()
print("-- what list_components says now")
print("   ", [entry["fixed"] for entry in
              json.loads(asm.execute("catia_list_components", {}))["components"]])

print()
print("-- can the first child be MOVED? (what 'fixed' operationally means)")
first = product.Products.Item(1)
for attribute in ("Position", "Move"):
    try:
        print("   first child ." + attribute, "->", repr(getattr(first, attribute))[:60])
    except Exception as error:                     # noqa: BLE001
        print("   first child ." + attribute, "raises:", str(error)[:80])

print()
print("done; run dir", RUN)
