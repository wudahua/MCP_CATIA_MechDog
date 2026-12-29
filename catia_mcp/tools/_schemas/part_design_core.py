"""Core PartDesign tool schemas (solid creation, dress-up, holes, patterns)."""
from __future__ import annotations
from typing import Any

_EDGE_ANCHOR_PROPERTIES: dict[str, Any] = {
    "edge_anchors": {
        "type": "array",
        "items": {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 3,
            "maxItems": 3,
        },
        "description": (
            "Edges given as [x, y, z] points that lie ON them. Each anchor is "
            "matched to the edge whose minimum distance to it is smallest, and "
            "the reply states the edge name and the measured distance for every "
            "anchor - so 'I selected the wrong edge' becomes visible instead of "
            "producing a legal fillet in the wrong place. An anchor that is "
            "outside anchor_tol, or equally close to two edges, is refused with "
            "the candidates and their distances. Can be combined with edge_names."
        ),
    },
    "anchor_tol": {
        "type": "number",
        "default": 0.5,
        "exclusiveMinimum": 0,
        "description": (
            "How far an anchor may sit from the edge it means, in mm. 0.5 "
            "accepts a coordinate rounded to a tenth; tighten it when two "
            "candidate edges pass close together."
        ),
    },
    "on_anchor_miss": {
        "type": "string",
        "enum": ["fail", "skip"],
        "default": "fail",
        "description": (
            "'fail' (default) refuses the whole batch if ANY anchor is beyond "
            "anchor_tol or ambiguous, and lists every one of them - nothing is "
            "filleted, so no edge gets a feature nobody asked for. 'skip' fillets "
            "the anchors that do match and reports the misses in the reply, which "
            "is what a long coordinate table needs: 20 anchors with one bad "
            "coordinate should not cost 20 round trips."
        ),
    },
    "resolve_only": {
        "type": "boolean",
        "default": False,
        "description": (
            "Match the anchors and STOP - build nothing, return JSON. Each row "
            "carries {anchor, edge, fingerprint, length_mm, bounded_by, "
            "distance_mm, status}. Matching costs one measurement per anchor per "
            "edge of the body (46 ms each on the 91-edge part in the 2026-12-02 "
            "report, 3.3 s for one anchor), and every call that takes anchors "
            "pays it again - so a caller with a coordinate table should resolve "
            "ONCE here, then address the edges by 'fingerprint', which needs no "
            "sweep at all. Nothing is created, so this is safe to run against a "
            "part you are not ready to change."
        ),
    },
}


