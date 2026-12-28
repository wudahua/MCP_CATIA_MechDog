"""Part Design tools for CATIA V5.

3D feature creation: Pad, Pocket, Fillet, Chamfer, Shaft, Groove, Hole,
RectPattern, CircPattern, Mirror, Rib, Slot, Shell, Thickness, Draft.
"""

from __future__ import annotations

from catia_mcp.tools._schemas.part_design import get_tool_definitions as _get_part_design_tool_definitions

import fnmatch
import json
import math
import re
import time
from typing import Any

from catia_mcp.connection import CATIAConnection
from catia_mcp.update_errors import describe, failing_elements
from catia_mcp.results import (CodedError, FeatureRejected, PreconditionRejected,
                               operation_result, success_result)
from catia_mcp import sketch_frames
from catia_mcp.sketch_frames import BASES, frame_of, point_world
from catia_mcp.results import ArgumentOutOfRange, ArgumentRejected
from catia_mcp.geometry2d import JUNCTION_TOL, free_ends_with_gaps, segments_of
from catia_mcp.topo_search import (
    edge_fingerprint,
    face_keys,
    nls_features,
    nls_of,
    search_topology,
    topology_cells,
    topology_reference,
    topology_references,
)



from catia_mcp.tools.part_design.helpers import (
    _EDGE_ANCHOR_PROPERTIES,
    _SKETCH_BASES,
    _ProbePoints,
    _describe_axes,
    _in_plane_distance,
    _material_names,
    _removed_centroid,
    _sketch_frame,
    _sketch_point_world,
)
from catia_mcp.tools.part_design.sketch_features import PartDesignSketchFeaturesMixin
from catia_mcp.tools.part_design.revolve_and_stiffener import PartDesignRevolveStiffenerMixin
from catia_mcp.tools.part_design.dressup_anchors import PartDesignDressupAnchorsMixin
from catia_mcp.tools.part_design.dressup import PartDesignDressupMixin
from catia_mcp.tools.part_design.chamfer_and_var_fillet import PartDesignChamferVarFilletMixin
from catia_mcp.tools.part_design.holes_and_patterns import PartDesignHolesPatternsMixin
from catia_mcp.tools.part_design.tree_and_delete import PartDesignTreeDeleteMixin
from catia_mcp.tools.part_design.bodies_and_booleans import PartDesignBodiesBooleansMixin
from catia_mcp.tools.part_design.topology import PartDesignTopologyMixin


