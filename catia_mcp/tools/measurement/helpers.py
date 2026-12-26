"""Shared constants, caches, cost/route/NLS helpers, and measurable readers."""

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



# CATIA V5's SPAWorkbench Measurable API returns every value in MKS units
# (meters, m2, m3, kg.m2) regardless of the document's display units.
# Feature creation APIs, by contrast, take millimeters. All measurement
# results are therefore converted to mm-based units here, at the server
# boundary, so agents always see consistent mm/mm2/mm3 values.
_M_TO_MM = 1000.0
_M2_TO_MM2 = 1e6
_M3_TO_MM3 = 1e9

# Said once, in both part routes, whenever a mass was computed from a density the
# caller passed: the number is density x volume, and it is NOT the tensor's mass
# when the part carries a material. Measured 2026-10-24 on an 8000 mm3 block.
_MASS_NOTE = (
    "mass_kg = the density you passed x volume; mass_from_material_kg = the mass "
    "CATIA gets from the part's own material, and that is also the density the "
    "inertia tensor is computed with - so when the two masses differ, the tensor "
    "and mass_kg differ by the same ratio (measured 2026-10-24: a 8000 mm3 block "
    "reported 0.0628 kg for density 7850, 0.008 kg from the material, and Ixx "
    "3.33e-7 = 0.008/12*(0.02^2+0.01^2))."
)


def _uniform_thickness(volume_mm3: float | None,
                       area_mm2: float | None) -> float | None:
    """2V/A: the wall thickness of an evenly thick shell, and only that.

    Added because the number kept being computed by hand. A 0.3 mm thick-surface
    bottle base answered volume 10099.5 mm3 and area 67392.8 mm2, and 2V/A =
    0.2997 mm was the only way to say what the wall actually came out at, since
    a thickened surface is two faces plus a rim and V/A is therefore about t/2
    (2026-11-04).

    It is NOT a thickness gauge. A solid cube reports a third of its edge, and a
    part with one thick boss and one thin panel gets a single number that
    describes neither. It is published because the even shell is the case where
    the caller has no other way to check the result, and the key is named
    "uniform" so nobody reads it as a local measurement.
    """
    if not volume_mm3 or not area_mm2:
        return None
    if volume_mm3 <= 0 or area_mm2 <= 0:
        return None
    return round(2.0 * volume_mm3 / area_mm2, 4)


# The two buckets a PART measurement publishes, in the same words on both part
# routes (the active document and `document=`). The assembly route has had them
# since 0.3.34; on a part they answer the one question `elapsed_ms` cannot: two
# parts of the same tool differed by 12x (174.3 ms against 2 117.3 ms) and the
# reply said nothing about where it went (reported 2026-10-28, §6.2).
_PART_COST_NOTE = (
    "the same two buckets the assembly route publishes, for one part: 'parts_ms' "
    "is this part's own measurement and 'overhead_ms' is everything else, which on "
    "this route is finding the document you named and building the reply - "
    "parts_ms + overhead_ms = elapsed_ms. Inside parts_ms there are three terms "
    "that add up exactly: 'measure_ms' reading volume / area / centroid, "
    "'tensor_ms' borrowing the activation for the inertia tensor (including the "
    "work of saying WHY it is missing, which walks the open assemblies), and "
    "'parts_other_ms', the remainder - fetching the main body, its shape count, "
    "the density arithmetic. 'tensor_ms' is the field that explains a slow part: a "
    "tensor that cannot be read still pays for the activation attempt")

def _cost_remainder(parts_ms: float, *terms: float) -> tuple[float, str | None]:
    """The last bucket of a cost breakdown: whatever the other terms did not take.

    Rounded, and deliberately NOT clamped at zero. `parts_ms`, `measure_ms` and
    `tensor_ms` are three separate clock readings each rounded to 0.1 ms; the two
    windows are inside the total, but their ROUNDED values can exceed a total that
    rounded the other way. Clamping the remainder to 0 then breaks the one promise
    the note makes - "three terms that add up exactly" - by up to 0.15 ms.

    A negative remainder is not negative time. It is that rounding, and naming it
    is cheaper than a number that does not close: the three fields then add up to
    `parts_ms` to the digit, and the sentence beside them says why one is -0.1.
    """
    remainder = round(parts_ms - sum(terms), 1)
    if remainder >= 0:
        return remainder, None
    return remainder, (
        f"the windows above were each rounded to 0.1 ms and round "
        f"{-remainder:.1f} ms past this part's total, so the remainder is negative "
        "by that much - no step took negative time, and the three fields still add "
        "up to parts_ms exactly")


