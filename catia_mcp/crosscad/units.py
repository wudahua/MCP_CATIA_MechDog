# -*- coding: utf-8 -*-
"""Unit conversions and exact extrude-direction math (zero COM)."""

from __future__ import annotations

import math
from typing import Any, Sequence

from catia_mcp.results import ArgumentRejected

M_TO_MM = 1000.0
MM_TO_M = 1e-3

#: Canonical SW/CrossCAD datum plane positive normals (ADR-003, report §2.5 & §9.5.3).
CANONICAL_DATUM_NORMALS: dict[str, tuple[float, float, float]] = {
    "front": (0.0, 0.0, 1.0),
    "xy": (0.0, 0.0, 1.0),
    "top": (0.0, 1.0, 0.0),
    "zx": (0.0, 1.0, 0.0),
    "xz": (0.0, 1.0, 0.0),
    "right": (1.0, 0.0, 0.0),
    "yz": (1.0, 0.0, 0.0),
}


def m_to_mm(val: float) -> float:
    return float(val) * M_TO_MM


def mm_to_m(val: float) -> float:
    return float(val) * MM_TO_M


def vec_m_to_mm(vec: Sequence[float]) -> list[float]:
    return [round(float(x) * M_TO_MM, 9) for x in vec]


def vec_mm_to_m(vec: Sequence[float]) -> list[float]:
    return [float(x) * MM_TO_M for x in vec]


def rad_to_deg(val: float) -> float:
    return math.degrees(float(val))


def deg_to_rad(val: float) -> float:
    return math.radians(float(val))


def area_m2_to_mm2(val: float) -> float:
    return float(val) * 1e6


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return float(a[0]) * float(b[0]) + float(a[1]) * float(b[1]) + float(a[2]) * float(b[2])


def _cross(a: Sequence[float], b: Sequence[float]) -> tuple[float, float, float]:
    return (
        float(a[1]) * float(b[2]) - float(a[2]) * float(b[1]),
        float(a[2]) * float(b[0]) - float(a[0]) * float(b[2]),
        float(a[0]) * float(b[1]) - float(a[1]) * float(b[0]),
    )


def _norm(a: Sequence[float]) -> tuple[float, float, float]:
    mag = math.sqrt(_dot(a, a))
    if mag <= 1e-12:
        raise ArgumentRejected(f"Zero-length vector: {a!r}")
    return (float(a[0]) / mag, float(a[1]) / mag, float(a[2]) / mag)


def frame_normal(frame: dict[str, Any]) -> tuple[float, float, float]:
    """Compute right-handed sketch normal ``xdir × ydir``."""
    return _norm(_cross(frame["xdir"], frame["ydir"]))


def effective_extrude_direction(
    frame: dict[str, Any],
    basis: str,
    reversed_flag: bool,
    *,
    datum_hint: str | None = None,
) -> tuple[tuple[float, float, float], str]:
    """Return ``(unit_world_dir, extrude_dir_str)`` for an extrude node.

    Implements ADR-003 / SW-08 exact semantics:
      - ``sketch_frame``: ``+normal`` when ``reversed=False``, ``-normal`` when ``True``.
      - ``canonical_datum``: sign anchored to the canonical datum plane normal
        (when ``datum_hint`` matches a known datum plane and is parallel to
        ``frame_normal``); falls back to ``frame_normal`` otherwise.
    ``extrude_dir_str`` is ``"normal"`` when aligned with ``frame_normal``
    else ``"reverse"``.
    """
    n_sk = frame_normal(frame)
    b = str(basis or "sketch_frame").strip().lower()
    if b == "canonical_datum" and datum_hint:
        key = str(datum_hint).strip().lower()
        n_ref = CANONICAL_DATUM_NORMALS.get(key)
        if n_ref is not None and abs(_dot(n_sk, n_ref)) > 0.999:
            base_dir = n_ref
        else:
            base_dir = n_sk
    else:
        base_dir = n_sk

    sign = -1.0 if reversed_flag else 1.0
    world_dir = (base_dir[0] * sign, base_dir[1] * sign, base_dir[2] * sign)
    extrude_dir_str = "normal" if _dot(world_dir, n_sk) >= 0.0 else "reverse"
    return world_dir, extrude_dir_str
