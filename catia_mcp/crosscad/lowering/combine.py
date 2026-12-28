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
    raw_op = str(node.get("combine_type") or node.get("operation") or "add").lower()
    op = _OP_MAP.get(raw_op, "add")
    node_to_body = ctx.get("node_to_body") or {}

    main_ref = node.get("main_body") or node.get("target_body")
    target_body = node_to_body.get(str(main_ref), str(main_ref)) if main_ref else "PartBody"

    tool_refs = node.get("tool_bodies")
    if isinstance(tool_refs, list) and tool_refs:
        steps: list[dict[str, Any]] = []
        for idx, tref in enumerate(tool_refs):
            tool_body = node_to_body.get(str(tref), str(tref))
            sid = nid if len(tool_refs) == 1 else f"{nid}_{idx}"
            steps.append({
                "id": sid,
                "node_id": nid,
                "tool": "catia_boolean",
                "args": {
                    "operation": op,
                    "target_body": target_body,
                    "tool_body": tool_body,
                },
                "expect": {},
            })
        return steps

    args: dict[str, Any] = {"operation": op}
    if main_ref:
        args["target_body"] = target_body
    if node.get("tool_body"):
        tb = str(node["tool_body"])
        args["tool_body"] = node_to_body.get(tb, tb)
    return [{"id": nid, "node_id": nid, "tool": "catia_boolean", "args": args, "expect": {}}]
