"""Parameter read/write and part-update mixin."""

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


class MeasurementParametersMixin:
    def _get_parameters(self, name_filter: str | None = None,
                          feature: str | None = None) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        params = part.Parameters

        result = []
        for i in range(1, params.Count + 1):
            param = params.Item(i)
            name = param.Name

            if name_filter and name_filter.lower() not in name.lower():
                continue
            # 0.3.203 (2026-12-23 report C2): a feature-name substring filter.
            if feature and str(feature).lower() not in name.lower():
                continue

            info: dict[str, Any] = {"name": name}
            try:
                info["value"] = param.Value
            except Exception:
                info["value"] = "N/A"
            try:
                info["comment"] = param.Comment
            except Exception:
                pass

            result.append(info)

        if not result:
            msg = "No parameters found" + (f" matching '{name_filter}'" if name_filter else "")
            return success_result(
                "catia_get_parameters",
                msg,
                data={"parameters": [], "count": 0},
                modified=False,
            )
        return success_result(
            "catia_get_parameters",
            f"{len(result)} parameter(s) found" + (f" matching '{name_filter}'" if name_filter else "") + ".",
            data={"parameters": result, "count": len(result)},
            modified=False,
        )

    @staticmethod
    def _driving_relations(part: Any, parameter_name: str) -> list[str]:
        """Which relations WRITE this parameter - the answer the raw error lacked.

        Measured on B30 2026-11-14: a Relation exposes ``NbOutParameters`` and
        ``GetOutParameter(i)``, so "StemLength is an output of DriveStem" is
        readable rather than guessed from the expression text. The 2026-11-14
        report (P1-2) got ``方法 Value 失败`` with no code and a diagnostic block
        pointing at in_work_object and the selection - all unrelated - and only
        deleting the relation made the same call work.
        """
        found: list[str] = []
        if not parameter_name:
            return found
        try:
            relations = part.Relations
            count = int(relations.Count)
        except Exception:  # noqa: BLE001 - no Relations collection to ask
            return found
        for index in range(1, count + 1):
            try:
                relation = relations.Item(index)
                outputs = int(relation.NbOutParameters)
            except Exception:  # noqa: BLE001
                continue
            for slot in range(1, outputs + 1):
                try:
                    driven = str(relation.GetOutParameter(slot).Name)
                except Exception:  # noqa: BLE001
                    continue
                if driven == parameter_name:
                    found.append(str(getattr(relation, "Name", "?")))
                    break
        return found

    def _set_parameter(self, name: str, value: float) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        params = part.Parameters

        # `params.Item(name)` answers a bare COM error when the name is not
        # there ("方法 Item 失败"), which reads as "CATIA failed" for what is a
        # misspelt name - the same complaint the 2026-11-15 report made about the
        # formula-locked branch, one entry earlier (its C4).
        try:
            param = params.Item(name)
        except Exception as error:  # noqa: BLE001 - reported as a coded refusal
            existing: list[str] = []
            try:
                for index in range(1, int(params.Count) + 1):
                    existing.append(str(params.Item(index).Name))
            except Exception:  # noqa: BLE001 - the list is a courtesy
                existing = []
            near = [item for item in existing
                    if str(name).lower() in item.lower()]
            raise CodedError(
                f"No parameter named '{name}' in this part, so nothing was "
                "changed (" + str(error).splitlines()[0][:100] + "). "
                "catia_get_parameters lists them, and `filter=` narrows the "
                "list - a 200-parameter part is not readable in one reply. "
                + (f" Closest names: {', '.join(near[:8])}." if near
                   else ("Parameters here: " + ", ".join(existing[:12])
                         + (" ..." if len(existing) > 12 else "") + "." )
                   if existing else "This part holds no parameters at all."),
                code="PARAMETER_NOT_FOUND", stage="validate",
                data={"name": str(name), "parameters": existing[:40],
                      "closest": near[:8]})
        full = str(getattr(param, "Name", name))
        # CHECK THE RELATIONS FIRST, because CATIA's own refusal is a bare COM
        # exception: "方法 Value 失败", no code, and a recovery block that talks
        # about the work object. A parameter that is an OUTPUT of a relation is
        # computed, not stored, so writing it cannot work by construction.
        drivers = self._driving_relations(part, full)
        if drivers:
            raise CodedError(
                f"Parameter '{name}' is DRIVEN BY A FORMULA ({', '.join(drivers)}), "
                "so its value is computed and cannot be assigned - CATIA answers "
                "only '方法 Value 失败'. Nothing was changed. Three ways out: "
                "(1) change what the formula reads (it is computed FROM those, so "
                "setting an input does move this one); (2) rewrite the relation "
                "with catia_set_formula; (3) remove it with catia_delete_relation "
                "and set the value directly. catia_list_relations lists them all.",
                code="PARAMETER_FORMULA_DRIVEN", stage="validate",
                data={"parameter": full, "relations": drivers},
                next_actions=[
                    "Set the parameter the formula READS instead - the driven one "
                    "then follows",
                    "Or catia_delete_relation(name=...) and set this value directly",
                ])
        old_value = param.Value
        try:
            param.Value = value
        except Exception as error:  # noqa: BLE001 - not a formula, something else
            raise CodedError(
                f"CATIA refused to set '{name}' to {value} "
                f"({str(error).splitlines()[0][:120]}). It is not driven by any "
                "relation (catia_list_relations shows none that writes it), so the "
                "cause is something else - a design table, or a read-only parameter "
                "type. It still reads " + str(old_value) + ".",
                code="PARAMETER_WRITE_FAILED", stage="execute") from error
        part.Update()

        self.conn.refresh_display()
        msg = f"Parameter '{name}' changed: {old_value} -> {value}"
        return success_result(
            "catia_set_parameter",
            msg,
            data={"name": name, "old_value": old_value, "value": value},
            modified=True,
        )

    def _update_part(self) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        try:
            part.Update()
        except Exception as error:  # noqa: BLE001 - diagnosed below
            # EVERY failing element, not the first one - and GSD included. The
            # 2026-11-10 report deleted two dead Part Design features and the
            # part still would not update, because the real culprit was a
            # projection inside a geometrical set: the probe only walked
            # bodies[].Shapes, so it could not name it and the reply said
            # "features that depended on it are now in error" about nothing.
            culprits = failing_elements(part)
            self._note_part_error(str(error))
            if culprits:
                raise RuntimeError(
                    f"Update failed, and " + describe(culprits) + " - every later "
                    "update stops there. A failed feature left in the tree does "
                    "exactly this (a rejected fillet leaves an empty 倒圆角.N "
                    "behind), and so does an element whose input was deleted. "
                    "Delete " + ("that element" if len(culprits) == 1 else
                                 "those elements") + " with catia_delete_feature("
                    + ("feature_name='%s'" % culprits[0] if len(culprits) == 1
                       else "names=[...]")
                    + ") and update again. "
                    f"Original error: {error}"
                ) from error
            raise RuntimeError(
                f"Update failed and no single element reproduces it on its own, so "
                f"the problem is a relation between features (a fillet whose support "
                f"moved, a pattern whose seed changed). Every body feature and every "
                f"geometrical-set element updates alone, which is why this one has "
                f"to be found by inspection rather than by bisection. "
                f"Original error: {error}"
            ) from error
        self._note_part_error(None)
        self.conn.refresh_display()
        return success_result(
            "catia_update_part",
            "Part updated successfully",
            data={"updated": True},
            modified=True,
        )

    def _note_part_error(self, message: str | None) -> None:
        """Remember whether the part is known to be in an update-error state.

        ``catia_list_bodies`` cannot tell: CATIA keeps answering with the last
        valid volume and face count while the tree is broken (2026-11-10 report,
        twice - the reporter trusted 168607.5 mm3 on a part whose update already
        failed). The one thing this server DOES know is its own update results,
        so that is what it publishes.
        """
        try:
            self.conn.part_in_error = message
        except Exception:  # noqa: BLE001 - a double without the attribute
            pass

    def _first_failing_feature(self, part: Any) -> str | None:
        """Name of the first feature that fails to update alone, or None.

        Only called when the whole-part update already failed, so the extra COM
        calls cost nothing in the normal path. Without it the answer to "why did
        Update fail" is a bare "方法 Update 失败", which is what made a 22-feature
        part look unrecoverable (reported 2026-10-24).
        """
        try:
            bodies = part.Bodies
        except Exception:  # noqa: BLE001
            return None
        for b in range(1, bodies.Count + 1):
            try:
                shapes = bodies.Item(b).Shapes
            except Exception:  # noqa: BLE001
                continue
            for i in range(1, shapes.Count + 1):
                shape = shapes.Item(i)
                try:
                    part.UpdateObject(shape)
                except Exception:  # noqa: BLE001 - this is the culprit
                    try:
                        return str(shape.Name)
                    except Exception:  # noqa: BLE001
                        return f"#{i} in '{bodies.Item(b).Name}'"
        return None