# How many STL vertices a part's cloud may hold while an assembly is being
# measured. The cloud is kept per PART and transformed once per INSTANCE, so the
# memory is bounded by this and the time by the instance count. Typical parts in
# the acceptance assemblies are 500-5 400 vertices; 200 000 is far above that and
# still only 4.8 MB per part as a flat list of floats.
_MESH_CLOUD_LIMIT = 200_000

# The values `source` takes when a part's box was bounded from its MESH, whose
# points are a FLAT list [x0, y0, z0, x1, ...] rather than a list of triplets.
#
# Two spellings because the two cases are different facts - "you asked for the
# mesh" and "the vertex sweep had nothing at an extremum, so the mesh was the
# fallback" - and one place that answers the question both readers ask. 0.3.45
# added the first spelling and taught the PRODUCER about it only; five readers
# still compared against the second one by hand, and the assembly route died with
# `'float' object is not subscriptable` on its first real call (reported
# 2026-11-01). Never compare a source against these strings directly - call
# _from_mesh, and `tests/test_reported_issues_2026_11_01_v0346.py` will fail if a
# sixth spelling appears.
MESH_SOURCES = frozenset({"mesh", "mesh_fallback"})


# WHY a box came from a mesh. The producer knows - it is the branch it took -
# so it records it, and the reader that writes the sentence does not have to
# guess from the source string. That guess is exactly what 0.3.45 got wrong.
MESH_ASKED_FOR = "method_mesh"
MESH_NO_VERTEX = "no_vertex_at_extremum"
#: Why an assembly's part was bounded from its mesh although vertices were asked
#: for: it has more vertices than the cap that bounds the sweep, and a capped
#: sweep is the box of a SAMPLE (0.3.153). The 2026-11-20 report paid 200 s for
#: that route over 17 instances; the same parts through their meshes cost
#: seconds, and the mesh box is the tighter of the two.
MESH_VERTEX_COUNT = "more_vertices_than_the_cap"
#: Why a part was bounded from its mesh although its VERTEX sweep answered: the
#: box those vertices give cannot contain the solid's own volume, so it is not an
#: envelope of anything. Measured on the 2026-12-02 report's P06_bigshaft: 9
#: vertices (a revolve contributes none - its extremum is on a cylindrical face -
#: and these nine all came from the flat slot) gave 20 x 3 x 6 = 360 mm3 for a
#: solid of 40 748.7 mm3. The assembly route published that as the part's
#: `local_dimensions` with no caveat, and 130 x 25 x 25 is the answer it needed.
#:
#: THE TEST IS ONE COMPARISON AND IT CANNOT BE FOOLED: every mm3 of material is
#: inside the true box, so box_volume >= solid_volume is NECESSARY. It is not
#: sufficient - a box that is generous in one axis can still be short in another
#: while holding the volume - but it catches this whole class (a sweep that never
#: saw the feature the extent comes from) for the price of one measurable.
MESH_VERTEX_BOX_SHORT = "vertex_box_cannot_hold_the_solid"


def _from_mesh(source: Any) -> bool:
    """Whether this box was bounded from a mesh cloud (flat points, not triplets)."""
    return source in MESH_SOURCES

# Mesh boxes measured from the SAVED file, keyed by that file's identity. The copy
# route (the only one used for an in-context part) reads the file, so an unchanged
# file gives the same box - and the route costs 12-17 s per part on B30 (measured
# 2026-10-26). Only this route is cached: an in-place export may include unsaved
# edits, which no file identity can describe.
_MESH_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_MESH_CACHE_LIMIT = 48
# A cloud bigger than this is not kept (it would be 1.2 MB+ each); the extent still
# is, so an extent-only caller keeps hitting the cache.
_MESH_CACHE_CLOUD_LIMIT = 50_000

# What happened to the per-part mesh cache on this call, in words a caller can act
# on. Reported per part (0.3.72) because "why is this call slow" is a question
# about one part, not about the assembly: on the 2026-11-06 report's product, five
# curved parts paid an export on every call while six planar ones cost nothing.
_MESH_CACHE_NOTE = {
    "reused": ("this part's mesh box was reused from an earlier call: its file is "
               "unchanged (same size and modified time) and it had no unsaved "
               "edits, so the numbers are the same ones an export would give"),
    "kept": ("this part's mesh box came from an export of the live document, and "
             "the document was clean, so it was stored under its file and a later "
             "call over the same assembly can reuse it"),
    "unsaved": ("this part has unsaved edits, so its mesh box was NOT cached: a "
                "file key cannot describe a live document that differs from it"),
    "hit": "the mesh box came from the file cache",
}

