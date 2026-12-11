"""B30 probe 2026-12-11: the members the Measurable interface really has.

Late-bound COM refuses `dir()`, so read the type library instead: a GetBoundingBox
/ GetExtremities member would settle Q7 outright, and knowing it is absent is
what justifies any other route.
"""
import os
import sys

import pythoncom

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection
from catia_mcp.tools.document import DocumentTools

PART = r"F:/WokrBuddy Catia Space/catia文建-越野车车轮轮胎/CATIA_out/shina.CATPart"
conn = CATIAConnection()
doc = DocumentTools(conn)
doc.execute("catia_open_document", {"path": PART})
part = conn.get_active_part()
spa = part.Parent.GetWorkbench("SPAWorkbench")
body_ref = part.CreateReferenceFromObject(conn.get_active_part_body())
m = spa.GetMeasurable(body_ref)


def members(obj, label):
    print(f"--- {label}")
    try:
        ti = obj._oleobj_.GetTypeInfo()
        ta = ti.GetTypeAttr()
        for index in range(ta.cFuncs):
            desc = ti.GetFuncDesc(index)
            try:
                names = ti.GetNames(desc.memid)
            except Exception:                        # noqa: BLE001
                continue
            if names:
                params = ", ".join(str(n) for n in names[1:] if n)
                print(f"    {names[0]}({params})")
    except Exception as error:                       # noqa: BLE001
        print("    type info failed:", type(error).__name__, str(error)[:200])


members(m, "Measurable")
members(spa, "SPAWorkbench")