def get_core_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "catia_pad",
            "description": (
                "Create a Pad (extrusion) from the last sketch: a 2D profile "
                "extruded along the sketch plane's normal. `direction` picks the "
                "side ('normal', 'reverse', or 'both' with symmetric=true). "
                "A pad that adds no material in the requested direction is "
                "FLIPPED and re-measured, and if that side grows the body the "
                "feature is KEPT and the reply says "
                "'direction auto-flipped to reach material' - the same behaviour "
                "catia_pocket has had since 0.3.4, because a seed sketch sitting "
                "on the material boundary is the common case, not an error. Only "
                "when BOTH orientations add nothing is the pad rolled back, and "
                "then the reply states that both were measured and whether your "
                "sketch is still in the tree. "
                "AN OPEN CURVE IN THE SKETCH IS REFUSED BEFORE CATIA IS ASKED: "
                "one free endpoint anywhere makes the whole profile unusable - "
                "measured on B30 2026-11-13, a circle alone cut 603.2 mm3 and the "
                "same circle with one open spline (through it or inside it) or "
                "one open line removed 0 mm3 in all three cells. The refusal names "
                "the free points; allow_open_curves=true sends it anyway."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "allow_open_curves": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Skip the open-outline refusal and let CATIA decide. "
                            "Measured 3/3 to remove nothing, so this is only for "
                            "the case where the drawing record is wrong about "
                            "what the sketch holds (a sketch edited by hand "
                            "after the tools drew it)."
                        ),
                    },
                    "open_tolerance_mm": {
                        "type": "number",
                        "description": (
                            "How wide a gap between two sketch ends still "
                            "counts as a JOINED corner, in mm. Default 0.001 "
                            "(the JUNCTION_TOL the guard uses). Raise it when "
                            "the sketch came from coordinates rounded to a few "
                            "decimals: the 2026-12-16 report's TXT arcs left "
                            "0.001 mm gaps at 4 corners and catia_pad refused "
                            "with SKETCH_HAS_OPEN_CURVES. Measured: a 0.0002 "
                            "mm gap was closed by CATIA at update by itself; "
                            "0.001 mm is the size this lets through to CATIA. "
                            "Above about 0.05 it is a real gap, not a rounding."
                        ),
                    },
                    "height": {
                        "type": "number",
                        "description": (
                            "Extrusion height in mm, on ONE side of the sketch "
                            "plane. For two different extents use limit1/limit2 "
                            "instead - they are the same feature, not two pads. "
                            "Omit it when limit_mode says where to stop; the "
                            "one case where a number is still the right answer "
                            "is a face that steps (see limit_mode)."
                        ),
                    },
                    "limit_mode": {
                        "type": "string",
                        "enum": ["blind", "up_to_next", "up_to_plane"],
                        "default": "blind",
                        "description": (
                            "Where the pad stops, instead of how far it runs. "
                            "'blind' (default) uses height/limit1/limit2. "
                            "'up_to_next' grows toward the material and ends ON "
                            "the first face it meets - on a CURVED face the end "
                            "face follows the curve, which is the 'extrude to "
                            "the body' that a tread block or a rib needs. "
                            "Measured on B30 2026-12-11: a 10x10 profile 40 mm "
                            "off an R20 cylinder, padded toward it, added "
                            "2021.0331 mm3 - the analytic volume trimmed by the "
                            "cylinder's outer surface - and the same sketch "
                            "40 mm the other way (material behind it) still "
                            "added 2021.0331, because this mode goes to the "
                            "face, not to the direction sign. Costs one node, "
                            "no extra body and no boolean. 'up_to_plane' stops "
                            "on a main datum plane (limit_plane) and does NOT "
                            "stop at the body: measured the same day, a pad "
                            "from z=40 down to PlaneXY added +3000.0000 "
                            "through a plate that ends at z=10. "
                            "NOT AVAILABLE on this build, each measured: "
                            "up_to_last (LimitMode=2) and up_thru_next (5) both "
                            "answered 2021.0331 on the cylinder above, i.e. the "
                            "same first face, so nothing here goes THROUGH a "
                            "wall; up_to_surface (4) takes a face reference and "
                            "then fails the update. For a face that steps, give "
                            "height= the distance to the face under the profile "
                            "- no mode can tell two faces apart on this build."
                        ),
                    },
                    "limit_plane": {
                        "type": "string",
                        "enum": ["xy", "yz", "zx"],
                        "description": (
                            "The main datum plane limit_mode='up_to_plane' "
                            "stops on. The pad crosses whatever is in the way, "
                            "so this is not 'to the body'. An arbitrary offset "
                            "plane is arithmetic, not a mode: height = "
                            "|offset - the sketch plane's coordinate|, exactly."
                        ),
                    },
                    "through_all": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Alias of limit_mode='up_to_next': grow toward the "
                            "material and stop on the first face met. It is NOT "
                            "CATIA's up-to-last, and that is measured rather "
                            "than assumed - on B30 2026-12-11 a pad 40 mm off "
                            "an R20 cylinder answered 2021.0331 mm3 (the "
                            "profile trimmed by the cylinder's outer surface) "
                            "with LimitMode 1, 2 AND 5 alike, while going "
                            "through the cylinder would have added 5978.9669. "
                            "So 'through' in CATIA's sense does not exist for a "
                            "pad here; what does exist is exactly what a "
                            "'boss / extrude to the body' asks for. The pad's "
                            "side is decided by where the material is, so the "
                            "requested side must hold material: when it does "
                            "not, the call refuses with THROUGH_ALL_NO_MATERIAL "
                            "and prints both distances (the 2026-12-06 report's "
                            "200 mm rod was a pad pointed at air). One face "
                            "only - a body whose far side STEPS cannot be "
                            "expressed, and height=<distance to the face under "
                            "the profile> is still the exact answer there."
                        ),
                    },
                    "limit1": {
                        "type": "number",
                        "description": (
                            "Two-sided extrusion: how far the pad runs toward "
                            "the sketch normal's positive side, in mm. Give "
                            "limit2 as well for the other side - one Pad whose "
                            "two extents differ, which is what a SolidWorks "
                            "'blind 57.5 / blind 4.5' becomes. Measured on B30 "
                            "2026-11-19: limit1=5, limit2=3 on a 20x10 profile "
                            "gave z -3.000..+5.000 and 1600 mm3 "
                            "(200 mm2 x 8). ONE feature in the tree instead "
                            "of two pads; the face count is the same either "
                            "way (72/191/120 measured both routes - CATIA "
                            "merges the coplanar walls), so the gain is the "
                            "tree and the volume, not the topology."
                        ),
                    },
                    "limit2": {
                        "type": "number",
                        "description": (
                            "How far the same Pad runs the OTHER way from the "
                            "sketch plane, in mm (CATIA's Limit 2). 0 or "
                            "omitted is one-sided. 'direction' decides which "
                            "side limit1 counts on, and reverse FLIPS THE "
                            "PAIR about the sketch plane - limit1 keeps its "
                            "magnitude and changes side (limit1=1, limit2=4 "
                            "with reverse gives z -4..+1, not -1..+4). "
                            "Measured on B30 2026-11-19."
                        ),
                    },
                    "direction": {
                        "type": "string",
                        "description": "Extrusion direction: 'normal' (default), 'reverse', 'both'",
                        "enum": ["normal", "reverse", "both"],
                        "default": "normal",
                    },
                    "auto_flip": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "Allow CATIA to auto-flip direction when requested side has no material. "
                            "Pass false in CrossCAD-IR paths so direction stays strictly deterministic."
                        ),
                    },
                    "allow_zero_delta": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Keep a valid pad that updates cleanly inside existing solid material "
                            "(zero net volume delta, emitting warning 'zero_material_delta'). "
                            "Used by CrossCAD-IR canonical_datum buried-boss semantics (SW-08 F6)."
                        ),
                    },
                    "symmetric": {
                        "type": "boolean",
                        "description": (
                            "Mirror the pad about the sketch plane. The documented "
                            "contract is that the TOTAL thickness is 'height' "
                            "(each side gets height/2). CATIA's own IsSymmetric is a "
                            "mirrored extent that gives each side the full dimension; "
                            "the tool halves it for you."
                        ),
                        "default": False,
                    },
                    "insert_after": {
                        "type": "string",
                        "description": (
                            "Name of a SOLID feature of the active body "
                            "('凸台.1', '凹槽.2'): the new feature is built "
                            "directly AFTER it in the history instead of at "
                            "the end. Until 0.3.164 this server always "
                            "appended, because _prepare_body puts "
                            "InWorkObject back on the body before every "
                            "factory call - and the 2026-11-23 report's "
                            "15-feature part needed one feature moved out of "
                            "the middle (P1-4). MEASURED on B30 2026-11-23: "
                            "with InWorkObject left on the first feature, "
                            "CATIA itself places a raw AddNewPocket at index "
                            "2 of 3 ([凸台.1, 凹槽.2, 凹槽.1]), so the "
                            "insertion point exists - this server was the "
                            "thing in front of it. "
                            "IT IS NOT ONE FEATURE BEING BUILT. Every "
                            "feature after the insertion point is "
                            "recomputed, and UpdateObject alone does not do "
                            "that: the new feature's own update leaves the "
                            "volume unchanged until a full part.Update() "
                            "(measured: 87738.0533 -> 85476.1066 only after "
                            "Update). So this call rebuilds the whole part "
                            "and is slower by the cost of the tail. If the "
                            "rebuild fails - a fillet whose edge got "
                            "shorter, a pocket whose support moved - the new "
                            "feature is taken back out, the reply says "
                            "whether the part is whole again and, if not, "
                            "which element still fails. "
                            "The reply also reads the tree back: a feature "
                            "can add exactly the right material and still "
                            "sit at the wrong place, so 'Placed at position "
                            "3 of 5' is a reading, not a claim. Naming a "
                            "feature that is not in this body is refused "
                            "before anything is built, with the body's "
                            "features and their positions. Omit it to "
                            "append, which is what every call did before."
                        ),
                    },
                    "sketch_name": {
                        "type": "string",
                        "description": "Name of sketch to use. If not specified, uses the last created sketch.",
                    },
                },
                "required": [],
                # One of the two extent FORMS, checked by the schema so a
                # call with neither is rejected before CATIA is touched:
                # height for one side, limit1 (with optional limit2) for two.
                "anyOf": [{"required": ["height"]}, {"required": ["limit1"]}],
            },
        },
        {
            "name": "catia_edit_pad",
            "description": (
                "CHANGE THE DEPTH OF A FEATURE THAT ALREADY EXISTS - a pad, a "
                "pocket, a shaft or a groove - instead of throwing the part "
                "away. Until 0.3.161 the only way to fix a pad built to the "
                "wrong depth was to delete it, which breaks every feature "
                "after it, so the 2026-11-23 report rebuilt a 15-feature part "
                "twice for a 5 mm mistake (P1-4). "
                "MEASURED on B30 2026-11-23: Pad.FirstLimit.Dimension.Value "
                "reads and writes (80 -> 20 on a 25x45 block gave 22500 mm3, "
                "exactly 25*45*20), SecondLimit.Dimension.Value reads 0 on a "
                "one-sided pad, and Pad.IsSymmetric reads. WHAT CANNOT BE "
                "EDITED, and is not offered: the DIRECTION (Pad.Direction, "
                "Pad.Reversed, Pad.Symmetric, FirstLimit.Type all raise "
                "'Item.X' on this build), a seed surface, and any reordering "
                "(Part and Body have no Insert/Reorder). A pad that points "
                "the wrong way is still a rebuild - what this fixes is the "
                "SIZE. "
                "The reply gives the old and new value, the volume before and "
                "after, and the IMPLIED AREA of the change (volume moved / "
                "depth changed) - a pad whose sketch is 25 x 45 answers 1125 "
                "mm2 there, and a change that landed on the wrong side "
                "answers the same number with the opposite sign."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "feature_name": {
                        "type": "string",
                        "description": (
                            "Feature to change ('凸台.1', '凹槽.2' - see "
                            "catia_list_features). Any Part Design feature that "
                            "carries a FirstLimit works; one that does not is "
                            "refused by name."
                        ),
                    },
                    "height": {
                        "type": "number",
                        "description": (
                            "New depth of the FIRST limit, in mm. This is the "
                            "number catia_pad was given as 'height'."
                        ),
                    },
                    "second_height": {
                        "type": "number",
                        "description": (
                            "New depth of the SECOND limit, in mm. A one-sided "
                            "pad reads 0 here, and setting it makes the pad "
                            "TWO-SIDED: measured on B30 2026-11-23, a 25x45 pad "
                            "at 20 mm plus a 5 mm second limit gave 28125 mm3, "
                            "exactly 25*45*25. Leave it out to keep the feature "
                            "one-sided."
                        ),
                    },
                    "symmetric": {
                        "type": "boolean",
                        "description": (
                            "Set the feature's IsSymmetric flag. It reads back "
                            "on this build; when the read-back disagrees the "
                            "change is undone and the call says so."
                        ),
                    },
                },
                "required": ["feature_name"],
            },
        },
        {
            "name": "catia_pocket",
            "description": (
                "Create a Pocket (cut extrusion) from a sketch. Removes material "
                "by extruding a 2D profile into the solid. Give either `depth` or "
                "`through_all`. This is also the tool for a plain cylindrical hole: "
                "sketch a circle and cut it."
                "SCOPE: a pocket cuts EVERYTHING it passes through in the active "
                "body - there is no 'only this object' argument, so a through cut "
                "meant for one panel also opens whatever else lies in its path. "
                "To isolate a cut, put the target in its own body "
                "(catia_new_body, catia_set_active_body), cut there, and combine "
                "with catia_boolean; or use a shallow depth that stops inside the "
                "panel. Reported 2026-11-07, P7, where a through-all slot opened "
                "the hull side behind it."
                "A SKETCH WITH AN OPEN CURVE IS REFUSED UP FRONT (several "
                "CLOSED regions are fine - see below). A sketch that holds "
                "a closed region plus an open curve - the boundary that divides "
                "the region into pieces - removes NOTHING: measured on B30 "
                "2026-11-13, a circle alone cut 603.2 mm3 and the same circle "
                "with one open spline through it, one inside it, or one open "
                "line through it all removed 0 mm3 (NO_MATERIAL). The open curve "
                "does not have to divide anything. This is checked from the "
                "drawing record BEFORE CATIA runs, so the failure costs no "
                "rollback and no feature node; the reply names the free points. "
                "SEVERAL CLOSED REGIONS CUT IN ONE CALL, and that is the "
                "measured default: a sketch holding two closed circles r=5 on a "
                "100x80x10 plate removed 785.3982 mm3 in one pocket (two D10 x 5 "
                "holes, two cylindrical r=5 faces, one node in the tree) on B30 "
                "2026-12-04. So a multi-region cut is ONE sketch and ONE pocket, "
                "not one sketch per region. "
                "There is no 'cut only this region' argument - draw each region "
                "in its own sketch, or pass allow_open_curves=true to send the "
                "sketch to CATIA anyway."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "allow_open_curves": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Skip the open-outline refusal and let CATIA decide. "
                            "Measured 3/3 to remove nothing, so this is only for "
                            "the case where the drawing record is wrong about "
                            "what the sketch holds."
                        ),
                    },
                    "open_tolerance_mm": {
                        "type": "number",
                        "description": (
                            "How wide a gap between two sketch ends still "
                            "counts as a JOINED corner, in mm. Default 0.001 "
                            "(the JUNCTION_TOL the guard uses). Raise it for "
                            "a sketch drawn from rounded coordinates (the "
                            "2026-12-16 report's 0.001 mm arc-end gaps). "
                            "Above about 0.05 it is a real gap, not a rounding."
                        ),
                    },
                    "depth": {
                        "type": "number",
                        "description": "Cut depth in mm. Omit when through_all is true.",
                    },
                    "limit1": {
                        "type": "number",
                        "description": (
                            "Two-sided cut: how far the pocket runs toward the "
                            "sketch normal's positive side, in mm. Give limit2 "
                            "for the other side - one Pocket whose two depths "
                            "differ (catia_pad has the same pair; measured "
                            "there on B30 2026-11-19, z -3..+5 for limit1=5, "
                            "limit2=3)."
                        ),
                    },
                    "limit2": {
                        "type": "number",
                        "description": (
                            "How far the same Pocket cuts the OTHER way from "
                            "the sketch plane, in mm. 0 or omitted = one-sided."
                        ),
                    },
                    "through_all": {
                        "type": "boolean",
                        "description": (
                            "Cut through the whole solid (CATIA 'up to last'), "
                            "whatever its thickness. Ignored if depth is given. "
                            "Combine with direction='both' to reach through from "
                            "a mid-plane sketch: that is built as two up-to-last "
                            "cuts, because one 'through all' only goes one way "
                            "(measured 2026-10-23: half the expected volume)."
                        ),
                        "default": False,
                    },
                    "direction": {
                        "type": "string",
                        "description": (
                            "Cut direction: 'normal' (default), 'reverse', "
                            "or 'both' (same as symmetric=true). 'DEPTH IS THE "
                            "TOTAL, on 'both' AS WELL': depth=14 removes 7 mm on "
                            "each side of the sketch plane, not 14. Reported "
                            "2026-11-13 after depth=14 cut y = -7..+7 on a 26 mm "
                            "wall and depth=28 was needed to go through - the "
                            "old text only said this for symmetric=true. "
                            "HOW MANY FEATURES: one, when the sketch plane sits "
                            "on a face (measured on B30 2026-11-13: a pocket on "
                            "a 40x40x10 block answered '5.000 mm total, 2.500 "
                            "each side' and added ONE '凹槽.1'). TWO when the "
                            "plane sits INSIDE the material - a mid-plane sketch "
                            "is built as two one-sided cuts, so the tree gains "
                            "'凹槽.1' and '凹槽.2' and the reply says 'two "
                            "one-sided cuts' (measured the same day, offset=5 on "
                            "a 10 mm block). Bookkeeping by feature count is off "
                            "by one in that case; catia_list_features shows both. "
                            "THE SECOND COST IS TOPOLOGY, AND IT DEPENDS ON THE "
                            "GEOMETRY - measured in both directions. The "
                            "2026-11-21 report's P01 skirt window came back with "
                            "37 faces against the source's 33, the extras "
                            "arriving as duplicate pairs at the sketch plane "
                            "(Face.4/Face.26 at 28.901 mm2, Face.5/Face.25 at "
                            "1191.621 mm2). A controlled through-cut from the "
                            "mid-plane of a 100x60x20 block did NOT split "
                            "anything on B30 the same day: 10 faces, exactly the "
                            "same as the same window cut one-sided from the top. "
                            "So neither 'it always splits' nor 'it never does' "
                            "is true; if a face count is your acceptance "
                            "criterion, cut ONE side from a sketch on an offset "
                            "plane (reported 2026-11-21, P1-13)."
                        ),
                        "enum": ["normal", "reverse", "both"],
                        "default": "normal",
                    },
                    "auto_flip": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "Allow CATIA to auto-flip direction when requested side has no material. "
                            "Pass false in CrossCAD-IR paths so direction stays strictly deterministic."
                        ),
                    },
                    "symmetric": {
                        "type": "boolean",
                        "description": (
                            "Cut equally on both sides of the sketch plane - "
                            "CATIA's 'mid-plane' cut. The documented contract is "
                            "that the TOTAL depth is 'depth' (each side gets "
                            "depth/2); the tool halves the dimension it hands to "
                            "CATIA, whose IsSymmetric is a mirrored extent. This "
                            "is how a spec's 'mid-plane cut 38.1' is meant: the "
                            "slot ends up 38.1 long in total, not 76.2."
                        ),
                        "default": False,
                    },
                    "insert_after": {
                        "type": "string",
                        "description": (
                            "Name of a SOLID feature of the active body "
                            "('凸台.1', '凹槽.2'): the new feature is built "
                            "directly AFTER it in the history instead of at "
                            "the end. Until 0.3.164 this server always "
                            "appended, because _prepare_body puts "
                            "InWorkObject back on the body before every "
                            "factory call - and the 2026-11-23 report's "
                            "15-feature part needed one feature moved out of "
                            "the middle (P1-4). MEASURED on B30 2026-11-23: "
                            "with InWorkObject left on the first feature, "
                            "CATIA itself places a raw AddNewPocket at index "
                            "2 of 3 ([凸台.1, 凹槽.2, 凹槽.1]), so the "
                            "insertion point exists - this server was the "
                            "thing in front of it. "
                            "IT IS NOT ONE FEATURE BEING BUILT. Every "
                            "feature after the insertion point is "
                            "recomputed, and UpdateObject alone does not do "
                            "that: the new feature's own update leaves the "
                            "volume unchanged until a full part.Update() "
                            "(measured: 87738.0533 -> 85476.1066 only after "
                            "Update). So this call rebuilds the whole part "
                            "and is slower by the cost of the tail. If the "
                            "rebuild fails - a fillet whose edge got "
                            "shorter, a pocket whose support moved - the new "
                            "feature is taken back out, the reply says "
                            "whether the part is whole again and, if not, "
                            "which element still fails. "
                            "The reply also reads the tree back: a feature "
                            "can add exactly the right material and still "
                            "sit at the wrong place, so 'Placed at position "
                            "3 of 5' is a reading, not a claim. Naming a "
                            "feature that is not in this body is refused "
                            "before anything is built, with the body's "
                            "features and their positions. Omit it to "
                            "append, which is what every call did before."
                        ),
                    },
                    "sketch_name": {
                        "type": "string",
                        "description": "Name of sketch to use. If not specified, uses the last sketch.",
                    },
                },
            },
        },
        {
            "name": "catia_shaft",
            "description": (
                "Create a Shaft (solid of revolution) from a sketch. "
                "The profile must be a closed contour; it is revolved about one "
                "of the sketch's axes (see `axis`). Use this for stepped shafts, "
                "pistons, covers - anything whose cross-section is a polygon "
                "turned 360 degrees, which Pad cannot produce. "
                "THIN-WALLED REVOLVE (a rim, a cup, a ``RevolutionThin``): draw "
                "the WALL first with catia_sketch_profile(offset={\"distance\": t, "
                "\"side\": ...}) and revolve that closed outline here. Its reply "
                "carries the Pappus volume (2*pi*first moment of the area), so "
                "the shaft's measured volume can be checked against arithmetic "
                "rather than against the source file. There is no 'thin' "
                "keyword on this tool on purpose: a shaft CONSUMES the sketch "
                "it is given, so building the wall inside this call would have "
                "to create a second sketch, draw into it and leave the section "
                "nobody wants in the tree - two calls do the same job with one "
                "sketch and a volume check in between."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "angle": {
                        "type": "number",
                        "description": (
                            "Revolution angle in degrees (default: 360 for full "
                            "revolution), swept on ONE side of the profile "
                            "plane. For 'the same sweep either side of that "
                            "plane' - a 67 deg segment centred on it - use "
                            "angle1/angle2 instead."
                        ),
                        "default": 360,
                    },
                    "angle1": {
                        "type": "number",
                        "description": (
                            "Revolution angle swept toward one side of the "
                            "profile plane, in degrees. With angle2 it makes "
                            "one Shaft whose segment straddles the plane - "
                            "CATIA's Angle 1 / Angle 2. Measured on B30 "
                            "2026-11-19: angle1=30, angle2=30 swept the same "
                            "total as a single 60 (1570.7963 mm3 both times) "
                            "but its extent moved, so angle2 really is the "
                            "OTHER side. A report's '67 deg, symmetric about "
                            "the mid-plane' is angle1=33.5, angle2=33.5."
                        ),
                    },
                    "angle2": {
                        "type": "number",
                        "description": (
                            "Revolution angle swept the other way from the "
                            "profile plane, in degrees (default 0). Only read "
                            "when angle1 is given."
                        ),
                        "default": 0,
                    },
                    "axis_ref": {
                        "type": "string",
                        "description": (
                            "Optional explicit revolution axis reference (e.g. GSD line, "
                            "edge, or feature axis name); overrides 'axis' when provided."
                        ),
                    },
                    "axis": {
                        "type": "string",
                        "description": (
                            "Axis to revolve about. 'horizontal' (default) is the "
                            "sketch's H axis (u axis, v=0) and suits a profile "
                            "drawn above it with x = axial, y = radius; "
                            "'vertical' is the V axis. WHICH WAY THOSE POINT IN "
                            "PART COORDINATES DEPENDS ON THE PLANE, and the "
                            "reply now names it: on xy H=+X V=+Y, on yz H=+Y "
                            "V=+Z, on zx H=+Z V=+X. A ring whose bore must be "
                            "along Y is therefore revolved about the vertical "
                            "of an xy sketch, not of a zx one - drawn on zx the "
                            "same wire turns about X and comes out crosswise "
                            "with the same volume, area and (0,0,0) centre of "
                            "gravity (nail-clipper P05, 2026-12-12). ANY OTHER "
                            "VALUE IS AN "
                            "ELEMENT NAME - a catia_gsd_line, 'Edge.3', the axis "
                            "of an earlier feature - and that works: measured on "
                            "B30 2026-11-14, the same profile revolved about "
                            "three lines gave 28274.33 / 18849.56 / 84823.00 mm3, "
                            "each matching 2*pi*R*area for that line's own "
                            "distance. A construction line INSIDE the sketch is "
                            "still refused by CATIA at update - draw the axis "
                            "outside the sketch (a gsd_line) and name it here."
                        ),
                        "default": "horizontal",
                    },
                    "axis_point": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": (
                            "A point the revolution axis passes through, "
                            "[x, y, z] in part coordinates - with axis_vector "
                            "it replaces 'axis' with an explicit line and takes "
                            "the sketch frame out of the question (2026-12-17 "
                            "report, issue 2: a frame sketch's H/V direction "
                            "decides which side the profile must sit on, and "
                            "guessing it is trial and error). Measured on B30 "
                            "2026-12-17: seven grooves at negative axial "
                            "coordinates removed nothing; the same profiles at "
                            "positive coordinates cut. Give both or neither."
                        ),
                    },
                    "axis_vector": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": (
                            "Direction of the explicit revolution axis, "
                            "[dx, dy, dz] (need not be unit length). Read only "
                            "with axis_point; the two build a line in the "
                            "part's PatternAxis geometrical set and revolve "
                            "about it."
                        ),
                    },
                    "sketch_name": {
                        "type": "string",
                        "description": "Name of sketch to use.",
                    },
                },
            },
        },
        {
            "name": "catia_groove",
            "description": (
                "Create a Groove (revolution cut), e.g. a piston ring groove. "
                "Removes material by revolving a closed profile about one of the "
                "sketch's axes (see `axis`)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "angle": {
                        "type": "number",
                        "description": (
                            "Revolution angle in degrees (default: 360), swept "
                            "on ONE side of the profile plane. Use "
                            "angle1/angle2 for a groove centred on that plane."
                        ),
                        "default": 360,
                    },
                    "angle1": {
                        "type": "number",
                        "description": (
                            "Sweep toward one side of the profile plane, in "
                            "degrees - see catia_shaft, where the pair is "
                            "measured."
                        ),
                    },
                    "angle2": {
                        "type": "number",
                        "description": (
                            "Sweep the other way from the profile plane, in "
                            "degrees (default 0). Only read when angle1 is "
                            "given."
                        ),
                        "default": 0,
                    },
                    "axis": {
                        "type": "string",
                        "description": (
                            "Axis to revolve about: 'horizontal' (default), "
                            "'vertical', or the NAME OF AN ELEMENT - a "
                            "catia_gsd_line or an edge - which is measured to "
                            "work (see catia_shaft). A construction line inside "
                            "the sketch is refused by CATIA at update."
                        ),
                        "default": "horizontal",
                    },
                    "axis_ref": {
                        "type": "string",
                        "description": (
                            "Optional explicit revolution axis reference (e.g. GSD line, "
                            "edge, or feature axis name); overrides 'axis' when provided."
                        ),
                    },
                    "axis_point": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": (
                            "A point the revolution axis passes through, "
                            "[x, y, z] in part coordinates - with axis_vector "
                            "it replaces 'axis' with an explicit line and takes "
                            "the sketch frame out of the question (2026-12-17 "
                            "report, issue 2: a frame sketch's H/V direction "
                            "decides which side the profile must sit on, and "
                            "guessing it is trial and error). Measured on B30 "
                            "2026-12-17: seven grooves at negative axial "
                            "coordinates removed nothing; the same profiles at "
                            "positive coordinates cut. Give both or neither."
                        ),
                    },
                    "axis_vector": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": (
                            "Direction of the explicit revolution axis, "
                            "[dx, dy, dz] (need not be unit length). Read only "
                            "with axis_point; the two build a line in the "
                            "part's PatternAxis geometrical set and revolve "
                            "about it."
                        ),
                    },
                    "sketch_name": {
                        "type": "string",
                        "description": "Name of sketch to use.",
                    },
                },
            },
        },
        {
            "name": "catia_fillet",
            "description": (
                "Add a fillet (rounded edge) to one or more edges of the current "
                "solid. Specify the radius and the edge names or feature to fillet. "
                "Pass 'edge_names' to fillet several edges in one call: each edge "
                "becomes its own feature, and if the single batch rebuild fails "
                "they are retried one at a time - the reply reports which ones "
                "took and why the others did not. Omit every edge argument to "
                "round ALL edges of the body: the tool enumerates them (CATIA's "
                "whole-feature fillet call does not build on B30 - measured on a "
                "2-edge cylinder, a 12-edge rectangle and two polylines), builds "
                "one feature per edge, and stops retrying above max_edges. "
                "Prefer the 'fingerprint' from "
                "catia_list_edges ('L17.6112|Pad.6;2|Sketch.7;2') over 'Edge.N': "
                "the index is renumbered by every feature, the fingerprint is "
                "re-resolved when the call runs. When the source data gives "
                "COORDINATES instead of edge names - 'R2.5 on the edge at "
                "(0, 65, -20)' - pass them as edge_anchors: each one is matched "
                "to the nearest edge, and the reply states the edge name and the "
                "measured distance for every anchor. An anchor that matches "
                "nothing within anchor_tol, or matches two edges equally well, "
                "is refused rather than guessed.\n"
                "A NAMED EDGE THAT DOES NOT TAKE THE ROUND MAKES THE CALL FAIL: "
                "if any requested edge is left out the reply is ok:false with "
                "code=PARTIAL_EDGES_FAILED (EDGES_REJECTED when none built), the "
                "applied and rejected edges in data, and modified=true when "
                "something did build. Measured on B30 2026-11-16: two ADJACENT "
                "top edges of a box give 1 of 2 - the second one's update "
                "refuses - while two OPPOSITE edges give 2 of 2. Omit every edge "
                "argument to round all of them: that path still answers in "
                "prose, because a short edge refusing a large radius is "
                "arithmetic rather than a failed request."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "radius": {
                        "type": "number",
                        "description": "Fillet radius in mm",
                    },
                    "partial_ok": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Keep the edges that built and report the rest, "
                            "instead of failing the call. Default false: a "
                            "caller who named 12 edges and got 8 has a model "
                            "that does not match its drawing, so a partial "
                            "batch stays a failure unless this says otherwise. "
                            "With it, the built edges stay, data.rejected "
                            "carries the rest with their reasons, and the reply "
                            "is ok:true with code=PARTIAL - which is what makes "
                            "it survive a stop_on_error plan. Measured on B30 "
                            "2026-12-06: 8 of 12 builds, 4 refused on "
                            "UpdateObject from one segmented pocket outline."
                        ),
                    },
                    "edge_name": {
                        "anyOf": [{"type": "string"}, {"type": "object"}],
                        "description": (
                            "'Edge.N' or a fingerprint from catia_list_edges, or "
                            "{\"length_mm\": 17.6112, \"faces\": [\"Pad.6;2\"]}. "
                            "Omit together with edge_names/edge_anchors to round "
                            "EVERY edge of the body: the tool enumerates them "
                            "and builds one feature per edge (see max_edges)."
                        ),
                    },
                    "edge_names": {
                        "type": "array",
                        "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
                        "description": (
                            "Several edges at once, e.g. ['Edge.4','Edge.7'] or a "
                            "list of fingerprints. Takes precedence over edge_name."
                        ),
                    },
                    "propagation": {
                        "type": "string",
                        "description": (
                            "How far the fillet may run past the edge you named. "
                            "CATIA exposes exactly TWO modes and NEITHER of them "
                            "means 'this edge and no other' (read from "
                            "PartTypeLib.tlb on B30 2026-12-02: "
                            "catMinimalFilletEdgePropagation = 0, "
                            "catTangencyFilletEdgePropagation = 1 - there is no "
                            "third value, and 2 is refused with E_INVALIDARG). "
                            "'minimal' (the default) stops where the radius can no "
                            "longer be held; on a chain that is SMOOTH all the way "
                            "that is further than it sounds - measured on the "
                            "2026-12-02 report's own part, a 10 mm edge whose "
                            "analytic removal is 19.31 mm3 removed 165.57 mm3, "
                            "i.e. 85.7 mm of R3 edge, because its upper end lands "
                            "on a tangency seam and CATIA kept going along it. "
                            "'tangency' runs to the end of every tangent-continuous "
                            "edge: same edge, same radius, 496.49 mm3 (25.7x). "
                            "Because neither mode can promise one edge, every "
                            "fillet is now measured after it builds and an over-cut "
                            "is ROLLED BACK instead of reported as success - see "
                            "allow_overcut."
                        ),
                        "enum": ["minimal", "none", "tangency"],
                        "default": "minimal",
                    },
                    "allow_overcut": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Build the fillet even when it removes more material "
                            "than the named edges can account for. The default is "
                            "to roll such a fillet back and fail, because 'the tool "
                            "cut 8.6x what the edge supports and answered ok:true' "
                            "is the most expensive reply this tool can give: the "
                            "2026-12-02 reporter only found it by subtracting "
                            "volumes by hand. Pass true when the chain is what you "
                            "actually want, or when the edge is on a body whose "
                            "volume cannot be read. "
                            "ON A HALF-THICKNESS RIM (R = plate/2, the walls become "
                            "semicircles) this is the one parameter that gets PART "
                            "of the rim built: measured 2026-12-12 on a 1 mm plate "
                            "at R0.5, edge-by-edge retry built 12 of its 50 edges "
                            "(the >=10 mm ones) and restored the volume to "
                            "+0.20 %, while the 2-10 mm edges still refused. It "
                            "does NOT give the whole rim in one feature - no "
                            "parameter here does, because CATIA's whole-feature "
                            "fillet call does not build on B30. Lowering R to slip "
                            "past the guard does not help either: the same report "
                            "measured R0.499 / 0.49 / 0.4 with 50 of 50 edges "
                            "selected and every one refused."
                        ),
                    },
                    "overcut_budget_mm3": {
                        "type": "number",
                        "description": (
                            "What these edges can remove, in mm3, when the "
                            "caller knows better than the tool. The default "
                            "budget is the 90-degree section (1 - pi/4)R^2 L, "
                            "refined by the measured dihedral when that "
                            "flags a call - but an edge between two CURVED "
                            "faces has no plane to measure, and a V-groove "
                            "or a drafted wall can legitimately be several "
                            "times the 90-degree figure. Give the number here "
                            "instead of allow_overcut=true: this keeps the "
                            "guard on, that turns it off."
                        ),
                    },
                    "max_edges": {
                        "type": "integer",
                        "default": 200,
                        "description": (
                            "Only used when edge_name/edge_names/edge_anchors "
                            "are all omitted. The tool then rounds EVERY edge "
                            "of the body and, up to this many edges, retries "
                            "each one on its own when the single batch rebuild "
                            "fails. Above it only the batch is attempted and "
                            "the reply says so: a retry is a separate rebuild "
                            "and a separate feature (measured: about 0.6 s per "
                            "edge that takes and longer for the ones that fail "
                            "- 381 edges of a real part took 458 s and left "
                            "101 features)."
                        ),
                    },
                    **_EDGE_ANCHOR_PROPERTIES,
                },
                "required": ["radius"],
            },
        },
        {
            "name": "catia_var_fillet",
            "description": (
                "Add a variable-radius edge fillet (AddNewEdgeFilletWithVaryingRadius) "
                "to one or more anchored edges of the active solid body. Supply "
                "edge_anchors (mm) plus either start_radius+end_radius OR control_points "
                "([{radius, ratio|point}], at least 2 entries). Vertex ordering is "
                "resolved against the curve endpoints via GetPointsOnCurve and GetPoint "
                "so ratio=0 always maps to the curve start and ratio=1 to the curve end."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "edge_anchors": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                        },
                        "description": "List of [x, y, z] anchor coordinates in mm identifying edges.",
                    },
                    "anchor_tol": {
                        "type": "number",
                        "default": 1.0,
                        "description": "Maximum distance (mm) allowed between an anchor and its edge.",
                    },
                    "start_radius": {
                        "type": "number",
                        "description": "Radius at curve start (ratio=0) in mm. Pair with end_radius.",
                    },
                    "end_radius": {
                        "type": "number",
                        "description": "Radius at curve end (ratio=1) in mm. Pair with start_radius.",
                    },
                    "control_points": {
                        "type": "array",
                        "minItems": 2,
                        "items": {
                            "type": "object",
                            "properties": {
                                "radius": {"type": "number", "description": "Radius at control point in mm."},
                                "ratio": {
                                    "type": "number",
                                    "minimum": 0.0,
                                    "maximum": 1.0,
                                    "description": "Normalized parameter along edge (0 = start, 1 = end).",
                                },
                                "point": {
                                    "type": "array",
                                    "items": {"type": "number"},
                                    "minItems": 3,
                                    "maxItems": 3,
                                    "description": "3D point [x, y, z] in mm used to match the control vertex.",
                                },
                            },
                            "required": ["radius"],
                        },
                        "description": "Variable-radius control points (use instead of start_radius/end_radius).",
                    },
                    "name": {
                        "type": "string",
                        "description": "Optional feature name in the PartBody tree.",
                    },
                },
                "required": ["edge_anchors"],
            },
        },
        {
            "name": "catia_stiffener",
            "description": (
                "Create a Part Design stiffener (rib) from an open profile sketch "
                "via ShapeFactory.AddNewStiffener. Measures body volume before and "
                "after Update and rolls back if the stiffener adds zero material."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sketch_name": {
                        "type": "string",
                        "description": "Name of the profile sketch (defaults to the last sketch).",
                    },
                    "thickness": {
                        "type": "number",
                        "description": "Rib thickness in mm (> 0).",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["from_side", "from_top"],
                        "default": "from_side",
                        "description": "Extrude mode: from_side (parallel to sketch plane) or from_top.",
                    },
                    "symmetric": {
                        "type": "boolean",
                        "default": True,
                        "description": "Neutral fiber symmetric thickness (default True).",
                    },
                    "reverse_direction": {
                        "type": "boolean",
                        "default": False,
                        "description": "Flip depth direction toward/away from the parent solid.",
                    },
                    "reverse_thickness": {
                        "type": "boolean",
                        "default": False,
                        "description": "Flip single-sided thickness via Stiffener.ReverseThickness().",
                    },
                    "material_direction": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Optional world unit vector [dx,dy,dz] for closed-loop depth check.",
                    },
                    "thickness_direction": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Optional world unit vector [dx,dy,dz] for single-side thickness check.",
                    },
                    "sketch_midpoint_mm": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Optional world midpoint [x,y,z] (mm) of the open rib sketch.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Optional feature name in the PartBody tree.",
                    },
                },
                "required": ["thickness"],
            },
        },
        {
            "name": "catia_chamfer",
            "description": (
                "Add a chamfer (beveled edge) to one or more edges of the "
                "current solid. Omit every edge argument to bevel ALL edges of "
                "the body: the tool enumerates them, builds one feature per "
                "edge and stops retrying above max_edges, because CATIA's "
                "whole-feature chamfer call does not build on B30 (measured: "
                "a feature reference and a body reference both fail at "
                "construction on a 2-edge cylinder and a 12-edge rectangle).\n"
                "A NAMED EDGE THAT DOES NOT TAKE THE BEVEL MAKES THE CALL FAIL: "
                "if any requested edge is left out the reply is ok:false with "
                "code=PARTIAL_EDGES_FAILED (EDGES_REJECTED when none built), the "
                "applied and rejected edges in data, and modified=true when "
                "something did build. Measured on B30 2026-11-16: two ADJACENT "
                "top edges of a box give 1 of 2 with 'UpdateObject failed' on "
                "the second, all four give 2 of 4, and two OPPOSITE edges give "
                "2 of 2 - so check whether the edges share a vertex before "
                "reading a partial result as a bad argument. Omit every edge "
                "argument to bevel all of them: that path still answers in "
                "prose, because a short edge refusing a large bevel is "
                "arithmetic rather than a failed request.\n"
                "TWO-DISTANCE (ASYMMETRIC) BEVEL: pass `length2` and the bevel "
                "is built in CATIA's catLengthLength mode instead of "
                "length+angle - `length` on one adjacent face, `length2` on "
                "the other, `angle` ignored. Measured on B30 2026-11-21 on a "
                "100 mm cube edge: 25/20 removes exactly 25*20/2*100 = "
                "25 000 mm3, where 25 mm at 20 deg removes 11 374 mm3 - so "
                "read the volume, not the face count, when checking this. "
                "WHICH face gets which distance follows the edge's own "
                "direction, not the caller's naming, and this build cannot "
                "read the two lengths back: Chamfer.Length and "
                "Chamfer.SecondLength both raise 'Item.Length' (measured on "
                "B30 2026-11-22, typed and dynamic dispatch alike), while "
                "Chamfer.Mode DOES read back. So the reply quotes the mode it "
                "read, says plainly that the lengths are the values that were "
                "sent, and reports the volume it removed against the ideal "
                "L*a*b/2 - which is the check the 2026-11-21 report did by "
                "hand. If the bevel landed on the wrong side, repeat with "
                "swap_distances=true instead of deleting and rebuilding by "
                "hand. This is what the 2026-11-21 report (P0-1) needed and "
                "had to cut two triangle sketches for."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "length": {
                        "type": "number",
                        "description": "Chamfer length in mm",
                    },
                    "partial_ok": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Keep the edges that built and report the rest, "
                            "instead of failing the call (same contract as "
                            "catia_fillet's partial_ok): the built bevels stay, "
                            "data.rejected carries the others with their "
                            "reasons, and the reply is ok:true with "
                            "code=PARTIAL so a stop_on_error plan goes on."
                        ),
                    },
                    "angle": {
                        "type": "number",
                        "description": "Chamfer angle in degrees (default: 45)",
                        "default": 45,
                    },
                    "length2": {
                        "type": "number",
                        "description": (
                            "Second distance in mm - selects a TWO-DISTANCE "
                            "(asymmetric) bevel: `length` on one adjacent "
                            "face, `length2` on the other, and `angle` is "
                            "then ignored. Measured on B30 2026-11-21: 25/20 "
                            "on a 100 mm edge removes exactly 25 000 mm3 "
                            "(25*20/2*100), against 11 374 mm3 for 25 mm at "
                            "20 deg. Omit it for the usual length+angle "
                            "bevel. Must be > 0."
                        ),
                    },
                    "edge_name": {
                        "anyOf": [{"type": "string"}, {"type": "object"}],
                        "description": (
                            "Edge to chamfer: 'Edge.N' or a fingerprint from "
                            "catia_list_edges. Omit together with edge_names/"
                            "edge_anchors to bevel EVERY edge of the body - the "
                            "tool enumerates them and builds one feature per "
                            "edge (see max_edges)."
                        ),
                    },
                    "swap_distances": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Exchange `length` and `length2` before building. "
                            "For the case the reply cannot decide for you: a "
                            "two-distance bevel landed with the long side on "
                            "the face you did not mean, and this build cannot "
                            "read the lengths back to prove it. Needs "
                            "length2; refused (nothing created) without it. "
                            "Delete the wrong feature first - this builds a "
                            "new one rather than editing the old."
                        ),
                    },
                    "edge_names": {
                        "type": "array",
                        "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
                        "description": "Several edges at once, e.g. ['Edge.3','Edge.9'] or a list of fingerprints. Takes precedence over edge_name.",
                    },
                    "max_edges": {
                        "type": "integer",
                        "default": 200,
                        "description": (
                            "Only used when every edge argument is omitted. "
                            "Up to this many edges each one is retried on its "
                            "own when the batch rebuild fails; above it only "
                            "the batch is attempted and the reply says so."
                        ),
                    },
                    "propagation": {
                        "type": "string",
                        "enum": ["minimal", "none", "tangency"],
                        "description": (
                            "Chamfer propagation mode: 'minimal' (default, "
                            "catMinimalChamfer=1) or 'tangency' "
                            "(catTangencyChamfer=0, propagates along tangent-"
                            "continuous closed loops such as filleted perimeters)."
                        ),
                    },
                    "allow_overcut": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Build the bevel even when it removes more "
                            "material than the named edges can account for. "
                            "Same rule and same floor as catia_fillet: an "
                            "over-cut is rolled back and reported as "
                            "FILLET_OVERCUT by default. Only the two-distance "
                            "form (length + length2) has an estimate; a "
                            "length/angle bevel is measured and published but "
                            "not refused, because its removed area depends on "
                            "which face the length is measured along."
                        ),
                    },
                    **_EDGE_ANCHOR_PROPERTIES,
                },
                "required": ["length"],
            },
        },
        {
            "name": "catia_hole",
            "description": (
                "Create a Hole feature on the active sketch. Supports simple, "
                "tapered, counterbored and countersunk holes. `depth` is applied "
                "through the hole's bottom limit (LimitMode 0 + Dimension), not "
                "through AddNewHoleFromSketch's second argument, which CATIA "
                "ignores - measured 2026-10-23: D4 x 4 in a 10 mm block removes "
                "50.3 mm3 and D4 x 6 removes 75.4 mm3, both exactly pi*r^2*d. The "
                "bottom is flat, so a blind hole has no drill point. "
                "WHERE THE BORE GOES: the Hole feature takes its axis from a "
                "POINT in the sketch, not from the circle's centre. A sketch "
                "holding only a circle is drilled at the SKETCH ORIGIN - "
                "measured 2026-10-27 on B30, circles at (0,0) and at (10,0) "
                "produced bit-identical parts, and a circle at (100,100) on a "
                "40x20 block drilled a bore through the middle of the block. So "
                "when the sketch was drawn in this session and holds a circle "
                "with no point at its centre, a construction point is added at "
                "that centre first (and the reply says so), and the bore's "
                "position is then CHECKED against the material actually removed: "
                "a bore that did not land on the profile is rolled back and "
                "reported as an error, never left in the tree. "
                "AN ARRAY OF BOLT HOLES IS ONE HOLE PLUS A PATTERN, not one "
                "sketch per bore: a sketch holding SEVERAL points drills ONE "
                "bore (measured 2026-12-03 on B30: two points at (10,10) and "
                "(30,30) removed 567.4502 mm3, exactly one D8.5 x 10 bore - the "
                "second point is ignored), while this hole followed by "
                "catia_rect_pattern(4x2) produced EIGHT bores in three tree "
                "elements, 4539.6014 mm3 = 8.00 bores, and kept the seed's "
                "threading mode. Build one threaded hole, then pattern it - "
                "catia_rect_pattern for a grid, catia_user_pattern plus a "
                "points sketch for a layout that is not one (the seed is KEPT, "
                "so N points give N+1 bores; measured on a 60x40x10 plate: one "
                "bore + three non-grid points = four bores, 1702.3505 mm3 of "
                "them added, four r=4.25 faces, three tree elements)."
                "`depth` is measured FROM THE SKETCH PLANE, not from the face "
                "the bore breaks out of, and the reply converts the removed "
                "volume into the bore length it actually drilled."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "diameter": {
                        "type": "number",
                        "description": "Hole diameter in mm",
                    },
                    "depth": {
                        "type": "number",
                        "description": (
                            "Hole depth in mm, measured from the SKETCH PLANE. "
                            "With the sketch on a datum plane an offset away from "
                            "the material, the bore is (distance to the face) + "
                            "depth long; the reply states the length it drilled. "
                            "Omit when through_all is true."
                        ),
                    },
                    "through_all": {
                        "type": "boolean",
                        "description": (
                            "Drill through the whole solid (CATIA 'up to last'). "
                            "Use it when the wall is thinner than the depth you "
                            "want, or when the sketch sits on a face."
                        ),
                        "default": False,
                    },
                    "type": {
                        "type": "string",
                        "description": "Hole type: 'simple', 'counterbored', 'countersunk', 'tapered'",
                        "enum": ["simple", "counterbored", "countersunk", "tapered"],
                        "default": "simple",
                    },
                    "threaded": {
                        "type": "boolean",
                        "description": (
                            "Add a thread to the bore (default: false). "
                            "CatHoleThreadingMode on B30 is 0 = threaded, "
                            "1 = smooth. Two measured facts shape this flag: "
                            "a new hole carries 1, so the thread is applied "
                            "AFTER the hole has materialized and the reply says "
                            "THREADED when it took; and a hole INHERITS the mode "
                            "of the hole before it in the same part, so this "
                            "flag is always written - leaving it at false still "
                            "resets the bore to smooth instead of inheriting the "
                            "previous thread. Pitch and thread standard are the "
                            "hole's own parameters and are NOT set here: the "
                            "thread is whatever CATIA defaults to for this "
                            "diameter, so a drawing that calls out a specific "
                            "pitch still needs the thread definition edited in "
                            "CATIA. "
                            "BUILD LIMIT: on V5-6R2022 (B32) this build cannot "
                            "thread a hole through ThreadingMode alone - the "
                            "update fails, the feature is removed again and the "
                            "call answers FEATURE_INCOMPLETE / execute with "
                            "rolled_back, so a plan that needs threads will stop "
                            "there (reported on B32 2026-11-05/06; B30 is the "
                            "verified build, and it reports NO_MATERIAL before "
                            "the write instead)."
                        ),
                        "default": False,
                    },
                    "insert_after": {
                        "type": "string",
                        "description": (
                            "Name of a SOLID feature of the active body "
                            "('凸台.1', '凹槽.2'): the hole is built directly "
                            "AFTER it in the history instead of at the end, "
                            "which is what catia_pad and catia_pocket mean by "
                            "the same argument (measured on B30 2026-11-23: "
                            "leaving InWorkObject on an earlier feature makes "
                            "CATIA insert the new one there). The whole part "
                            "is rebuilt afterwards by a full part.Update(), "
                            "because UpdateObject does not rebuild the "
                            "features that follow; if that "
                            "rebuild fails the hole is taken out and the "
                            "reply says whether the part is whole again and "
                            "what still fails. Omit it to append."
                        ),
                    },
                    "reverse": {
                        "type": "boolean",
                        "description": (
                            "Drill in the opposite direction to CATIA's default "
                            "(Hole.Reverse(); default: false)."
                        ),
                        "default": False,
                    },
                    "thread_diameter": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": (
                            "Major thread diameter in mm (must be > diameter). "
                            "Requires threaded=true."
                        ),
                    },
                    "thread_pitch": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": "Thread pitch in mm. Requires threaded=true.",
                    },
                    "thread_depth": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": (
                            "Effective thread depth in mm (for blind holes must be <= depth). "
                            "Requires threaded=true."
                        ),
                    },
                    "thread_side": {
                        "type": "string",
                        "enum": ["right", "left"],
                        "default": "right",
                        "description": "Thread handedness (default: 'right'). Requires threaded=true.",
                    },
                    "sketch_name": {
                        "type": "string",
                        "description": "Sketch containing the hole center point",
                    },
                },
                "required": ["diameter"],
            },
        },
        {
            "name": "catia_rect_pattern",
            "description": (
                "Create a Rectangular Pattern of the last feature. "
                "Duplicates a feature in a grid along two directions. Prefer "
                "dir1_axis / dir2_axis (x, y or z) over dir1_edge / dir2_edge: "
                "an edge's DIRECTION cannot be read back from any listing, so "
                "two edges of equal length give opposite directions and the only "
                "way to tell which you got is the volume delta (reported "
                "2026-10-24, with 3 attempts and 2 wasted features). Omit all "
                "four to use CATIA's origin planes, which drive dir1 along -Y "
                "and dir2 along -X on this build (measured 2026-11-08 by "
                "reading the body's box ENDPOINTS - a length delta cannot see "
                "a sign). The explicit dir1_axis/dir2_axis form builds exactly "
                "what it says: 'axis x+' moves the copies to +X. "
                "A HOLE CAN BE THE SEED: one D8.5 threaded hole patterned 4x2 "
                "at 10/20 mm on B30 2026-12-03 gave eight bores in three tree "
                "elements (pad, hole, pattern), 4539.6014 mm3 = 8.00 bores, "
                "eight cylindrical r=4.25 faces - so a bolt pattern is one "
                "hole and one pattern, not one sketch per bore. A PAD patterns "
                "the same way: one 10x15x20 rib 2x2 at 20/20 mm on B30 "
                "2026-12-03 gave 4.00 ribs (6000.0000 mm3 against 1500.0000 "
                "per rib) - so a row of identical ribs is a pattern, and only a "
                "CHIRAL one (an L-shaped rib) needs building again. "
                "A LAYOUT THAT IS NOT A GRID IS catia_user_pattern: same seed, "
                "plus a sketch holding one point per extra instance (the seed is "
                "kept, so N points give N+1). Measured: three non-grid points "
                "around one D8.5 bore gave four bores, 1702.3505 mm3 of them "
                "added, four r=4.25 faces, three tree elements."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dir1_axis": {
                        "type": "string",
                        "enum": ["x", "y", "z"],
                        "description": (
                            "Direction 1 as a global axis (recommended). Do not "
                            "combine with dir1_edge."
                        ),
                    },
                    "dir2_axis": {
                        "type": "string",
                        "enum": ["x", "y", "z"],
                        "description": "Direction 2 as a global axis.",
                    },
                    "reverse_dir1": {
                        "type": "boolean",
                        "default": False,
                        "description": "Step along -dir1 instead of +dir1.",
                    },
                    "reverse_dir2": {
                        "type": "boolean",
                        "default": False,
                        "description": "Step along -dir2 instead of +dir2.",
                    },
                    "dir1_edge": {
                        "type": "string",
                        "description": (
                            "Edge giving direction 1 ('Edge.N' from "
                            "catia_list_edges). Pass with dir2_edge, two "
                            "ADJACENT edges sharing a corner (CATIA "
                            "rejects parallel directions). Omit both to "
                            "let CATIA pick defaults."
                        ),
                    },
                    "dir2_edge": {
                        "type": "string",
                        "description": "Edge giving direction 2 ('Edge.N', adjacent to dir1_edge)",
                    },
                    "dir1_count": {
                        "type": "integer",
                        "description": "Number of instances in first direction",
                    },
                    "dir1_spacing": {
                        "type": "number",
                        "description": "Spacing in first direction (mm)",
                    },
                    "dir2_count": {
                        "type": "integer",
                        "description": "Number of instances in second direction (default: 1)",
                        "default": 1,
                    },
                    "dir2_spacing": {
                        "type": "number",
                        "description": "Spacing in second direction (mm)",
                        "default": 0,
                    },
                    "feature_name": {
                        "type": "string",
                        "description": "Name of the feature to pattern. Defaults to last feature.",
                    },
                },
                "required": ["dir1_count", "dir1_spacing"],
            },
        },
        {
            "name": "catia_circ_pattern",
            "description": (
                "Create a Circular Pattern of the last feature around a main "
                "axis through 'center'. 'count' includes the original, so "
                "count=12 adds 11 instances. "
                "THE DEFAULT DIRECTION IS CLOCKWISE ABOUT THE NAMED AXIS, "
                "which is the OPPOSITE of the right-hand rule that 'axis z' "
                "suggests - measured on B30 2026-11-02: a 4x4 pad seeded at "
                "(30, 0) with +90 deg about Z puts its copy at (0, -30). Pass "
                "reverse=true for the right-hand direction. This matters only "
                "for an ASYMMETRIC seed (a blade, a drive plate), where the "
                "angle is part of the geometry; the reply lists every "
                "instance's angle so it can be checked against the design "
                "table rather than inferred (2026-12-13 report, P2-1). "
                "The rotation axis is built as a "
                "line in the part's own 'PatternAxis' geometrical set and kept "
                "there - a Reference to another document's geometry dies when "
                "that document closes, which is why this tool used to fail "
                "100% of the time at update. The reply reports the volume "
                "change - which proves the INSTANCES were built, and says "
                "nothing about their orientation. That distinction is not "
                "academic: with radius_aligned=false CATIA places every copy "
                "at the right angle and leaves its body parallel to the seed, "
                "and the volume is still exactly count x seed (reported "
                "2026-10-30: an 8-blade fan came out with blades that did "
                "not turn, bbox Z +-305 where 8-fold symmetry needs +-500)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "axis": {
                        "type": "string",
                        "enum": ["x", "y", "z"],
                        "description": "Rotation axis direction (default z)",
                    },
                    "center": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Point [x, y, z] in mm the rotation axis passes through (default origin)",
                    },
                    "count": {
                        "type": "integer",
                        "description": "Number of instances around the circle",
                    },
                    "angular_spacing": {
                        "type": "number",
                        "description": "Angular spacing in degrees (default: equal spacing = 360/count)",
                    },
                    "feature_name": {
                        "type": "string",
                        "description": "Feature to pattern. Defaults to last feature.",
                    },
                    "feature_names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "SEVERAL features to pattern together - a boss "
                            "AND the hole through it, which is the seed a "
                            "'circular pattern of the boss with its counterbore' "
                            "names (2026-12-11 report, Q6: split into two "
                            "patterns the geometry is right and the tree is "
                            "not). HONEST LIMIT, measured on B30 the same day: "
                            "CATIA's one-node form exists "
                            "(ShapeFactory.AddNewCircPatternofList) but takes a "
                            "Knowledgeware List object, and this build exposes "
                            "no way to create one - the List interface is in "
                            "KweTypeLib with Add/Item/Count but has no "
                            "co-class, so Dispatch('List') fails and a Python "
                            "tuple is rejected with 'The Python instance can "
                            "not be converted to a COM object'. So this makes "
                            "ONE NODE PER NAME, in one call, and says so. The "
                            "reply gives each feature's own volume delta and "
                            "the node names, so a caller comparing trees knows "
                            "what it got."
                        ),
                    },
                    "radius_aligned": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "Whether each copy is ROTATED with the pattern "
                            "(CATIA's 'radius aligned'). True by default, "
                            "because a circular pattern of a real part - a "
                            "blade, a crank, a lug - means the copy points "
                            "outward. With false, CATIA translates each copy "
                            "to its angular position and keeps it parallel to "
                            "the seed: correct for a ring of identical bosses, "
                            "wrong for anything with a direction. Measured on "
                            "B30 2026-10-30: an 8-copy pattern of a 400 mm "
                            "bar gave Z +-305 with false and +-500 with true, "
                            "while the volume was 8x the seed in both."
                        ),
                    },
                    "reverse": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Turn the copies the other way round the axis. "
                            "The measured default is CLOCKWISE about the named "
                            "axis - a 4x4 pad seeded at (30, 0) copied to "
                            "(0, -30) with angular_spacing 90 about Z, on B30 "
                            "2026-11-02 - which is the opposite of the "
                            "right-hand rule a caller reads off 'axis z'. "
                            "Until 0.3.48 the only workaround was a negative "
                            "angular_spacing, and the flag behind it was hard "
                            "coded. The reply now says which way it went."
                        ),
                    },
                },
                "required": ["count"],
            },
        },
        {
            "name": "catia_user_pattern",
            "description": (
                "Create a User Pattern: copies of a feature placed on the "
                "points of a sketch (the most flexible pattern, e.g. "
                "arbitrary bolt layouts). Draw the points with "
                "catia_sketch_point in a dedicated sketch and close it; "
                "pass its name from catia_close_sketch. Points must not "
                "coincide with the seed feature's position. "
                "THIS IS HOW AN IRREGULAR LAYOUT OF HOLES IS DONE - the seed is "
                "KEPT and one copy lands on each point, so N points give N+1 "
                "holes, not N. Measured on B30 2026-12-03 on a 60x40x10 plate "
                "with one D8.5 threaded bore: a point at (30,10) added "
                "567.4501 mm3 (exactly one more bore), points at (30,10) and "
                "(10,30) added 1134.9003 (two), and three non-grid points at "
                "(30,10), (10,30), (40,25) added 1702.3505 - three more, four "
                "bores in all, four 'cylindrical r=4.25' faces, and three tree "
                "elements (the pad, the hole, the pattern). A single point 300 mm "
                "OFF the plate cut nothing and left the seed bore in place, "
                "which is what proves the seed survives. 'count' is not used by "
                "CATIA here: the number of copies is the number of points."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "count": {
                        "type": "integer",
                        "description": "Number of instances (number of locating points)",
                    },
                    "sketch_name": {
                        "type": "string",
                        "description": "REQUIRED: name of the points sketch as reported by catia_close_sketch (e.g. 'Sketch.3')",
                    },
                    "feature_name": {
                        "type": "string",
                        "description": "Feature to pattern. Defaults to last feature.",
                    },
                },
                "required": ["count", "sketch_name"],
            },
        },
        {
            "name": "catia_mirror",
            "description": (
                "MIRROR THE WHOLE BODY about a plane and UNION the copy with it "
                "- Transform > Mirror, not 'mirror this one feature'. The "
                "distinction is not cosmetic, and it is measured FOUR ways on "
                "B30 2026-11-22 (the 2026-11-22 report asked whether another "
                "route existed, so the whole surface was read): "
                "(1) ShapeFactory.AddNewMirror takes ONE argument and ignores "
                "what kind of reference it is - passed a plane reference and "
                "passed a FEATURE reference, a 60x40x50 box with a 10x10x10 pad "
                "on top answered 121 000 -> 242 000 mm3 both times, the whole "
                "body twice; "
                "(2) the feature's Object AND MirroringObject both raise "
                "\"can not be set\"; only MirroringPlane is writable; "
                "(3) Mirror.AddObjectToMirror(reference) is accepted, but it "
                "appends to a list that already holds the BODY and nothing "
                "removes the body - 112 000 mm3 became 224 000; "
                "(4) on a body symmetric about the plane (232 000 mm3, one "
                "off-centre pocket) the same call gave 240 000: the mirrored "
                "body's material lands in the pocket and FILLS it. "
                "Earlier rounds measured the same operation's cost on real "
                "parts: a 60x40x50 box with a 20x40 pocket (80000 mm3) answers "
                "160000, and the 2026-11-17 report's groove went 26228730.962 -> "
                "42188262.4593 mm3 (the pre-groove volume). "
                "SO IT IS REFUSED WHEN THE LAST FEATURE IS A CUT (pocket, "
                "groove, hole, split, shell, thickness): MIRROR_WOULD_FILL_CUT, "
                "nothing created, and the volume in the payload. "
                "feature='<name>' is refused too (MIRROR_SEED_UNSUPPORTED) - "
                "this API cannot target a seed, and accepting the parameter "
                "would produce the body operation under a feature's name. "
                "TO MIRROR ONE FEATURE, build it twice: a second sketch on the "
                "mirrored frame, then the same pocket/groove. The report that "
                "found this reached -0.00027% of its source volume that way "
                "(frame u negated, two catia_groove(360) calls). "
                "AND WHEN THE MIRROR IS PURELY TRANSLATIONAL, A PATTERN IS "
                "CHEAPER THAN EITHER: one 10x15x20 rib pad patterned 2x2 at "
                "20/20 mm on B30 2026-12-03 gave 4.00 ribs (6000.0000 mm3 "
                "against 1500.0000 per rib), three tree elements. A pattern only "
                "translates, so a CHIRAL feature - an L-shaped rib, a drafted "
                "wall - still has to be built twice; a row of identical bars "
                "does not."
                "allow_body_mirror=true performs the body operation anyway, for "
                "the case it IS right for: completing a symmetric part whose "
                "half was built from pads. Every reply carries the volume before "
                "and after, so 'the copy was added' is a measurement and not a "
                "claim."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plane": {
                        "type": "string",
                        "description": "Mirror plane: 'xy', 'yz', or 'zx'",
                        "enum": ["xy", "yz", "zx"],
                    },
                    "feature": {
                        "type": "string",
                        "description": (
                            "A feature name from catia_list_features, if what you "
                            "want is one FEATURE mirrored. Refused with "
                            "MIRROR_SEED_UNSUPPORTED and the two-call recipe. "
                            "Measured on B30 2026-11-22: no seed route exists - "
                            "Object/MirroringObject are read-only, AddNewMirror "
                            "mirrors the whole body whichever reference is "
                            "passed, and AddObjectToMirror only appends to a list "
                            "that already holds the body. Answering with the "
                            "whole-body operation would be a different shape, "
                            "not a narrower one."),
                    },
                    "allow_body_mirror": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Perform the whole-body mirror even though the last "
                            "feature is a cut. Correct for completing a symmetric "
                            "half built from pads; it WILL put material back into "
                            "a cut, and the reply says by how much."),
                    },
                },
                "required": ["plane"],
            },
        },
        {
            "name": "catia_shell",
            "description": (
                "Create a Shell feature: hollows out a solid, leaving walls of the "
                "given thickness. 'thickness' is the INTERNAL one (material goes "
                "inward); 'external_thickness' is the other side of CATIA's "
                "AddNewShell(face, internal, external) and is the only way to get "
                "material outside the original surfaces. Both were measured on B30 "
                "2026-10-25 on a 60x40x40 box (96 000 mm3) with one face removed: "
                "internal 5 gives 43 500 mm3, external 5 gives 61 500, and 2.5/2.5 "
                "gives 52 125 - three different shapes, so say which side you "
                "mean. 'thickness' must be POSITIVE: CATIA rejects a negative "
                "value with a bare 'UpdateObject failed', which reads like a bad "
                "feature name rather than a bad argument. The first face in "
                "'faces_to_remove' is what the API calls the face to remove, so "
                "at least one is required - a closed shell is not expressible "
                "through this factory. Measured 2026-10-25: passing None for "
                "the face 'succeeds' and leaves an EMPTY feature (volume 0.0 "
                "on a 96 000 mm3 box), which is worse than a refusal. For a "
                "part that must stay closed, shell it with one face removed "
                "and thicken or pad the opening back, or build the walls as a "
                "pad of the outer profile minus a pocket of the inner one."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "thickness": {
                        "type": "number",
                        "minimum": 0,
                        "description": (
                            "Wall thickness in mm, measured INWARD from the "
                            "surface. 0 is allowed when external_thickness > 0: "
                            "that is a purely OUTWARD shell, whose wall grows "
                            "outside the original envelope (a part whose "
                            "tolerances are on the outside needs exactly that). "
                            "A negative value is refused up front - CATIA "
                            "rejects it with a bare 'UpdateObject failed'."
                        ),
                    },
                    "external_thickness": {
                        "type": "number",
                        "minimum": 0,
                        "default": 0,
                        "description": (
                            "Thickness added OUTSIDE the original surface "
                            "(CATIA's third AddNewShell argument). 0 = the "
                            "usual inward shell."
                        ),
                    },
                    "faces_to_remove": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "anyOf": [
                                {"type": "string"},
                                {"type": "object"},
                            ],
                        },
                        "description": (
                            "The face(s) to remove and open. Either an indexed "
                            "name ('Face.N' from catia_list_faces) or a "
                            "GEOMETRIC SELECTOR, which is what makes a plan "
                            "reproducible across machines: the same part "
                            "answered Face.3 and Face.8 on two build paths "
                            "(measured, 2026-12-11 report Q3), so a plan that "
                            "carries the index silently opens a different face "
                            "somewhere else - no error, another shape. A "
                            "selector is matched against the same listing "
                            "catia_list_faces prints: "
                            "{\"type\": \"cylinder\", \"radius\": 113.85}, "
                            "{\"type\": \"plane\", \"axis\": \"y\", "
                            "\"offset\": 5.35} (or \"normal\": [0,1,0]), "
                            "{\"type\": \"cone\"}, \"torus\", \"sphere\", "
                            "\"planar\", \"cylindrical\", and optional "
                            "\"radius_tolerance\" (default max(0.01, 0.5% of "
                            "the radius)), \"position_tolerance\" for planes "
                            "(default 0.01 mm) and \"match\": \"all\" to "
                            "accept more than one hit. Zero hits and (without "
                            "match='all') more than one hit are both REFUSED, "
                            "with the matches listed - the report asked for "
                            "exactly that, because 'the face with r=113.85' "
                            "matching nothing or three things must stop the "
                            "plan, not pick one. The reply echoes what each "
                            "selector resolved to and how many faces matched."
                        ),
                    },
                },
                "required": ["thickness", "faces_to_remove"],
            },
        },
        {
            "name": "catia_draft",
            "description": (
                "Add a Draft Angle to a face for mold-release purposes. Tapers "
                "the face by a given angle about a neutral face along a pulling "
                "direction. CATIA wants the neutral as a real FACE reference - a "
                "datum plane is rejected outright (AddNewDraft fails, measured). "
                "Omit `neutral_face` to have the largest remaining face picked "
                "for you; the reply always says which face was used, because the "
                "hinge determines whether the wall thickens or thins."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "angle": {
                        "type": "number",
                        "description": "Draft angle in degrees",
                    },
                    "face_name": {
                        "type": "string",
                        "description": "REQUIRED: indexed face to draft ('Face.N' from catia_list_faces)",
                    },
                    "neutral_face": {
                        "type": "string",
                        "description": (
                            "Face the draft hinges on ('Face.N'). It must touch "
                            "the drafted face. Omit to auto-pick the largest "
                            "remaining face."
                        ),
                    },
                    "pulling_direction": {
                        "type": "string",
                        "description": "Pulling direction plane: 'xy', 'yz', 'zx'",
                        "enum": ["xy", "yz", "zx"],
                        "default": "xy",
                    },
                    "faces": {
                        "type": "array",
                        "description": "Multi-face selectors ('Face.N', 'F:...', or selector dict).",
                    },
                    "pull_direction": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "Explicit world unit vector [dx,dy,dz] overriding pulling_direction.",
                    },
                    "neutral_plane": {
                        "type": "object",
                        "description": "Datum neutral plane {origin_mm:[x,y,z], normal:[nx,ny,nz]}; resolves coplanar BRep face.",
                    },
                },
                "required": ["angle"],
            },
        },
        {
            "name": "catia_thickness",
            "description": (
                "Add or remove thickness from faces of a solid. "
                "Offsets faces inward or outward."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "offset": {
                        "type": "number",
                        "description": "Thickness offset in mm (positive = outward, negative = inward)",
                    },
                    "face_name": {
                        "type": "string",
                        "description": "REQUIRED: indexed face to thicken ('Face.N' from catia_list_faces)",
                    },
                },
                "required": ["offset"],
            },
        },
    ]
