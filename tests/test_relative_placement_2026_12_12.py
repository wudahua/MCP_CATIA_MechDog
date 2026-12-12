"""Cross-instance coordinate algebra, pinned to the nail-clipper P05 case.

The 2026-12-12 build got P05's placement wrong three times. Every time the
instance transform itself was faithful (read-back 2.9e-10 mm); what was missing
was a way to ask "where is this point in the other part's frame?" — so the
question was answered by five throwaway scripts, each open to a transpose or a
unit mistake. These are the readings those scripts produced on B30 and the
numbers the TXT author finally adopted as the acceptance gate.
"""
from __future__ import annotations

import math

import pytest

from catia_mcp import relative


def pose(rows: list[list[float]], t: list[float], unit: str = "mm") -> dict:
    return {"rotation_rows": rows, "translation": t, "translation_unit": unit}


# Appendix D of the TXT v3.0 — I03 lower jaw and I05 disc, 9 decimals.
I03 = pose(
    [[-0.995397202, 0.052162474, -0.080395812],
     [0.051608569, 0.998627251, 0.008953746],
     [0.080752498, 0.004763421, -0.996722802]],
    [-53.170382, -37.908629, 80.156073],
)
I05_OPTION_A = pose(
    [[0.995723609, 0.056309646, 0.073237414],
     [-0.051873685, 0.996781320, -0.061123815],
     [-0.076443546, 0.057063331, 0.995439682]],
    [-52.726064, -37.757300, 85.536247],
)
I05_OPTION_B = pose(
    [[0.995723609, 0.056309646, 0.073237414],
     [-0.051873685, 0.996781320, -0.061123815],
     [-0.076443546, 0.057063331, 0.995439682]],
    [-52.759668, -38.234445, 85.426977],
)
# The disc is symmetric about its own Y=0, so its centre is its instance origin.
DISC_CENTRE_LOCAL = [0.0, 0.0, 0.0]


def _disc_centre_in_jaw(disc: dict) -> list[float]:
    world = relative.world_point(disc, DISC_CENTRE_LOCAL)
    return relative.local_point(I03, world)


def test_world_then_local_round_trips() -> None:
    p = [3.5, -1.25, 8.0]
    world = relative.world_point(I05_OPTION_B, p)
    # The matrix is printed to 9 decimals, so Aᵀ·A is orthogonal only to ~6e-9;
    # a round trip cannot be tighter than the pose's own precision.
    assert relative.local_point(I05_OPTION_B, world) == pytest.approx(p, abs=1e-7)


def test_disc_centre_option_b_sits_on_jaw_midplane() -> None:
    """The accepted pose: Y = -0.2788 mm, 0.0002 from the -0.279 midplane."""
    local = _disc_centre_in_jaw(I05_OPTION_B)
    assert local == pytest.approx([0.0000, -0.2788, -5.2896], abs=1e-3)
    assert abs(local[1] - (-0.279)) < 0.01


def test_disc_centre_option_a_is_buried_in_the_board() -> None:
    """The source pose: Y = +0.1999 mm, 0.4789 above the midplane — rejected."""
    local = _disc_centre_in_jaw(I05_OPTION_A)
    assert local == pytest.approx([0.0000, 0.1999, -5.3969], abs=1e-3)
    assert abs(local[1] - (-0.279)) > 0.01


def test_relative_pose_origin_matches_local_point() -> None:
    """A_rel's translation IS the target origin in the reference frame."""
    rel = relative.relative_pose(I03, I05_OPTION_B)
    direct = _disc_centre_in_jaw(I05_OPTION_B)
    assert rel["origin_of_target_in_reference_mm"] == pytest.approx(direct, abs=1e-9)


def test_relative_pose_composes_back_to_world() -> None:
    rel = relative.relative_pose(I03, I05_OPTION_B)
    local = [1.0, 2.0, 3.0]
    in_ref = relative.world_point(rel, local)
    expected = relative.world_point(
        I03, in_ref)
    # P_world = A_ref · (A_rel · P_t + t_rel) + t_ref
    assert expected == pytest.approx(relative.world_point(I05_OPTION_B, local),
                                     abs=1e-8)


def test_metre_translation_is_converted_not_guessed() -> None:
    """The source table writes translations in metres; 0.0527 m is 52.7 mm."""
    in_metres = pose(I05_OPTION_A["rotation_rows"],
                     [-0.052726064, -0.037757300, 0.085536247], unit="m")
    assert relative.translation_mm(in_metres) == pytest.approx(
        I05_OPTION_A["translation"], abs=1e-6)


