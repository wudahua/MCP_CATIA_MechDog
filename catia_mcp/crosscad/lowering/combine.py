# -*- coding: utf-8 -*-
"""Multi-body boolean combine node lowering."""

from __future__ import annotations

from typing import Any

_OP_MAP = {
    "add": "add",
    "union": "add",
    "subtract": "remove",
    "cut": "remove",
    "remove": "remove",
    "intersect": "intersect",
    "common": "intersect",
}


def lower_combine(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    raw_op = str(node.get("operation", "add")).lower()
    args: dict[str, Any] = {"operation": _OP_MAP.get(raw_op, "add")}
    if node.get("target_body"):
        args["target_body"] = str(node["target_body"])
    if node.get("tool_body"):
        args["tool_body"] = str(node["tool_body"])
    return [{"id": nid, "node_id": nid, "tool": "catia_boolean", "args": args, "expect": {}}]
