"""Part and assembly mass-property / inertia mixin."""

from __future__ import annotations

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
from catia_mcp.arguments import (
    ELEMENT1_NAMES,
    ELEMENT2_NAMES,
    alias_properties as _alias_properties,
)
from catia_mcp.connection import CATIAConnection
from catia_mcp.regime import (
    BOOK_MASS,
    BOOK_TOPOLOGY,
    MASS_PROPERTIES,
    MESH_EXPORT,
    TOPOLOGY,
    SessionBooks,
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
from catia_mcp.update_errors import describe, failing_elements

from catia_mcp.tools.measurement.mesh_analysis import *  # noqa: F401,F403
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
from catia_mcp.tools.measurement.mesh_analysis import (
    _SOLID_NAME_HINTS, _SOLID_TYPE_HINTS, _curvature_stats, _fold_stats,
    _hide_body_datums, _hide_body_sketches, _hide_construct_geometry,
    _hide_other_bodies, _in_region, _interpolate_bins, _prominent_maxima,
    _read_show, _region_bounds, _restore_visibility, _seam_hint, _set_members,
    _set_tree, _shape_profile, _stl_extent, _stl_scan, _stl_triangles,
    _type_name, _write_show,
)


class MeasurementInertiaMixin:

    _VBS_INERTIA = (
        "Public Function catia_mcp_inertia(oBody)\n"
        "    Dim oSPA, oInertia, i\n"
        "    Dim m(8)\n"
        "    Dim a(9)\n"
        "    Set oSPA = CATIA.ActiveDocument.GetWorkbench(\"SPAWorkbench\")\n"
        "    Set oInertia = oSPA.Inertias.Add(oBody)\n"
        "    oInertia.GetInertiaMatrix m\n"
        "    a(0) = oInertia.Mass\n"
        "    For i = 0 To 8\n"
        "        a(i + 1) = m(i)\n"
        "    Next\n"
        "    catia_mcp_inertia = a\n"
        "End Function\n"
    )

    # Same measurement, but the workbench comes from the DOCUMENT THAT HANDED THE
    # BODY IN instead of from CATIA.ActiveDocument. That difference is the whole
    # of report P2-22 (2026-11-22): the `document=` route used to answer
    # `tensor: null` with `not_on_this_route`, and the only documented way to get
    # a matrix was to borrow the activation - which a part loaded in context
    # cannot give up (see `_tensor_for`).
    #
    # Measured on B30 2026-11-22 on a 40x40x40 block: the tensor read through its
    # OWN document's workbench is identical to the one read while that document
    # was active (0.064 mass, 1.7e-05 diagonal), and ActiveDocument was left on
    # the other document both before and after the call. So no activation is
    # needed at all - which is better than the `borrow_focus` the report
    # suggested, because it moves nothing the caller can see.
    _VBS_INERTIA_DOC = (
        "Public Function catia_mcp_inertia_doc(oDoc, oBody)\n"
        "    Dim oSPA, oInertia, i\n"
        "    Dim m(8)\n"
        "    Dim a(9)\n"
        "    Set oSPA = oDoc.GetWorkbench(\"SPAWorkbench\")\n"
        "    Set oInertia = oSPA.Inertias.Add(oBody)\n"
        "    oInertia.GetInertiaMatrix m\n"
        "    a(0) = oInertia.Mass\n"
        "    For i = 0 To 8\n"
        "        a(i + 1) = m(i)\n"
        "    Next\n"
        "    catia_mcp_inertia_doc = a\n"
        "End Function\n"
    )

    def _part_inertia(self, part: Any, density: float | None,
                      label: str) -> str:
        """Volume / area / centroid of a specific Part, by name or object."""
        started = time.perf_counter()
        doc = part.Parent
        # WHICH BODY: the same one the no-argument route would measure. Until
        # 0.3.165 this route always took MainBody while the active route took the
        # session's active body, so naming the document and not naming it could
        # answer two different solids - and after catia_move_body the moved one is
        # the only one the caller cares about (2026-11-23 report, P1-N1, whose
        # step 6 only worked because the active route reads the active body).
        body = part.MainBody
        body_source = "main_body"
        if self._active_document_is(part):
            try:
                candidate = self.conn.get_active_part_body()
            except Exception:  # noqa: BLE001 - MainBody still answers
                candidate = None
            if candidate is not None:
                body, body_source = candidate, "active_body"
        if body.Shapes.Count == 0:
            raise PreconditionRejected(self._no_solid_reason(part, body, label))
        # Where the milliseconds of this route go, measured rather than inferred.
        # A 24000 mm3 box measured in 2 117.3 ms next to a 12-times smaller
        # 174.3 ms for another part is not explainable from `elapsed_ms` alone,
        # and the answer (a failed activation attempt) was only reachable from a
        # KNOWN bug described in another section of the same report (reported
        # 2026-10-28, §6.2).
        t_read = time.perf_counter()
        spa = doc.GetWorkbench("SPAWorkbench")
        measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
        payload: dict[str, Any] = {"document": label, "scope": body_source,
                                   "body": str(body.Name),
                                   "body_source": body_source}
        payload.update(self._measured_quantities(measurable))
        hidden = self._body_hidden(part, body)
        payload["body_visible"] = None if hidden is None else not hidden
        if hidden:
            payload["body_visible_note"] = (
                f"the body measured here ('{body.Name}') is HIDDEN. Hiding does not "
                "suppress: CATIA still counts it, and a part can hold a second, "
                "visible body with the same volume (catia_move_body leaves exactly "
                "that - the source hidden and the moved copy in a new body). "
                "catia_list_bodies reports visible_volume_mm3 and "
                "hidden_volume_mm3 separately.")
        measure_ms = round((time.perf_counter() - t_read) * 1000, 1)
        volume_mm3 = payload.get("volume_mm3")
        if density and volume_mm3 is not None:
            payload["mass_kg"] = round(density * volume_mm3 / 1e9, 6)
            payload["mass_g"] = round(density * volume_mm3 / 1e6, 3)
            payload["density_kg_m3"] = density
        # The tensor, WITHOUT borrowing the activation (2026-11-22 report,
        # P2-22). Until this release the route answered `tensor: null` with
        # `not_on_this_route`, and the documented way to get a matrix was to
        # call again with no `document` so that the part happened to be active -
        # which a caller checking nine parts in the background cannot arrange,
        # and which a part loaded in context cannot be made to do at all.
        #
        # The fix is not `borrow_focus` (the report's suggestion): the VBScript
        # takes the document as a parameter and asks THAT document for its SPA
        # workbench, so nothing is activated and ActiveDocument is the same
        # before and after. Measured on B30 2026-11-22 on a 40x40x40 block: the
        # matrix is identical to the active-document reading, and the focus did
        # not move.
        t_tensor = time.perf_counter()
        payload["tensor"] = None
        try:
            values = self._evaluate_floats(self._VBS_INERTIA_DOC,
                                           "catia_mcp_inertia_doc", [doc, body])
            payload.update(self._matrix_fields(values))
            # `tensor` was ALWAYS null on this route - a field named after the
            # answer that never held it, while the matrix sat under
            # `inertia_matrix_kg_m2`. A caller reading `tensor` had no way to
            # learn that (reported 2026-11-22, P2-22 quoted "tensor: null" as
            # the symptom). Both keys now carry the same matrix.
            payload["tensor"] = payload["inertia_matrix_kg_m2"]
            volume = payload.get("volume_mm3")
            mass = payload.get("mass_from_material_kg")
            if isinstance(volume, (int, float)) and volume > 0 \
                    and isinstance(mass, (int, float)):
                payload["density_implied_kg_m3"] = round(
                    float(mass) / (float(volume) * 1e-9), 3)
                if abs(payload["density_implied_kg_m3"] - 1000.0) <= 1.0:
                    payload["density_implied_note"] = (
                        "exactly 1000 kg/m3 - the density CATIA assumes when the "
                        "part has no material, so mass_from_material_kg and the "
                        "matrix are volume x 1000 here, not a material property. "
                        "Pass density=<kg/m3> for the mass you actually mean.")
            payload["tensor_route"] = (
                "read through THIS document's own SPA workbench, so no document "
                "was activated - ActiveDocument is the same before and after "
                "this call")
        except Exception as exc:  # noqa: BLE001 - the reading is reported
            payload["tensor_why"] = (
                "the inertia matrix could not be read from this document's own "
                f"SPA workbench: {str(exc).splitlines()[0][:120]}")
            payload["tensor_reason_code"] = "unreadable"
            payload["tensor_reason"] = (
                "volume / area / centre of gravity are complete; only the 3x3 "
                "matrix failed. Calling catia_get_inertia() with no 'document' "
                "measures whichever document CATIA has in front - this part is "
                "not it, so that route is not equivalent.")
        payload["note"] = (
            "measured on this document's own Part, independent of which document "
            "CATIA reports as active. The 3x3 matrix comes from this document's "
            "own SPA workbench, so asking for a document by name neither needs "
            "nor changes the active one.")
        tensor_ms = round((time.perf_counter() - t_tensor) * 1000, 1)
        # What this route cost, in the vocabulary the assembly route already uses,
        # so "174.3 ms here, 2 117.3 ms there, same tool" has an answer inside the
        # reply instead of in a bug report (reported 2026-10-28, §6.2).
        parts_ms = round((time.perf_counter() - started) * 1000, 1)
        # The residual, named. `parts_ms` is not "measure + tensor" - it also holds
        # fetching the main body, its shape count, the density arithmetic and
        # building this payload - and calling it a sum of two gave a caller who
        # added them a number 18-19 % short of the field beside it (reported
        # 2026-10-29, §6.1). Same failure as the four-key breakdown this release
        # fixed, one field over, so it gets the same treatment: a name for the
        # remainder, and a closure that holds to 0.1 ms.
        parts_other_ms, other_note = _cost_remainder(parts_ms, measure_ms,
                                                     tensor_ms)
        payload["parts_ms"] = parts_ms
        payload["measure_ms"] = measure_ms
        payload["tensor_ms"] = tensor_ms
        payload["parts_other_ms"] = parts_other_ms
        if other_note:
            payload["parts_other_note"] = other_note
        payload["overhead_note"] = _PART_COST_NOTE
        payload.update(self._mass_property_regime(
            part, route="inertia.part_document", payload=payload,
            elapsed_ms=parts_ms))
        return json.dumps(payload, indent=2)

    def _any_assembly_open(self) -> bool:
        """Is any Product document open? "Cannot tell" counts as yes.

        A part is only ever a component of an assembly that is OPEN, so a "no"
        here answers the nesting question without walking anything. A wrong "no"
        would hide a real cause, so the error paths return True and pay the old
        cost rather than assert something they could not read.
        """
        try:
            documents = self.conn.documents
            for index in range(1, documents.Count + 1):
                try:
                    if str(documents.Item(index).Type) == "ProductDocument":
                        return True
                except Exception:  # noqa: BLE001 - one unreadable doc is not "none"
                    continue
        except Exception:  # noqa: BLE001
            return True
        return False

    def _tensor_refusal(self, doc: Any, label: str) -> tuple[str, str]:
        """Why the tensor is missing, as a code AND a sentence that agree.

        One code could not say two different things. ``no_own_window`` asserted
        "this part is a component of an open assembly" about every part that
        could not be activated - including a part reached through
        ``document=`` that no assembly references at all, where the same reply's
        ``catia_list_documents`` output showed no ``component_of`` entry. The
        advice was wrong in the same way: it sent the caller to look for an
        assembly that does not hold the part (reported 2026-10-28, §6.3).

        So: ask the connection which assemblies reference this part (the reading
        the listing prints), and answer ``nested_in_assembly`` only when one does.
        Anything else is ``not_activated`` - CATIA kept another document in front,
        which ``catia_activate_document`` fixes.
        """
        why = getattr(self, "_tensor_why", None)
        try:
            doc_name = str(doc.Name)
        except Exception:  # noqa: BLE001 - the label is what the caller passed
            doc_name = str(label)
        users: list[str] = []
        # Only an open PRODUCT can make a part a component, so with no product
        # open the question is already answered and component_usage() - which
        # walks every open assembly - is not asked. It cost 3.1 s per call on a
        # 18-document session where all 18 were parts, paid to explain a tensor
        # that was never available in the first place (reported 2026-11-04).
        if self._any_assembly_open():
            try:
                users = list(self.conn.component_usage().get(doc_name) or [])
            except Exception:  # noqa: BLE001 - a refusal is not worth an exception
                users = []
        if users:
            holders = ", ".join(f"'{name}'" for name in users)
            return ("nested_in_assembly",
                    f"nested in an open assembly: CATIA computes the tensor only "
                    f"for the ACTIVE document, and {holders} uses this part as a "
                    "component, so Activate() leaves the assembly in front. Fix: "
                    f"catia_get_inertia(document='{label}') already reads its own "
                    "Part without needing the window - for the tensor itself, open "
                    "it as its own document (catia_open_document), activate it, then "
                    "call get_inertia without 'document'")
        if why == "unreadable":
            return ("unreadable",
                    "CATIA raised on the inertia query for this part's main body "
                    "(the message is in the plan's diagnostics): the part is in no "
                    "open assembly and CATIA did put it in front, so this is the "
                    "measurement itself. Check that the body holds a solid "
                    "(catia_measure_topology).")
        return ("not_activated",
                f"not activated: CATIA computes the tensor only for the ACTIVE "
                f"document, and activating '{doc_name}' did not leave it in front - "
                "it is in no open assembly, so this is a focus refusal, not a "
                "nested component. Fix: catia_activate_document('"
                f"{doc_name}') and retry, or double the route with "
                "catia_open_document if it was never opened as its own document.")

    def _measured_quantities(self, measurable: Any) -> dict[str, Any]:
        """`volume` / `area` / `center_of_gravity`, in one key table.

        Both part routes (`document=<part>` and "the active part") read the SAME
        measurable, and until 0.3.28 they published different subsets of it:
        `volume_cm3` / `area_cm2` / `mass_g` existed only on the active-part
        route, so `r["area_cm2"]` worked in one call shape and raised KeyError in
        the other - for the same document and the same numbers (reported
        2026-10-27). One reader, one set of keys, for both.

        A quantity that cannot be read is ``None`` with ``<name>_error`` beside
        it: never absent (a KeyError is not a diagnosis) and never a sentence
        where a number belongs (``"unavailable: …"`` in a float field broke the
        caller that tried to compare it).
        """
        fields: dict[str, Any] = {}
        volume_mm3 = None
        try:
            volume_mm3 = measurable.Volume * _M3_TO_MM3
        except Exception as exc:  # noqa: BLE001 - reported as a field
            fields["volume_error"] = str(exc).splitlines()[0][:90]
        fields["volume_mm3"] = None if volume_mm3 is None else round(volume_mm3, 4)
        fields["volume_cm3"] = (None if volume_mm3 is None
                                else round(volume_mm3 / 1000.0, 4))
        area_mm2 = None
        try:
            area_mm2 = measurable.Area * _M2_TO_MM2
        except Exception as exc:  # noqa: BLE001
            fields["area_error"] = str(exc).splitlines()[0][:90]
        fields["area_mm2"] = None if area_mm2 is None else round(area_mm2, 4)
        fields["area_cm2"] = None if area_mm2 is None else round(area_mm2 / 100.0, 4)
        try:
            cog = self._read_measurable_array(measurable, "GetCOG", 3)
            fields["center_of_gravity_mm"] = {k: round(v, 4)
                                              for k, v in zip("xyz", cog)}
        except Exception as exc:  # noqa: BLE001
            fields["center_of_gravity_mm"] = None
            fields["center_of_gravity_error"] = str(exc).splitlines()[0][:90]
        thickness = _uniform_thickness(volume_mm3, area_mm2)
        if thickness is not None:
            fields["uniform_thickness_mm"] = thickness
        return fields

    def _tensor_for(self, part: Any) -> dict[str, Any] | None:
        """Inertia tensor of a specific part, by borrowing the activation.

        Returns None when the part cannot be made active (a component with no
        window of its own), which is the one case where the caller still has to
        open the document first. ``self._tensor_why`` records WHICH case it was -
        ``activation_refused`` or ``unreadable`` - because the caller has to say
        something more useful than "no tensor" and the two need different advice
        (see ``_tensor_refusal``).

        The restore keeps the previous document as an OBJECT, not as a name. It
        used to search ``Documents`` for the old name and activate the first hit,
        so with two documents sharing a name - which this server itself creates,
        see ``CATIAConnection.resolve_document`` - measuring the SAVED copy left
        the UNSAVED copy in front, or the other way round (measured on B30
        2026-10-28: active went from the unsaved ``v36_dup.CATPart`` to the saved
        one after a named ``catia_get_inertia``). A measurement that silently
        changes which document is in front also changes what the NEXT no-argument
        call measures - which is how a wrong number appears two calls later.
        """
        doc = part.Parent
        self._tensor_why = None
        previous = None
        try:
            previous = self.conn.active_document
        except Exception:  # noqa: BLE001 - nothing was in front
            previous = None
        try:
            doc.Activate()
            # Identity, not name: two documents can share a name, and then a name
            # comparison says "activated" about whichever one CATIA left in front.
            active = self.conn.app.ActiveDocument
            same = None
            try:
                same = bool(active == doc)
            except Exception:  # noqa: BLE001 - not comparable on this build
                same = None
            if same is None:
                same = str(active.Name) == str(doc.Name)
            if not same:
                self._tensor_why = "activation_refused"
                return None
            body = part.MainBody
            if body.Shapes.Count == 0:
                self._tensor_why = "unreadable"
                return None
            vals = self._evaluate_floats(self._VBS_INERTIA, "catia_mcp_inertia", [body])
            return self._matrix_fields(vals)
        except Exception:  # noqa: BLE001 - the caller reports what is missing
            self._tensor_why = "unreadable"
            return None
        finally:
            if previous is not None:
                try:
                    previous.Activate()
                except Exception:  # noqa: BLE001 - best effort, as before
                    pass

    @staticmethod
    def _no_solid_reason(part: Any, body: Any, label: str) -> str:
        """Say why a part has no solid, without calling an empty part 'surface-only'.

        A brand-new part and a part made of GSD surfaces both have an empty main
        body, and they need different advice: the first one has nothing to measure
        at all, the second one is one close_surface away from a solid. Reported
        2026-10-24: a completely empty part was told it was "surface-only".
        """
        try:
            surfaces = sum(
                part.HybridBodies.Item(i).HybridShapes.Count
                for i in range(1, part.HybridBodies.Count + 1))
        except Exception:  # noqa: BLE001
            surfaces = -1
        if surfaces == 0:
            return (
                f"'{label}' is empty: '{getattr(body, 'Name', 'the main body')}' holds "
                "no solid and there is no surface geometry either, so volume / area / "
                "centroid are undefined. Build something first (catia_pad / "
                "catia_gsd_*)."
            )
        counted = ("no surface geometry either" if surfaces < 0
                   else f"{surfaces} surface element(s) and no solid")
        # The solids may be somewhere else in the same part, which is what
        # 2026-11-15 report C4 hit after catia_activate_document reset the active
        # body: the refusal advised closing surfaces that were already closed,
        # while the answer was "the solid is in another body".
        hint = ""
        others = []
        try:
            for index in range(1, int(part.Bodies.Count) + 1):
                candidate = part.Bodies.Item(index)
                if str(candidate.Name) == str(getattr(body, "Name", "")):
                    continue
                if int(candidate.Shapes.Count):
                    others.append(str(candidate.Name))
        except Exception:  # noqa: BLE001 - a hint, not the measurement
            others = []
        if others:
            hint = (" This part DOES hold solid(s), in "
                    + ", ".join(f"'{name}'" for name in others[:5])
                    + " - measure one with body='<name>' on catia_get_bounding_box, "
                      "or make it active with catia_set_active_body before calling "
                      "catia_get_inertia (which follows the ACTIVE body).")
        return (
            f"'{label}' has no solid in '{getattr(body, 'Name', 'the main body')}' "
            f"({counted}), so volume / area / centroid are undefined. Close the "
            "surfaces into a solid first (catia_gsd_close_surface) or measure the "
            "surfaces another way." + hint
        )

    def _get_inertia(self, density: float | None = None,
                     document: str | None = None,
                     scope: str | None = None,
                     position_unit: Any = None) -> str:
        # The schema restricts scope to the two words the reply itself uses;
        # this repeats it because a caller reaching the tool through a path that
        # skips validation should get the reason, not a silently ignored
        # argument. 'active_body' and 'main_body' name the same thing - which one
        # comes back depends on the call shape, not on the request.
        if scope is not None and scope not in ("main_body", "active_body"):
            raise ArgumentRejected(
                f"scope={scope!r} is not available for mass properties: they are "
                "defined for the whole solid, so the only values are 'main_body' "
                "and 'active_body' (both mean the same thing; the reply echoes "
                "whichever this call used). Nothing was measured.")
        self.conn.ensure_connected()
        # The assembly route has published elapsed_ms since 0.3.26; the two PART
        # routes did not, so the field's presence depended on which document
        # happened to be active - an asymmetry a caller budgeting a timeout runs
        # straight into (reported 2026-10-27).
        started = time.perf_counter()
        if document:
            self.opened_for_measurement = None
            doc = self._resolve_open_document(document)
            if self._is_product_document(doc):
                # A Product has no Part, but its mass properties are exactly what
                # the no-argument route returns when the assembly is active - and
                # naming it is the only unambiguous way to ask (a second client can
                # change ActiveDocument between two calls). Reaching for `.Part`
                # here produced "Active document 'X' exposes no 'Part'" about a
                # document the caller had just NAMED (reported 2026-10-27).
                return self._envelope_json(
                    "catia_get_inertia",
                    self._assembly_inertia(density, doc, position_unit),
                    modified=False,
                )
            try:
                part = self.conn.part_of(doc)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"'{doc.Name}' is neither a Part nor a Product document ({exc})."
                ) from exc
            reply = self._stamp_elapsed(
                self._part_inertia(part, density, str(doc.Name)), started)
            if self.opened_for_measurement:
                payload = json.loads(reply)
                payload["opened"] = (
                    f"'{self.opened_for_measurement}' existed only as a component of "
                    "an open assembly, so it was opened as its own document to be "
                    "measured; it stays open (close it with catia_close_document)."
                )
                return self._envelope_json("catia_get_inertia", payload, modified=False)
            return self._envelope_json("catia_get_inertia", reply, modified=False)
        if self._document_kind() == "assembly":
            return self._envelope_json(
                "catia_get_inertia",
                self._assembly_inertia(density, position_unit=position_unit),
                modified=False,
            )
        spa = self._spa_workbench()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()
        # A part made only of surfaces has volume/area/centroid = undefined, and
        # SPA answers with placeholder strings that a caller then tries to use.
        # Say it here: run_plan records this as inertia_error and carries on.
        try:
            if body.Shapes.Count == 0:
                raise PreconditionRejected(self._no_solid_reason(part, body, part.Name))
        except RuntimeError:
            raise
        except Exception:  # noqa: BLE001 - Shapes is readable on every part
            pass
        ref = part.CreateReferenceFromObject(body)

        measurable = spa.GetMeasurable(ref)

        # WHICH BODY this number belongs to. Measured on B30 2026-11-15: the same
        # part gave 2 000 mm3 with 'SideView' in work and 24 000 mm3 with
        # 零件几何体 in work, and the reply said just "volume_mm3" both times - so
        # a plan with two bodies recorded one body's volume and looked like the
        # part's (2026-11-15 report, C6).
        result: dict[str, Any] = {"scope": "active_body", "body": str(body.Name),
                                  "body_source": "active_body"}
        # IS THE BODY IT MEASURED EVEN ON SCREEN? A hidden body still holds its
        # volume, and catia_move_body leaves the source hidden while putting the
        # moved solid in a new body - so "6000 mm3 at x=10" after a +50 mm move was
        # a true reading of the wrong body (2026-11-23 report, P1-N1).
        hidden = self._body_hidden(part, body)
        result["body_visible"] = None if hidden is None else not hidden
        if hidden:
            result["body_visible_note"] = (
                f"the body measured here ('{body.Name}') is HIDDEN - it is still in "
                "the part and still counted, but it is not what is on screen. If "
                "you just moved a solid, catia_move_body puts the moved copy in a "
                "NEW body and switches to it; this reading is of the source. "
                "catia_list_bodies shows both, with visible/hidden volumes.")
        # Same reader as the `document=` route: one key table for the same
        # reading (reported 2026-10-27 - `area_cm2` existed on this route only).
        t_read = time.perf_counter()
        result.update(self._measured_quantities(measurable))
        measure_ms = round((time.perf_counter() - t_read) * 1000, 1)
        volume_mm3 = result.get("volume_mm3")

        if density and volume_mm3 is not None:
            result["mass_kg"] = round(density * volume_mm3 / 1e9, 6)
            result["mass_g"] = round(density * volume_mm3 / 1e6, 3)
            result["density_kg_m3"] = density

        t_tensor = time.perf_counter()
        try:
            # Inertia data lives on the SPAWorkbench Inertia object, not on
            # Measurable (Measurable.GetInertia does not exist in V5).
            vals = self._evaluate_floats(self._VBS_INERTIA, "catia_mcp_inertia", [body])
            result.update(self._matrix_fields(vals))
            if "mass_kg" in result:
                result["mass_note"] = _MASS_NOTE
        except Exception as e:
            result["inertia_matrix_kg_m2"] = f"unavailable: {e}"
        tensor_ms = round((time.perf_counter() - t_tensor) * 1000, 1)

        # The same buckets the `document=` route publishes, measured from this
        # call's own start so `parts_ms + overhead_ms = elapsed_ms` holds here too
        # (reported 2026-10-28, §6.2: the ACTIVE part route was the one with
        # elapsed_ms and nothing else), including the residual that makes
        # `measure_ms + tensor_ms + parts_other_ms = parts_ms` close (reported
        # 2026-10-29, §6.1).
        parts_ms = round((time.perf_counter() - started) * 1000, 1)
        result["parts_ms"] = parts_ms
        result["measure_ms"] = measure_ms
        result["tensor_ms"] = tensor_ms
        result["parts_other_ms"], other_note = _cost_remainder(
            parts_ms, measure_ms, tensor_ms)
        if other_note:
            result["parts_other_note"] = other_note
        result["overhead_note"] = _PART_COST_NOTE
        result.update(self._mass_property_regime(
            part, route="inertia.part_active", payload=result,
            elapsed_ms=parts_ms))
        stamped = self._stamp_elapsed(json.dumps(result, indent=2), started)
        vol = result.get("volume_mm3")
        msg = (
            f"Inertia measured (volume={vol} mm^3, area={result.get('area_mm2')} mm^2)."
            if vol is not None
            else "Inertia measured."
        )
        return self._envelope_json("catia_get_inertia", stamped, message=msg, modified=False)

    @staticmethod
    def _matrix_fields(vals: list[float]) -> dict[str, Any]:
        """The tensor fields, from the 10 numbers the VBS macro returns."""
        inertia = vals[1:10]
        # Inertia spans 1e-9 .. 1e2 kg.m2, so a fixed number of DECIMALS is wrong
        # by construction: rounding to 4 places turned a 72 cm3 plate's three
        # principal moments (Ixx 2.1e-5, Izz 5.6e-5) into 0.0 / 0.0001 and a
        # 73 cm3 loft's into all zeros - a number a caller then compares against
        # CAD and reads as "0 % error" (reported 2026-10-24). Six significant
        # digits survive the whole range.
        matrix = [
            [_sig(inertia[0]), _sig(inertia[1]), _sig(inertia[2])],
            [_sig(inertia[3]), _sig(inertia[4]), _sig(inertia[5])],
            [_sig(inertia[6]), _sig(inertia[7]), _sig(inertia[8])],
        ]
        # Products of inertia come back as floating-point dust on a symmetric part
        # (-4.28e-50 was reported). Six significant digits keeps it, and a caller
        # then has to decide whether 1e-50 is an error. Anything below 1e-12 of
        # the largest principal moment is zero for every purpose this is used for.
        scale = max((abs(matrix[i][i]) for i in range(3)), default=0.0)
        if scale > 0:
            floor = 1e-12 * scale
            matrix = [[0.0 if abs(value) < floor else value for value in row]
                      for row in matrix]
        return {
            "mass_from_material_kg": round(vals[0], 6),
            # WHICH WAY THE BODY IS LONG (2026-12-12). The nail-clipper file was
            # revolved about the sketch's vertical on zx, which is +X, while its
            # bore was drawn along local Y: same volume, same area, same (0,0,0)
            # centre of gravity, a rotation-only assembly check that passes, and a
            # disc lying crosswise in the clipper. The tensor knows: two principal
            # moments equal means a solid of revolution, and the odd one is the
            # axis. Published with the spread so "0.276 % apart" is a number the
            # caller judges, not a verdict this tool hides.
            "principal_moments_kg_m2": _principal_moments(matrix),
            "axis_of_revolution": tensor.axis_of_revolution(matrix),
            "axis_of_revolution_note": (
                "the axis this body would spin about without wobbling, in the "
                "document's own axes, read off the measured tensor: when two "
                "principal moments agree, the third eigenvector is that axis. "
                "null is an answer, not a failure - a cube's three moments agree "
                "and a plate's do not pair up, and 'axis_of_revolution_note' says "
                "which. This is the one field that says a revolved part was turned "
                "the wrong way while its volume, area and centre of gravity all "
                "still matched: a Ø8 x 5 ring reported its axis as X on 2026-12-12 "
                "when the drawing's bore was Y"),
            # WHAT THAT MASS IS MADE OF (2026-12-11 report, P2-4). CATIA answers
            # `Inertia.` even for a part that carries no material, using its own
            # default density of 1000 kg/m3 - so a 380.95 mm3 solid came back as
            # 0.000381 kg, which is volume x 1000 and not a property of any
            # material. The implied density is published so that default is
            # visible as the round number it is, instead of looking measured.
            "mass_from_material_note": (
                "CATIA's own mass from the part's material. When NO material is "
                "applied it still answers, using a default density of 1000 kg/m3: "
                "a mass of exactly volume x 1000 is that default, not a measured "
                "material. Read density_implied_kg_m3 before quoting a mass."),
            "inertia_matrix_kg_m2": matrix,
            "inertia_matrix_unit": "kg*m^2",
            "inertia_matrix_about": (
                "component axes through the centre of gravity, in the document's "
                "own axis system (CATIA Inertia.GetInertiaMatrix); the diagonal is "
                "Ixx/Iyy/Izz, the off-diagonals are the products of inertia"
            ),
        }



    def _assembly_inertia(self, density: float | None = None,
                          doc: Any | None = None,
                          position_unit: Any = None) -> str:
        """Volume, area and centre of gravity of an assembly, per component.

        Each component's own volume / area / COG are read from its part
        document and moved into world space by its placement; the totals are the
        volume-weighted sums. That is the number a placement script has to hit,
        and on a Product document it used to be unavailable (get_inertia
        required a Part).

        A SUB-ASSEMBLY is not a Part, and until 0.3.28 a component that was one
        was dropped with "part not loaded" while the totals kept the assembly's
        name - a two-level assembly holding 60 000 + 60 000 mm3 reported 60 000
        and a COG at the wrong end, with nothing in the reply saying so
        (reported 2026-10-27). It is aggregated now: the recursion composes the
        two placements, then every leaf is added up as if it had been placed
        directly. The totals also carry `complete` / `instances` /
        `incomplete_because`, the same vocabulary the bounding box uses, so a
        partial sum cannot be read as a total.

        ``doc`` names the assembly to measure; without it the active document is
        used (the older behaviour, and the only one before 0.3.27).
        """
        started = time.perf_counter()
        doc = doc if doc is not None else self.conn.active_document
        # Millimetres per Position unit - the same rule as the box route, from
        # the same table, so the two aggregators cannot disagree on one assembly.
        pose_scale = units.factor_for(position_unit)
        leaves: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        part_cache: dict[Any, Any] = {}
        # Same three buckets the bounding box publishes, accumulated during the
        # walk: reading the component tree (poses included), reading each part's
        # mass properties, and everything else. The box route has had a full cost
        # account since 0.3.34, so the two aggregators on ONE assembly could not be
        # compared - "4.2 s" with no breakdown, next to a box call that says where
        # every millisecond went (reported 2026-10-28, §5.6).
        cost = {"components_doc": 0.0, "part_props": 0.0}
        # Per PART (not per instance): what its mass properties cost and which
        # regime that reading came from. `leaves` answers "where is this instance";
        # this answers "which part is expensive", which is the question 28 parts
        # repeated 70 times cannot answer.
        parts_detail: dict[Any, dict[str, Any]] = {}
        self._poses_route = None
        self._inertia_collect(doc, [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0],
                                    [0.0, 0.0, 1.0]], [0.0, 0.0, 0.0],
                              1, "", leaves, skipped, part_cache, cost,
                              parts_detail, pose_scale)
        poses_route = self._poses_route
        t_walk = time.perf_counter()
        total = sum(entry["volume_mm3"] for entry in leaves)
        total_area = sum(entry["area_mm2"] for entry in leaves)
        acc = [0.0, 0.0, 0.0]
        for entry in leaves:
            cog = entry["center_of_gravity_mm"]
            for i, axis in enumerate("xyz"):
                acc[i] += entry["volume_mm3"] * cog[axis]
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        parts_ms = round(cost["part_props"] * 1000, 1)
        components_doc = round(cost["components_doc"] * 1000, 1)
        computed = round((t_walk - started) * 1000, 1)
        walk_other = round(max(computed - components_doc - parts_ms, 0.0), 1)
        overhead_ms = round(max(elapsed - parts_ms, 0.0), 1)
        report_ms = round(max(overhead_ms - components_doc - walk_other, 0.0), 1)
        cost_fields: dict[str, Any] = {
            "parts_ms": parts_ms,
            "overhead_ms": overhead_ms,
            "overhead_breakdown": {
                "components_doc_ms": components_doc,
                "walk_other_ms": walk_other,
                "report_ms": report_ms,
            },
            "overhead_note": (
                "the same three buckets catia_get_bounding_box publishes, so the "
                "two aggregators can be compared on one assembly: "
                "components_doc_ms is reading the component tree (placements "
                "included), walk_other_ms is transforming each leaf and aggregating, "
                "report_ms is what is left. parts_ms is the parts' own mass "
                "properties, cached per part, so multiple instances of one part "
                "count once. walk_other_ms is small HERE by nature, not by "
                "optimisation: this route moves one centroid per instance, while "
                "the same assembly's bounding box moves every part's whole vertex "
                "cloud into world coordinates - 9.4 ms against 463-486 ms for one "
                "70-instance assembly on B30 on 2026-10-28. Read the "
                "two blocks' walk_other_ms as different jobs, not as one job done "
                "faster"),
        }
        if poses_route:
            cost_fields["poses_route"] = poses_route
            cost_fields["poses_route_note"] = _pose_note(poses_route)
        # Which regime this call ran in, and which part is expensive: the box
        # route has answered both since 0.3.34 / 0.3.36 and this one answered
        # neither, so "is this inertia number cold or warm" had no answer on the
        # route that reads every part's mass properties - the exact question
        # after_cold exists for (reported 2026-10-29, §5.1).
        inertia_parts = list(parts_detail.values())
        session_first = sum(1 for entry in inertia_parts
                            if entry.get("first_measure"))
        cold_reasons: dict[str, int] = {}
        for entry in inertia_parts:
            if entry.get("first_measure"):
                reason = entry.get("cold_reason") or MASS_PROPERTIES
                cold_reasons[reason] = cold_reasons.get(reason, 0) + 1
        cost_fields["parts_total"] = len(inertia_parts)
        cost_fields["parts"] = inertia_parts
        try:
            doc_name = str(doc.Name)
        except Exception:  # noqa: BLE001 - the numbers are the point
            doc_name = None
        depth_max = max((entry["depth"] for entry in leaves), default=1)
        instances = {"total": len(leaves) + len(skipped),
                     "measured": len(leaves), "skipped": len(skipped)}

        if total <= 0:
            # Same shape as the bounding-box path, because a script that measures
            # volume first used to be stopped dead here while the box call happily
            # returned "which component, and why" (reported 2026-10-24: the tool
            # that needed the diagnosis most was the one that threw it away).
            #
            # "No component at all" is not "every component failed", and the two
            # must not be told apart by counting entries: the box route said
            # `instances.total: 1` with a placeholder in `skipped`, this one said
            # 0, for the same document in the same second (reported 2026-10-28,
            # §3.3). Both now say 0 instances, 0 skipped, and the reason in
            # `empty_assembly` + `incomplete_because`.
            empty_product = not leaves and not skipped
            return json.dumps({
                "volume_mm3": None,
                "volume_cm3": None,
                "area_mm2": None,
                "area_cm2": None,
                "center_of_gravity_mm": None,
                "components": [],
                "complete": False,
                "empty_assembly": empty_product,
                "instances": ({"total": 0, "measured": 0, "skipped": 0}
                              if empty_product else instances),
                "assembly_depth_max": depth_max,
                "elapsed_ms": elapsed,
                **cost_fields,
                **_BOOKS.describe(
                    book=BOOK_MASS,
                    route="inertia.empty",
                    measured=False,
                    parts_total=0,
                    session_first=0,
                    doc_key=doc_name or "",
                    empty_reason=(
                        "'parts_total' is 0 because this product holds no "
                        "component, so no part's regime is being reported"),
                ),
                **({"document": doc_name} if doc_name else {}),
                "skipped": [] if empty_product else skipped,
                "incomplete_because": (
                    f"'{doc_name or 'the active document'}' holds no component, so "
                    "there is no total - 'complete: false' here means 'nothing was "
                    "asked for', not 'the measurement failed', and 'skipped' is "
                    "empty because no component was skipped"
                    if empty_product else
                    "no component could be measured, so there is no total - not "
                    "even a partial one. A component without a solid "
                    "(surface-only, or an empty part) has no volume to add; each "
                    "reason is in 'skipped'."),
                "note": ("nothing was measured, so every total is null rather than "
                         "0 - a 0 here would read as 'this assembly weighs "
                         "nothing'."),
            }, indent=2)

        payload: dict[str, Any] = {
            "volume_mm3": round(total, 4),
            "volume_cm3": round(total / 1000.0, 4),
            "area_mm2": round(total_area, 4),
            "area_cm2": round(total_area / 100.0, 4),
            "center_of_gravity_mm": {k: round(acc[i] / total, 4)
                                     for i, k in enumerate("xyz")},
            "complete": not skipped,
            "inertia_matrix_note": (
                "Not aggregated on assemblies; query each component part individually."
            ),
            "instances": instances,
            "assembly_depth_max": depth_max,
            "elapsed_ms": elapsed,
            # Cost model before the 70-entry component list, for the reason
            # `_cost_first` exists: a truncated reply used to lose exactly the
            # fields that say which regime produced the number (reported
            # 2026-10-27). Same order here, since this route now carries them.
            **cost_fields,
            **_BOOKS.describe(
                book=BOOK_MASS,
                route="inertia.assembly",
                measured=True,
                parts_total=len(inertia_parts),
                session_first=session_first,
                cold_reasons=cold_reasons,
                doc_key=doc_name or "",
                elapsed_ms=elapsed,
                # What this call measured: the whole assembly, always - this route
                # has no `component=` narrowing - so the scope only has to record
                # how many instances it walked, which is what makes two calls of
                # different assemblies (or of the same one before and after an
                # insert) non-comparable rather than a delta.
                scope=("", instances["total"]),
            ),
            "components": leaves,
            # WHICH UNIT THE PLACEMENTS WERE READ IN (2026-12-12 report). CATIA's
            # Position is in the session's length unit and the option cannot be
            # read on this build (`SettingControllers.Count` answers 84 but
            # `Item(i)` raises for every index, measured 2026-12-12), so the caller
            # states it and this field says which statement produced the numbers.
            "position_unit_used": units.label_for(position_unit),
            **_placement_scale_check(leaves),
            "note": ("volume-weighted aggregation of the components' own volumes "
                     "and centres of gravity, moved into world space by each "
                     "component's placement. Surface area is summed (it is "
                     "additive for disjoint solids). A sub-assembly is expanded: "
                     "its leaves are reported with their path ('ASM/PART.1') and "
                     "its placement composed with theirs, so 'components' sums to "
                     "the totals. The inertia matrix is not aggregated (it would "
                     "need each part's tensor rotated by its placement)"),
        }
        if doc_name:
            payload["document"] = doc_name
        if density:
            payload["mass_kg"] = round(density * total / 1e9, 6)
            payload["mass_g"] = round(density * total / 1e6, 3)
            payload["density_kg_m3"] = density
        if skipped:
            payload["skipped"] = skipped
            payload["incomplete_because"] = (
                f"{len(skipped)} of {instances['total']} component(s) could not be "
                "measured, so volume_mm3, area_mm2 and center_of_gravity_mm are the "
                "sum of the ones that WERE measured - a PARTIAL result, not this "
                "assembly's total. What to try: read each reason in 'skipped' (a "
                "sub-assembly that could not be expanded says so), measure that "
                "component on its own with catia_get_inertia(document=...), and add "
                "it in yourself.")
        return json.dumps(payload, indent=2)

    _INERTIA_MAX_DEPTH = 8

    def _inertia_collect(self, doc: Any, matrix: list[list[float]],
                         translation: list[float], depth: int, prefix: str,
                         leaves: list[dict[str, Any]],
                         skipped: list[dict[str, Any]],
                         part_cache: dict[Any, Any],
                         cost: dict[str, float] | None = None,
                         parts_detail: dict[Any, dict[str, Any]] | None = None,
                         pose_scale: float = 1.0
                         ) -> None:
        """Flatten an assembly into world-space leaves, recursing into sub-assemblies.

        ``matrix``/``translation`` are the accumulated placement of the assembly
        being walked, so a leaf two levels down is placed by the composition of
        both, which is what makes a nested assembly's COG land where its parent
        put it.

        ``cost`` accumulates where the time went, so this route can publish the
        same three buckets as the box route.
        """
        read_started = time.perf_counter()
        rows = self._components_doc(doc)
        if cost is not None:
            cost["components_doc"] += time.perf_counter() - read_started
        if not rows and depth > 1:
            skipped.append({"component": f"<sub-assembly {prefix}>", "kind":
                            "sub_assembly", "path": prefix, "depth": depth,
                            "error": "the sub-assembly holds no components, so it "
                                     "contributes nothing to the totals"})
            return
        for row in rows:
            label = row["part_number"] or row["name"] or f"#{row['index']}"
            name = row["name"] or label
            path = f"{prefix}/{name}" if prefix else name
            if row["matrix"] is None or row["translation"] is None:
                skipped.append({"component": label, "path": path, "depth": depth,
                                "kind": row.get("kind", "unknown"),
                                "error": "; ".join(row["problems"])
                                         or "its placement could not be read"})
                continue
            world_matrix = self._mat_mul(matrix, row["matrix"])
            # `pose_scale` converts THIS row's translation into millimetres and
            # nothing else: the inherited `translation` was scaled when it was
            # read, so applying the factor at every level would compound it. It is
            # not a preference - CATIA's Position is in the session's length unit,
            # and on the 2026-12-12 report's machine that unit was metres, which is
            # exactly why every one of its numbers is O/1000.
            world_t = [sum(matrix[i][k] * row["translation"][k] for k in range(3))
                       * pose_scale + translation[i] for i in range(3)]
            if row.get("kind") == "sub_assembly":
                nested = row.get("nested_doc")
                if nested is None:
                    skipped.append({"component": label, "path": path,
                                    "depth": depth, "kind": "sub_assembly",
                                    "error": "sub-assembly, but its document could "
                                             "not be read, so its components are not "
                                             "in these totals"})
                    continue
                if depth >= self._INERTIA_MAX_DEPTH:
                    skipped.append({"component": label, "path": path,
                                    "depth": depth, "kind": "sub_assembly",
                                    "error": f"nested deeper than "
                                             f"{self._INERTIA_MAX_DEPTH} levels, so "
                                             "this branch was not expanded"})
                    continue
                self._inertia_collect(nested, world_matrix, world_t, depth + 1,
                                      path, leaves, skipped, part_cache, cost,
                                      parts_detail, pose_scale)
                continue
            if row["part"] is None:
                skipped.append({"component": label, "path": path, "depth": depth,
                                "kind": row.get("kind", "unknown"),
                                "error": "; ".join(row["problems"])})
                continue
            props_started = time.perf_counter()
            props = self._part_mass_properties(row["part"], part_cache)
            props_ms = round((time.perf_counter() - props_started) * 1000, 1)
            if cost is not None:
                cost["part_props"] += time.perf_counter() - props_started
            if "error" in props:
                skipped.append({"component": label, "path": path, "depth": depth,
                                "kind": "part", "error": props["error"]})
                continue
            if parts_detail is not None:
                self._note_inertia_part(row["part"], label, props, props_ms,
                                        parts_detail)
            world = self._to_world(world_matrix, world_t, props["cog"])
            leaves.append({
                "component": label,
                "name": name,
                "path": path,
                "depth": depth,
                "volume_mm3": round(props["volume"], 4),
                "area_mm2": round(props["area"], 4),
                "center_of_gravity_mm": {k: round(v, 4)
                                         for k, v in zip("xyz", world)},
                # THE PLACEMENT THIS INSTANCE WAS MOVED BY, in mm. Published so a
                # caller can check the composition itself instead of trusting the
                # COG: `center_of_gravity_mm - this` is the rotated local offset,
                # and its length cannot exceed the part's own half-diagonal
                # (2026-12-12 report, §4.5 asked for exactly this check).
                "placement_mm": {k: round(v, 4) for k, v in zip("xyz", world_t)},
            })

    def _mass_property_regime(self, part: Any, *, route: str,
                              payload: dict[str, Any],
                              elapsed_ms: float) -> dict[str, Any]:
        """The regime fields for a ONE-part mass-properties call.

        The two part routes (`document='X'` and the active part) published
        `elapsed_ms`, `parts_ms`, `measure_ms` and `tensor_ms` and NOT ONE word
        about which regime produced them, so a caller holding 174 ms from one
        session and 2 117 ms from another had nothing to tell them apart - while
        the same tool's assembly route had answered that question since 0.3.38.
        Same route through the same book now, so the answer cannot depend on
        which argument shape reached the part.

        The two routes share `BOOK_MASS` with the assembly route's per-part
        reader: measuring this part's volume inside an assembly and outside one
        is the same job, and a second book would report "first time" twice.
        """
        identity = self._part_identity(part)
        first = _BOOKS.is_new(BOOK_MASS, identity)
        if first:
            _BOOKS.note(BOOK_MASS, identity, MASS_PROPERTIES)
        _BOOKS.record_time(BOOK_MASS, identity, elapsed_ms, first)
        payload["first_measure"] = first
        payload["cold_reason"] = (
            _BOOKS.reason_of(BOOK_MASS, identity) or MASS_PROPERTIES)
        payload.update(_BOOKS.time_of(BOOK_MASS, identity))
        return _BOOKS.describe(
            book=BOOK_MASS,
            route=route,
            measured=True,
            parts_total=1,
            session_first=1 if first else 0,
            cold_reasons={MASS_PROPERTIES: 1} if first else {},
            doc_key=_document_key(getattr(part, "Parent", None)),
            elapsed_ms=elapsed_ms,
            scope=("", 1),
        )

    def _note_inertia_part(self, part: Any, label: str, props: dict[str, Any],
                           props_ms: float,
                           parts_detail: dict[Any, dict[str, Any]]) -> None:
        """Record one part's mass-properties cost, and its two regimes.

        A book of its own (``BOOK_MASS``), not the box route's: the first reading
        in the session is the first mass-properties reading even if that part's
        BOX was measured long ago, because these are different jobs and they do
        not warm up together. Mixing them would report a cold/warm ratio across
        two different jobs, which is how the 21x-26x mesh-export ratios ended up
        looking like a property of CATIA (reported 2026-10-29, §5.2).
        """
        try:
            key = self._part_identity(part)
        except Exception:  # noqa: BLE001 - an unidentifiable part is still measured
            return
        entry = parts_detail.get(key)
        if entry is None:
            first = _BOOKS.is_new(BOOK_MASS, key)
            if first:
                _BOOKS.note(BOOK_MASS, key, MASS_PROPERTIES)
            _BOOKS.record_time(BOOK_MASS, key, props_ms, first)
            entry = {
                "part": label,
                "instances": 0,
                "volume_mm3": round(props["volume"], 4),
                "area_mm2": round(props["area"], 4),
                "elapsed_ms": props_ms,
                "first_measure": first,
                # Which job this part's first reading paid for. Same field name
                # as the box route's, because the question a caller asks is the
                # same one ("why was this part slow once?") and the answer has to
                # be readable without knowing which tool answered.
                "cold_reason": (_BOOKS.reason_of(BOOK_MASS, key)
                                or MASS_PROPERTIES),
            }
            entry.update(_BOOKS.time_of(BOOK_MASS, key))
            if "cold_warm_ratio" in entry:
                entry["cold_warm_note"] = _COLD_RATIO_NOTE
            parts_detail[key] = entry
        else:
            # A cached part costs nothing here, and saying 0.0 ms would read as
            # "this part got free"; the number stays the one from its first read
            # in THIS call and the instance count says why it is not paid again.
            pass
        entry["instances"] = entry.get("instances", 0) + 1

    def _part_mass_properties(self, part: Any,
                              cache: dict[Any, Any] | None = None
                              ) -> dict[str, Any]:
        """Volume, area and local COG of one part, read once per part.

        Once per PART, not per instance: 70 instances of 28 parts used to pay
        70 volume + 70 COG (and would pay 70 areas) for 28 distinct answers.
        The values are in the part's own coordinates, so every instance gets the
        same numbers and only the placement differs.
        """
        key = None
        if cache is not None:
            try:
                key = self._part_identity(part)
            except Exception:  # noqa: BLE001 - just read it again
                key = None
            if key is not None and key in cache:
                return cache[key]
        try:
            body = part.MainBody
            if body.Shapes.Count == 0:
                raise PreconditionRejected("no solid in the main body")
            spa = part.Parent.GetWorkbench("SPAWorkbench")
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
            result = {
                "volume": measurable.Volume * _M3_TO_MM3,
                "area": measurable.Area * _M2_TO_MM2,
                "cog": self._read_measurable_array(measurable, "GetCOG", 3),
            }
        except Exception as exc:  # noqa: BLE001 - reported per component
            result = {"error": str(exc).splitlines()[0][:90]}
        if key is not None:
            cache[key] = result
        return result

