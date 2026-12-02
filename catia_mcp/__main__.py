"""Allow running as: python -m catia_mcp

Goes through `catia_mcp.cli` rather than straight to the server: the CLI writes
one environment line to stderr and to the log BEFORE the heavy imports, which is
what makes "the server never started" distinguishable from "the server started
and said nothing" (2026-12-02 report, §1).
"""

from catia_mcp.cli import main

main()
