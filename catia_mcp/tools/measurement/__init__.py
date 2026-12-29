"""Measurement and analysis tools for CATIA V5.

Distance, angle, inertia, bounding box, and part property queries.
"""

from __future__ import annotations

from catia_mcp.tools._schemas.measurement import get_tool_definitions as _get_measurement_tool_definitions

import json
import math
import os
import re
import struct
import tempfile
import time
import uuid
from typing import Any

from catia_mcp import envelope, peak, tensor, units
from catia_mcp.connection import CATIAConnection
from catia_mcp.regime import (
    BOOK_MASS,
    BOOK_TOPOLOGY,
    MASS_PROPERTIES,
    MESH_EXPORT,
    TOPOLOGY,
    SessionBooks,
)
from catia_mcp.update_errors import describe, failing_elements
from catia_mcp.arguments import (
    ELEMENT1_NAMES,
    ELEMENT2_NAMES,
    alias_properties as _alias_properties,
)
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    ComponentNotFound,
    PreconditionRejected,
    success_result,
)
from catia_mcp.topo_search import is_construction, nls_of, search_topology



from catia_mcp.tools.measurement.mesh_analysis import *  # noqa: F401,F403
from catia_mcp.tools.measurement.mesh_analysis import (
    _SOLID_NAME_HINTS, _SOLID_TYPE_HINTS, _curvature_stats, _fold_stats,
    _hide_body_datums, _hide_body_sketches, _hide_construct_geometry,
    _hide_other_bodies, _in_region, _interpolate_bins, _prominent_maxima,
    _read_show, _region_bounds, _restore_visibility, _seam_hint, _set_members,
    _set_tree, _shape_profile, _stl_extent, _stl_scan, _stl_triangles,
    _type_name, _write_show,
)
from catia_mcp.tools.measurement.helpers import *  # noqa: F401,F403
from catia_mcp.tools.measurement.helpers import (
    _BOOKS, _BATCH_POINTS, _BATCH_SWEEP, _COLD_RATIO_NOTE,
    _MESH_CACHE, _MESH_CACHE_CLOUD_LIMIT, _MESH_CACHE_LIMIT, _MESH_CACHE_NOTE,
    _MESH_CLOUD_LIMIT, MESH_VERTEX_BOX_SHORT, _MIN_DISTANCE_POINTS,
    _M_TO_MM, _M2_TO_MM2, _M3_TO_MM3, _MASS_NOTE, _NLS_NOTE, _PART_COST_NOTE,
    _cost_first, _cost_remainder, _doc_is_saved, _document_key, _file_identity,
    _from_mesh, _group_same_warnings, _mesh_cache_get, _mesh_cache_put,
    _nls_fields, _pick, _placement_scale_check, _pose_note, _principal_moments,
    _route_name, _sig, _uniform_thickness,
)
from catia_mcp.tools.measurement.inertia import MeasurementInertiaMixin
from catia_mcp.tools.measurement.bbox import MeasurementBBoxMixin
from catia_mcp.tools.measurement.extreme_and_audit import MeasurementExtremeAuditMixin
from catia_mcp.tools.measurement.l4_edit import MeasurementL4EditMixin
from catia_mcp.tools.measurement.l4_inspect import MeasurementL4InspectMixin
from catia_mcp.tools.measurement.parameters import MeasurementParametersMixin