# What this PROCESS has read, per JOB. Session state - CATIA's own caches are
# session state too, so two tool objects talking to one CATIA share it (a second
# book would report "first time" about a part this server had already read).
#
# It used to be `_MEASURED_PARTS` (a bare set) plus five attributes on
# `MeasurementTools`, and the cold/warm fields built from them were written out
# THREE times and missing from four branches. There is one book now
# (`catia_mcp.regime.SessionBooks`) and one function that turns it into fields.
_BOOKS = SessionBooks()


def _group_same_warnings(warnings: list[str]) -> list[str]:
    """One line per DISTINCT statement, naming every part it applies to.

    ``warnings`` is built per part, so four in-context parts of one assembly
    produced four copies of one long sentence differing only in the label - and
    a reader counts four problems (reported 2026-11-22, P9: "去重为一个汇总
    提示"). Grouping here rather than at each append site keeps the producers
    simple and gives one place to test.

    A line is only grouped when it LOOKS like ``<label>: <statement>`` and the
    statement is the same text: two parts that share a sentence share a fact,
    while two different sentences never merge. Order follows first appearance,
    so a reader still meets the warnings in the order the walk found them.
    """
    order: list[str] = []
    labels: dict[str, list[str]] = {}
    passthrough: dict[str, list[str]] = {}
    for line in warnings:
        label, sep, rest = line.partition(": ")
        if not sep or len(rest) < 40 or len(label) > 40:
            passthrough.setdefault(line, [line])
            order.append(line)
            continue
        key = rest
        if key not in labels:
            labels[key] = []
            order.append(key)
        labels[key].append(label)
    out: list[str] = []
    for key in order:
        if key in labels:
            names = labels[key]
            if len(names) == 1:
                out.append(f"{names[0]}: {key}")
            else:
                # Two parts can carry the SAME part number (P05_legrod and
                # P06_mir_legrod both answer 'P05_legrod' on the 2026-11-22
                # assembly), and a list that repeats a name reads as a typo.
                # The count says the truth: two documents, one part number.
                counted: dict[str, int] = {}
                for name in names:
                    counted[name] = counted.get(name, 0) + 1
                listed = ", ".join(f"{name} x{count}" if count > 1 else name
                                   for name, count in counted.items())
                out.append(f"{len(names)} parts ({listed}): {key}")
        else:
            out.extend(passthrough[key])
    return out


def reset_session_books() -> None:
    """Forget every first-reading and every warm time. Tests call this."""
    _BOOKS.reset()


def _file_identity(path: str) -> tuple[str, int, int] | None:
    """``(path, size, mtime_ns)`` - what makes a saved file's box reproducible."""
    try:
        stat = os.stat(path)
    except OSError:  # deleted, moved, or unreadable: do not cache
        return None
    return (os.path.normcase(os.path.abspath(path)), stat.st_size, stat.st_mtime_ns)


def _doc_is_saved(doc: Any) -> bool | None:
    """``Document.Saved`` - True when the live part IS what is on disk.

    The one cheap validity signal for a file-keyed cache, and it has to be read
    BEFORE the measurement, because the measurement itself destroys it:
    ``part.Update()`` clears the flag on a document that was not rebuilt at all.
    Measured on B30 2026-11-06 - a part reopened from disk read ``Saved: True``,
    and an ``Update()`` that changed nothing turned it to ``False`` while the
    file on disk, the geometry and the exported STL stayed byte-identical.

    ``None`` means this build does not answer the question, which is treated as
    "cannot vouch for it", not as "clean".
    """
    try:
        return bool(doc.Saved)
    except Exception:  # noqa: BLE001 - a missing property is not a clean file
        return None


def _mesh_cache_get(identity: tuple[str, int, int], want_cloud: bool
                    ) -> tuple[list[float], list[float], list[float] | None,
                               int] | None:
    entry = _MESH_CACHE.get(identity)
    if entry is None:
        return None
    if not want_cloud:
        return list(entry["lo"]), list(entry["hi"]), None, entry["seen"]
    cloud = entry.get("cloud")
    if cloud is None:
        # The stored entry has no cloud (it was too big to keep). Do NOT fake one
        # from the two corners: that is the diagonal bug of 0.3.23.
        return None
    return list(entry["lo"]), list(entry["hi"]), cloud, entry["seen"]