def test_transpose_still_looks_like_a_pose_so_it_must_be_named() -> None:
    """A transpose is orthogonal too — validation cannot catch it.

    This is exactly why every pose in this module carries an explicit
    `rotation_rows` name and why the convention is stated in the docstring:
    a transposed proper rotation passes every orthonormality check, so only
    naming the convention (or comparing two non-symmetric instances) can
    tell the two readings apart. Do not 'improve' validate_pose to reject
    a transpose — there is nothing in a single matrix to reject.
    """
    basis = I03["rotation_rows"]        # rows = A here, columns = basis
    transposed = [[basis[j][i] for j in range(3)] for i in range(3)]
    relative.validate_pose(pose(transposed, I03["translation"]))  # passes
    checked = relative.validate_pose(I03)
    assert checked["determinant"] == pytest.approx(1.0, abs=1e-6)

    # I03 is near-symmetric about Y, so its own transpose only moves the local-Y
    # image by 0.24 deg. That makes it a real instance that cannot decide the
    # convention from one axis. (The rotation AS A WHOLE differs by 9.25 deg —
    # a different measurement, pinned in test_transform_reply_warnings.)
    near_y = relative.mat_vec(I03["rotation_rows"], [0.0, 1.0, 0.0])
    near_y_t = relative.mat_vec(
        [[I03["rotation_rows"][j][i] for j in range(3)] for i in range(3)],
        [0.0, 1.0, 0.0])
    assert relative.axis_angle_deg(near_y, near_y_t) == pytest.approx(
        0.242, abs=0.01)
    # Use a conspicuously non-symmetric rotation to show the readings diverge.
    turn = math.radians(30.0)
    a = [[math.cos(turn), 0.0, math.sin(turn)],
         [0.0, 1.0, 0.0],
         [-math.sin(turn), 0.0, math.cos(turn)]]
    a_t = [[a[j][i] for j in range(3)] for i in range(3)]
    local_x = [1.0, 0.0, 0.0]
    assert relative.axis_angle_deg(
        relative.mat_vec(a, local_x), relative.mat_vec(a_t, local_x)) == pytest.approx(60.0, abs=1e-6)


def test_axis_distance_not_skew_line_distance() -> None:
    """A disc 62 mm off the rivet axis must report 62 mm, not ~0."""
    origin = [-48.343652, -49.817565, 147.263798]
    axis = [-0.052162, -0.998627, -0.004763]
    point = [-52.759668, -38.234445, 85.426977]
    result = relative.point_distance_to_axis(point, origin, axis)
    assert result["distance_mm"] == pytest.approx(62.093, abs=0.01)


def test_axis_angle_ignores_direction_sign() -> None:
    a = [0.056310, 0.996781, 0.057063]
    assert relative.axis_angle_deg(a, a) == pytest.approx(0.0)
    assert relative.axis_angle_deg(a, [-x for x in a]) == pytest.approx(0.0)
    assert relative.axis_angle_deg([1, 0, 0], [0, 1, 0]) == pytest.approx(90.0)


def test_local_vector_ignores_translation() -> None:
    """Directions rotate; only points are translated."""
    world_direction = [0.0, 1.0, 0.0]
    in_part = relative.local_vector(I05_OPTION_B, world_direction)
    back = relative.mat_vec(I05_OPTION_B["rotation_rows"], in_part)
    assert back == pytest.approx(world_direction, abs=1e-6)


def test_tool_reports_relative_placement_without_catia() -> None:
    """The tool must work on literal poses — no COM, no open document."""
    from catia_mcp.tools.assembly import AssemblyTools

    tools = AssemblyTools(None)
    args = {
        "reference_pose": I03,
        "target_pose": I05_OPTION_B,
        "points": [
            {"label": "disc centre", "point": [0, 0, 0], "frame": "target"},
        ],
    }
    envelope = tools.execute("catia_relative_placement", args)
    # P2 (2026-12-12 report): success is the operation envelope, not bare text.
    assert envelope["ok"] is True
    assert envelope["code"] == "OK"
    assert envelope["tool"] == "catia_relative_placement"
    assert envelope["modified"] is False
    report = envelope["data"]
    assert report["basis"] == "literal pose"
    assert report["target"] == "literal pose"
    # The target's origin in the lower jaw's frame decides the seat.
    assert report["relative"]["origin_of_target_in_basis_mm"] == pytest.approx(
        [0.0000, -0.2788, -5.2896], abs=1e-3)
    pt = report["points"][0]
    assert pt["in_basis_mm"] == pytest.approx([0.0000, -0.2788, -5.2896], abs=1e-3)
    assert pt["world_mm"] == pytest.approx(I05_OPTION_B["translation"], abs=1e-3)


def test_tool_converts_metre_pose_to_mm() -> None:
    from catia_mcp.tools.assembly import AssemblyTools

    tools = AssemblyTools(None)
    in_metres = {
        "rotation_rows": I05_OPTION_A["rotation_rows"],
        "translation": [-0.052726064, -0.037757300, 0.085536247],
        "translation_unit": "m",
    }
    envelope = tools.execute("catia_relative_placement", {
        "reference_pose": I03,
        "target_pose": in_metres,
    })
    assert envelope["data"]["relative"]["origin_of_target_in_basis_mm"] == pytest.approx(
        [0.0000, 0.1999, -5.3969], abs=1e-3)


def test_literal_path_never_touches_the_connection() -> None:
    """P1 (2026-12-12 report): a literal-pose call must not connect at all.

    The 12 offline tests above prove the algebra; they all call the tool
    directly and never cross the server's `ensure_connected()` gate, which is
    why the release shipped with the literal path answering COM_ERROR on a
    machine with no CATIA. This test pins the tool-level half: even an
    AssemblyTools whose connection raises is fine on the literal path, and
    still asks for the connection when a component name is given.
    """
    from catia_mcp.tools.assembly import AssemblyTools

    class RefusingConnection:
        asked = 0

        def ensure_connected(self) -> None:
            RefusingConnection.asked += 1
            raise RuntimeError("ENSURE_CONNECTED_CALLED")

    tools = AssemblyTools(RefusingConnection())
    envelope = tools.execute("catia_relative_placement", {
        "reference_pose": I03, "target_pose": I05_OPTION_B})
    assert envelope["ok"] is True
    assert RefusingConnection.asked == 0        # literal path never connects

    with pytest.raises(RuntimeError, match="ENSURE_CONNECTED_CALLED"):
        tools.execute("catia_relative_placement", {
            "basis": "P03_lower", "target": "P05_file"})
    assert RefusingConnection.asked == 1        # component path does
