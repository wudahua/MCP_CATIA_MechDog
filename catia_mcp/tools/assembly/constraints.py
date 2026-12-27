"""Assembly constraint tools for CATIA V5 (verified on B30 SP0 & B32 SP6).

Earlier rounds (2026-10-23 to 2026-12-03) saw ``E_FAIL`` because the MCP sent
raw ``Product`` objects with incorrect type codes (0 for coincidence, 2 for
angle). Two rounds of B32 SP6 probes (2026-12-26) and three rounds of B30 SP0
probes (2026-12-27) proved all 9 constraint types work via
``Product.CreateReferenceFromName(...)`` and corrected ``CatConstraintType``
codes (see :mod:`catia_mcp.assembly_refs`).

Set ``CATIA_MCP_ASSEMBLY_CONSTRAINTS=off`` to force upfront refusal
(``UNSUPPORTED_CAPABILITY``) on environments where constraints must be disabled;
default is ``"auto"`` (execute directly).
"""

from __future__ import annotations

import math
import os
from typing import Any

from catia_mcp.assembly_refs import (
    CONSTRAINT_TYPE_CODES,
    DIMENSIONAL_CONSTRAINTS,
    MONARY_CONSTRAINTS,
    ORIENTATION_CODES,
    make_assembly_reference,
)
from catia_mcp.results import (
    ArgumentRejected,
    CodedError,
    success_result,
)
from catia_mcp.tools.assembly.helpers import position_components