def _mesh_cache_put(identity: tuple[str, int, int],
                    result: tuple[list[float], list[float], list[float] | None, int],
                    want_cloud: bool) -> None:
    lo, hi, cloud, seen = result
    entry = _MESH_CACHE.get(identity)
    if entry is None:
        if len(_MESH_CACHE) >= _MESH_CACHE_LIMIT:
            _MESH_CACHE.pop(next(iter(_MESH_CACHE)))
        entry = _MESH_CACHE[identity] = {"lo": list(lo), "hi": list(hi),
                                         "seen": seen, "cloud": None}
    else:
        entry["lo"], entry["hi"], entry["seen"] = list(lo), list(hi), seen
    if want_cloud and cloud is not None and len(cloud) // 3 == seen \
            and seen <= _MESH_CACHE_CLOUD_LIMIT:
        entry["cloud"] = cloud


def _principal_moments(matrix: list[list[float]]) -> list[float] | None:
    """The three principal moments, ascending, or None when they cannot be read.

    None, not zeros: a tensor that is not a 3x3 of finite numbers has no
    principal moments, and answering [0, 0, 0] would read as "measured, and they
    are all zero" - the mistake 0.3.11 fixed for the tensor itself.
    """
    try:
        moments, _axes = tensor.jacobi(matrix)
    except tensor.TensorRejected:
        return None
    return [_sig(moment) for moment in moments]


def _sig(value: float, digits: int = 6) -> float:
    """Round to significant digits, not decimal places.

    Quantities that span many orders of magnitude - inertia in kg.m2 goes from
    1e-9 (a 2 g screw) to 1e2 (a jig) - cannot be rounded to a fixed number of
    decimals without either losing the small ones or padding the large ones.
    """
    try:
        return float(f"{float(value):.{digits}g}")
    except (TypeError, ValueError):
        return 0.0


def read_measurable_array(app: Any, measurable: Any, method: str, count: int) -> list[float]:
    """Run `measurable.<method> a` inside CATIA via SystemService.Evaluate and
    return the filled array (field-proven on V5R20 for GetCOG/GetPlane).

    Coordinates returned this way (GetCOG, GetPoint, GetPlane) are observed in
    the document's length unit (mm), unlike Area/Volume which are MKS.
    """
    code = (
        "Public Function catia_mcp_out(measurable)\n"
        f"    Dim a({count - 1})\n"
        f"    measurable.{method} a\n"
        "    catia_mcp_out = a\n"
        "End Function\n"
    )
    result = app.SystemService.Evaluate(code, 0, "catia_mcp_out", [measurable])
    values = [float(v) for v in result]
    if len(values) != count:
        raise CodedError(
            f"{method} returned {len(values)} values, expected {count}"
        , code="COM_RESULT_UNEXPECTED", stage="execute")
    return values


_MIN_DISTANCE_POINTS = (
    # GetMinimumDistance returns a distance and nothing else, and
    # GetMinimumDistancePoints needs an OUT array, which pywin32's late-bound
    # call cannot supply (it answers "type mismatch" / drops the result). The
    # CATScript engine can, so the pair of closest points is read there.
    "Public Function catia_mcp_minpoints(measurable, other)\n"
    "    Dim a(5)\n"
    "    measurable.GetMinimumDistancePoints other, a\n"
    "    catia_mcp_minpoints = a\n"
    "End Function\n"
)


def read_min_distance_points(app: Any, measurable: Any,
                             other_ref: Any) -> tuple[list[float], list[float]]:
    """Closest point on the measured object, and the matching point on ``other``.

    ``other_ref`` is a REFERENCE (a point object), not a Measurable: passing a
    Measurable raises "type mismatch" - measured on B30 2026-10-25.
    """
    result = app.SystemService.Evaluate(_MIN_DISTANCE_POINTS, 0,
                                        "catia_mcp_minpoints",
                                        [measurable, other_ref])
    values = [float(v) for v in result]
    if len(values) != 6:
        raise CodedError(
            f"GetMinimumDistancePoints returned {len(values)} values, expected 6"
        , code="COM_RESULT_UNEXPECTED", stage="execute")
    return values[:3], values[3:]