class PartDesignTools(
    PartDesignSketchFeaturesMixin,
    PartDesignRevolveStiffenerMixin,
    PartDesignDressupAnchorsMixin,
    PartDesignDressupMixin,
    PartDesignChamferVarFilletMixin,
    PartDesignHolesPatternsMixin,
    PartDesignTreeDeleteMixin,
    PartDesignBodiesBooleansMixin,
    PartDesignTopologyMixin,
):
    """Tools for 3D Part Design features in CATIA V5."""

    #: Tools of this class that carry a semantic check catia_run_plan can pre-run
    #: (see planner's _semantic_problems). Only the loft is here: its minimum is a
    #: COUNT, which no argument schema can express, and a one-section loft used to
    #: be refused after the plan had already built the section.
    PRE_CHECKS = {"catia_solid_loft": "_precheck_loft"}

    def _precheck_loft(self, args: dict[str, Any]) -> None:
        """Refuse a loft the tool would refuse, without touching CATIA."""
        sections = args.get("sections")
        if not isinstance(sections, (list, tuple)):
            return
        if len(sections) < 2:
            raise ArgumentRejected(
                "A loft needs at least two sections - one section is a face, not "
                "a solid. Nothing was created.",
                code="NOT_ENOUGH_SECTIONS", stage="validate")

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        #: absolute axis system (origin, H, V) of each sketch this call deleted,
        #: by name. Read BEFORE the delete because nothing about a deleted sketch
        #: can be read afterwards, and the frame cleanup needs it to know which
        #: surviving sketches could have been standing on the datum (0.3.149:
        #: the whole axis system, not just the plane - two frames on one plane
        #: are two datums).
        self._deleted_sketch_datums: dict[str, Any] = {}

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return _get_part_design_tool_definitions()


    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_pad":
                return self._pad(arguments)
            case "catia_pocket":
                return self._pocket(arguments)
            case "catia_edit_pad":
                return self._edit_pad(arguments)
            case "catia_shaft":
                return self._shaft(arguments)
            case "catia_groove":
                return self._groove(arguments)
            case "catia_fillet":
                try:
                    return self._fillet(arguments)
                except CodedError as refusal:
                    accepted = self._partial_ok_result(refusal, arguments, "fillet")
                    if accepted is not None:
                        return accepted
                    raise
            case "catia_var_fillet":
                return self._var_fillet(arguments)
            case "catia_chamfer":
                try:
                    return self._chamfer(arguments)
                except CodedError as refusal:
                    accepted = self._partial_ok_result(refusal, arguments, "chamfer")
                    if accepted is not None:
                        return accepted
                    raise
            case "catia_hole":
                return self._hole(arguments)
            case "catia_rect_pattern":
                return self._rect_pattern(arguments)
            case "catia_user_pattern":
                return self._user_pattern(arguments)
            case "catia_circ_pattern":
                return self._circ_pattern_many(arguments)
            case "catia_mirror":
                return self._mirror(arguments)
            case "catia_shell":
                return self._shell(arguments)
            case "catia_stiffener":
                return self._stiffener(arguments)
            case "catia_draft":
                return self._draft(arguments)
            case "catia_thickness":
                return self._thickness(arguments)
            case "catia_delete_feature":
                reply = self._delete_feature(arguments)
                # A delete that was given a document SWITCHED the active one, and
                # that is a change outside the model, so it is said in the reply -
                # unless the reply is a JSON payload, where appending prose would
                # break the shape the caller parses.
                switched = getattr(self, "_document_switched", "")
                self._document_switched = ""
                if switched and isinstance(reply, str) and not reply.lstrip().startswith("{"):
                    reply += (f" The active document is now '{switched}': this call "
                              "switched it, because 'document' named it and every "
                              "delete step resolves names in the active part.")
                return reply
            case "catia_list_features":
                return self._list_features(arguments.get("document"))
            case "catia_new_body":
                return self._new_body(arguments.get("name"))
            case "catia_solid_loft":
                return self._solid_loft(arguments)
            case "catia_delete_body":
                return self._delete_body(arguments["name"],
                                         bool(arguments.get("force", False)))
            case "catia_move_body":
                return self._move_body(arguments)
            case "catia_reorder_feature":
                return self._reorder_feature(arguments)
            case "catia_list_bodies":
                return self._list_bodies()
            case "catia_set_active_body":
                return self._set_active_body(arguments.get("name", "PartBody"))
            case "catia_set_visibility":
                if arguments.get("kind"):
                    return self._set_visibility_kind(
                        str(arguments["kind"]), bool(arguments.get("show", False)))
                return self._set_visibility(
                    arguments["name"], bool(arguments.get("show", False)))
            case "catia_boolean":
                return self._boolean(arguments)
            case "catia_split_solid":
                return self._split_solid(arguments)
            case "catia_list_faces":
                return self._list_faces(arguments.get("body_name"),
                                        bool(arguments.get("geometry", True)),
                                        arguments.get("group_by"),
                                        arguments.get("document"))
            case "catia_face_loops":
                return self._face_loops(
                    str(arguments.get("axis", "z")),
                    str(arguments.get("side", "max")),
                    arguments.get("at_mm"),
                    float(arguments.get("tolerance_mm", 0.01)),
                    int(arguments.get("samples", 0) or 0),
                    arguments.get("body_name"))
            case "catia_list_edges":
                return self._list_edges(
                    arguments.get("min_length"), arguments.get("max_length"),
                    arguments.get("faces"), int(arguments.get("offset", 0) or 0),
                    int(arguments.get("limit", 0) or 0),
                    bool(arguments.get("include_nls", True)),
                    bool(arguments.get("coords", False)),
                    # Passed RAW: a non-numeric value has to become an
                    # ArgumentRejected that names 'samples', and int() here would
                    # raise a bare ValueError before the tool could say so.
                    arguments.get("samples", 0))
            case "catia_resolve_face":
                return self._resolve_face(arguments)
            case "catia_resolve_edge":
                return self._resolve_edge(arguments)
            case _:
                raise ArgumentRejected(f"Unknown part design tool: {tool_name}")

    def _get_last_sketch(self, sketch_name: str | None = None) -> Any:
        """Get a sketch by name, or the most recently created one.

        ``body.Sketches`` is ordered by **tree position, not creation order**.
        On a real part that means ``Item(Count)`` returns some earlier profile:
        a cylinder cap with three sketches came back as 草图.1 / 草图.3 / 草图.2,
        so a pocket aimed at the bolt-hole sketch cut the boss instead, and the
        volume landed exactly on the boss volume. Creation order is therefore
        remembered on the connection and preferred here.
        """
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()
        sketches = body.Sketches

        if sketch_name:
            try:
                return sketches.Item(sketch_name)
            except Exception:
                replacement = self._sketch_alias(sketch_name)
                if replacement is not None:
                    try:
                        return sketches.Item(replacement)
                    except Exception:  # noqa: BLE001 - fall through to the error
                        pass
                names = self._sketch_names_with_aliases(body)
                hint = ""
                if replacement:
                    hint = (f" '{sketch_name}' was re-created as '{replacement}', "
                            "which is no longer in the tree either - read "
                            "catia_list_features.sketches.")
                raise CodedError(
                    f"No sketch named '{sketch_name}' in the active body. "
                    f"Available: {names or 'none'}.{hint}",
                    code="SKETCH_NOT_FOUND",
                    # The lookup is a walk over Body.Sketches; nothing was built,
                    # so the envelope must not say "model changes were not
                    # verified" (reported 2026-10-28, §5.2).
                    modified=False,
                    next_actions=[
                        "Pick a name from 'Available' (each one lists the older "
                        "names that still resolve to it) or call "
                        "catia_list_features to see the body's sketches; this "
                        "call created nothing, so nothing has to be undone"
                    ], stage="validate",
                )

        remembered = getattr(self.conn, "last_sketch", None)
        if remembered is not None:
            try:
                _ = remembered.Name  # still alive?
                return remembered
            except Exception:
                self.conn.last_sketch = None

        if sketches.Count == 0:
            raise PreconditionRejected("No sketches found in the active body. Create a sketch first.")
        return sketches.Item(sketches.Count)

    def _get_last_shape(self, feature_name: str | None = None) -> Any:
        """Get a shape/feature by name, or the body's final solid.

        The body itself (not ``body.Shapes.Item(last)``) is returned for the
        no-name case: a selection search on the body enumerates the final
        solid's topology, while ``Shapes.Item(last)`` resolves to only the
        last feature's own region (a pocket's cut cylinders, a fillet's
        torus, ...), not the accumulated solid.
        """
        body = self.conn.get_active_part_body()
        shapes = body.Shapes

        if feature_name:
            try:
                return shapes.Item(feature_name)
            except Exception:
                names = ", ".join(str(shapes.Item(i).Name) for i in range(1, shapes.Count + 1))
                raise ArgumentRejected(
                    f"No feature named '{feature_name}' in the active body. "
                    f"Available: {names or 'none'}."
                )

        if shapes.Count == 0:
            raise PreconditionRejected("No features found in the active body.")
        return body

    def _clear_selection(self) -> None:
        try:
            self.conn.hso.Clear()
        except Exception:
            pass