class AssemblyConstraintsMixin:
    """Constraint creation & read-only listing methods for AssemblyTools."""

    CONSTRAINT_TOOLS = (
        "catia_fix_constraint",
        "catia_coincidence_constraint",
        "catia_offset_constraint",
        "catia_angle_constraint",
    )

    def _constraint_failed(self, kind: str, exc: Exception) -> RuntimeError:
        return RuntimeError(
            f"{kind} failed via CreateReferenceFromName + CATIAConstraints: {exc}. "
            "Check component names, face/axis anchors, or verify the machine with "
            "catia_probe_assembly_constraints."
        )

    def _refuse_constraint(self, kind: str, args: dict[str, Any]) -> None:
        """Refuse upfront only when ``CATIA_MCP_ASSEMBLY_CONSTRAINTS=off``."""
        if args.get("force"):
            return
        mode = os.environ.get("CATIA_MCP_ASSEMBLY_CONSTRAINTS", "auto").strip().lower()
        if mode != "off":
            return
        raise CodedError(
            f"{kind} constraint refused because CATIA_MCP_ASSEMBLY_CONSTRAINTS=off. "
            "Unset the variable (default 'auto') or pass force: true to execute. "
            "Verified working on CATIA V5-6R2020 (B30) & R2022 (B32) via "
            "CreateReferenceFromName + corrected CatConstraintType codes.",
            code="UNSUPPORTED_CAPABILITY",
            stage="validate",
            modified=False,
            next_actions=[
                "Unset CATIA_MCP_ASSEMBLY_CONSTRAINTS or set it to 'auto'",
                "Pass force: true to bypass the opt-out guard",
                "Use catia_set_component_transform for absolute placement",
            ],
        )

    @staticmethod
    def _describe_constraint(cst: Any) -> dict[str, Any]:
        info: dict[str, Any] = {}
        for attr, key in (
            ("Name", "name"),
            ("Type", "type"),
            ("Status", "status_code"),
            ("Mode", "mode"),
            ("Orientation", "orientation_code"),
        ):
            try:
                val = getattr(cst, attr)
                info[key] = int(val) if isinstance(val, (int, bool)) else str(val)
            except Exception:  # noqa: BLE001
                info[key] = None
        if info.get("status_code") == 0:
            info["status"] = "resolved"
        elif info.get("status_code") is not None:
            info["status"] = f"status_{info['status_code']}"
        else:
            info["status"] = "unknown"
        return info

    def _read_pose_summary(self, root_product: Any, instance_path: list[str]) -> dict[str, Any] | None:
        try:
            cur = root_product
            for idx, seg in enumerate(instance_path):
                child = cur.Products.Item(seg)
                if idx < len(instance_path) - 1:
                    cur = child.ReferenceProduct
                else:
                    comp = child
            comps = position_components(self.conn.app, comp.Position)
            rot_z_deg = round(math.degrees(math.atan2(comps[1], comps[0])), 6)
            return {
                "origin_mm": [round(float(x), 6) for x in comps[9:12]],
                "z_axis": [round(float(x), 6) for x in comps[6:9]],
                "rotation_about_z_deg": rot_z_deg,
            }
        except Exception:  # noqa: BLE001
            return None

    def _add_assembly_constraint(self, args: dict[str, Any]) -> str:
        ctype = str(args.get("type", "") or "").strip().lower()
        if ctype not in CONSTRAINT_TYPE_CODES:
            raise ArgumentRejected(
                f"Unsupported constraint type {ctype!r}; expected one of: "
                f"{', '.join(sorted(CONSTRAINT_TYPE_CODES))}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        self._refuse_constraint(ctype, args)

        elem1 = args.get("element1")
        if not isinstance(elem1, dict):
            raise ArgumentRejected(
                "catia_add_assembly_constraint requires 'element1' object.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        is_monary = ctype in MONARY_CONSTRAINTS
        elem2 = args.get("element2")
        if not is_monary and not isinstance(elem2, dict):
            raise ArgumentRejected(
                f"Constraint type {ctype!r} requires 'element2' object.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        if ctype == "concentric":
            if elem1.get("kind") != "axis" or elem2.get("kind") != "axis":
                raise ArgumentRejected(
                    "concentric constraint requires kind='axis' for both element1 and element2 "
                    "(uses code 2 + Axis:(<cyl_face_nls>); code 3 always fails with E_FAIL).",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )

        value = args.get("value")
        if ctype in DIMENSIONAL_CONSTRAINTS and value is None:
            raise ArgumentRejected(
                f"Constraint type {ctype!r} requires numeric 'value' "
                f"({'mm' if ctype == 'offset' else 'degrees'}).",
                code="BAD_ARGUMENT",
                stage="validate",
            )

        orient_key = args.get("orientation")
        orient_code: int | None = None
        if orient_key is not None:
            ok = str(orient_key).strip().lower()
            if ok not in ORIENTATION_CODES:
                raise ArgumentRejected(
                    f"Unsupported orientation {orient_key!r}; expected aligned, anti_aligned, or undefined.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            orient_code = ORIENTATION_CODES[ok]

        root_product = self.conn.get_active_product()
        ref1 = make_assembly_reference(self.conn, root_product, elem1)
        ref2 = None
        if not is_monary:
            ref2 = make_assembly_reference(self.conn, root_product, elem2)
            if ref1.owner_name != ref2.owner_name:
                raise CodedError(
                    f"Cross-level constraint elements have different owning products "
                    f"('{ref1.owner_name}' vs '{ref2.owner_name}'). Place both instances "
                    "under the same parent Product/sub-assembly.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                    modified=False,
                )

        owner_product = ref1.owner_product
        constraints = owner_product.Connections("CATIAConstraints")
        code = CONSTRAINT_TYPE_CODES[ctype]
        warnings: list[str] = []
        try:
            if is_monary:
                cst = constraints.AddMonoEltCst(code, ref1.reference)
            else:
                cst = constraints.AddBiEltCst(code, ref1.reference, ref2.reference)
            if args.get("name"):
                cst.Name = str(args["name"])
            if ctype in DIMENSIONAL_CONSTRAINTS:
                cst.Dimension.Value = float(value)
            if orient_code is not None and not is_monary:
                cst.Orientation = int(orient_code)
            do_update = bool(args.get("update", True))
            if do_update:
                root_product.Update()
        except Exception as exc:  # noqa: BLE001
            raise self._constraint_failed(f"{ctype} constraint", exc) from exc

        desc = self._describe_constraint(cst)
        dim_readback: float | None = None
        if ctype in DIMENSIONAL_CONSTRAINTS:
            try:
                dim_readback = float(cst.Dimension.Value)
            except Exception:  # noqa: BLE001
                dim_readback = None

        pose_after = self._read_pose_summary(
            root_product, ref2.instance_path if ref2 is not None else ref1.instance_path
        )
        if ctype == "angle" and pose_after is not None and value is not None:
            req_ang = float(value)
            meas_ang = float(pose_after["rotation_about_z_deg"])
            if abs(meas_ang - req_ang) > 0.5 and abs(meas_ang + req_ang) <= 0.5:
                warnings.append(
                    f"ANGLE_SIGN_REVERSED: requested {req_ang} deg, readback rotZ={meas_ang} deg "
                    "(matches CATIA B30/B32 opposite-sign convention on datum planes)."
                )

        self.conn.refresh_display()
        payload: dict[str, Any] = {
            "type": ctype,
            "code": code,
            "owner_product": ref1.owner_name,
            "element1_path": ref1.path,
            "element1_matched": ref1.matched,
            "element2_path": ref2.path if ref2 is not None else None,
            "element2_matched": ref2.matched if ref2 is not None else None,
            "constraint": desc,
            "dimension_readback": dim_readback,
            "pose_after": pose_after,
            "warnings": warnings,
        }
        msg = (
            f"{ctype} constraint '{desc.get('name')}' created "
            f"(code={code}, status={desc.get('status')})"
            + (f" · dim={dim_readback}" if dim_readback is not None else "")
            + (" · " + "; ".join(warnings) if warnings else "")
        )
        return success_result(
            "catia_add_assembly_constraint",
            msg,
            data=payload,
            modified=True,
        )

    def _fix_constraint(self, component_name: str, args: dict[str, Any] | None = None) -> str:
        """Fix (reference) one component via ``CreateReferenceFromName`` (code 0)."""
        opts = args or {}
        elem1 = opts.get("element1") or {"component": component_name, "kind": "component"}
        res = self._add_assembly_constraint({
            "type": "fix",
            "element1": elem1,
            "name": f"Fix.{component_name}",
            "update": bool(opts.get("update", True)),
            "force": bool(opts.get("force", False)),
        })
        data = dict(res["data"])
        data["component"] = str(component_name)
        return success_result(
            "catia_fix_constraint",
            f"Fix constraint applied to '{component_name}' (status={data['constraint']['status']})",
            data=data,
            modified=True,
        )

    def _coincidence_constraint(self, args: dict[str, Any]) -> str:
        elem1 = args.get("element1") or {"component": args["component1"], "kind": "datum", "plane": "xy"}
        elem2 = args.get("element2") or {"component": args["component2"], "kind": "datum", "plane": "xy"}
        res = self._add_assembly_constraint({
            "type": "coincidence",
            "element1": elem1,
            "element2": elem2,
            "orientation": args.get("orientation"),
            "update": bool(args.get("update", True)),
            "force": bool(args.get("force", False)),
        })
        data = dict(res["data"])
        data.update(component1=str(args["component1"]), component2=str(args["component2"]))
        return success_result(
            "catia_coincidence_constraint",
            f"Coincidence constraint created between '{args['component1']}' and '{args['component2']}'",
            data=data,
            modified=True,
        )

    def _offset_constraint(self, args: dict[str, Any]) -> str:
        elem1 = args.get("element1") or {"component": args["component1"], "kind": "datum", "plane": "yz"}
        elem2 = args.get("element2") or {"component": args["component2"], "kind": "datum", "plane": "yz"}
        res = self._add_assembly_constraint({
            "type": "offset",
            "element1": elem1,
            "element2": elem2,
            "value": float(args["offset"]),
            "orientation": args.get("orientation"),
            "update": bool(args.get("update", True)),
            "force": bool(args.get("force", False)),
        })
        data = dict(res["data"])
        data.update(
            component1=str(args["component1"]),
            component2=str(args["component2"]),
            offset=float(args["offset"]),
        )
        return success_result(
            "catia_offset_constraint",
            f"Offset constraint: {args['offset']} mm between '{args['component1']}' and '{args['component2']}'",
            data=data,
            modified=True,
        )

    def _angle_constraint(self, args: dict[str, Any]) -> str:
        elem1 = args.get("element1") or {"component": args["component1"], "kind": "datum", "plane": "yz"}
        elem2 = args.get("element2") or {"component": args["component2"], "kind": "datum", "plane": "yz"}
        res = self._add_assembly_constraint({
            "type": "angle",
            "element1": elem1,
            "element2": elem2,
            "value": float(args["angle"]),
            "orientation": args.get("orientation"),
            "update": bool(args.get("update", True)),
            "force": bool(args.get("force", False)),
        })
        data = dict(res["data"])
        data.update(
            component1=str(args["component1"]),
            component2=str(args["component2"]),
            angle=float(args["angle"]),
        )
        return success_result(
            "catia_angle_constraint",
            f"Angle constraint: {args['angle']} deg between '{args['component1']}' and '{args['component2']}'",
            data=data,
            modified=True,
        )

    def _list_constraints(self) -> str:
        product = self.conn.get_active_product()
        try:
            constraints = product.Connections("CATIAConstraints")
        except Exception as error:  # noqa: BLE001 - reported, not swallowed
            unreadable_payload = {
                "constraints": [],
                "count": None,
                "readable": False,
                "note": (
                    "this build cannot read the constraint collection, so the "
                    "assembly's constraints are UNKNOWN — not zero. "
                    f"Product.Connections('CATIAConstraints') answered: {error}."
                ),
            }
            return success_result(
                "catia_list_constraints",
                "Constraint collection is unreadable on this CATIA build (count unknown).",
                data=unreadable_payload,
                modified=False,
            )

        cst_list = []
        for i in range(1, constraints.Count + 1):
            cst = constraints.Item(i)
            info = {
                "index": i,
                "name": cst.Name,
                "type": cst.Type if hasattr(cst, "Type") else "unknown",
            }
            try:
                info["status"] = "resolved" if cst.Status == 0 else "broken"
            except Exception:
                pass
            cst_list.append(info)

        payload: dict[str, Any] = {
            "constraints": cst_list,
            "count": len(cst_list),
            "readable": True,
        }
        if not cst_list:
            payload["note"] = "the active assembly holds no constraint - an empty list, not a failure"
        return success_result(
            "catia_list_constraints",
            f"{len(cst_list)} constraint(s) in the active assembly.",
            data=payload,
            modified=False,
        )