_BATCH_POINTS = (
    # Reading one point per SystemService.Evaluate call costs about 75 ms per
    # vertex, because each call compiles a fresh CATScript. Measured on B30
    # 2026-10-26: 8 vertices took 605 ms one at a time and 98 ms through this
    # function (6.2x), with identical coordinates - and the assembly bounding box
    # (2 049 vertices over 26 parts) spent 149 s of its 304 s in that loop.
    "Public Function catia_mcp_points(spa, refs)\n"
    "    Dim i, n, a(2)\n"
    "    n = UBound(refs) + 1\n"
    "    Dim out()\n"
    "    ReDim out(3 * n - 1)\n"
    "    For i = 0 To n - 1\n"
    "        spa.GetMeasurable(refs(i)).GetPoint a\n"
    "        out(3 * i) = a(0)\n"
    "        out(3 * i + 1) = a(1)\n"
    "        out(3 * i + 2) = a(2)\n"
    "    Next\n"
    "    catia_mcp_points = out\n"
    "End Function\n"
)


_BATCH_SWEEP = (
    # The whole sweep in ONE script call: enumerate the selection, drop the
    # construction cells by their NLS name, and read each survivor's coordinates.
    #
    # Why it exists: the per-cell route costs about 9.4 ms per topology cell warm
    # (26 parts, 3 349 cells, 31.5 s of a 43 s call) and 16-90 ms cold, because
    # every `sel.Item(i)`, `.Value.Name` and `.Reference` is a COM round trip from
    # Python. The same statements inside CATIA cost a fraction of that, so a
    # 70-instance assembly pays Python's overhead 3 349 times for no reason
    # (reported 2026-10-27: "cold 4.65x only annotated, not fixed").
    #
    # out(0) = cells returned by the search, out(1) = cells kept, out(2) =
    # characters of NLS name read (the size indicator), then 3 floats per kept
    # cell. The filter mirrors topo_search.is_construction: a leading type token
    # containing Wire/Border is construction, and so is a datum-plane border.
    "Public Function catia_mcp_sweep(sel, spa, limit)\n"
    "    Dim i, n, a(2), out(), kept, chars, name, head, skip\n"
    "    n = sel.Count\n"
    "    ReDim out(4 + 3 * n)\n"
    "    kept = 0\n"
    "    chars = 0\n"
    "    On Error Resume Next\n"
    "    For i = 1 To n\n"
    "        name = sel.Item(i).Value.Name\n"
    "        chars = chars + Len(name)\n"
    "        head = name\n"
    "        If InStr(name, \":\") > 0 Then head = Left(name, InStr(name, \":\") - 1)\n"
    "        skip = False\n"
    "        If InStr(head, \"Wire\") > 0 Then skip = True\n"
    "        If InStr(head, \"Border\") > 0 Then skip = True\n"
    "        If InStr(name, \"Brp:(GSMPlane.\") > 0 Then skip = True\n"
    "        If limit > 0 And kept >= limit Then skip = True\n"
    "        If Not skip Then\n"
    "            spa.GetMeasurable(sel.Item(i).Reference).GetPoint a\n"
    "            out(4 + 3 * kept) = a(0)\n"
    "            out(4 + 3 * kept + 1) = a(1)\n"
    "            out(4 + 3 * kept + 2) = a(2)\n"
    "            kept = kept + 1\n"
    "        End If\n"
    "    Next\n"
    "    out(0) = n\n"
    "    out(1) = kept\n"
    "    out(2) = chars\n"
    "    out(3) = 0\n"
    "    catia_mcp_sweep = out\n"
    "End Function\n"
)


