"""Assembly COM helpers and module-level placement/reference utilities."""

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



# `Position.GetComponents` fills 12 by-ref slots; pywin32 cannot call that
# directly (it fails with "方法 GetComponents 失败"), so it goes through
# SystemService.Evaluate, which is also how the other array reads work here.
POSITION_SCRIPT = (
    "Public Function position_components(p)\n"
    "    Dim a(11)\n"
    "    p.GetComponents a\n"
    "    position_components = a\n"
    "End Function\n"
)


def position_components(app: Any, position: Any) -> list[float]:
    """CATIA's 12 placement numbers: three basis vectors, then the origin."""
    raw = app.SystemService.Evaluate(POSITION_SCRIPT, 0, "position_components",
                                     [position])
    return [float(value) for value in raw]


# Every pose read is one Evaluate call, and one Evaluate call costs ~86 ms on
# B30 (measured 2026-10-28: 10 instances = 866 ms of components_doc_ms). For a
# 70-instance assembly that is the 5 036 ms an acceptance report measured as
# 90.5 % of the reply's whole overhead block - five seconds spent asking CATIA
# seventy times for twelve numbers. The same statements inside ONE script cost a
# fraction of that, exactly like the vertex sweep in 0.3.31.
#
# Layout: out[0 .. 12n-1] poses (12 per component), out[12n .. 13n-1] status
# (1 = read, 0 = CATIA refused for that component). A failed slot is left Empty
# and comes back as None, which the parser maps to 0.0 - the status byte is what
# decides, never the numbers.
POSES_SCRIPT = (
    "Public Function catia_mcp_poses(prods, count)\n"
    "    Dim i, j, out(), a(11)\n"
    "    ReDim out(13 * count - 1)\n"
    "    On Error Resume Next\n"
    "    For i = 1 To count\n"
    "        Err.Clear\n"
    "        prods.Item(i).Position.GetComponents a\n"
    "        out(12 * count + i - 1) = 0\n"
    "        If Err.Number = 0 Then\n"
    "            For j = 0 To 11\n"
    "                out(12 * (i - 1) + j) = a(j)\n"
    "            Next\n"
    "            out(12 * count + i - 1) = 1\n"
    "        End If\n"
    "    Next\n"
    "    catia_mcp_poses = out\n"
    "End Function\n"
)


def batch_positions(app: Any, products: Any,
                    count: int) -> list[list[float] | None] | None:
    """Every child's 12 placement numbers in ONE call; ``None`` per failure.

    Returns ``None`` when the script route is refused, so the caller keeps its
    per-component reader: a number a caller acts on must not depend on whether
    this build accepts CATScript.
    """
    if count <= 0:
        return []
    for attempt in (1, 2):
        try:
            raw = app.SystemService.Evaluate(POSES_SCRIPT, 0, "catia_mcp_poses",
                                             [products, int(count)])
            flat = [float(value) if value is not None else 0.0 for value in raw]
            break
        except Exception:  # noqa: BLE001 - the per-component route still works
            if attempt == 2:
                return None
            continue
    if len(flat) < 13 * count:
        return None
    poses: list[list[float] | None] = []
    for i in range(count):
        ok = flat[12 * count + i] >= 0.5
        poses.append(flat[12 * i:12 * i + 12] if ok else None)
    return poses


def assemblies_referencing(path: str, documents: Any) -> list[dict[str, Any]]:
    """Which OPEN assemblies hold instances of ``path``, and which instances.

    The 2026-11-21 report (P1-11) is the reason this exists: rebuilding a part
    with ``catia_new_part(overwrite=true)`` gives the file a new internal document
    id, and this build resolves an instance by that id - so every instance that
    pointed at the file keeps its pose and throws on ``PartNumber``. The caller
    only found out by listing components afterwards, eight times over.

    Read-only and best-effort by design: an assembly is listed only when at least
    one instance resolved to ``path`` (or when an instance could not be READ at
    all, which is the state this warning is trying to prevent - those are counted
    in ``unreadable`` rather than guessed at). Scope is the documents open in this
    session; a closed .CATProduct cannot be inspected without opening it.

    The document-type check is the AssemblyTools one, not a fourth copy of it: the
    three copies that already exist are three places that can disagree.
    """
    wanted = os.path.normcase(os.path.abspath(path))
    found: list[dict[str, Any]] = []
    try:
        count = int(documents.Count)
    except Exception:  # noqa: BLE001 - no documents, nothing to warn about
        return found
    for i in range(1, count + 1):
        try:
            doc = documents.Item(i)
        except Exception:  # noqa: BLE001
            continue
        if not AssemblyHelpersMixin._is_product_document(doc):
            continue
        try:
            products = doc.Product.Products
            total = int(products.Count)
        except Exception:  # noqa: BLE001 - an unsaved product with no root
            continue
        instances: list[str] = []
        unreadable = 0
        for j in range(1, total + 1):
            try:
                component = products.Item(j)
            except Exception:  # noqa: BLE001
                continue
            try:
                full = str(component.ReferenceProduct.Parent.FullName or "")
            except Exception:  # noqa: BLE001 - a dead link is data here
                unreadable += 1
                continue
            if full and os.path.normcase(os.path.abspath(full)) == wanted:
                try:
                    instances.append(str(component.Name))
                except Exception:  # noqa: BLE001 - the count still matters
                    instances.append("?")
        if instances or unreadable:
            found.append({"document": str(doc.Name), "instances": instances,
                          "unreadable": unreadable})
    return found



