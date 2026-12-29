# -*- coding: utf-8 -*-
"""Live 6-DOF assembly perturbation probe tool (``catia_probe_assembly_dofs``).

Distilled from CrossCAD-IR Phase 3 Pilot #3: uses VBScript ``GetComponents``,
``SetComponents``, and ``Move.Apply`` (avoiding late-bound ``pywin32`` array
marshaling drops) to test which of the 6 rigid-body DOFs are free or locked
after optionally suppressing one constraint, then restores state in ``finally``.
"""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.results import (
    ArgumentRejected,
    ComponentNotFound,
    PreconditionRejected,
    success_result,
)
from catia_mcp.tools.assembly.helpers import position_components

_SET_POSITION_SCRIPT = (
    "Public Function catia_mcp_set_pos(p, m0, m1, m2, m3, m4, m5, m6, m7, m8, m9, m10, m11)\n"
    "    Dim a(11)\n"
    "    a(0) = CDbl(m0) : a(1) = CDbl(m1) : a(2) = CDbl(m2)\n"
    "    a(3) = CDbl(m3) : a(4) = CDbl(m4) : a(5) = CDbl(m5)\n"
    "    a(6) = CDbl(m6) : a(7) = CDbl(m7) : a(8) = CDbl(m8)\n"
    "    a(9) = CDbl(m9) : a(10) = CDbl(m10) : a(11) = CDbl(m11)\n"
    "    p.SetComponents a\n"
    "    catia_mcp_set_pos = 1\n"
    "End Function\n"
)

_APPLY_MOVE_SCRIPT = (
    "Public Function catia_mcp_apply_move(mv, m0, m1, m2, m3, m4, m5, m6, m7, m8, m9, m10, m11)\n"
    "    Dim a(11)\n"
    "    a(0) = CDbl(m0) : a(1) = CDbl(m1) : a(2) = CDbl(m2)\n"
    "    a(3) = CDbl(m3) : a(4) = CDbl(m4) : a(5) = CDbl(m5)\n"
    "    a(6) = CDbl(m6) : a(7) = CDbl(m7) : a(8) = CDbl(m8)\n"
    "    a(9) = CDbl(m9) : a(10) = CDbl(m10) : a(11) = CDbl(m11)\n"
    "    mv.Apply a\n"
    "    catia_mcp_apply_move = 1\n"
    "End Function\n"
)

DOF_ORDER: tuple[str, ...] = (
    "translation_x",
    "translation_y",
    "translation_z",
    "rotation_x",
    "rotation_y",
    "rotation_z",
)


def set_position_components(app: Any, position: Any, mat12: list[float]) -> None:
    """Write CATIA's 12 placement components via VBScript (avoids pywin32 ByRef bugs)."""
    args = [position] + [float(v) for v in mat12[:12]]
    app.SystemService.Evaluate(_SET_POSITION_SCRIPT, 0, "catia_mcp_set_pos", args)


def apply_move_components(app: Any, move: Any, mat12: list[float]) -> None:
    """Apply a relative 12-float CATIA ``Move.Apply`` transform via VBScript."""
    args = [move] + [float(v) for v in mat12[:12]]
    app.SystemService.Evaluate(_APPLY_MOVE_SCRIPT, 0, "catia_mcp_apply_move", args)


def build_perturbation_matrices(
    translation_mm: float = 10.0,
    rotation_deg: float = 10.0,
) -> dict[str, list[float]]:
    """Build column-major 12-float CATIA ``Move.Apply`` matrices for all 6 DOFs."""
    t = float(translation_mm)
    ang = math.radians(float(rotation_deg))
    ca, sa = math.cos(ang), math.sin(ang)
    return {
        "translation_x": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, t, 0.0, 0.0],
        "translation_y": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, t, 0.0],
        "translation_z": [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, t],
        "rotation_x": [1.0, 0.0, 0.0, 0.0, ca, sa, 0.0, -sa, ca, 0.0, 0.0, 0.0],
        "rotation_y": [ca, 0.0, -sa, 0.0, 1.0, 0.0, sa, 0.0, ca, 0.0, 0.0, 0.0],
        "rotation_z": [ca, sa, 0.0, -sa, ca, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0],
    }