def batch_vertex_sweep(app: Any, sel: Any, spa: Any,
                       stats: dict[str, Any] | None = None,
                       limit: int = 0
                       ) -> tuple[list[list[float]], int, int] | None:
    """``(points, cells, nls_chars)`` for a selection, in one script call.

    Returns None when the script route is refused, so the caller keeps its own
    per-cell reader: the numbers a caller acts on must not depend on whether this
    build accepts CATScript. ``stats["route"]`` says which route ran.

    ``limit`` caps how many points are READ (0 = all). It is applied inside the
    script, not afterwards: the single-part route wants at most 200 points, and
    reading 5 000 of them to throw 4 800 away would cost more than the route it
    replaced.
    """
    try:
        sel_count = int(sel.Count)
    except Exception:  # noqa: BLE001
        return None
    if sel_count <= 0:
        return [], 0, 0
    flat: list[float] = []
    for attempt in (1, 2):
        try:
            raw = app.SystemService.Evaluate(_BATCH_SWEEP, 0, "catia_mcp_sweep",
                                             [sel, spa, int(limit)])
            # Unset slots come back as Empty/None: a VBScript array is typed by
            # its first assignment, and `out(3)` is never written by the script.
            flat = [float(v) if v is not None else 0.0 for v in raw]
            break
        except Exception:  # noqa: BLE001 - the per-cell route still works
            if attempt == 2:
                if stats is not None:
                    stats["sweep_route"] = "per_cell"
                return None
            continue
    if len(flat) < 4:
        if stats is not None:
            stats["sweep_route"] = "per_cell"
        return None
    cells, kept, chars = int(flat[0]), int(flat[1]), int(flat[2])
    values = flat[4:4 + 3 * kept]
    if len(values) != 3 * kept:
        if stats is not None:
            stats["sweep_route"] = "per_cell"
        return None
    if stats is not None:
        stats["sweep_route"] = "one_call"
    return ([values[i:i + 3] for i in range(0, len(values), 3)], cells, chars)


def _route_name(route: Any) -> str:
    """Name the reader that ran, in the reply - including when nothing went wrong.

    ``points_route`` used to appear only on the degraded path, so a caller could
    not tell "the batch worked" from "this build has no such field" (reported
    2026-10-26). ``_local_box`` reports CATIA's half of it; this maps the internal
    value onto the published one.
    """
    if route == "per_point":
        return "per_point"
    if route == "batch_retried":
        return "batched_retried"
    return "batched"


def _pose_note(route: str) -> str:
    """What the pose reader did, in the words of the route that actually ran.

    Three routes, three sentences - including the one that read a single pose
    because that is all a narrowed call needs. A caller that branches on
    ``poses_route`` should never have to infer "the key is missing, so maybe it
    was the cheap path".
    """
    if route == "single":
        return ("this call was narrowed to one component, so exactly one "
                "placement was read. 'components_doc_ms' is NOT that one read: it "
                "also covers matching the name you passed against every component "
                "in the assembly (two COM string reads each), which is why a "
                "narrowed call on 70 instances still paid 303.3 ms for one pose in "
                "one B30 run on 2026-10-28 - three times what a single unfiltered "
                "read costs. That number is B30's, not a figure from anyone's "
                "acceptance run: the 2026-10-28 acceptance machine reads this same "
                "line at 166.5 ms and the 2026-10-29 one at 378.8 ms, so read it "
                "as 'the lookup can dominate the pose', not as a constant. "
                "'component_lookup_ms' - published beside "
                "'overhead_breakdown', not inside it, because it is a part of that "
                "block's first term - is the matching half; the rest is the pose. "
                "Drop 'component' to measure the whole assembly")
    if route == "per_component":
        return ("one COM round trip per instance: this build refused the script "
                "that reads them all in one call (~86 ms per instance on B30, so "
                "~6 s on 70 instances - the cost 0.3.34 removed). The numbers are "
                "the same; only the price differs")
    return ("every instance's placement (12 numbers) was read inside ONE CATIA "
            "script call. Before 0.3.34 each instance cost a round trip of its "
            "own: 5 036 ms of a 5 563 ms overhead block on 70 instances")


def _document_key(doc: Any) -> str:
    """The document's name, or ``""`` when it cannot be read.

    The regime book keys warm times by document, and a document whose name
    cannot be read simply gets no delta rather than a KeyError: the numbers are
    the answer, the label is a courtesy.
    """
    try:
        return str(doc.Name)
    except Exception:  # noqa: BLE001 - see docstring
        return ""


def _cost_first(payload: dict[str, Any]) -> dict[str, Any]:
    """Answer first, cost model next, per-component detail last.

    The 197.8-second call in the 2026-10-27 acceptance run came back CUT OFF in
    the caller's wrapper, and the two fields that say which regime produced that
    number - ``cold_parts`` and ``elapsed_note`` - sat at the back, behind 28
    per-part objects. So the most useful fields were exactly the ones a truncated
    reply loses. Nothing is dropped; the order is.
    """
    order = ("dimensions", "min", "max", "complete", "empty_assembly",
             "elapsed_ms", "regime", "session_first_parts", "parts_total",
             "cold_reasons", "part_boxes_total", "part_boxes", "parts_ms",
             "overhead_ms",
             "overhead_note", "overhead_breakdown", "component_lookup_ms",
             "poses_route", "poses_route_note", "after_cold", "elapsed_note",
             "document", "assembly_depth_max", "instances",
             "mesh_fallback_instances", "scope", "note_scope")
    head = {key: payload[key] for key in order if key in payload}
    for key in head:
        payload.pop(key)
    return {**head, **payload}