class MeasurementTools(
    MeasurementInertiaMixin,
    MeasurementBBoxMixin,
    MeasurementExtremeAuditMixin,
    MeasurementParametersMixin,
    MeasurementL4InspectMixin,
    MeasurementL4EditMixin,
):
    """Tools for measurement and analysis in CATIA V5."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        # Set when a measurement had to open a component's part to reach it, so
        # the reply can say the session gained a document.
        self.opened_for_measurement: str | None = None
        # "hit" / "miss" for the last mesh export, so the reply can state whether
        # the box was read from the file this time or reused from an earlier call.
        self._mesh_last_cache: str | None = None
        # Which way the last _components_doc read the per-instance placements.
        # Kept on the instance rather than added to the signature: every test and
        # every caller stubs _components_doc(doc, only), and a third argument
        # would have been a breaking change for a diagnostic field. The server
        # runs tools on ONE worker thread, so the attribute cannot race with
        # itself inside one call.
        self._poses_route: str | None = None
        # Milliseconds a narrowed call spent matching the requested name against
        # every component, inside components_doc_ms. Published as a sub-bucket so
        # "components_doc_ms is that one read" stops being a false label
        # (reported 2026-10-28, §5.3).
        self._lookup_ms: float | None = None
        # Cold/warm bookkeeping lives in `_BOOKS` (module level, one book per
        # JOB), not on this object: what a part's first reading cost is a fact
        # about the session, and a second MeasurementTools sharing one CATIA must
        # answer it the same way. The four attributes that used to sit here grew
        # a second set when the inertia route needed them, and the two sets
        # disagreed about what "cold" meant - which is what `catia_mcp.regime`
        # exists to stop.

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return _get_measurement_tool_definitions()




    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_measure_distance":
                return self._measure_distance(
                    _pick(arguments, *ELEMENT1_NAMES),
                    _pick(arguments, *ELEMENT2_NAMES))
            case "catia_get_inertia":
                return self._get_inertia(arguments.get("density"),
                                         arguments.get("document")
                                         or arguments.get("document_name"),
                                         arguments.get("scope"),
                                         arguments.get("position_unit"))
            case "catia_get_bounding_box":
                reply = self._get_bounding_box(
                    arguments.get("method", "auto"),
                    arguments.get("component"),
                    arguments.get("document") or arguments.get("document_name"),
                    bool(arguments.get("include_curved", True)),
                    arguments.get("body"),
                    bool(arguments.get("allow_truncated", False)),
                    arguments.get("position_unit"))
                # warm_up runs the same measurement and throws the geometry away:
                # the point is to make CATIA pay its first-read cost now rather
                # than inside the call that needs the answer (reported 2026-10-27).
                if arguments.get("warm_up"):
                    return self._warm_up_report(reply)
                return self._envelope_json("catia_get_bounding_box", reply, modified=False)
            case "catia_get_extreme_point":
                return self._extreme_point(
                    str(arguments.get("axis") or "all"),
                    float(arguments.get("tolerance_mm", 0.001)),
                    arguments.get("document") or arguments.get("document_name"),
                    arguments.get("body"))
            case "catia_shape_audit":
                return self._shape_audit(
                    int(arguments.get("bins", 72)),
                    int(arguments["fold"]) if arguments.get("fold") else None,
                    arguments.get("document") or arguments.get("document_name"),
                    int(arguments.get("top", 6)))
            case "catia_get_parameters":
                return self._get_parameters(arguments.get("filter"),
                                            arguments.get("feature"))
            case "catia_set_parameter":
                return self._set_parameter(arguments["name"], arguments["value"])
            case "catia_inspect_editable_parameters":
                return self._inspect_editable_parameters(arguments)
            case "catia_l4_edit_parameter":
                return self._l4_edit_parameter(arguments)
            case "catia_update_part":
                return self._update_part()
            case "catia_check_surface":
                return self._check_surface(
                    float(arguments.get("crease_deg", 25.0)),
                    int(arguments.get("cap", 600000)),
                    arguments.get("document") or arguments.get("document_name"),
                    arguments.get("region"),
                    int(arguments.get("top_creases", 8)),
                    float(arguments["thickness"]) if arguments.get("thickness")
                    else None,
                    # include_construction is "measure what is on screen", so it
                    # must stay opt-in: the default answers for the SOLID, which
                    # is the question a finished part raises (0.3.99).
                    bool(arguments.get("include_construction", False)),
                    bool(arguments.get("brief", False)))
            case _:
                raise ArgumentRejected(f"Unknown measurement tool: {tool_name}")

    def _evaluate_floats(self, script: str, func: str, params: list) -> list[float]:
        """Run a VBScript function inside CATIA and return its array as floats.

        In/out CATSafeArrayVariant parameters (GetCOG, GetPoint, GetPlane,
        GetInertiaMatrix) do not marshal through late-bound IDispatch: the
        Python list is passed by value and silently left untouched. The
        R20-documented route (also used by pycatia, field-proven on V5R20)
        is SystemService.Evaluate running a VBScript function that declares
        the array locally and returns it.
        """
        raw = self.conn.app.SystemService.Evaluate(script, 0, func, params)
        return [float(v) for v in raw]

    def _read_measurable_array(self, measurable: Any, method: str, count: int) -> list[float]:
        """Call an array-filling Measurable method inside CATIA and return it."""
        return read_measurable_array(self.conn.app, measurable, method, count)


    def _spa_workbench(self) -> Any:
        """Get the SPAWorkbench measurement workbench.

        GetWorkbench is documented on Document, not Application, so try the
        active document first and keep the application call as a fallback
        for environments where it happens to resolve there.
        """
        doc = self.conn.active_document
        try:
            return doc.GetWorkbench("SPAWorkbench")
        except AttributeError:
            return self.conn.app.GetWorkbench("SPAWorkbench")

    def _resolve_reference(self, part: Any, name: str) -> Any:
        """Resolve an element name to a CATIA Reference.

        Tree-named objects (Pad.1, Sketch.2) resolve through a Name= search.
        Topology uses the indexed form Face.N / Edge.N over the body's final
        shape, matching the indices listed by catia_list_faces and
        catia_list_edges. Topology references come from the selection's
        Reference property: CreateReferenceFromObject rejects HSO-resolved
        topology cells (field-verified E_INVALIDARG on V5R20).
        """
        sel = self.conn.hso
        topo = re.match(r"^(Face|Edge)\.(\d+)$", name)
        try:
            if topo:
                kind, idx = topo.group(1), int(topo.group(2))
                body = self.conn.get_active_part_body()
                if body.Shapes.Count == 0:
                    raise PreconditionRejected(
                        f"Cannot resolve '{name}': the active body has no "
                        "solid shape to enumerate topology from."
                    )
                # Search the body itself: only it resolves to the final
                # solid's topology (Shapes.Item(last) is the last feature's
                # own region).
                sel.Clear()
                sel.Add(body)
                search_topology(sel, kind)
                count = sel.Count
                if idx < 1 or idx > count:
                    raise ArgumentOutOfRange(
                        f"'{name}' is out of range: the final shape exposes "
                        f"{count} {kind.lower()}(s). Use catia_list_faces / "
                        "catia_list_edges to enumerate valid indices."
                    )
                return sel.Item(idx).Reference

            sel.Clear()
            sel.Search(f"Name={name},all")
            if sel.Count == 0:
                raise ArgumentRejected(
                    f"Element '{name}' not found by tree name. Use feature "
                    "or sketch names (e.g. 'Pad.1'), or the indexed topology "
                    "form Face.N / Edge.N from catia_list_faces / "
                    "catia_list_edges."
                )
            obj = sel.Item(1).Value
            return part.CreateReferenceFromObject(obj)
        finally:
            try:
                sel.Clear()
            except Exception:
                pass

    @staticmethod
    def _envelope_json(
        tool: str,
        reply: str | dict[str, Any],
        *,
        message: str | None = None,
        modified: bool = False,
    ) -> dict[str, Any]:
        if isinstance(reply, dict) and "ok" in reply and "tool" in reply:
            return reply
        if isinstance(reply, dict):
            payload = reply
        else:
            parsed = json.loads(reply)
            payload = parsed if isinstance(parsed, dict) else {"value": parsed}
        warnings = payload.get("warnings")
        warn_list = (
            [str(w) for w in warnings if w]
            if isinstance(warnings, list) and warnings
            else None
        )
        msg = message or str(
            payload.get("headline")
            or payload.get("message")
            or payload.get("summary")
            or f"{tool} completed."
        )
        return success_result(tool, msg, data=payload, modified=modified, warnings=warn_list)

    def _measure_distance(self, elem1_name: str, elem2_name: str) -> dict[str, Any]:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        spa = self._spa_workbench()

        ref1 = self._resolve_reference(part, elem1_name)
        ref2 = self._resolve_reference(part, elem2_name)

        # Unit split in the SPA Measurable API (field-verified 2026-10-13 on
        # V5-6R2020 B30, zh): Volume/Area are MKS, GetCOG and
        # GetMinimumDistance come back in the document's length unit (mm).
        # GetMinimumDistance therefore needs NO conversion - multiplying by
        # 1000 here used to inflate every distance 1000x (a phi80 disc cannot
        # have two edges 2828 mm apart).
        measurable = spa.GetMeasurable(ref1)
        distance = measurable.GetMinimumDistance(ref2)

        if abs(distance) < 1e-9:
            # 0 is a legitimate answer for touching faces, and 0 is also what you
            # get when both names resolve to the same element - which happens as
            # soon as an Edge.N / Face.N index has been renumbered by a feature.
            # Reported 2026-10-23 as "parallel faces always read 0.0000": the two
            # parallel faces of a plain block measure 10.0000 mm here, so the
            # number was not the bug, the stale index was.
            msg = (
                f"'{elem1_name}' and '{elem2_name}' are 0.0000 mm apart: they touch "
                "or overlap, or both names resolved to the same element. If a gap "
                "was expected, the names are stale - Face.N / Edge.N are "
                "enumeration positions, renumbered by every feature that changes "
                "the topology. Re-list with catia_list_faces / catia_list_edges and "
                "retry. (Parallel non-adjacent faces do measure: 10.0000 mm on a "
                "10 mm block.)"
            )
            return success_result(
                "catia_measure_distance",
                msg,
                data={"element1": elem1_name, "element2": elem2_name, "distance_mm": 0.0},
                modified=False,
            )
        msg = f"Minimum distance between '{elem1_name}' and '{elem2_name}': {distance:.4f} mm"
        return success_result(
            "catia_measure_distance",
            msg,
            data={
                "element1": elem1_name,
                "element2": elem2_name,
                "distance_mm": float(distance),
            },
            modified=False,
        )

    def _resolve_open_document(self, name: str) -> Any:
        """An open document by name - the assembly cannot steal this one.

        Activating a component's part inside an open product does not reliably
        change what ``ActiveDocument`` returns on every build, so a measurement
        aimed at "the part I just activated" silently measured the assembly
        (reported 2026-10-24). Matching is case-insensitive on the full name and
        on the stem, like catia_activate_document - but NO LONGER "first hit
        wins". This docstring used to open with "A name is unambiguous", and this
        server is what falsified it: creating a part under a name that is already
        open leaves two documents with the same ``Name`` (see
        ``CATIAConnection.resolve_document``), so the first hit answered with the
        other model's mass properties and echoed the name back - no error, no
        hint, a plausible wrong number (reported 2026-10-28, P1).

        A part that exists only as a component of an open product is NOT in
        ``Documents`` at all (measured on B30 2026-10-24: opening a product that
        references two parts leaves Documents holding just the product), which is
        why ``document='<part>.CATPart'`` used to answer "No open document
        matches" in exactly the case the argument was added for. The component's
        own file is located by path and opened, so the call works without the
        caller knowing this rule.
        """
        doc, matches = self.conn.resolve_document(name)
        if doc is not None:
            return doc
        if matches:
            # Two documents answer to this name. Choosing one is the defect, so
            # name both and let the caller pass a path - the saved copy carries
            # its full path as its Name, which resolves unambiguously.
            rows = self.conn.describe_matches(matches)
            # One formatter, in the connection, so this sentence and the plan
            # route's cannot drift apart (reported 2026-10-29, §5.2).
            listing = self.conn.format_matches(rows)
            raise CodedError(
                f"'{name}' matches {len(rows)} open documents: {listing}. This call "
                "did NOT pick one: the two models differ, and the name you passed "
                "reads the same either way. Pass the full path of the one you mean "
                "(that is what catia_list_documents prints), or close/rename the "
                "other copy first.",
                code="DOCUMENT_NAME_AMBIGUOUS",
                modified=False,
                next_actions=[
                    "Pass the full path from catia_list_documents instead of the "
                    "bare name - a saved document's Name IS its path, so the path "
                    "matches exactly one document and nothing was measured or "
                    "changed by this call",
                    "If both copies are unsaved (neither shows a path), give them "
                    "different part numbers with catia_new_part or close one: no "
                    "argument can tell them apart",
                ],
                data={"candidates": rows}, stage="validate",
            )
        opened = self._open_component_part(name)
        if opened is not None:
            return opened
        docs = self.conn.documents
        names = ", ".join(str(docs.Item(i).Name) for i in range(1, docs.Count + 1))
        raise CodedError(
            f"No open document matches '{name}', and no component of an open "
            f"assembly references a part by that name either. Open: "
            f"{names or 'none'}. Pass the full name from catia_list_documents, or "
            "open the part first with catia_open_document.",
            # A lookup in the Documents collection. COM_ERROR made "I typed the
            # name wrong" indistinguishable from "CATIA failed" (reported
            # 2026-10-28, §5.3).
            code="DOCUMENT_NOT_FOUND",
            modified=False,
            next_actions=[
                "Pass a name from catia_list_documents, or open the file first - "
                "no document was opened or changed by this call"
            ], stage="validate",
        )

    def _open_component_part(self, name: str) -> Any:
        """Open a part that is only reachable through an open assembly.

        Returns the opened document, or None when nothing matches. Matching is on
        the component name (``P05_CylinderCap.1``), its part number, and the file
        name of the part it references, so every handle a caller may hold works.
        """
        key = name.strip().casefold()
        for i in range(1, self.conn.documents.Count + 1):
            try:
                document = self.conn.documents.Item(i)
                product = self.conn.product_of(document)
            except Exception:  # noqa: BLE001 - not a Product
                continue
            try:
                children = product.Products
            except Exception:  # noqa: BLE001
                continue
            for index in range(1, children.Count + 1):
                try:
                    child = children.Item(index)
                    candidates = {str(child.Name).casefold(),
                                  str(child.PartNumber).casefold()}
                    part_doc = child.ReferenceProduct.Parent
                    candidates.add(str(part_doc.Name).casefold())
                    candidates.add(str(part_doc.Name).split(".")[0].casefold())
                except Exception:  # noqa: BLE001 - a dead link, not a match
                    continue
                if key not in candidates:
                    continue
                try:
                    path = str(part_doc.FullName)
                except Exception:  # noqa: BLE001
                    path = ""
                if not path or not os.path.isabs(path):
                    raise PreconditionRejected(
                        f"'{name}' is a component of '{document.Name}' but its part "
                        "has never been saved, so it cannot be opened as its own "
                        "document; save the part first (catia_save_document)."
                    )
                opened = self.conn.documents.Open(os.path.normpath(path))
                self.opened_for_measurement = str(opened.Name)
                return opened
        return None

    def _active_document_is(self, part: Any) -> bool:
        """Is this part's document the ACTIVE one? Then its active body is ours.

        The session's active body (``conn.get_active_part_body``) belongs to the
        active document, so it may only be used for a part whose document is
        active. Comparing names is enough and avoids activating anything - the same
        rule the tensor route follows.
        """
        try:
            active = self.conn.active_document
            document = part.Parent
            return str(getattr(active, "Name", "")) == str(getattr(document, "Name", ""))
        except Exception:  # noqa: BLE001 - a document being closed answers nothing
            return False

    @staticmethod
    def _body_hidden(part: Any, body: Any) -> bool | None:
        """``True`` when the body is hidden, ``False`` shown, ``None`` unreadable.

        ``Body.Visible`` / ``.Show`` / ``.IsVisible`` / ``.Hidden`` all raise
        ``Item.X`` on this build (measured on B30 2026-11-23), and a Part has no
        visibility member of its own either. The one reading that works is the one
        ``catia_set_visibility`` writes: select the node and ask
        ``VisProperties.GetShow()``, which answers ``(0, 1)`` hidden and
        ``(0, 0)`` shown. It is asked through the PART'S OWN selection, so naming a
        document that is not the active one does not move the active document -
        the same rule the inertia tensor route follows.
        """
        try:
            selection = part.Parent.Selection
        except Exception:  # noqa: BLE001 - a part left behind by a closed doc
            return None
        try:
            selection.Clear()
            selection.Add(body)
            state = selection.VisProperties.GetShow()
            return bool(state[1])
        except Exception:  # noqa: BLE001 - an unreadable state is not "shown"
            return None
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001
                pass