def _rotation_angle_deg(before: list[float], after: list[float]) -> float:
    """Geodesic angle (degrees) between two column-major 3x3 rotation blocks."""
    # R_before = columns [0..2], [3..5], [6..8]; trace(R_before^T @ R_after) = sum_i b[i]*a[i]
    trace = sum(float(before[i]) * float(after[i]) for i in range(9))
    cos_theta = max(-1.0, min(1.0, (trace - 1.0) * 0.5))
    return math.degrees(math.acos(cos_theta))


def classify_dof_probe(
    before_pose: list[float],
    after_pose: list[float],
    dof_name: str,
    *,
    translation_tol_mm: float = 1.0,
    rotation_tol_deg: float = 1.0,
) -> dict[str, Any]:
    """Classify one DOF probe response as free or locked with exact delta."""
    if dof_name.startswith("translation_"):
        axis_idx = 9 + "xyz".index(dof_name[-1])
        delta = abs(float(after_pose[axis_idx]) - float(before_pose[axis_idx]))
        return {
            "delta": round(delta, 6),
            "unit": "mm",
            "free": delta > float(translation_tol_mm),
        }
    if dof_name.startswith("rotation_"):
        delta_deg = _rotation_angle_deg(before_pose, after_pose)
        return {
            "delta": round(delta_deg, 6),
            "unit": "deg",
            "free": delta_deg > float(rotation_tol_deg),
        }
    raise ArgumentRejected(f"Unknown DOF name: {dof_name!r}", code="BAD_ARGUMENT", stage="validate")