#: What a per-part cold/warm ratio means, in the same words on every entry.
#:
#: No numbers. This note has now carried wrong numbers twice: 0.3.36 quoted
#: 1.30x / 15.10x as "measured in one session", and 0.3.37 replaced them with a
#: range from the 0.3.36 run - which the very next session falsified, because all
#: seven 12-cell parts read 1.93x-3.70x, ABOVE the range's upper end, and P01 read
#: 18.84x against a 17.25x ceiling (reported 2026-10-29, §6.2). Adding a version
#: tag to a number that moves with the session does not make it stable; the fix is
#: to stop publishing multipliers here and let the two fields in this entry - which
#: ARE this call's reading - carry the value.
#:
#: The rule the report proposed, adopted as the standard: a range is published only
#: if it holds in three independent sessions. Otherwise: mechanism + the field.
_COLD_RATIO_NOTE = (
    "this part's FIRST measurement in the session against its latest warm one. The "
    "ratio is per PART - it is how much internal structure that part's first "
    "topology read has to build - and it moves between sessions on one unchanged "
    "model, so no multiplier is quoted here on purpose: 'cold_ms' and "
    "'cold_warm_ratio' in this entry ARE the reading. Use those two, and do not "
    "carry this part's ratio into a comparison with another part, assembly, "
    "session or version. The assembly-level 'cold costs N times warm' figure is a "
    "weighted sum over these, not a property of CATIA or of this code")

#: What `nls_chars` means, in the same words on both routes.
#:
#: A SIZE indicator, not a cost predictor. 0.3.29 claimed it was "the filter's
#: whole per-cell cost"; an acceptance run over 26 parts falsified that - nls/cell
#: varied 1.31x while ms/cell varied 5.49x (r = 0.34), and the part with the
#: longest paths (P10, 267 chars/cell) was the fastest (16.4 ms/cell). 0.3.31 makes
#: the sentence travel with the number, because the single-part route published the
#: number without it (reported 2026-10-27, §P3-3).
_NLS_NOTE = (
    "characters of NLS path the construction filter read (one path per cell): how "
    "much construction geometry there was to filter, NOT how long the sweep took. "
    "Measured on 26 parts: nls/cell varies 1.31x while ms/cell varies 5.49x "
    "(r = 0.34), and the part with the longest paths was the fastest. Treat this "
    "as a size indicator, not a cost predictor")


def _nls_fields(stats: dict[str, Any]) -> dict[str, Any]:
    """``nls_chars`` (and how many cells it covers) when the filter counted them.

    Characters of NLS path read by the construction filter: a SIZE indicator for
    how much construction geometry a part carries - not a cost predictor. It was
    published in 0.3.29 with the claim that it was "the filter's whole per-cell
    cost"; an acceptance run on 26 parts falsified that (nls/cell varies 1.31x
    while ms/cell varies 5.49x, r = 0.34, and the part with the longest paths was
    the fastest). Free to collect - the string is already in hand - so it rides
    along; it just does not explain the time (reported 2026-10-27).
    """
    if stats.get("nls_chars") is None:
        return {}
    fields: dict[str, Any] = {"nls_chars": stats["nls_chars"],
                              "nls_chars_note": _NLS_NOTE}
    cells, walked = stats.get("cells"), stats.get("nls_chars_cells")
    if walked is not None and cells is not None and walked < cells:
        # The single-part route walks at most 200 cells, so on a big part the
        # number is a SAMPLE. Say so rather than let it be compared with the
        # assembly route's full count.
        fields["nls_chars_cells"] = walked
    return fields


