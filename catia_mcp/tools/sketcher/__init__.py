"""Sketcher tools subpackage for CATIA V5.

2D sketch creation and editing: lines, circles, rectangles, arcs, splines, constraints.
All dimensions are in millimeters. CATIA COM API uses millimeters natively.
"""

from __future__ import annotations

import json
import math
from typing import Any, Sequence

from catia_mcp import interpolate, nurbs
from catia_mcp import offset as offset_geometry
from catia_mcp.connection import CATIAConnection
from catia_mcp.fonts import has_glyph, text_to_outlines, text_to_strokes
from catia_mcp.fonts import supported as font_charset
from catia_mcp.geometry2d import crossings, describe, segments_of
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    PreconditionRejected,
    envelope_message,
    operation_result,
    success_result,
)
from catia_mcp.sketch_frames import plane_angle_frame, point_world
from catia_mcp.topo_search import topology_reference
from catia_mcp.tools.sketcher.helpers import (
    DEFAULT_SAMPLING_TOLERANCE_MM,
    MAX_SAMPLES_PER_SPAN,
    _limited_by,
    _pair,
    _on_circle,
    _point_gap,
    CENTRE_MIRROR_TOL_MM,
    _centre_mirrors,
    _centre_mirror_hint,
    _seam_report,
    HALF_CIRCLE_TOL,
    DIRECTION_WINS_TOL,
    _sweep_choice,
    ARC_CENTRE_DRIFT_LIMIT,
    ARC_RADIUS_SPLIT_REL,
    ARC_RADIUS_SPLIT_ABS,
    CHORD_TOL,
    _circle_at_radius,
    _project_to_circle,
    _fmt_coord,
    _fmt_point,
    _fmt_gap,
    _fmt_gap_signed,
    _mm,
    _stroke_box,
    _stroke_data,
    _vector_text,
    PLANE_MAP,
)
from catia_mcp.tools.sketcher.constraints import SketcherConstraintsMixin
from catia_mcp.tools.sketcher.curves import SketcherCurvesMixin
from catia_mcp.tools.sketcher.lifecycle import SketcherLifecycleMixin
from catia_mcp.tools.sketcher.planes import SketcherPlanesMixin
from catia_mcp.tools.sketcher.profiles import SketcherProfilesMixin
from catia_mcp.tools.sketcher.schemas import get_tool_definitions as _get_sketcher_tool_definitions
from catia_mcp.tools.sketcher.strokes import SketcherStrokesMixin