class AssemblyHelpersMixin:
    """Shared product resolution and lookup helpers."""

    @staticmethod
    def _is_product_document(doc: Any) -> bool:
        """Whether ``doc`` is an assembly, decided by its type - not by ``.Product``.

        ``PartDocument`` answers ``.Product`` too (a stub created for the
        document's single component), so probing for the property proves
        nothing: ``get_active_product()`` happily returns that stub while a Part
        is active, and the insert then fails on it with '_AddComponentsFromFiles
        失败'. Measured on B30 2026-10-25 (reported 2026-10-25).
        """
        try:
            kind = str(doc.Type)
        except Exception:  # noqa: BLE001 - fall back to the file name
            kind = ""
        if kind:
            # "Product" on B30, "ProductDocument" through other bindings: both
            # contain PRODUCT, and no other document type does.
            return "PRODUCT" in kind.upper()
        try:
            return str(doc.FullName).upper().endswith(".CATPRODUCT")
        except Exception:  # noqa: BLE001 - unsaved and untyped: assume no
            return False

    def _require_active_product(self) -> Any:
        """The active Product, or a message that names the actual state.

        ``AddComponentsFromFiles`` is a method of ``Products``, so it needs a
        Product document to be active. Measuring a part by name leaves the PART
        active (``document=`` restores what was active before, which is often the
        part), so the very next insert failed with a bare
        'AddComponentsFromFiles 失败' plus a diagnostic about Part Design
        factories - neither of which is true (reported 2026-10-24). If exactly one
        product is open, activate it and say so.

        The type check is what makes the fallback reachable at all: before
        0.3.15 it asked ``get_active_product()`` first, which succeeds on a Part
        document, so "activate the only open assembly for you" never ran and the
        caller got the Part Design diagnostic instead (reported 2026-10-25).
        """
        try:
            active_doc = self.conn.active_document
        except Exception:  # noqa: BLE001 - no document at all
            active_doc = None
        self._activated_for_insert = None
        if active_doc is not None and self._is_product_document(active_doc):
            return self.conn.product_of(active_doc)

        try:
            active = str(active_doc.Name)
        except Exception:  # noqa: BLE001
            active = "<none>"
        open_products = []
        for i in range(1, self.conn.documents.Count + 1):
            doc = self.conn.documents.Item(i)
            if self._is_product_document(doc):
                open_products.append(str(doc.Name))
        if len(open_products) == 1:
            for i in range(1, self.conn.documents.Count + 1):
                doc = self.conn.documents.Item(i)
                if str(doc.Name) == open_products[0]:
                    doc.Activate()
                    # Only one assembly is open, so activating it is unambiguous -
                    # but it changes what the caller has in front of them, so the
                    # reply has to say it happened.
                    self._activated_for_insert = open_products[0]
                    return self.conn.product_of(doc)
        raise PreconditionRejected(
            f"catia_add_component needs the ASSEMBLY to be the active document, and "
            f"'{active}' is active. A component can only be inserted into a Product. "
            + (f"Open assemblies: {', '.join(open_products)} - activate one with "
               "catia_activate_document." if open_products
               else "No Product document is open - create one with catia_new_product.")
        )

    @staticmethod
    def _resolve_component(product: Any, name: Any) -> Any:
        """Accept a name, a 1-based index (as a string), or part+occurrence.

        ``{"part_number": "P02_motor", "occurrence": 3}`` exists because an
        instance name carries a CATIA-assigned suffix: after one silent insert
        failure ``P02_motor.3`` is no longer the third motor anyone meant, and an
        assembly-wide index has to be counted by hand (reported 2026-10-25).
        """
        products = product.Products
        if isinstance(name, dict):
            wanted = str(name.get("part_number") or name.get("name") or "").strip()
            occurrence = int(name.get("occurrence", 1))
            if not wanted:
                raise ArgumentRejected(
                    "The component object needs 'part_number' (and optionally "
                    "'occurrence', 1-based)."
                )
            matches = []
            for i in range(1, products.Count + 1):
                component = products.Item(i)
                stem = str(component.Name).rsplit(".", 1)[0]
                try:
                    part_number = str(component.PartNumber)
                except Exception:  # noqa: BLE001 - broken link, still match on name
                    part_number = ""
                if wanted in (stem, part_number):
                    matches.append(component)
            if not matches:
                available = [products.Item(i).Name
                             for i in range(1, products.Count + 1)]
                raise ArgumentRejected(
                    f"No component whose part is '{wanted}'. Available: {available}"
                )
            if not 1 <= occurrence <= len(matches):
                names = [str(c.Name) for c in matches]
                raise ArgumentOutOfRange(
                    f"'{wanted}' has {len(matches)} instance(s) in this assembly "
                    f"({', '.join(names)}), so occurrence {occurrence} does not "
                    "exist. Occurrence is 1-based, in tree order."
                )
            return matches[occurrence - 1]
        name = str(name)
        if name.isdigit():
            index = int(name)
            if 1 <= index <= products.Count:
                return products.Item(index)
        for i in range(1, products.Count + 1):
            component = products.Item(i)
            if component.Name == name:
                return component
        available = [products.Item(i).Name for i in range(1, products.Count + 1)]
        raise ComponentNotFound(
            f"No component '{name}'. Available: {available}")

    @staticmethod
    def _reference_path(component: Any) -> tuple[str | None, str]:
        """(the file this instance really references, why not when unreadable).

        ``ReferenceProduct`` is a Product and its ``Parent`` is the document that
        owns it, so ``FullName`` is the answer the insert cannot give: measured on
        B30 2026-11-08, the same call on a freshly inserted instance answered the
        full path of the part's own document. Returns ``(None, reason)``
        instead of raising, because "the reference is a dead link" is a fact the
        reply should carry, not an error that hides the rest of the work.
        """
        try:
            parent = component.ReferenceProduct.Parent
        except Exception as error:  # noqa: BLE001 - a broken link is data
            return None, (f"its ReferenceProduct.Parent could not be read "
                          f"({str(error).splitlines()[0][:60]})")
        try:
            full = str(parent.FullName or "")
        except Exception as error:  # noqa: BLE001
            return None, (f"its ReferenceProduct.Parent has no readable FullName "
                          f"({str(error).splitlines()[0][:60]})")
        if not full:
            return None, ("its ReferenceProduct.Parent has no FullName - a dead "
                          "link, or a document that was never saved")
        return full, ""

    @staticmethod
    def _undo_insert(products: Any, component: Any) -> str:
        """Remove an instance this call just added. Returns what happened."""
        try:
            products.Remove(component)
        except Exception as error:  # noqa: BLE001 - the report says so
            return ("the instance this call inserted could NOT be removed again "
                    f"({str(error).splitlines()[0][:70]}) - it is still in the tree")
        return "the instance this call inserted was removed again"

    @staticmethod
    def _instances_of(product: Any, part_number: str) -> list[str]:
        """Every component name in the assembly whose part is ``part_number``."""
        names = []
        try:
            products = product.Products
        except Exception:  # noqa: BLE001
            return names
        for i in range(1, products.Count + 1):
            component = products.Item(i)
            try:
                matches = str(component.PartNumber) == part_number
            except Exception:  # noqa: BLE001 - fall back to the name stem
                matches = str(component.Name).rsplit(".", 1)[0] == part_number
            if matches:
                try:
                    names.append(str(component.Name))
                except Exception:  # noqa: BLE001
                    continue
        return names

    def _no_active_assembly_text(self) -> str:
        """Why a component listing cannot be answered right now, and what is open."""
        name = "?"
        try:
            name = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - nothing active
            name = "none"
        open_products: list[str] = []
        try:
            docs = self.conn.documents
            for i in range(1, docs.Count + 1):
                doc = docs.Item(i)
                # By document TYPE, not by ".Product answers": a PartDocument
                # returns a Product stub, so probing the property listed 13
                # .CATPart files as "Open assemblies" and sent the caller to
                # activate documents that cannot hold components (reported
                # 2026-10-26). Same judgement, same helper as add_component.
                if self._is_product_document(doc):
                    open_products.append(str(doc.Name))
        except Exception:  # noqa: BLE001 - listing is best effort
            open_products = []
        if open_products:
            return (
                f"The active document is '{name}', a Part - a component list needs "
                "an assembly (Product) document to be active. Open assemblies: "
                + ", ".join(f"'{p}'" for p in open_products)
                + ". Activate one (catia_activate_document) and repeat."
            )
        return (
            f"The active document is '{name}', a Part - a component list needs an "
            "assembly (Product) document to be active, and no assembly is open. "
            "Open one with catia_open_document (or build one with "
            "catia_new_product), then list again."
        )