def read_measurable_points(app: Any, spa: Any, refs: list[Any],
                           fallback: Any = None,
                           stats: dict[str, Any] | None = None
                           ) -> list[list[float]]:
    """Every point's coordinates in ONE call, falling back to one call each.

    ``refs`` are topology references; ``spa`` is the document's SPAWorkbench and
    is passed INTO the engine so the Python side does not pay a COM round trip
    per vertex either. ``fallback`` is the per-point reader to use if the batched
    form is refused (it takes a reference and returns three floats).

    The batch is retried once before falling back, because the failure is not a
    property of the model: measured on B30 2026-10-26, the same 335 references
    went through this call in 424 ms on a warm session - and in 27.3 s (the
    per-point route, 335 x 82 ms) right after an assembly had been opened, when
    CATIA refused the script once and the silent fallback took over. A 60x
    slowdown that reports nothing is worse than a slow path that says so, hence
    ``stats["route"]``.
    """
    if not refs:
        return []
    for attempt in (1, 2):
        try:
            flat = list(app.SystemService.Evaluate(_BATCH_POINTS, 0,
                                                   "catia_mcp_points",
                                                   [spa, list(refs)]))
            if len(flat) == 3 * len(refs):
                values = [float(v) for v in flat]
                if stats is not None:
                    stats["route"] = "batch" if attempt == 1 else "batch_retried"
                return [values[i:i + 3] for i in range(0, len(values), 3)]
        except Exception:  # noqa: BLE001 - the slow route still works
            if attempt == 1:
                continue
    if stats is not None:
        stats["route"] = "per_point"
    if fallback is None:
        return []
    return [fallback(ref) for ref in refs]


def _pick(arguments: dict[str, Any], *names: str) -> str:
    """First present alias, or a message naming every accepted spelling.

    Callers reach for element1 / elem1_name / element1_name interchangeably -
    the schemas were not consistent about it - and a strict lookup then failed
    with "is a required property", which reads like the caller passed nothing
    at all rather than the wrong spelling.
    """
    for name in names:
        if arguments.get(name) is not None:
            return arguments[name]
    # ArgumentRejected, not ValueError: a plain ValueError carries no code and no
    # stage, so the server fell back to COM_ERROR with failure_stage "execute" -
    # a communication failure reported for a call that never reached CATIA, with
    # the "check in_work_object" paragraph attached. Reported 2026-10-31 and left
    # open for seven releases because the fix looked like it needed schema-level
    # `required`, which the aliases make impossible; the tool can say it itself.
    raise ArgumentRejected(
        "missing element argument: pass '%s' (accepted spellings: %s)."
        % (names[0], ", ".join(names))
    )


def _placement_scale_check(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A one-sided check that the placements were read in the unit they claim.

    Every instance's `placement_mm` is already in millimetres, so this cannot
    validate the factor - what it CAN see is the shape of a unit mix: an assembly
    whose instances all sit within a tenth of a millimetre of the origin while
    the parts they carry are millimetres to centimetres across, with more than one
    distinct placement (an assembly genuinely centred on its origin has one).

    Nothing is refused on it: the number may still be right, and the caller may
    know why. It is reported so the 1000x cannot be silent - which is the whole
    defect in the 2026-12-12 report, whose only visible symptom was a centre of
    gravity that read as the part's origin divided by 1000.
    """
    magnitudes = []
    for row in rows:
        placement = row.get("placement_mm")
        if not isinstance(placement, dict):
            continue
        try:
            magnitudes.append(math.sqrt(sum(float(placement[k]) ** 2
                                            for k in ("x", "y", "z"))))
        except Exception:                    # noqa: BLE001 - one row, not the rest
            continue
    sizes = []
    for row in rows:
        volume = row.get("volume_mm3")
        if isinstance(volume, (int, float)) and volume > 0:
            sizes.append(float(volume) ** (1.0 / 3.0))
            continue
        dimensions = row.get("dimensions")
        if isinstance(dimensions, dict):
            values = [abs(float(v)) for v in dimensions.values()
                      if isinstance(v, (int, float))]
            if values:
                sizes.append(max(values))
    if units.suspect_metres(magnitudes, sizes):
        return {"placement_scale": {
            "verdict": "SUSPECT_UNIT",
            "largest_placement_mm": round(max(magnitudes), 6),
            "largest_part_mm": round(max(sizes), 4),
            "why": ("every instance sits within 5% of the largest part's size of "
                    "the assembly origin, and their placements differ - which is "
                    "the shape of a 1000x unit mix, not of an assembly. CATIA's "
                    "Position is in the session's length unit; if that unit is "
                    "metres on this session, every world value above is 1000x too "
                    "small. Send the same call with position_unit='m' and compare "
                    "- the number itself is NOT withheld."),
        }}
    return {}

