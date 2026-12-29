# -*- coding: utf-8 -*-
"""Guarded L4 in-place parameter & constraint edit tool (``catia_l4_edit_parameter``).

Distilled from CrossCAD-IR Phase 3 Pilots #0–#3:
  1. Pre-write identity & conflict guards (``NotFound``, ``MultipleCandidates``,
     ``ConflictingIdentities``) refuse BEFORE any COM write (``write_called=False``).
  2. Failed regeneration discards unsaved changes when ``discard_on_fail=True``
     and verifies the previous on-disk SHA-256 is byte-identically preserved.
  3. Reload verification (save -> close -> reopen -> readback + inertia) checks
     ``stale`` volume and optional ``expected_volume_mm3`` (``silent_loss_detected``).
"""

from __future__ import annotations

import hashlib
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


def _sha256_file_bytes(path: Path) -> str | None:
    try:
        if path.is_file():
            return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    return None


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


class MeasurementL4EditMixin:
    """Mixin adding ``catia_l4_edit_parameter`` to :class:`MeasurementTools`."""

    def _collect_l4_candidates(
        self,
        *,
        target_kind: str,
        exact_name: str | None,
        pattern: str | None,
    ) -> list[tuple[str, Any, Any]]:
        """Return list of ``(name, current_value, write_handle)`` triples."""
        out: list[tuple[str, Any, Any]] = []
        if target_kind == "assembly_constraint":
            doc = self.conn.active_document
            try:
                product = doc.Product
                cs = product.Connections("CATIAConstraints")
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
            return out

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
        return out

    def _read_part_inertia_dict(self) -> dict[str, Any] | None:
        try:
            raw = self._get_inertia()
            if isinstance(raw, dict) and raw.get("ok") and isinstance(raw.get("data"), dict):
                return raw["data"]
        except Exception:  # noqa: BLE001
            return None
        return None

    def _l4_edit_parameter(self, args: dict[str, Any]) -> dict[str, Any]:
        exact_name = str(args["name"]).strip() if args.get("name") else None
        pattern = str(args["pattern"]).strip() if args.get("pattern") else None
        if not exact_name and not pattern:
            raise ArgumentRejected(
                "Provide either 'name' or 'pattern' to identify the target parameter/constraint.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        if "value" not in args or isinstance(args["value"], bool):
            raise ArgumentRejected(
                "Numeric 'value' is required.", code="BAD_ARGUMENT", stage="validate"
            )
        new_value = args["value"]
        target_kind = str(args.get("target_kind") or "part_parameter").strip().lower()
        if target_kind not in ("part_parameter", "assembly_constraint"):
            raise ArgumentRejected(
                f"Unknown target_kind {target_kind!r}; use 'part_parameter' or 'assembly_constraint'.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        expected_before = (
            float(args["expected_before"])
            if args.get("expected_before") is not None
            else None
        )
        before_tol = float(args.get("before_tol", 1e-3))
        allow_multiple = bool(args.get("allow_multiple", False))
        discard_on_fail = bool(args.get("discard_on_fail", True))
        expect_vol_change = bool(args.get("expect_volume_change", False))
        expected_vol = (
            float(args["expected_volume_mm3"])
            if args.get("expected_volume_mm3") is not None
            else None
        )
        vol_tol = float(args.get("volume_tol_mm3", 1.0))

        self.conn.ensure_connected()
        doc = self.conn.active_document
        doc_full = ""
        try:
            doc_full = str(getattr(doc, "FullName", "") or "")
        except Exception:  # noqa: BLE001
            doc_full = ""
        save_target = Path(str(args["file_path"])).expanduser().resolve() if args.get("file_path") else (
            Path(doc_full).resolve() if doc_full and os.path.isabs(doc_full) else None
        )
        has_disk_file = save_target is not None and save_target.is_file()
        verify_reload = bool(args["verify_reload"]) if args.get("verify_reload") is not None else has_disk_file

        triples = self._collect_l4_candidates(
            target_kind=target_kind, exact_name=exact_name, pattern=pattern
        )
        preflight = evaluate_l4_preflight(
            candidates=[(nm, val) for nm, val, _ in triples],
            expected_before=expected_before,
            before_tol=before_tol,
            allow_multiple=allow_multiple,
        )
        initial_sha = _sha256_file_bytes(save_target) if has_disk_file and save_target is not None else None
        if not preflight["ok"]:
            return operation_result(
                tool="catia_l4_edit_parameter",
                ok=False,
                code=preflight["code"],
                message=preflight["message"],
                data={
                    "target_kind": target_kind,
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
                },
                modified=False,
            )

        vol_before: float | None = None
        if target_kind == "part_parameter":
            inert_b = self._read_part_inertia_dict()
            if inert_b and inert_b.get("volume_mm3") is not None:
                vol_before = float(inert_b["volume_mm3"])

        matched_names = [nm for nm, _, _ in triples]
        update_obj = doc.Product if target_kind == "assembly_constraint" else self.conn.get_active_part()

        try:
            for _, _, handle in triples:
                handle.Value = new_value
            update_obj.Update()
        except Exception as exc:  # noqa: BLE001
            preserved = True
            if discard_on_fail and has_disk_file and save_target is not None:
                try:
                    doc.Close()
                except Exception:  # noqa: BLE001
                    pass
                post_disk_sha = _sha256_file_bytes(save_target)
                preserved = (initial_sha is None) or (post_disk_sha == initial_sha)
            return operation_result(
                tool="catia_l4_edit_parameter",
                ok=False,
                code="L4_REGEN_FAILED",
                message=(
                    f"Regeneration failed after writing {matched_names} = {new_value}: {exc}"
                    + (" (dirty document closed; previous file preserved)." if discard_on_fail and preserved else ".")
                ),
                data={
                    "target_kind": target_kind,
                    "matched_names": matched_names,
                    "candidate_count": len(triples),
                    "readback_before": preflight["readback_before"],
                    "write_called": True,
                    "write_call_count": len(triples),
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

        reloaded = False
        post_sha: str | None = None
        if verify_reload and save_target is not None:
            save_target.parent.mkdir(parents=True, exist_ok=True)
            same_path = bool(doc_full) and os.path.normcase(os.path.abspath(doc_full)) == os.path.normcase(str(save_target))
            if same_path:
                doc.Save()
            else:
                doc.SaveAs(str(save_target))
            doc.Close()
            post_sha = _sha256_file_bytes(save_target)
            self.conn.documents.Open(str(save_target))
            reloaded = True

        # Post-reload readback & volume verification
        after_triples = self._collect_l4_candidates(
            target_kind=target_kind, exact_name=exact_name, pattern=pattern
        )
        readback_after = after_triples[0][1] if after_triples else None
        vol_after: float | None = None
        area_after: float | None = None
        cog_after: dict[str, Any] | None = None
        if target_kind == "part_parameter":
            inert_a = self._read_part_inertia_dict()
            if inert_a:
                if inert_a.get("volume_mm3") is not None:
                    vol_after = float(inert_a["volume_mm3"])
                if inert_a.get("area_mm2") is not None:
                    area_after = float(inert_a["area_mm2"])
                cog_after = inert_a.get("center_of_gravity_mm")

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
                    f"{matched_names} to {new_value}."
                ),
                data={
                    "target_kind": target_kind,
                    "matched_names": matched_names,
                    "candidate_count": len(triples),
                    "readback_before": preflight["readback_before"],
                    "readback_after": readback_after,
                    "write_called": True,
                    "write_call_count": len(triples),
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
        payload = {
            "target_kind": target_kind,
            "matched_names": matched_names,
            "candidate_count": len(triples),
            "readback_before": preflight["readback_before"],
            "readback_after": readback_after,
            "write_called": True,
            "write_call_count": len(triples),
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

        msg = (
            f"L4 edit verified for {matched_names}: {preflight['readback_before']} -> {readback_after}"
            + (f" (reloaded, V={vol_after:.4f} mm3)." if reloaded and vol_after is not None
               else (" (reloaded)." if reloaded else "."))
        )
        return success_result("catia_l4_edit_parameter", msg, data=payload, modified=True)
