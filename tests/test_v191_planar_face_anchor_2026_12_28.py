# -*- coding: utf-8 -*-
"""Unit tests for v1.9.1 off-centroid planar face anchor matching."""

from __future__ import annotations

import pytest

from catia_mcp.assembly_refs import match_face_anchor
from catia_mcp.results import CodedError


def _base_plate_faces() -> list[dict]:
    """Six planar faces of a 100x60x15 mm plate with off-center holes."""
    return [
        {
            "nls": "TOP_Z15",
            "area_mm2": 5836.6,
            "cog_mm": [-0.6, 0.0, 15.0],
            "geometry_name": 7,
            "plane_origin_mm": [0.0, 0.0, 15.0],
            "plane_normal": [0.0, 0.0, 1.0],
        },
        {
            "nls": "BOT_Z0",
            "area_mm2": 5836.6,
            "cog_mm": [-0.6, 0.0, 0.0],
            "geometry_name": 7,
            "plane_origin_mm": [0.0, 0.0, 0.0],
            "plane_normal": [0.0, 0.0, -1.0],
        },
        {
            "nls": "RIGHT_X50",
            "area_mm2": 900.0,
            "cog_mm": [50.0, 0.0, 7.5],
            "geometry_name": 7,
            "plane_origin_mm": [50.0, 0.0, 7.5],
            "plane_normal": [1.0, 0.0, 0.0],
        },
        {
            "nls": "LEFT_XM50",
            "area_mm2": 900.0,
            "cog_mm": [-50.0, 0.0, 7.5],
            "geometry_name": 7,
            "plane_origin_mm": [-50.0, 0.0, 7.5],
            "plane_normal": [-1.0, 0.0, 0.0],
        },
        {
            "nls": "BACK_Y30",
            "area_mm2": 1500.0,
            "cog_mm": [0.0, 30.0, 7.5],
            "geometry_name": 7,
            "plane_origin_mm": [0.0, 30.0, 7.5],
            "plane_normal": [0.0, 1.0, 0.0],
        },
        {
            "nls": "FRONT_YM30",
            "area_mm2": 1500.0,
            "cog_mm": [0.0, -30.0, 7.5],
            "geometry_name": 7,
            "plane_origin_mm": [0.0, -30.0, 7.5],
            "plane_normal": [0.0, -1.0, 0.0],
        },
    ]


def test_off_centroid_interior_point_matches_planar_face() -> None:
    faces = _base_plate_faces()
    hit_stop = match_face_anchor(faces, {"near": [35.0, 20.0, 15.0], "geometry_name": 7, "tol_mm": 5.0})
    assert hit_stop["nls"] == "TOP_Z15"
    hit_spacer = match_face_anchor(faces, {"near": [0.0, 20.0, 15.0], "geometry_name": 7, "tol_mm": 5.0})
    assert hit_spacer["nls"] == "TOP_Z15"


def test_coplanar_split_faces_tiebroken_by_cog_distance() -> None:
    faces = [
        {
            "nls": "SPLIT_LEFT",
            "area_mm2": 500.0,
            "cog_mm": [-20.0, 0.0, 15.0],
            "geometry_name": 7,
            "plane_origin_mm": [0.0, 0.0, 15.0],
            "plane_normal": [0.0, 0.0, 1.0],
        },
        {
            "nls": "SPLIT_RIGHT",
            "area_mm2": 500.0,
            "cog_mm": [20.0, 0.0, 15.0],
            "geometry_name": 7,
            "plane_origin_mm": [0.0, 0.0, 15.0],
            "plane_normal": [0.0, 0.0, 1.0],
        },
    ]
    hit = match_face_anchor(faces, {"near": [35.0, 0.0, 15.0], "geometry_name": 7, "tol_mm": 5.0})
    assert hit["nls"] == "SPLIT_RIGHT"


def test_out_of_plane_point_still_rejected() -> None:
    faces = _base_plate_faces()
    with pytest.raises(CodedError) as exc_info:
        match_face_anchor(faces, {"near": [35.0, 20.0, 17.5], "geometry_name": 7, "tol_mm": 5.0})
    assert exc_info.value.code == "ANCHOR_UNRESOLVED"


def test_stop_block_off_center_bottom_anchor_beats_side_face() -> None:
    stop_faces = [
        {
            "nls": "STOP_BOT_Z0",
            "area_mm2": 350.0,
            "cog_mm": [0.0, 0.0, 0.0],
            "geometry_name": 7,
            "plane_origin_mm": [0.0, 0.0, 0.0],
            "plane_normal": [0.0, 0.0, -1.0],
        },
        {
            "nls": "STOP_SIDE_Y10",
            "area_mm2": 200.0,
            "cog_mm": [0.0, 10.0, 10.0],
            "geometry_name": 7,
            "plane_origin_mm": [0.0, 10.0, 10.0],
            "plane_normal": [0.0, 1.0, 0.0],
        },
    ]
    hit = match_face_anchor(stop_faces, {"near": [0.0, 8.0, 0.0], "geometry_name": 7, "tol_mm": 5.0})
    assert hit["nls"] == "STOP_BOT_Z0"


def test_legacy_face_dict_without_plane_fields_backward_compat() -> None:
    legacy = [
        {"nls": "LEGACY_TOP", "area_mm2": 100.0, "cog_mm": [0.0, 0.0, 10.0], "geometry_name": 7},
    ]
    # Direct COG hit still works.
    assert match_face_anchor(legacy, {"near": [0.0, 0.0, 10.0], "geometry_name": 7, "tol_mm": 5.0})["nls"] == "LEGACY_TOP"
    # Far point without plane metadata still raises ANCHOR_UNRESOLVED.
    with pytest.raises(CodedError) as exc_info:
        match_face_anchor(legacy, {"near": [30.0, 0.0, 10.0], "geometry_name": 7, "tol_mm": 5.0})
    assert exc_info.value.code == "ANCHOR_UNRESOLVED"