class SketcherTools(
    SketcherPlanesMixin,
    SketcherLifecycleMixin,
    SketcherProfilesMixin,
    SketcherCurvesMixin,
    SketcherConstraintsMixin,
    SketcherStrokesMixin,
):
    """Tools for 2D sketching in CATIA V5."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        self._active_sketch: Any | None = None
        self._active_factory: Any | None = None
        # Endpoints of the profile as drawn, in sketch coordinates. Kept
        # because the COM API will not give them back: see _draw_arc.
        self._profile_ends: list[tuple[float, float]] = []
        # What this session drew into each sketch, by sketch name. The only
        # read-back that survives closing a sketch, because it comes from the
        # arguments rather than from CATIA (see the note in _get_geometry).
        self._drawn: dict[str, list[dict[str, Any]]] = {}

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return _get_sketcher_tool_definitions()

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str | dict[str, Any]:
        match tool_name:
            case "catia_create_sketch":
                return self._create_sketch(
                    arguments.get("plane", "xy"), arguments.get("offset"),
                    arguments.get("name")
                )
            case "catia_close_sketch":
                return self._close_sketch(bool(arguments.get("structured", True)),
                                          arguments.get("purpose"),
                                          arguments.get("sketch_name"))
            case "catia_sketch_line":
                return self._draw_line(
                    arguments["x1"], arguments["y1"],
                    arguments["x2"], arguments["y2"],
                    arguments.get("construction", False),
                )
            case "catia_sketch_rectangle":
                return self._draw_rectangle(
                    arguments["x1"], arguments["y1"],
                    arguments["x2"], arguments["y2"],
                )
            case "catia_sketch_centered_rectangle":
                return self._draw_centered_rectangle(
                    arguments.get("cx", 0), arguments.get("cy", 0),
                    arguments["width"], arguments["height"],
                )
            case "catia_sketch_circle":
                return self._draw_circle(
                    arguments.get("cx", 0), arguments.get("cy", 0),
                    arguments["radius"],
                    bool(arguments.get("driven", True)),
                )
            case "catia_sketch_ellipse":
                return self._draw_ellipse(
                    arguments.get("cx", 0), arguments.get("cy", 0),
                    arguments["major"], arguments["minor"],
                    arguments.get("angle", 0),
                    bool(arguments.get("construction", False)),
                    bool(arguments.get("driven", True)))
            case "catia_sketch_arc":
                return self._draw_arc(
                    arguments["cx"], arguments["cy"], arguments["radius"],
                    arguments.get("start_angle"), arguments.get("end_angle"),
                    p1=arguments.get("p1"), p2=arguments.get("p2"),
                    direction=arguments.get("direction") or "ccw",
                    major=bool(arguments.get("major", False)),
                    constrain_radius=bool(arguments.get("constrain_radius", False)),
                )
            case "catia_sketch_spline":
                return self._draw_spline(
                    arguments.get("points"), arguments.get("closed", False),
                    max_segment_mm=arguments.get("max_segment_mm"),
                    control_points=arguments.get("control_points"),
                    degree=arguments.get("degree"),
                    knots=arguments.get("knots"),
                    weights=arguments.get("weights"),
                    samples=arguments.get("samples"),
                    tolerance=arguments.get("tolerance"),
                    structured=bool(arguments.get("structured", False)),
                )
            case "catia_sketch_point":
                return self._draw_point(arguments["x"], arguments["y"],
                                        bool(arguments.get("construction", False)))
            case "catia_sketch_constraint":
                return self._add_constraint(arguments)
            case "catia_set_constraint_value":
                return self._set_constraint_value(arguments.get("sketch_name"),
                                                  arguments["constraint"],
                                                  arguments["value"])
            case "catia_sketch_get_geometry":
                return self._get_geometry(arguments.get("sketch_name"),
                                          bool(arguments.get("hide_construction", True)))
            case "catia_sketch_edit":
                return self._edit_sketch(arguments.get("sketch_name"))
            case "catia_sketch_delete_element":
                return self._delete_element(arguments["index"],
                                            arguments.get("sketch_name"),
                                            bool(arguments.get("recompute", True)))
            case "catia_sketch_copy":
                return self._copy_sketch(arguments)
            case "catia_sketch_strokes":
                return self._draw_strokes(arguments["strokes"],
                                          bool(arguments.get("construction", False)))
            case "catia_sketch_profile":
                return self._draw_profile(
                    arguments["segments"],
                    float(arguments.get("tolerance", 0.05)),
                    bool(arguments.get("strict_arc", False)),
                    int(arguments.get("pending_curves", 0) or 0),
                    bool(arguments.get("allow_reversed_arcs", False)),
                    arguments.get("offset"))
            case "catia_text_strokes":
                return self._draw_text(arguments)
            case "catia_sketch_gear":
                return self._draw_gear(arguments)
            case _:
                raise ArgumentRejected(f"Unknown sketcher tool: {tool_name}")

    PRE_CHECKS = {"catia_sketch_ellipse": "_precheck_ellipse"}

__all__ = [
    "SketcherTools",
    "DEFAULT_SAMPLING_TOLERANCE_MM",
    "MAX_SAMPLES_PER_SPAN",
    "_limited_by",
    "_pair",
    "_on_circle",
    "_point_gap",
    "CENTRE_MIRROR_TOL_MM",
    "_centre_mirrors",
    "_centre_mirror_hint",
    "_seam_report",
    "HALF_CIRCLE_TOL",
    "DIRECTION_WINS_TOL",
    "_sweep_choice",
    "ARC_CENTRE_DRIFT_LIMIT",
    "ARC_RADIUS_SPLIT_REL",
    "ARC_RADIUS_SPLIT_ABS",
    "CHORD_TOL",
    "_circle_at_radius",
    "_project_to_circle",
    "_fmt_coord",
    "_fmt_point",
    "_fmt_gap",
    "_fmt_gap_signed",
    "_mm",
    "_stroke_box",
    "_stroke_data",
    "_vector_text",
    "PLANE_MAP",
]
