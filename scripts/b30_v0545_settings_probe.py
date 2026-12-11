"""B30 probe 2026-12-11: is the STL export precision readable (and so boundable)?

Every route that would prove an extreme on the wheel part needs ONE number the
server does not have: how far the exported mesh may sit inside the true surface.
CATIA derives that from a global setting, so if the setting can be read, the mesh
box becomes a proved bracket [mesh, mesh + sag] instead of a vague "lower bound".

Read-only: nothing is written, no setting is changed.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from catia_mcp.connection import CATIAConnection

conn = CATIAConnection()
conn.ensure_connected()
app = conn.app
print("--- SettingControllers")
try:
    controllers = app.SettingControllers
    print("count:", controllers.Count)
    for index in range(1, min(controllers.Count, 80) + 1):
        try:
            item = controllers.Item(index)
            print(f"  {index:>2} {item.Name}")
        except Exception as error:                   # noqa: BLE001
            print(f"  {index:>2} ? {type(error).__name__}: {str(error)[:80]}")
except Exception as error:                           # noqa: BLE001
    print("  ERROR", type(error).__name__, str(error)[:200])
