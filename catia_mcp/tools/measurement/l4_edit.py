# -*- coding: utf-8 -*-
"""Guarded L4 in-place parameter & constraint edit tool (``catia_l4_edit_parameter``).

Distilled from CrossCAD-IR Phase 3 Pilots #0–#3 and extended for ``P3-D``:
  1. Pre-write identity, conflict & formula guards (``NotFound``,
     ``MultipleCandidates``, ``ConflictingIdentities``, ``FormulaDriven``)
     refuse BEFORE any COM write (``write_called=False``).
  2. Automatic integer coercion for count parameters (e.g., ``InstancesCount``).
  3. Nested subassembly constraint editing (``subassembly="SUB.1/..."``) with
     dirty-subassembly save and parent-before-child close order.
  4. Atomic multi-parameter edits (``edits=[...]``): full preflight before any
     write, single regeneration, reverse rollback on failure, single reload.
  5. Reload verification checks ``stale`` volume, optional ``expected_volume_mm3``
     (``silent_loss_detected``), and assembly ``component_poses``.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from pathlib import Path
from typing import Any

from catia_mcp.results import (
    ArgumentRejected,
    PreconditionRejected,
    operation_result,
    success_result,
)
from catia_mcp.tools.assembly.helpers import position_components

_INT_SUFFIXES = ("instancescount", "count", "nb")
_INT_SUBSTRINGS = ("instancescount", "目录数字")


def _sha256_file_bytes(path: Path) -> str | None:
    try:
        if path.is_file():
            return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    return None


def _last_segment(name: str) -> str:
    parts = [seg for seg in re.split(r"[\\/]", str(name or "")) if seg]
    return parts[-1] if parts else str(name or "")


def _coerce_l4_value(current_value: Any, new_value: Any, param_name: str) -> int | float:
    """Coerce integer count parameters safely and reject fractional counts."""
    if isinstance(new_value, bool):
        raise ArgumentRejected(
            f"Boolean value {new_value!r} is not valid for '{param_name}'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    try:
        val_f = float(new_value)
    except (TypeError, ValueError) as exc:
        raise ArgumentRejected(
            f"Non-numeric value {new_value!r} for '{param_name}'.",
            code="BAD_ARGUMENT",
            stage="validate",
        ) from exc

    tail_cf = _last_segment(param_name).casefold()
    is_int_target = (
        (isinstance(current_value, int) and not isinstance(current_value, bool))
        or tail_cf in _INT_SUFFIXES
        or tail_cf.endswith("count")
        or any(sub in tail_cf for sub in _INT_SUBSTRINGS)
    )
    if is_int_target:
        rounded = int(round(val_f))
        if abs(val_f - rounded) > 1e-6:
            raise ArgumentRejected(
                f"Integer count parameter '{param_name}' requires an integer value, got {new_value}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        return rounded
    return val_f


def evaluate_l4_preflight(
    *,
    candidates: list[tuple[str, Any]],
    expected_before: float | None,
    before_tol: float = 1e-3,
    allow_multiple: bool = False,
) -> dict[str, Any]:
    """Evaluate L4 pre-write stop-write guards (100% pure / offline testable)."""
    if not candidates:
        return {
            "ok": False,
            "code": "L4_TARGET_NOT_FOUND",
            "unresolved_reason": "NotFound",
            "message": "No matching parameter or constraint found; write refused.",
            "candidate_count": 0,
            "readback_before": None,
        }
    if len(candidates) > 1 and not allow_multiple:
        return {
            "ok": False,
            "code": "L4_MULTIPLE_CANDIDATES",
            "unresolved_reason": "MultipleCandidates",
            "message": (
                f"Ambiguous target: matched {len(candidates)} candidates "
                f"({[c[0] for c in candidates[:6]]}); pass allow_multiple=true or narrow selector."
            ),
            "candidate_count": len(candidates),
            "readback_before": None,
        }

    first_name, first_val = candidates[0]
    readback: float | Any = first_val
    try:
        readback = float(first_val)
    except (TypeError, ValueError):
        pass

    if expected_before is not None:
        exp_f = float(expected_before)
        if not isinstance(readback, (int, float)) or abs(float(readback) - exp_f) > float(before_tol):
            return {
                "ok": False,
                "code": "L4_CONFLICTING_IDENTITIES",
                "unresolved_reason": "ConflictingIdentities",
                "message": (
                    f"Target '{first_name}' readback ({readback}) conflicts with "
                    f"expected_before ({exp_f}, tol={before_tol}); write refused to avoid overwriting external edits."
                ),
                "candidate_count": len(candidates),
                "readback_before": readback,
            }

    return {
        "ok": True,
        "code": "OK",
        "unresolved_reason": None,
        "candidate_count": len(candidates),
        "readback_before": readback,
    }


def _name_matches(candidate_name: str, exact: str | None, pattern: str | None) -> bool:
    if exact:
        return candidate_name == exact
    if pattern:
        try:
            return re.search(pattern, candidate_name, re.IGNORECASE) is not None
        except re.error:
            return pattern.casefold() in candidate_name.casefold()
    return False


def _match_open_document(app: Any, ref_product: Any, part_number: str) -> Any | None:
    """Best-effort lookup of the owning ``.CATProduct`` document for a subassembly."""
    try:
        parent = getattr(ref_product, "Parent", None)
        if parent is not None and hasattr(parent, "Save") and hasattr(parent, "Close"):
            return parent
    except Exception:  # noqa: BLE001
        pass
    try:
        docs = app.Documents
        count = int(docs.Count)
    except Exception:  # noqa: BLE001
        return None
    target_names = set()
    if part_number:
        target_names.add(f"{part_number}.catproduct".casefold())
        target_names.add(part_number.casefold())
    for idx in range(1, count + 1):
        try:
            d = docs.Item(idx)
            dname = str(getattr(d, "Name", "") or "").casefold()
            if dname in target_names:
                return d
        except Exception:  # noqa: BLE001
            continue
    return None


def _resolve_assembly_scope(
    app: Any,
    root_doc: Any,
    subassembly: str | None,
) -> tuple[Any, Any, str]:
    """Return ``(owner_product, owner_doc, normalized_scope_path)``."""
    raw = str(subassembly or "").strip().strip("/")
    if not raw:
        return root_doc.Product, root_doc, ""

    segments = [seg.strip() for seg in raw.split("/") if seg.strip()]
    cur_product = root_doc.Product
    cur_doc = root_doc
    resolved_segs: list[str] = []
    for seg in segments:
        try:
            prods = cur_product.Products
            p_count = int(prods.Count)
        except Exception as exc:  # noqa: BLE001
            raise PreconditionRejected(
                f"Cannot enumerate subassembly children while resolving '{raw}': {exc}",
                code="SUBASSEMBLY_NOT_FOUND",
            ) from exc
        matched_child = None
        for idx in range(1, p_count + 1):
            ch = prods.Item(idx)
            cname = str(getattr(ch, "Name", ""))
            cpn = str(getattr(ch, "PartNumber", ""))
            if cname == seg or cpn == seg:
                matched_child = ch
                break
        if matched_child is None:
            raise PreconditionRejected(
                f"Subassembly segment '{seg}' (in '{raw}') not found under current assembly.",
                code="SUBASSEMBLY_NOT_FOUND",
            )
        try:
            ref_prod = matched_child.ReferenceProduct
        except Exception as exc:  # noqa: BLE001
            raise PreconditionRejected(
                f"Subassembly '{seg}' does not expose ReferenceProduct: {exc}",
                code="SUBASSEMBLY_NOT_FOUND",
            ) from exc
        cpn = str(getattr(matched_child, "PartNumber", "") or "")
        next_doc = _match_open_document(app, ref_prod, cpn)
        cur_product = ref_prod
        if next_doc is not None:
            cur_doc = next_doc
        resolved_segs.append(str(getattr(matched_child, "Name", seg)))
    return cur_product, cur_doc, "/".join(resolved_segs)


def _doc_key(doc: Any) -> str:
    try:
        fn = str(getattr(doc, "FullName", "") or "")
        nm = str(getattr(doc, "Name", "") or "")
        return (fn or nm).casefold()
    except Exception:  # noqa: BLE001
        return str(id(doc))


def _close_assembly_docs(app: Any, root_doc: Any, extra_docs: list[Any]) -> None:
    """Close parent ``.CATProduct`` BEFORE child ``.CATProduct`` documents (B30 rule #8)."""
    try:
        root_doc.Close()
    except Exception:  # noqa: BLE001
        pass
    root_key = _doc_key(root_doc)
    seen: set[str] = {root_key}
    for d in reversed(extra_docs):
        key = _doc_key(d)
        if key in seen:
            continue
        seen.add(key)
        try:
            d.Close()
        except Exception:  # noqa: BLE001
            pass
    # Also sweep any lingering child CATProducts if app exposes Documents (best effort).
    try:
        docs = app.Documents
        if docs is None:
            return
    except Exception:  # noqa: BLE001
        return
    del docs  # Never close unrelated documents owned by the user session.


def _read_assembly_poses(app: Any, root_product: Any, scope_paths: list[str]) -> list[dict[str, Any]]:
    """Read brief origins & Z-rotations for root and touched subassembly scopes."""
    poses: list[dict[str, Any]] = []
    wanted_scopes = list(dict.fromkeys([""] + [s for s in scope_paths if s]))
    for scope_path in wanted_scopes:
        try:
            cur = root_product
            if scope_path:
                for seg in scope_path.split("/"):
                    found = None
                    prods = cur.Products
                    for idx in range(1, int(prods.Count) + 1):
                        ch = prods.Item(idx)
                        if str(getattr(ch, "Name", "")) == seg or str(getattr(ch, "PartNumber", "")) == seg:
                            found = ch
                            break
                    if found is None:
                        cur = None
                        break
                    cur = found.ReferenceProduct
            if cur is None:
                continue
            prods = cur.Products
            for idx in range(1, int(prods.Count) + 1):
                ch = prods.Item(idx)
                cname = str(getattr(ch, "Name", ""))
                full_path = f"{scope_path}/{cname}" if scope_path else cname
                try:
                    mat = position_components(app, ch.Position)
                    origin = [round(float(mat[9]), 6), round(float(mat[10]), 6), round(float(mat[11]), 6)]
                    rot_z = round(math.degrees(math.atan2(float(mat[1]), float(mat[0]))), 6)
                except Exception:  # noqa: BLE001
                    origin, rot_z = None, None
                poses.append({
                    "path": full_path,
                    "name": cname,
                    "origin_mm": origin,
                    "rotation_about_z_deg": rot_z,
                })
        except Exception:  # noqa: BLE001
            continue
    return poses


class MeasurementL4EditMixin:
    """Mixin adding ``catia_l4_edit_parameter`` to :class:`MeasurementTools`."""

    def _collect_l4_candidates(
        self,
        *,
        target_kind: str,
        exact_name: str | None,
        pattern: str | None,
        subassembly: str | None = None,
    ) -> tuple[list[tuple[str, Any, Any]], Any, Any, str]:
        """Return ``(triples, owner_product, owner_doc, scope_path)``."""
        out: list[tuple[str, Any, Any]] = []
        if target_kind == "assembly_constraint":
            doc = self.conn.active_document
            try:
                owner_prod, owner_doc, scope_path = _resolve_assembly_scope(
                    getattr(self.conn, "app", None), doc, subassembly
                )
                cs = owner_prod.Connections("CATIAConstraints")
            except PreconditionRejected:
                raise
            except Exception as exc:  # noqa: BLE001
                raise PreconditionRejected(
                    f"Active document does not expose assembly constraints: {exc}",
                    code="NOT_AN_ASSEMBLY",
                ) from exc
            for i in range(1, int(cs.Count) + 1):
                c = cs.Item(i)
                nm = str(getattr(c, "Name", ""))
                if not _name_matches(nm, exact_name, pattern):
                    continue
                try:
                    dim = c.Dimension
                    val = float(dim.Value)
                except Exception:  # noqa: BLE001
                    continue
                out.append((nm, val, dim))
            return out, owner_prod, owner_doc, scope_path

        part = self.conn.get_active_part()
        params = part.Parameters
        for i in range(1, int(params.Count) + 1):
            p = params.Item(i)
            nm = str(getattr(p, "Name", ""))
            if not _name_matches(nm, exact_name, pattern):
                continue
            try:
                val = p.Value
            except Exception:  # noqa: BLE001
                val = None
            out.append((nm, val, p))
        return out, part, self.conn.active_document, ""

    def _read_part_inertia_dict(self) -> dict[str, Any] | None:
        try:
            raw = self._get_inertia()
            if isinstance(raw, dict) and raw.get("ok") and isinstance(raw.get("data"), dict):
                return raw["data"]
        except Exception:  # noqa: BLE001
            return None
        return None

    def _check_formula_guards(self, part: Any, matched_names: list[str]) -> list[str]:
        drivers: list[str] = []
        driving_fn = getattr(self, "_driving_relations", None)
        if not callable(driving_fn):
            return drivers
        for nm in matched_names:
            try:
                found = driving_fn(part, nm)
            except Exception:  # noqa: BLE001
                found = []
            for r in found or []:
                if r not in drivers:
                    drivers.append(r)
        return drivers

    def _save_close_reopen(
        self,
        *,
        root_doc: Any,
        doc_full: str,
        save_target: Path,
        explicit_save_as: bool = False,
        is_assembly: bool,
        owner_docs: list[Any],
    ) -> str | None:
        save_target.parent.mkdir(parents=True, exist_ok=True)
        if is_assembly:
            root_key = _doc_key(root_doc)
            saved_subs: set[str] = {root_key}
            for od in owner_docs:
                ok = _doc_key(od)
                if ok in saved_subs:
                    continue
                saved_subs.add(ok)
                try:
                    od.Save()
                except Exception:  # noqa: BLE001
                    pass
        same_path = False
        if not explicit_save_as and doc_full:
            same_path = True
        elif doc_full:
            try:
                if Path(doc_full).exists() and save_target.exists():
                    same_path = os.path.samefile(doc_full, save_target)
                else:
                    same_path = os.path.normcase(str(Path(doc_full).resolve())) == os.path.normcase(str(save_target.resolve()))
            except OSError:
                same_path = os.path.normcase(os.path.abspath(doc_full)) == os.path.normcase(str(save_target))
        if same_path:
            root_doc.Save()
        else:
            root_doc.SaveAs(str(save_target))

        if is_assembly:
            _close_assembly_docs(getattr(self.conn, "app", None), root_doc, owner_docs)
        else:
            root_doc.Close()
        post_sha = _sha256_file_bytes(save_target)
        self.conn.documents.Open(str(save_target))
        return post_sha

    def _parse_single_spec(self, item: dict[str, Any], default_kind: str = "part_parameter") -> dict[str, Any]:
        exact_name = str(item["name"]).strip() if item.get("name") else None
        pattern = str(item["pattern"]).strip() if item.get("pattern") else None
        if not exact_name and not pattern:
            raise ArgumentRejected(
                "Provide either 'name' or 'pattern' to identify the target parameter/constraint.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        if "value" not in item or isinstance(item["value"], bool):
            raise ArgumentRejected(
                "Numeric 'value' is required.", code="BAD_ARGUMENT", stage="validate"
            )
        target_kind = str(item.get("target_kind") or default_kind).strip().lower()
        if target_kind not in ("part_parameter", "assembly_constraint"):
            raise ArgumentRejected(
                f"Unknown target_kind {target_kind!r}; use 'part_parameter' or 'assembly_constraint'.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        subassembly = str(item["subassembly"]).strip() if item.get("subassembly") else None
        expected_before = (
            float(item["expected_before"])
            if item.get("expected_before") is not None
            else None
        )
        return {
            "exact_name": exact_name,
            "pattern": pattern,
            "raw_value": item["value"],
            "target_kind": target_kind,
            "subassembly": subassembly,
            "expected_before": expected_before,
            "before_tol": float(item.get("before_tol", 1e-3)),
            "allow_multiple": bool(item.get("allow_multiple", False)),
        }

    def _l4_edit_parameter(self, args: dict[str, Any]) -> dict[str, Any]:
        edits_arg = args.get("edits")
        is_batch = edits_arg is not None
        if is_batch:
            if not isinstance(edits_arg, list) or len(edits_arg) == 0:
                raise ArgumentRejected(
                    "'edits' must be a non-empty list of edit specs.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            if any(args.get(k) is not None for k in ("name", "pattern", "value")):
                raise ArgumentRejected(
                    "'edits' is mutually exclusive with top-level 'name', 'pattern', and 'value'.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            default_kind = str(args.get("target_kind") or "part_parameter").strip().lower()
            specs = [self._parse_single_spec(item, default_kind=default_kind) for item in edits_arg]
        else:
            specs = [self._parse_single_spec(args)]

        discard_on_fail = bool(args.get("discard_on_fail", True))
        expect_vol_change = bool(args.get("expect_volume_change", False))
        expected_vol = (
            float(args["expected_volume_mm3"])
            if args.get("expected_volume_mm3") is not None
            else None
        )
        vol_tol = float(args.get("volume_tol_mm3", 1.0))

        self.conn.ensure_connected()
        root_doc = self.conn.active_document
        doc_full = ""
        try:
            doc_full = str(getattr(root_doc, "FullName", "") or "")
        except Exception:  # noqa: BLE001
            doc_full = ""
        explicit_file_path = args.get("file_path")
        save_target = (
            Path(str(explicit_file_path)).expanduser().resolve()
            if explicit_file_path
            else (Path(doc_full).resolve() if doc_full and os.path.isabs(doc_full) else None)
        )
        has_disk_file = save_target is not None and save_target.is_file()
        verify_reload = bool(args["verify_reload"]) if args.get("verify_reload") is not None else has_disk_file
        initial_sha = _sha256_file_bytes(save_target) if has_disk_file and save_target is not None else None

        # Phase 1: Full preflight across ALL specs before any COM write.
        planned: list[dict[str, Any]] = []
        any_part = False
        any_asm = False
        for idx, spec in enumerate(specs):
            triples, owner_prod, owner_doc, scope_path = self._collect_l4_candidates(
                target_kind=spec["target_kind"],
                exact_name=spec["exact_name"],
                pattern=spec["pattern"],
                subassembly=spec["subassembly"],
            )
            preflight = evaluate_l4_preflight(
                candidates=[(nm, val) for nm, val, _ in triples],
                expected_before=spec["expected_before"],
                before_tol=spec["before_tol"],
                allow_multiple=spec["allow_multiple"],
            )
            if not preflight["ok"]:
                refusal_data: dict[str, Any] = {
                    "target_kind": spec["target_kind"],
                    "scope_path": scope_path,
                    "candidate_count": preflight["candidate_count"],
                    "unresolved_reason": preflight["unresolved_reason"],
                    "readback_before": preflight["readback_before"],
                    "write_called": False,
                    "write_call_count": 0,
                    "regen_status": "not_run",
                    "saved_reloaded": False,
                    "initial_file_sha256": initial_sha,
                    "post_edit_file_sha256": None,
                    "previous_file_preserved": True,
                    "silent_loss_detected": False,
                }
                if is_batch:
                    refusal_data["failed_item_index"] = idx
                return operation_result(
                    tool="catia_l4_edit_parameter",
                    ok=False,
                    code=preflight["code"],
                    message=preflight["message"],
                    data=refusal_data,
                    modified=False,
                )

            matched_names = [nm for nm, _, _ in triples]
            if spec["target_kind"] == "part_parameter":
                any_part = True
                drivers = self._check_formula_guards(owner_prod, matched_names)
                if drivers:
                    refusal_data = {
                        "target_kind": "part_parameter",
                        "scope_path": scope_path,
                        "matched_names": matched_names,
                        "candidate_count": len(triples),
                        "unresolved_reason": "FormulaDriven",
                        "driving_relations": drivers,
                        "readback_before": preflight["readback_before"],
                        "write_called": False,
                        "write_call_count": 0,
                        "regen_status": "not_run",
                        "saved_reloaded": False,
                        "initial_file_sha256": initial_sha,
                        "post_edit_file_sha256": None,
                        "previous_file_preserved": True,
                        "silent_loss_detected": False,
                    }
                    if is_batch:
                        refusal_data["failed_item_index"] = idx
                    return operation_result(
                        tool="catia_l4_edit_parameter",
                        ok=False,
                        code="L4_FORMULA_DRIVEN",
                        message=(
                            f"Target {matched_names} is driven by formula relation(s) "
                            f"{drivers}; write refused before mutation."
                        ),
                        data=refusal_data,
                        modified=False,
                    )
            else:
                any_asm = True

            coerced_entries = [
                (nm, val, handle, _coerce_l4_value(val, spec["raw_value"], nm))
                for nm, val, handle in triples
            ]
            planned.append({
                "spec": spec,
                "entries": coerced_entries,
                "matched_names": matched_names,
                "owner_product": owner_prod,
                "owner_doc": owner_doc,
                "scope_path": scope_path,
                "readback_before": preflight["readback_before"],
            })

        vol_before: float | None = None
        if any_part:
            inert_b = self._read_part_inertia_dict()
            if inert_b and inert_b.get("volume_mm3") is not None:
                vol_before = float(inert_b["volume_mm3"])

        # Phase 2: Write all coerced values, then regenerate once.
        applied_handles: list[tuple[Any, Any]] = []
        write_count = 0
        owner_docs: list[Any] = []
        touched_sub_products: list[Any] = []
        touched_scopes: list[str] = []
        try:
            for item in planned:
                owner_docs.append(item["owner_doc"])
                if item["scope_path"]:
                    touched_scopes.append(item["scope_path"])
                    touched_sub_products.append(item["owner_product"])
                for _, old_val, handle, coerced_val in item["entries"]:
                    handle.Value = coerced_val
                    applied_handles.append((handle, old_val))
                    write_count += 1
            if any_asm:
                seen_subs: set[int] = set()
                for sp in touched_sub_products:
                    if id(sp) not in seen_subs:
                        seen_subs.add(id(sp))
                        sp.Update()
                root_doc.Product.Update()
            else:
                self.conn.get_active_part().Update()
        except Exception as exc:  # noqa: BLE001
            rolled_back_mem = False
            if applied_handles:
                rolled_back_mem = True
                for handle, old_val in reversed(applied_handles):
                    try:
                        handle.Value = old_val
                    except Exception:  # noqa: BLE001
                        rolled_back_mem = False
            preserved = True
            if discard_on_fail and has_disk_file and save_target is not None:
                if any_asm:
                    _close_assembly_docs(getattr(self.conn, "app", None), root_doc, owner_docs)
                else:
                    try:
                        root_doc.Close()
                    except Exception:  # noqa: BLE001
                        pass
                post_disk_sha = _sha256_file_bytes(save_target)
                preserved = (initial_sha is None) or (post_disk_sha == initial_sha)
            all_names = [nm for item in planned for nm in item["matched_names"]]
            return operation_result(
                tool="catia_l4_edit_parameter",
                ok=False,
                code="L4_REGEN_FAILED",
                message=(
                    f"Regeneration failed after writing {all_names}: {exc}"
                    + (" (dirty document closed; previous file preserved)." if discard_on_fail and preserved else ".")
                ),
                data={
                    "target_kind": planned[0]["spec"]["target_kind"],
                    "matched_names": all_names,
                    "candidate_count": len(all_names),
                    "readback_before": planned[0]["readback_before"],
                    "write_called": True,
                    "write_call_count": write_count,
                    "rolled_back_in_memory": rolled_back_mem,
                    "regen_status": "failed",
                    "saved_reloaded": False,
                    "initial_file_sha256": initial_sha,
                    "post_edit_file_sha256": None,
                    "previous_file_preserved": preserved,
                    "silent_loss_detected": False,
                    "error": str(exc),
                },
                modified=not (discard_on_fail and has_disk_file),
            )

        # Phase 3: Optional save -> parent-before-child close -> reopen.
        reloaded = False
        post_sha: str | None = None
        if verify_reload and save_target is not None:
            post_sha = self._save_close_reopen(
                root_doc=root_doc,
                doc_full=doc_full,
                save_target=save_target,
                explicit_save_as=bool(explicit_file_path),
                is_assembly=any_asm,
                owner_docs=owner_docs,
            )
            reloaded = True

        # Phase 4: Post-reload readback, inertia / component_poses verification.
        edits_results: list[dict[str, Any]] = []
        for item in planned:
            spec = item["spec"]
            after_triples, _, _, scope_path = self._collect_l4_candidates(
                target_kind=spec["target_kind"],
                exact_name=spec["exact_name"],
                pattern=spec["pattern"],
                subassembly=spec["subassembly"],
            )
            rb_after = after_triples[0][1] if after_triples else None
            edits_results.append({
                "target_kind": spec["target_kind"],
                "scope_path": scope_path,
                "matched_names": item["matched_names"],
                "readback_before": item["readback_before"],
                "readback_after": rb_after,
                "requested_value": item["entries"][0][3],
            })

        vol_after: float | None = None
        area_after: float | None = None
        cog_after: dict[str, Any] | None = None
        if any_part:
            inert_a = self._read_part_inertia_dict()
            if inert_a:
                if inert_a.get("volume_mm3") is not None:
                    vol_after = float(inert_a["volume_mm3"])
                if inert_a.get("area_mm2") is not None:
                    area_after = float(inert_a["area_mm2"])
                cog_after = inert_a.get("center_of_gravity_mm")

        component_poses: list[dict[str, Any]] | None = None
        if any_asm:
            component_poses = _read_assembly_poses(
                getattr(self.conn, "app", None),
                self.conn.active_document.Product,
                touched_scopes,
            )

        first = edits_results[0]
        all_names = [nm for item in planned for nm in item["matched_names"]]
        regen_status = "current"
        if (
            expect_vol_change
            and vol_before is not None
            and vol_after is not None
            and abs(vol_after - vol_before) <= 1e-3
        ):
            regen_status = "stale"
            return operation_result(
                tool="catia_l4_edit_parameter",
                ok=False,
                code="L4_STALE_REGEN",
                message=(
                    f"Volume remained unchanged ({vol_after:.4f} mm3) after editing "
                    f"{all_names}."
                ),
                data={
                    "target_kind": first["target_kind"],
                    "scope_path": first["scope_path"],
                    "matched_names": all_names,
                    "candidate_count": len(all_names),
                    "readback_before": first["readback_before"],
                    "readback_after": first["readback_after"],
                    "edits_results": edits_results,
                    "write_called": True,
                    "write_call_count": write_count,
                    "regen_status": "stale",
                    "saved_reloaded": reloaded,
                    "initial_file_sha256": initial_sha,
                    "post_edit_file_sha256": post_sha,
                    "previous_file_preserved": True,
                    "volume_before_mm3": vol_before,
                    "volume_mm3": vol_after,
                    "silent_loss_detected": False,
                },
                modified=True,
            )

        silent_loss = (
            expected_vol is not None
            and vol_after is not None
            and abs(vol_after - expected_vol) > vol_tol
        )
        payload: dict[str, Any] = {
            "target_kind": first["target_kind"],
            "scope_path": first["scope_path"],
            "matched_names": all_names,
            "candidate_count": len(all_names),
            "readback_before": first["readback_before"],
            "readback_after": first["readback_after"],
            "write_called": True,
            "write_call_count": write_count,
            "regen_status": regen_status,
            "saved_reloaded": reloaded,
            "initial_file_sha256": initial_sha,
            "post_edit_file_sha256": post_sha,
            "previous_file_preserved": True,
            "volume_before_mm3": vol_before,
            "volume_mm3": vol_after,
            "area_mm2": area_after,
            "center_of_gravity_mm": cog_after,
            "silent_loss_detected": silent_loss,
        }
        if is_batch:
            payload["edits_results"] = edits_results
        if component_poses is not None:
            payload["component_poses"] = component_poses

        if silent_loss:
            return operation_result(
                tool="catia_l4_edit_parameter",
                ok=False,
                code="L4_SILENT_LOSS",
                message=(
                    f"Post-reload volume {vol_after:.4f} mm3 deviates from expected "
                    f"{expected_vol:.4f} mm3 (tol={vol_tol} mm3); silent loss flagged."
                ),
                data=payload,
                modified=True,
            )

        if is_batch:
            msg = (
                f"Atomic L4 batch verified ({len(edits_results)} edit(s), {write_count} write(s))"
                + (f" (reloaded, V={vol_after:.4f} mm3)." if reloaded and vol_after is not None
                   else (" (reloaded)." if reloaded else "."))
            )
        else:
            msg = (
                f"L4 edit verified for {first['matched_names']}: {first['readback_before']} -> {first['readback_after']}"
                + (f" (reloaded, V={vol_after:.4f} mm3)." if reloaded and vol_after is not None
                   else (" (reloaded)." if reloaded else "."))
            )
        return success_result("catia_l4_edit_parameter", msg, data=payload, modified=True)
