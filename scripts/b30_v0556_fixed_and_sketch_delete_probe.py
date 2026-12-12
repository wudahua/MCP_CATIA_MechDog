"""Two of the 2026-12-11 report's leftovers, measured instead of argued.

P2-1: `catia_list_components.fixed` is null because `Product.IsFixed` and
`Product.Move.IsFixed` raise (measured 2026-11-23). But a fixed instance is
represented IN THE ASSEMBLY as a constraint, and `Product.Connections` was never
tried. If `CATIAConstraints` answers, `fixed` can be read rather than inferred
from insertion order - which is what made the reporter rebuild a whole assembly.

P2-2: `catia_delete_feature` uses `Selection.Add(sketch); Selection.Delete()`.
The report's unconsumed sketch refused both, with the sketch not in edit mode.
Four other routes are tried here, each with its own COM error, so the answer is
which one works rather than which one sounds plausible.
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
                   "probe1212a_" + str(int(time.time()))[-6:])
os.makedirs(RUN, exist_ok=True)

conn = CATIAConnection()
doc = DocumentTools(conn)
sk = SketcherTools(conn)
pd = PartDesignTools(conn)
asm = AssemblyTools(conn)


def line(p1, p2):
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def say(title):
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


# ---------------------------------------------------------------- P2-1 fixed
say("P2-1  can a fixed instance be READ?")

part = os.path.join(RUN, "F20.CATPart")
doc.execute("catia_new_part", {"name": "F20", "file_path": part})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((0, 0), (20, 0)), line((20, 0), (20, 20)),
    line((20, 20), (0, 20)), line((0, 20), (0, 0))]})
pd.execute("catia_pad", {"height": 20.0})
doc.execute("catia_save_document", {"save": True})

prod_path = os.path.join(RUN, "F20ASM.CATProduct")
doc.execute("catia_new_product", {"name": "F20ASM", "file_path": prod_path})
for _ in range(3):
    asm.execute("catia_add_component", {"file_path": part})

product = conn.active_document.Product
print("root:", product.Name, "| children:", product.Products.Count)
try:
    print("catia_list_components fixed:", [entry["fixed"] for entry in
          json.loads(asm.execute("catia_list_components", {}))["components"]])
except Exception as error:                       # noqa: BLE001 - the answer
    print("list_components failed:", str(error)[:160])

print()
print("-- Product.Connections: what collections does it hold?")
try:
    connections = product.Connections
    for attribute in ("Count", "Name"):
        try:
            print("   Connections." + attribute, "->", getattr(connections, attribute))
        except Exception as error:               # noqa: BLE001
            print("   Connections." + attribute, "raises:", str(error)[:90])
    try:
        names = [connections.Item(i).Name for i in range(1, connections.Count + 1)]
        print("   collection names:", names)
    except Exception as error:                   # noqa: BLE001
        print("   collections by index raise:", str(error)[:120])
except Exception as error:                       # noqa: BLE001
    print("   Product.Connections itself raises:", str(error)[:120])

print()
print("-- Product.GetTechnologicalObject / Connections('CATIAConstraints')")
for call in ("Connections", "GetTechnologicalObject"):
    for key in ("CATIAConstraints", "CATIAParameters", "Constraints"):
        try:
            if call == "Connections":
                got = product.Connections.Item(key)
            else:
                got = product.GetTechnologicalObject(key)
            print(f"   {call}('{key}') ->", repr(got)[:90])
        except Exception as error:               # noqa: BLE001
            print(f"   {call}('{key}') raises:", str(error)[:80])

print()
print("-- enumerating constraints, if any collection answered")
for key in ("CATIAConstraints",):
    try:
        collection = product.Connections.Item(key)
        count = int(collection.Count)
        print(f"   {key}: {count} constraint(s)")
        for index in range(1, count + 1):
            constraint = collection.Item(index)
            row = {"index": index}
            for attribute in ("Name", "Type", "Status", "Value", "Dimension",
                              "Broken", "Activity"):
                try:
                    row[attribute] = getattr(constraint, attribute)
                except Exception as error:       # noqa: BLE001 - per field
                    row[attribute] = "raises: " + str(error)[:40]
            try:
                row["components"] = [str(c.Name) for c in constraint.Components]
            except Exception as error:           # noqa: BLE001
                row["components"] = "raises: " + str(error)[:40]
            print("    ", json.dumps(row, ensure_ascii=False, default=str)[:400])
    except Exception as error:                   # noqa: BLE001
        print(f"   {key} unusable:", str(error)[:120])

print()
print("-- the report's fallback evidence: tree position")
for index in range(1, product.Products.Count + 1):
    child = product.Products.Item(index)
    print(f"   Products[{index}] name={child.Name!r} "
          f"is first child={index == 1}")

print()
print("-- Product.Move members")
try:
    move = product.Products.Item(1).Move
    for attribute in ("IsFixed", "Movable", "Pose"):
        try:
            print("   Move." + attribute, "->", repr(getattr(move, attribute))[:60])
        except Exception as error:               # noqa: BLE001
            print("   Move." + attribute, "raises:", str(error)[:70])
except Exception as error:                       # noqa: BLE001
    print("   .Move raises:", str(error)[:100])


# ------------------------------------------------- P2-2 unconsumed sketch
say("P2-2  deleting a sketch nothing consumes")

spart = os.path.join(RUN, "S_DEL.CATPart")
doc.execute("catia_new_part", {"name": "S_DEL", "file_path": spart})
sk.execute("catia_create_sketch", {"plane": "xy"})
sk.execute("catia_sketch_profile", {"segments": [
    line((0, 0), (10, 0)), line((10, 0), (10, 10)),
    line((10, 10), (0, 10)), line((0, 10), (0, 0))]})
sk.execute("catia_close_sketch", {})
print("sketches in the tree:", json.loads(
    pd.execute("catia_list_features", {})).get("sketches")
    if False else "(listing skipped)")

active_part = conn.get_active_part()
body = conn.get_active_part_body()
sketch_names = [body.Sketches.Item(i).Name
                for i in range(1, int(body.Sketches.Count) + 1)]
print("body.Sketches:", sketch_names)
name = sketch_names[-1]
sketch = body.Sketches.Item(name)

print()
print("route 1: the shipped one - sel.Add(sketch); sel.Delete()")
sel = conn.hso
try:
    sel.Clear()
    sel.Add(sketch)
    sel.Delete()
    print("   WORKED")
except Exception as error:                       # noqa: BLE001
    print("   raises:", type(error).__name__, str(error)[:200])
print("   still in tree:", [body.Sketches.Item(i).Name
                            for i in range(1, int(body.Sketches.Count) + 1)])

print()
print("route 2: sel.Add(part.CreateReferenceFromObject(sketch))")
if name in [body.Sketches.Item(i).Name
            for i in range(1, int(body.Sketches.Count) + 1)]:
    sketch = body.Sketches.Item(name)
    try:
        sel.Clear()
        sel.Add(active_part.CreateReferenceFromObject(sketch))
        sel.Delete()
        print("   WORKED")
    except Exception as error:                   # noqa: BLE001
        print("   raises:", type(error).__name__, str(error)[:200])
    print("   still in tree:", [body.Sketches.Item(i).Name
                                for i in range(1, int(body.Sketches.Count) + 1)])

print()
print("route 3: sel.Add(sketch) without Clear() first, after Delete() left it")
if name in [body.Sketches.Item(i).Name
            for i in range(1, int(body.Sketches.Count) + 1)]:
    sketch = body.Sketches.Item(name)
    try:
        body.InWorkObject = sketch
        print("   set body.InWorkObject = sketch ok")
    except Exception as error:                   # noqa: BLE001
        print("   InWorkObject raises:", str(error)[:100])
    try:
        sel.Clear()
        sel.Add(sketch)
        sel.Delete()
        print("   WORKED after InWorkObject=sketch")
    except Exception as error:                   # noqa: BLE001
        print("   raises:", type(error).__name__, str(error)[:200])

print()
print("route 4: body.Sketches.Remove(name)")
if name in [body.Sketches.Item(i).Name
            for i in range(1, int(body.Sketches.Count) + 1)]:
    try:
        body.Sketches.Remove(name)
        print("   WORKED")
    except Exception as error:                   # noqa: BLE001
        print("   raises:", type(error).__name__, str(error)[:200])

print()
print("route 5: the tool itself, on whatever is left")
remaining = [body.Sketches.Item(i).Name
             for i in range(1, int(body.Sketches.Count) + 1)]
print("   remaining:", remaining)
if remaining:
    try:
        print("   ->", json.loads(pd.execute("catia_delete_feature",
                                            {"name": remaining[-1]})))
    except Exception as error:                   # noqa: BLE001
        print("   refuses:", getattr(error, "code", None), str(error)[:260])

print()
print("=" * 78)
print("done; run dir", RUN)
