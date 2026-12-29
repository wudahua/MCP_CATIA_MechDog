"""Tool schemas for PartDesignTools (aggregator)."""
from __future__ import annotations
from typing import Any

from catia_mcp.tools._schemas.part_design_core import (
    _EDGE_ANCHOR_PROPERTIES,
    get_core_tool_definitions,
)
from catia_mcp.tools._schemas.part_design_dressup import (
    get_dressup_tool_definitions,
)

__all__ = ["_EDGE_ANCHOR_PROPERTIES", "get_tool_definitions"]


def get_tool_definitions() -> list[dict[str, Any]]:
    return [*get_core_tool_definitions(), *get_dressup_tool_definitions()]
