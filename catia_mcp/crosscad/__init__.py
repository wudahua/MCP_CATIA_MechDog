# -*- coding: utf-8 -*-
"""Clean-room MIT CrossCAD-IR adapter, offline compiler, and guards for CATIA V5."""

from __future__ import annotations

from catia_mcp.crosscad.compiler import CompiledPlan, compile_ir_to_plan
from catia_mcp.crosscad.profile_gate import CATIA_EXTENSION_NAMESPACE, check_catia_profile

__all__ = [
    "CATIA_EXTENSION_NAMESPACE",
    "CompiledPlan",
    "check_catia_profile",
    "compile_ir_to_plan",
]