class AssemblyDofProbeMixin:
    """Mixin adding ``catia_probe_assembly_dofs`` to :class:`AssemblyTools`."""

    def _find_constraint_for_probe(self, product: Any, target: str) -> Any:
        wanted = target.strip()
        cs = product.Connections("CATIAConstraints")
        count = int(cs.Count)
        exact = None
        for i in range(1, count + 1):
            c = cs.Item(i)
            if str(getattr(c, "Name", "")) == wanted:
                exact = c
                break
        if exact is not None:
            return exact
        # Allow case-insensitive match or substring when unique
        low = wanted.casefold()
        matches = [
            cs.Item(i) for i in range(1, count + 1)
            if low in str(getattr(cs.Item(i), "Name", "")).casefold()
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            names = [str(getattr(c, "Name", "")) for c in matches]
            raise PreconditionRejected(
                f"Constraint selector '{wanted}' is ambiguous ({len(matches)} matches: {names}).",
                code="CONSTRAINT_AMBIGUOUS",
            )
        raise PreconditionRejected(
            f"Constraint '{wanted}' not found in active assembly.",
            code="CONSTRAINT_NOT_FOUND",
        )

    def _probe_assembly_dofs(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_comp_name = str(args.get("component_name") or "").strip()
        if not raw_comp_name:
            raise ArgumentRejected(
                "component_name is required.", code="BAD_ARGUMENT", stage="validate"
            )
        raw_subasm = str(args.get("subassembly") or "").strip().strip("/")
        if not raw_subasm and "/" in raw_comp_name:
            parts = [seg.strip() for seg in raw_comp_name.strip("/").split("/") if seg.strip()]
            raw_subasm = "/".join(parts[:-1])
            comp_name = parts[-1]
        else:
            comp_name = raw_comp_name

        translation_mm = float(args.get("translation_mm", 10.0))
        rotation_deg = float(args.get("rotation_deg", 10.0))
        translation_tol_mm = float(args.get("translation_tol_mm", 1.0))
        rotation_tol_deg = float(args.get("rotation_tol_deg", 1.0))
        for label, val in (
            ("translation_mm", translation_mm),
            ("rotation_deg", rotation_deg),
            ("translation_tol_mm", translation_tol_mm),
            ("rotation_tol_deg", rotation_tol_deg),
        ):
            if val <= 0.0:
                raise ArgumentRejected(
                    f"{label} must be > 0, got {val}.", code="BAD_ARGUMENT", stage="validate"
                )
        suppress_name = args.get("suppress_constraint")
        restore = bool(args.get("restore", True))

        self.conn.ensure_connected()
        app = self.conn.app
        doc = self.conn.active_document
        if not self._is_product_document(doc):
            raise PreconditionRejected(
                "Active document is not an assembly (.CATProduct).",
                code="NOT_AN_ASSEMBLY",
            )
        root_product = doc.Product
        target_product = root_product
        resolved_scope_segs: list[str] = []
        if raw_subasm:
            for seg in raw_subasm.split("/"):
                prods_cur = target_product.Products
                sub_child = None
                for i in range(1, int(prods_cur.Count) + 1):
                    ch = prods_cur.Item(i)
                    if str(getattr(ch, "Name", "")) == seg or str(getattr(ch, "PartNumber", "")) == seg:
                        sub_child = ch
                        break
                if sub_child is None:
                    raise PreconditionRejected(
                        f"Subassembly '{seg}' (in '{raw_subasm}') not found in active assembly.",
                        code="SUBASSEMBLY_NOT_FOUND",
                    )
                target_product = sub_child.ReferenceProduct
                resolved_scope_segs.append(str(getattr(sub_child, "Name", seg)))
        scope_path = "/".join(resolved_scope_segs)
        is_nested = bool(scope_path)

        prods = target_product.Products
        comp = None
        for i in range(1, int(prods.Count) + 1):
            ch = prods.Item(i)
            cname = str(getattr(ch, "Name", ""))
            cpn = str(getattr(ch, "PartNumber", ""))
            if cname == comp_name or cpn == comp_name:
                comp = ch
                break
        if comp is None:
            raise ComponentNotFound(
                f"Component '{comp_name}' not found in "
                + (f"subassembly '{scope_path}'." if scope_path else "active assembly.")
            )

        resolved_name = str(getattr(comp, "Name", comp_name))
        initial_pose = position_components(app, comp.Position)
        initial_origin = [round(initial_pose[9], 6), round(initial_pose[10], 6), round(initial_pose[11], 6)]

        cst = None
        suppressed_resolved: str | None = None
        was_active = True
        matrices = build_perturbation_matrices(translation_mm=translation_mm, rotation_deg=rotation_deg)
        dof_table: dict[str, dict[str, Any]] = {}
        free_dofs: list[str] = []
        locked_dofs: list[str] = []
        reset_origin = list(initial_origin)
        reset_max_err_mm = 0.0

        def _update_scope() -> None:
            target_product.Update()
            if is_nested:
                root_product.Update()

        try:
            if suppress_name:
                cst = self._find_constraint_for_probe(target_product, str(suppress_name))
                suppressed_resolved = str(getattr(cst, "Name", suppress_name))
                try:
                    was_active = not bool(cst.IsInactive())
                except Exception:  # noqa: BLE001
                    was_active = True
                if was_active:
                    cst.Deactivate()
                    _update_scope()

            for dof_name in DOF_ORDER:
                set_position_components(app, comp.Position, initial_pose)
                _update_scope()
                before_pose = position_components(app, comp.Position)
                apply_move_components(app, comp.Move, matrices[dof_name])
                _update_scope()
                after_pose = position_components(app, comp.Position)
                entry = classify_dof_probe(
                    before_pose,
                    after_pose,
                    dof_name,
                    translation_tol_mm=translation_tol_mm,
                    rotation_tol_deg=rotation_tol_deg,
                )
                dof_table[dof_name] = entry
                (free_dofs if entry["free"] else locked_dofs).append(dof_name)
        finally:
            if restore:
                if cst is not None and was_active:
                    try:
                        cst.Activate()
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    set_position_components(app, comp.Position, initial_pose)
                    _update_scope()
                    after_restore = position_components(app, comp.Position)
                    reset_origin = [
                        round(after_restore[9], 6),
                        round(after_restore[10], 6),
                        round(after_restore[11], 6),
                    ]
                    reset_max_err_mm = round(
                        max(abs(after_restore[k] - initial_pose[k]) for k in (9, 10, 11)), 6
                    )
                except Exception:  # noqa: BLE001
                    pass

        msg = (
            f"Probed 6 DOFs for '{resolved_name}'"
            + (f" in '{scope_path}'" if scope_path else "")
            + (f" (suppressed '{suppressed_resolved}')" if suppressed_resolved else "")
            + f": free={free_dofs or 'none'}, locked={len(locked_dofs)}"
            + (f", restored (max err {reset_max_err_mm:.4f} mm)." if restore else " (left perturbed).")
        )
        return success_result(
            "catia_probe_assembly_dofs",
            msg,
            data={
                "component": resolved_name,
                "scope_path": scope_path,
                "suppressed_constraint": suppressed_resolved,
                "free_dofs": free_dofs,
                "locked_dofs": locked_dofs,
                "dof_count": len(free_dofs),
                "dofs": dof_table,
                "initial_origin_mm": initial_origin,
                "reset_origin_mm": reset_origin,
                "reset_max_err_mm": reset_max_err_mm,
                "restored": restore,
            },
            modified=not restore,
        )
