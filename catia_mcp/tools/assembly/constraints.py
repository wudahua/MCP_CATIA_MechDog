"""Assembly constraint refusal explanations and read-only constraint listing."""

from __future__ import annotations

import json
import math
import os
from typing import Any

from catia_mcp.colours import hex_of, is_default, read_rgb
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    ComponentNotFound,
    PreconditionRejected,
    operation_result,
    success_result,
)


class AssemblyConstraintsMixin:
    """Constraint methods (refused upfront on B30/B32) for AssemblyTools."""

    _CONSTRAINT_EXPLAIN = (
        "CATIA refused the constraint. Measured on V5-6R2020 B30, three rounds "
        "(2026-10-23, and twice on 2026-11-19 after the second report asked for "
        "the routes the first one suggested), constraints cannot be created "
        "through this automation surface at all:\n"
        "  · AddMonoEltCst returns E_FAIL for EVERY constraint type code 0-13, on "
        "the root product's 'CATIAConstraints' collection and on a child "
        "product's, in an assembly whose part was created in place and in one "
        "built from saved .CATPart files, with the element given as the product, "
        "as its ReferenceProduct, as the root product, and as the Reference the "
        "visible selection returns (Selection.Item(1).Reference - this route "
        "works and had not been tried before);\n"
        "  · the same call WITH THE SAME CODE 0 AND A REFERENCE SUCCEEDS ON A "
        "SKETCH in the same session ('固定的.1' created), so the method, the "
        "argument type and the marshalling are not the problem - the assembly "
        "collection is;\n"
        "  · the workbench is not the problem either: Application.GetWorkbenchId() "
        "answers 'Assembly' with this document active, and StartWorkbench is a "
        "no-op on this build (it returns None for a name that does not exist and "
        "does not change the id even when asked for 'Part Design'), so the older "
        "wording that read its 'OK' as meaningless was right about the return "
        "value and wrong about the reason;\n"
        "  · AddBiEltCst fails the same way (code 2, coincidence, between two "
        "instance references);\n"
        "  · the UI command cannot settle it either: Application.StartCommand "
        "does NOT validate its argument on this build - 'Update', 'Fix', "
        "'CATAssembly.CreateFix' and the nonsense name 'ZzzNoSuchCommand' all "
        "return None and all open a '未知命令' box (measured 2026-11-20, nonsense "
        "name as the control), so the box proves nothing about the command set. "
        "An earlier round read it as 'the commands are not registered' and "
        "pointed at the licence; THAT IS WITHDRAWN - nothing measured here "
        "separates a licence problem from a configuration one, so this reply "
        "does not name a culprit either;\n"
        "  · Product.GenerateConstraints does not exist on the type.\n"
        "What to do instead: place components with absolute transforms. "
        "catia_set_component_transform writes the position directly, which is "
        "how a 24-instance quadcopter assembly was placed with a 5e-7 mm "
        "residual and the 2026-11-19 report's 17 instances at 4.45e-10 mm. The "
        "tree then shows the root as not fixed and nothing moves because of it: "
        "that is not a parameterised assembly, and no tool on this surface can "
        "make it one. Build it from a spec table of transforms instead."
    )

    def _constraint_failed(self, kind: str, exc: Exception) -> RuntimeError:
        return RuntimeError(f"{kind}: {self._CONSTRAINT_EXPLAIN} Original error: {exc}")

    CONSTRAINT_TOOLS = ("catia_fix_constraint", "catia_coincidence_constraint",
                        "catia_offset_constraint", "catia_angle_constraint")

    def _refuse_constraint(self, kind: str, args: dict[str, Any]) -> None:
        """Refuse BEFORE reaching CATIA unless the caller says ``force: true``.

        The 2026-11-20 re-test of 0.3.152 made the point sharply: the tool
        DESCRIPTIONS said "unavailable", and the tools still went to CATIA and
        came back with a bare ``COM_ERROR`` / ``方法 AddMonoEltCst 失败`` - which
        reads like a bad argument or a broken model, not like a machine that
        cannot do it. A caller who did not read the description learns nothing
        from the tenth call that the first one could have told it.

        So the refusal is now a DECISION this server makes, with
        ``modified: false`` (nothing was touched, because CATIA was never asked)
        and the way to re-test written down: ``force: true`` runs the old path
        and reports what CATIA says, which is what to use after a licence or
        configuration change. Three independent measurements are behind it; the
        probe tool re-checks the machine instead of trusting them.
        """
        if args.get("force"):
            return
        raise CodedError(
            f"{kind} constraint: NOT AVAILABLE ON THIS BUILD - refused here, "
            "before CATIA was called, so nothing was changed. Three measurement "
            "rounds on V5-6R2020 B30 (2026-10-23, 2026-11-19 twice, and the "
            "2026-11-20 re-test of 0.3.152) all answer E_FAIL for every route: "
            "all 14 constraint type codes, the root product's collection and a "
            "child's, parts created in place and parts loaded from disk, and the "
            "element given as the component, its ReferenceProduct, the root, or "
            "the Reference from Selection.Item(1).Reference. The same call on a "
            "SKETCH works in the same session and the assembly workbench IS active "
            "(GetWorkbenchId() = 'Assembly'), so the method and the marshalling "
            "are fine and the assembly constraint collection is what refuses. "
            "The UI command cannot narrow it further: StartCommand does not "
            "validate its argument on this build ('Fix', 'CATAssembly.CreateFix' "
            "and a nonsense name all open the same '未知命令' box, measured "
            "2026-11-20), so WHICH LAYER REFUSES IS NOT ESTABLISHED: nothing "
            "here can name a licence or a configuration as the cause. WHAT TO "
            "DO: place "
            "components with catia_set_component_transform from a table of "
            "transforms - that is absolute placement, NOT a parameterised "
            "assembly, and no tool here can make it one. To re-test the machine "
            "after a licence/config change, call "
            "catia_probe_assembly_constraints, or pass force: true to this tool.",
            code="UNSUPPORTED_CAPABILITY", stage="validate", modified=False,
            next_actions=[
                "Use catia_set_component_transform (transform_13 or "
                "rotation_rows + translation) to place the component where the "
                "constraint would have put it - nothing was changed here",
                "Call catia_probe_assembly_constraints once to confirm this "
                "machine's verdict, and paste its 'conclusion' into a bug report",
                "If the licence or the CATIA configuration changed, pass "
                "force: true to let this tool try the real call again",
            ])

    def _fix_constraint(self, component_name: str) -> str:
        """Fix (reference) one component so the assembly is not floating.

        AddMonoEltCst(0, product) fails with E_FAIL on V5-6R2020 B30 unless the
        component is in the selection first - the same "CATIA needs the object
        selected" rule that bites every constraint API. Field case: placing a
        24-instance quadcopter, every transform applied correctly, then the Fix
        constraint refused with '方法 AddMonoEltCst 失败' and took the whole
        script down with it.
        """
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        component = product.Products.Item(component_name)
        selector = self.conn.hso
        try:
            selector.Clear()
            selector.Add(component)
            cst = constraints.AddMonoEltCst(0, component)  # catCstTypeReference
        except Exception as exc:  # noqa: BLE001 - explained below
            raise self._constraint_failed(
                f"Fix constraint on '{component_name}'", exc) from exc
        finally:
            try:
                selector.Clear()
            except Exception:
                pass
        cst.Name = f"Fix.{component_name}"

        self.conn.refresh_display()
        return success_result(
            "catia_fix_constraint",
            f"Fix constraint applied to '{component_name}'",
            data={"component": str(component_name)},
            modified=True,
        )

    def _coincidence_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        comp1 = product.Products.Item(args["component1"])
        comp2 = product.Products.Item(args["component2"])

        try:
            cst = constraints.AddBiEltCst(0, comp1, comp2)  # Coincidence
        except Exception as exc:  # noqa: BLE001 - explained by _constraint_failed
            raise self._constraint_failed("Coincidence constraint", exc) from exc
        self.conn.refresh_display()
        msg = (
            f"Coincidence constraint created between "
            f"'{args['component1']}' and '{args['component2']}'"
        )
        return success_result(
            "catia_coincidence_constraint",
            msg,
            data={"component1": str(args["component1"]), "component2": str(args["component2"])},
            modified=True,
        )

    def _offset_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        comp1 = product.Products.Item(args["component1"])
        comp2 = product.Products.Item(args["component2"])

        try:
            cst = constraints.AddBiEltCst(1, comp1, comp2)  # Offset
            cst.Dimension.Value = args["offset"]
        except Exception as exc:  # noqa: BLE001 - explained by _constraint_failed
            raise self._constraint_failed("Offset constraint", exc) from exc

        self.conn.refresh_display()
        msg = (
            f"Offset constraint: {args['offset']} mm between "
            f"'{args['component1']}' and '{args['component2']}'"
        )
        return success_result(
            "catia_offset_constraint",
            msg,
            data={"component1": str(args["component1"]), "component2": str(args["component2"]), "offset": args["offset"]},
            modified=True,
        )

    def _angle_constraint(self, args: dict[str, Any]) -> str:
        product = self.conn.get_active_product()
        constraints = product.Connections("CATIAConstraints")

        comp1 = product.Products.Item(args["component1"])
        comp2 = product.Products.Item(args["component2"])

        try:
            cst = constraints.AddBiEltCst(2, comp1, comp2)  # Angle
            cst.Dimension.Value = args["angle"]
        except Exception as exc:  # noqa: BLE001 - explained by _constraint_failed
            raise self._constraint_failed("Angle constraint", exc) from exc

        self.conn.refresh_display()
        msg = (
            f"Angle constraint: {args['angle']}° between "
            f"'{args['component1']}' and '{args['component2']}'"
        )
        return success_result(
            "catia_angle_constraint",
            msg,
            data={"component1": str(args["component1"]), "component2": str(args["component2"]), "angle": args["angle"]},
            modified=True,
        )

    def _list_constraints(self) -> str:
        product = self.conn.get_active_product()
        # On B30/B32 the constraint collection is not reachable at all:
        # Product.Connections('CATIAConstraints') raises '方法 Connections 失败'
        # (measured B30 2026-12-12, and the 2026-12-12 B32 report §2.2 again).
        # This used to escape as a bare COM_ERROR, which also answers "before
        # reading that as a bad name, check the session" — about a build where
        # the collection itself is missing. A read-only query has two honest
        # answers and must not merge them: "read it, here they are" and
        # "cannot read it on this build". Returning `count: 0` for the second
        # would say the assembly holds no constraint, which is a claim this
        # tool cannot make (2026-12-12 report §2.4-2 asked for exactly this).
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
                    "Product.Connections('CATIAConstraints') answered: "
                    f"{error}. Assembly constraints are unavailable on this "
                    "environment (AddMonoEltCst E_FAIL on 14 codes), which is "
                    "why the collection cannot be reached; use "
                    "catia_list_components for the placements, which is what a "
                    "table-built assembly actually consists of."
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

        # Same rule, and this one was worse: a full assembly answered with a
        # bare LIST and an empty one with a STRING, so the shape changed twice.
        payload: dict[str, Any] = {"constraints": cst_list, "count": len(cst_list),
                                   "readable": True}
        if not cst_list:
            payload["note"] = ("the active assembly holds no constraint - an empty "
                               "list, not a failure")
        return success_result(
            "catia_list_constraints",
            f"{len(cst_list)} constraint(s) in the active assembly.",
            data=payload,
            modified=False,
        )
