"""Tool schemas for GSDTools."""
from __future__ import annotations
from typing import Any

POINT_OR_NAME = {
    "oneOf": [
        {"type": "string", "description": "Name of an existing point element"},
        {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 3,
            "maxItems": 3,
            "description": "[x, y, z] coordinates in mm (creates a new point)",
        },
    ],
}


def get_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "catia_gsd_create_geoset",
            "description": (
                "Create a new Geometrical Set (HybridBody) in the active Part and "
                "make it the active target for subsequent GSD elements. Pass "
                "'parent' to create it INSIDE another set: without that, a set "
                "created while another was active still landed at the root, so "
                "no caller could build the nested tree that "
                "catia_set_visibility descends into (reported 2026-11-08)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Name for the new geometrical set",
                        "default": "GSD_Set",
                    },
                    "parent": {
                        "type": "string",
                        "description": (
                            "Name of an existing geometrical set to create "
                            "this one inside. Omit for the root of the part."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_gsd_set_active_geoset",
            "description": (
                "Select which Geometrical Set receives subsequently created GSD elements."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Name of an existing geometrical set",
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "catia_gsd_list_elements",
            "description": (
                "List all geometrical sets with their wireframe/surface elements and "
                "sketches, plus sketches in solid bodies. Use this to find element "
                "names for other GSD tools."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "catia_gsd_point",
            "description": "Create a 3D point at (x, y, z). Coordinates in mm.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "x": {"type": "number", "description": "X coordinate (mm)"},
                    "y": {"type": "number", "description": "Y coordinate (mm)"},
                    "z": {"type": "number", "description": "Z coordinate (mm)"},
                    "name": {"type": "string", "description": "Optional name for the point"},
                },
                "required": ["x", "y", "z"],
            },
        },
        {
            "name": "catia_gsd_line",
            "description": (
                "Create a 3D line between two points. Each point is an existing "
                "element name or [x, y, z] coordinates."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "point1": POINT_OR_NAME,
                    "point2": POINT_OR_NAME,
                    "name": {"type": "string", "description": "Optional name for the line"},
                },
                "required": ["point1", "point2"],
            },
        },
        {
            "name": "catia_gsd_plane_offset",
            "description": (
                "Create a plane offset from a reference plane. Reference is 'xy', 'yz', "
                "'zx', or the name of an existing plane element."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "base_plane": {
                        "type": "string",
                        "description": "Reference plane: 'xy', 'yz', 'zx', or element name",
                    },
                    "support": {
                        "type": "string",
                        "description": "Alias for base_plane",
                    },
                    "plane": {
                        "type": "string",
                        "description": "Alias for base_plane",
                    },
                    "offset": {"type": "number", "description": "Offset distance (mm)"},
                    "reverse": {
                        "type": "boolean",
                        "description": "Offset in the opposite direction",
                        "default": False,
                    },
                    "name": {"type": "string", "description": "Optional name for the plane"},
                },
                # base_plane left out of required so its aliases can stand in.
                "required": ["offset"],
            },
        },
        {
            "name": "catia_gsd_plane_3points",
            "description": "Create a plane through three points (element names or [x,y,z]).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "point1": POINT_OR_NAME,
                    "point2": POINT_OR_NAME,
                    "point3": POINT_OR_NAME,
                    "name": {"type": "string", "description": "Optional name for the plane"},
                },
                "required": ["point1", "point2", "point3"],
            },
        },
        {
            "name": "catia_gsd_plane_normal_to_curve",
            "description": (
                "Create a datum plane NORMAL to a curve, with its origin ON that "
                "curve at a given fraction of its length - the tutorial's "
                "'Normal to Curve + Set Origin on Curve'. 'position' is 0..1 "
                "(0 start, 1 end, 0.5 middle) and it IS a fraction: measured on "
                "B30 2026-11-08, a point at 0.5 on a 100 mm line put the plane "
                "0.000 mm from a datum point at z=50. The reply states the "
                "curve's measured length and the distance along it, because the "
                "point's own coordinates cannot be read back on this build. Both "
                "halves are real type-library members (AddNewPlaneNormal(iCurve, "
                "iPt) and AddNewPointOnCurveFromPercent(iCrv, iLong, "
                "iOrientation) - note the THREE arguments, a two-argument call "
                "answers 'invalid number of arguments'), and the plane this "
                "produces is a TREE ELEMENT: unlike the frame sketch that used "
                "to be the only way, later features can reference it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "curve": {
                        "type": "string",
                        "description": "Name of the curve (line, spline, circle, edge) the plane is normal to",
                    },
                    "position": {
                        "type": "number",
                        "description": "Fraction of the curve's length for the plane's origin (0..1, default 0.5)",
                        "default": 0.5,
                    },
                    "name": {"type": "string", "description": "Optional name for the plane"},
                },
                "required": ["curve"],
            },
        },
        {
            "name": "catia_gsd_plane_angle",
            "description": (
                "Create a datum plane rotated a given angle about an axis - "
                "the tutorial's Step 3 ('以轴线为参考，新建 36.00° 的基准面'), "
                "and the general way to take one 1/N sector of a revolved "
                "part. 'plane' is 'xy'/'yz'/'zx' or the name of any planar "
                "element in the tree; 'axis' is 'x'/'y'/'z' (a line on the "
                "origin axis is built for you) or the name of a line. The "
                "result is a TREE ELEMENT: visible, named, editable and "
                "referenceable - which is what the frame-sketch workaround "
                "could never be. "
                "TWO MEASURED RULES. (1) THE AXIS HAS TO LIE IN THE "
                "REFERENCE PLANE. Rotating a plane about its own normal "
                "leaves it where it was, and CATIA answers with a generic "
                "E_FAIL that looks like a bad argument - measured on B30 "
                "2026-11-09, eight argument shapes were refused before the "
                "geometry was blamed: plane='xy' with axis='z' can never "
                "work, plane='yz' with axis='z' does. (2) The angle is in "
                "DEGREES: 72 put the plane 0.0000 mm from a point at 72 "
                "degrees, while 1.2566 (the same angle in radians) was read "
                "as 1.2566 degrees."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plane": {
                        "type": "string",
                        "description": "Reference plane: 'xy', 'yz', 'zx', or "
                                       "the name of a planar element in the tree",
                    },
                    "axis": {
                        "type": "string",
                        "description": "Rotation axis: 'x', 'y', 'z', or the "
                                       "name of a line element. It must lie in "
                                       "the reference plane",
                    },
                    "angle": {
                        "type": "number",
                        "description": "Rotation angle in DEGREES (72 for a "
                                       "five-fold sector)",
                    },
                    "orientation": {
                        "type": "integer",
                        "description": "Passed to AddNewPlaneAngle unchanged "
                                       "(default 0). Measured: 0, 1 and -1 all "
                                       "gave the same plane on a YZ/Z case, so "
                                       "this is not interpreted here",
                        "default": 0,
                    },
                    "name": {"type": "string",
                             "description": "Optional name for the plane"},
                },
                "required": ["plane", "axis", "angle"],
            },
        },
        {
            "name": "catia_gsd_spline",
            "description": (
                "Create a 3D spline through a list of points. Each point is an "
                "existing element name or [x, y, z] coordinates in mm. "
                "Pass 'element' instead of 'points' to take the corners of a "
                "sketch THIS SERVER drew in this session: useful when the "
                "sketch holds a polygon (catia_sketch_rectangle, or a chain of "
                "catia_sketch_line calls), because a loft section is ONE curve "
                "and a polygon outline is four - the spline turns it into a "
                "curve that can be lofted. The corners come back in loop order "
                "and in global XYZ, converted through the plane the sketch was "
                "created on (xy/yz/zx; a sketch on a face has no readable "
                "frame and is refused rather than guessed). It also saves "
                "transcribing coordinates: they were typed once, when the "
                "polygon was drawn. "
                "WHAT YOU GET IS A SPLINE, NOT THE POLYGON: the curve "
                "interpolates, so it bulges outward between the corners and "
                "bulges most across the short side - a closed spline through "
                "the corners of a 20 x 12 rectangle measured 24.04 x 21.46 on "
                "B30 2026-10-25 (+20 % / +79 %). If the sections are a "
                "specification with tolerances, that bulge is a shape change, "
                "not a conversion; check the envelope after using this, or "
                "cancel it: scale the points toward their centroid by "
                "k = sqrt(target area / measured area) and rebuild once - "
                "measured on a nine-section blade, k=0.76 landed within 2 %. "
                "SHORTER ROUTE on the sketch side: catia_sketch_spline("
                "closed=true) draws the same interpolating curve INSIDE the "
                "sketch, so the sketch is already one curve and can be a loft "
                "section directly - measured on B30 2026-10-25, such a sketch "
                "lofts and closes into a solid. Use this 3D spline when the "
                "curve has to live in GSD (blend, trim, offset); use the sketch "
                "spline when it just has to be loftable. "
                "NARROW FEATURE: DO NOT PUT A PLATEAU AND A NARROW TRANSITION "
                "BAND SIDE BY SIDE IN ONE CLOSED SECTION. A section that is "
                "flat over an arc and then transitions over a much shorter arc "
                "cannot be sampled: at 4 degrees per point a 0.6 degree band "
                "falls between two samples and the section jumps (13 mm on a "
                "16 mm claw), and tightening the sampling to catch it drives "
                "the spacing below 0.1 mm. The way through is one continuous "
                "function whose SHAPE is changed instead of its piecewise "
                "structure: z = z_valley + (z_foot - z_valley) * "
                "smoothstep((psi/11)**n), which puts plateau and transition on "
                "the same curve, and n = ln(0.5)/ln(W_half/11) sets the "
                "half-height width W_half directly. Reported from a five-petal "
                "bottle base on B32 SP6 2026-11-03: with that mapping a "
                "8.50 mm valley width, a 50 degree claw width and a 0.3 mm wall "
                "offset all held in one 12-step plan at a uniform 4 degree "
                "sampling, where the plateau+band version had twice failed to "
                "thicken. Reported, not measured here - the arithmetic is the "
                "caller's, but the sampling argument is worth reading before "
                "declaring a shape impossible."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "points": {
                        "type": "array",
                        "items": POINT_OR_NAME,
                        "minItems": 2,
                        "description": "Points the spline passes through, in order",
                    },
                    "element": {
                        "type": "string",
                        "description": (
                            "Sketch name (e.g. '草图.1') whose drawn outline "
                            "becomes the point list, in loop order. Only "
                            "sketches this server drew in this session, on a "
                            "datum plane. Mutually exclusive with 'points'."
                        ),
                    },
                    "closed": {
                        "type": "boolean",
                        "description": "Close the spline into a loop",
                        "default": False,
                    },
                    "create_points": {
                        "type": "boolean",
                        "description": (
                            "Put the coordinate points in the tree as Point "
                            "features. Default false: the points are still "
                            "created, still referenced by the spline and still "
                            "saved with the part (measured 2026-11-03: save + "
                            "reopen keeps the curve at its exact length), they "
                            "are just not listed - which keeps a hundred-point "
                            "ring at one tree element instead of a hundred and "
                            "one. Set true only when you want to select, "
                            "measure or move the individual points."
                        ),
                        "default": False,
                    },
                    "name": {"type": "string", "description": "Optional name for the spline"},
                    "deviation": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "With 'element' AND closed=true: measure how far "
                            "the spline strayed from the outline's own sides "
                            "and report deviation_mm. The probes are the "
                            "midpoints of the outline's sides - where an "
                            "interpolating curve bulges - plus three corners, "
                            "which must read 0.0000 mm; when they do not, the "
                            "reply says the reading is NOT calibrated instead "
                            "of quoting it. Measured on B30 2026-11-15 on a "
                            "100 x 40 rectangle: a corner reads 0.0000 mm and "
                            "a side midpoint 25.6325 mm. Costs one point "
                            "element per probe (24 by default) and they are "
                            "deleted again. A 2D sketch spline through the "
                            "same corners reads 33.1387 mm at that same "
                            "midpoint - the two interpolants differ, so this "
                            "number describes THIS curve only."
                        ),
                    },
                },
                "required": [],
            },
        },
        {
            "name": "catia_gsd_splines",
            "description": (
                "Several 3D splines in ONE call - the section chain of a loft, or "
                "any set of curves that is produced by the same loop. Asked for by "
                "the 0.3.120 acceptance report (P2-3): a 17-section handle dome "
                "cost 17 calls and 380 hand-fed coordinates, and a 13-section "
                "bend the same, with the 429 rate limit waiting in between. "
                "Everything each spline gets is the same as catia_gsd_spline - "
                "points as [x, y, z] or element names, closed, create_points, "
                "name - so the two calls do not drift apart: this one loops over "
                "that one. "
                "WHAT IT DOES NOT HIDE: a closed ring that repeats its first "
                "point has that repeat dropped (a closed spline already joins "
                "back to its start, and keeping the repeat makes CATIA refuse the "
                "whole curve), and the reply counts how many entries that "
                "happened to, so a 21-point ring that becomes 20 is stated and "
                "not discovered later in a volume. "
                "PARTIAL FAILURE IS NOT A SUCCESS: if entry 12 of 17 is refused, "
                "the reply is an error carrying the 11 that DO exist (checked by "
                "name in the tree after the update) and the entry that failed - "
                "nothing is rolled back, because deleting a coordinate spline "
                "leaves its points behind (measured on B30 2026-11-03: six "
                "points stayed after the spline went), so a rollback would leave "
                "more clutter than it removes. Build the rest, or delete the "
                "named ones with catia_delete_feature. "
                "THE BULGE WARNING OF catia_gsd_spline APPLIES TO EVERY ENTRY: "
                "the curve interpolates and bulges between points (+20 % / +79 % "
                "measured on a 20 x 12 rectangle's corners), so a chain of "
                "sections made this way is an approximation of the polygon it "
                "came from. "
                "PASS A FILE INSTEAD OF A LIST: source_file= reads the same "
                "entries from a JSON or CSV file, so coordinates that already "
                "live in a file do not have to be pasted into a tool call and "
                "retyped into the next one."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "entries": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "points": {
                                    "type": "array",
                                    "items": POINT_OR_NAME,
                                    "minItems": 2,
                                },
                                "element": {"type": "string"},
                                "closed": {"type": "boolean"},
                                "create_points": {"type": "boolean"},
                                "name": {"type": "string"},
                            },
                            "additionalProperties": False,
                        },
                        "description": (
                            "One object per spline: {name?, points?|element?, "
                            "closed?, create_points?}. Same meaning as the "
                            "arguments of catia_gsd_spline; unknown keys are "
                            "refused rather than ignored, so a typo in 'closed' "
                            "cannot silently produce an open section."
                        ),
                    },
                    "source_file": {
                        "type": "string",
                        "description": (
                            "Read the entries from a file instead of passing "
                            "them inline - the 2026-11-13 report (P1-4) had to "
                            "paste 380 coordinates into one call, then 1 440 "
                            "more for a 15-section flare body. JSON is either "
                            "{'entries': [...]} or the list itself (a bare list "
                            "of points is wrapped as one entry); CSV is one "
                            "point per row, 'x,y,z' or 'name,x,y,z', a blank "
                            "line or a '#' comment ending a section, and a run "
                            "of rows sharing a name is one section. A section "
                            "is CLOSED when its last point repeats its first or "
                            "when the file has a '# closed' line ('# closed: "
                            "false' turns that off) - CSV has no boolean "
                            "column, and a ring read as an open spline lofts "
                            "to nothing. Files are "
                            "read as UTF-8 (a BOM is ignored), capped at 8 MB, "
                            "and must end in .json/.csv/.txt. Entries from a "
                            "file are validated by exactly the same rules as "
                            "inline ones. Mutually exclusive with 'entries'."
                        ),
                    },
                },
                "required": [],
            },
        },
        {
            "name": "catia_gsd_circle",
            "description": (
                "Create a full 3D circle from a center point, a support plane, and a "
                "radius. Useful as a section for multi-sections surfaces."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "center": POINT_OR_NAME,
                    "support_plane": {
                        "type": "string",
                        "description": "Support plane: 'xy', 'yz', 'zx', or element name",
                    },
                    # The same idea under the names the sibling tools use.
                    # Declared here because a client validates against this
                    # schema BEFORE the server can normalise anything, so an
                    # alias the schema does not list is unreachable no matter
                    # what execute() accepts (reported 2026-11-04 - the
                    # CHANGELOG claimed "all three answer to all three" while
                    # the schema refused two of them).
                    "support": {
                        "type": "string",
                        "description": "Alias for support_plane",
                    },
                    "plane": {
                        "type": "string",
                        "description": "Alias for support_plane",
                    },
                    "radius": {"type": "number", "description": "Radius (mm)"},
                    "start_angle": {"type": "number", "description": "Optional start angle (degrees) to create an associative 3D arc"},
                    "end_angle": {"type": "number", "description": "Optional end angle (degrees) to create an associative 3D arc"},
                    "name": {"type": "string", "description": "Optional name for the circle"},
                },
                # support_plane is NOT required here for the sole reason that
                # aliases have to be able to stand in for it; the server
                # rejects the call when none of the three is given. Message is
                # from _MISSING_KEYS below.
                "required": ["center", "radius"],
            },
        },
        {
            "name": "catia_gsd_project",
            "description": (
                "Project a curve or point onto a support surface or plane, and "
                "MEASURE WHAT LANDED. A projection runs along the support's own "
                "normal, so on a curved support part of the element can miss it "
                "entirely: measured on B30 2026-11-10, a 63.947 mm glyph "
                "outline onto a lofted bottle face produced a 4.000 mm curve - "
                "6.3 %, one segment - and the reply said only 'created'. "
                "catia_measure_distance then answered 0.0000 mm, because that "
                "is a MINIMUM: the fragment touches, so the number looks "
                "perfect. The reply now starts with WARNING and carries the "
                "projected length against the source's, so a fragment cannot be "
                "mistaken for the whole element. That matters downstream: "
                "catia_surface_engrave sweeps a tube along THIS curve, and a "
                "4 mm tube removes nothing (measured the same day)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element": {
                        "type": "string",
                        "description": "Name of the element to project",
                    },
                    "support": {
                        "type": "string",
                        "description": "Projection support: 'xy', 'yz', 'zx', or element name",
                    },
                    "support_plane": {
                        "type": "string",
                        "description": "Alias for support",
                    },
                    "plane": {
                        "type": "string",
                        "description": "Alias for support",
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                # 'support' left out of required so its aliases can stand in;
                # the server rejects a call that gives none of the three.
                "required": ["element"],
            },
        },
        {
            "name": "catia_gsd_extract",
            "description": (
                "Extract a curve or surface from existing geometry into the active "
                "geometrical set. Needed whenever a downstream feature demands a "
                "wire/surface but you only have a sketch or a solid's topology: "
                "catia_gsd_fill's boundaries, and loft sections that came from a "
                "multi-entity outline, both fail on a raw sketch reference and work "
                "on the Extract."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element": {
                        "type": "string",
                        "description": (
                            "Element to extract: a tree name, or 'Edge.N' / 'Face.N' "
                            "taken from the active body (see catia_list_edges)"
                        ),
                    },
                    "propagation": {
                        "type": "integer",
                        "enum": [1, 2, 3, 4],
                        "default": 1,
                        "description": (
                            "1 = none (this element only), 2 = point, 3 = tangent "
                            "continuity, 4 = curvature continuity"
                        ),
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                "required": ["element"],
            },
        },
        {
            "name": "catia_gsd_heal",
            "description": (
                "STITCH separate surfaces into one: closes the gaps between "
                "them up to 'merging_distance', and that is all it does. "
                "MEASURED on B30 2026-11-03 with every state isolated in its "
                "own STL - two lofts whose sections sit 0.05 mm apart start "
                "with 48 open edges at the seam; healing them at Continuity 1 "
                "with merging_distance 0.5 turns those into 24 interior edges "
                "and 0 open ones (the same 112 triangles, same extent), while "
                "merging_distance 0.001 leaves all 48 open. So the distance "
                "has to exceed the gap. "
                "WHAT IT DOES NOT DO: it does not change CONTINUITY. Two lofts "
                "sharing a section exactly - one geometry, two "
                "parametrisations, 0.52 deg across the seam - came out "
                "identical at Continuity 1 and 2: same 112 triangles, same 24 "
                "interior edges, same 0.52 deg. And an honest G0 fold stays: "
                "two walls at 90 deg read 90.0 before and after, 4 triangles "
                "either way. If a seam is already joined and you want it "
                "smooth, the surfaces have to be rebuilt tangent "
                "(catia_gsd_blend, or sections that meet properly) - there is "
                "no smoothing operator in this automation. "
                "WHY THAT IS WORTH SAYING TWICE: HybridShapeHealing exposes "
                "AddBodyToHeal, SetMergingDistance, SetTangencyAngle and more, "
                "and with NO body registered it is a pass-through that reports "
                "success. 0.3.51 concluded 'healing does nothing' from exactly "
                "that pass-through; this tool registers every element you name."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "elements": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "description": (
                            "Surfaces (or curves) to stitch, by tree name. "
                            "Two or more for a seam; one is accepted and "
                            "heals that element's own gaps."),
                    },
                    "continuity": {
                        "type": "integer",
                        "enum": [0, 1, 2],
                        "default": 1,
                        "description": (
                            "0 = threshold (no curvature change), 1 = tangent, "
                            "2 = curvature. Measured: the value changes nothing "
                            "about an already closed seam, so 1 is the honest "
                            "default."),
                    },
                    "merging_distance": {
                        "type": "number",
                        "default": 0.1,
                        "description": (
                            "Gaps up to this size are closed, in mm. Measured: "
                            "0.001 left a 0.05 mm gap open, 0.5 closed it. Read "
                            "the gap with catia_measure_distance first; too "
                            "large a value merges things you meant to keep "
                            "apart."),
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                "required": ["elements"],
            },
        },
        {
            "name": "catia_gsd_fillet_surface",
            "description": (
                "Round the edge where TWO SURFACES meet: a rolling-ball fillet "
                "of the given radius, as a GSD surface. "
                "MEASURED on B30 2026-11-03, and the reason this tool exists: "
                "AddNewFilletBiTangent(el1, el2, r, o1, o2, trim, relim) "
                "updates for exactly ONE of the four orientation pairs on a "
                "straight corner, (-1, +1), and what it builds is a real "
                "fillet - on 60/90/120 deg wedges every mesh vertex sat at "
                "exactly r from the rolling-ball axis (min = max = r, area "
                "314.159 mm2 for r=5 on a 40 mm 90 deg edge, i.e. "
                "(pi - theta) * r * L to 0.001 %), and the same held for a "
                "floor-and-wall corner built in a different direction - so "
                "(-1,+1) is a property of the call, not of the build order. "
                "This tool tries all four and keeps what CATIA accepts, but "
                "ONLY when exactly one survives. None surviving means the two "
                "surfaces do not form a corner (measured: two disjoint "
                "parallel cylinders, 0 of 9 combinations, which is the "
                "arrangement 0.3.53 mistook for a verdict). MORE THAN ONE "
                "surviving means the pair is not a plain corner: a disc with a "
                "cylinder standing on it built both (+1,+1) and (+1,-1), "
                "573.4 and 391.3 mm2, two different surfaces - and then this "
                "tool refuses rather than picking one for the caller. "
                "Trim is fixed at 0 on purpose: trim=1 also trims the SUPPORT "
                "surfaces, so the result covers the walls as well (measured: "
                "the same 90 deg case jumped from 314.159 to 4714.159 mm2). "
                "Round a SOLID edge with catia_fillet when the wall is thick "
                "enough for the radius; catia_gsd_blend joins two curves, it "
                "does not round an edge."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "surface1": {
                        "type": "string",
                        "description": "First surface, by tree name",
                    },
                    "surface2": {
                        "type": "string",
                        "description": (
                            "Second surface, by tree name. It has to share an "
                            "edge with the first: two surfaces that meet at a "
                            "corner, not two that merely exist."),
                    },
                    "radius": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": "Fillet radius in mm",
                    },
                    "name": {"type": "string", "description": "Optional name"},
                },
                "required": ["surface1", "surface2", "radius"],
            },
        },
        {
            "name": "catia_gsd_spine",
            "description": (
                "Create a SPINE: the curve normal to a series of section "
                "curves - reference geometry for carrying sweep sections "
                "along. Feed the result to catia_gsd_sweep as its 'guide'. "
                "CORRECTION to what 0.3.53 wrote: 'the typelib names no way to "
                "give it sections' was wrong. HybridShapeSpine declares 40 "
                "members, among them AddSection(iSection), AddGuide(iGuide), "
                "GetNumberOfSections(), GetSection and ModifySectionCurve; the "
                "0.3.53 probe listed dir(spine) filtered for 'Add' and found "
                "nothing, which for a late-bound COM object proves nothing at "
                "all. "
                "MEASURED on B30 2026-11-03: AddSection takes a circle, "
                "GetNumberOfSections counts it, and UpdateObject SUCCEEDS - "
                "the failure 0.3.53 measured was on an EMPTY spine, which is a "
                "different statement. One section is not enough (update "
                "fails). And it is a spine, not a line through the centres: "
                "three parallel rings 40 mm apart gave 40.0000 mm along their "
                "common axis and stayed there when a centre was offset 30 mm "
                "sideways, because a spine follows the sections' NORMALS; a "
                "second ring tilted 45 deg turned it into a 37.9224 mm curve "
                "that leaves that axis by 7.05 mm at z=10. "
                "Guides are accepted too (AddGuide moved the guide count to 1 "
                "and the update stayed clean)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sections": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 2,
                        "description": (
                            "Section curves by tree name, at least two. Their "
                            "orientation decides the spine's direction, so "
                            "tilted sections make it curve."),
                    },
                    "guides": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional guide curves",
                    },
                    "name": {"type": "string", "description": "Optional name"},
                },
                "required": ["sections"],
            },
        },
        {
            "name": "catia_gsd_boundary",
            "description": (
                "Extract the BOUNDARY CURVE of a surface into the active "
                "geometrical set. This is how a patch is rebuilt from its own "
                "border: take the boundary, delete the face, loft again over the "
                "same outline - the workflow a C0 seam between two joined "
                "patches needs, and the one catia_gsd_extract cannot do (an "
                "extract of a face gives a surface, not a wire). "
                "MEASURED on B30 2026-11-03: AddNewBoundaryOfSurface takes ONE "
                "argument and updates; on the 30 mm extrusion of a r=10 circle "
                "the result measured 125.664 mm, exactly the two circles. A "
                "closed surface gives one curve carrying both loops, so the "
                "length is the sum of the borders - that is not a defect. "
                "TAKING ONE LOOP (0.3.85): pass 'edge' and the reply is that "
                "loop alone - AddNewBoundary(edge, support, propagation) has "
                "the selector AddNewBoundaryOfSurface lacks (three arguments "
                "against one). Measured on a cone: propagation 0 -> 188.496 mm "
                "(both loops), 1 -> 62.832 mm (the r=10 loop) or 125.664 mm "
                "(the r=20 loop) depending on which edge is named, 2 -> the "
                "same as 1 on a smooth border. This is a SINGLE-FEATURE tool: "
                "on a JOIN result (an array) all 30 border edges of a "
                "five-patch base refused at update, while the whole-border "
                "call on that same surface worked. "
                "NOT the same tool as catia_gsd_extract (which copies the "
                "element you name, keeping its type). "
                "This does NOT smooth a seam: CATIA V5 automation exposes no "
                "Match and AddNewHealing leaves a 90-degree fold at 90 degrees "
                "(measured), so a G0 seam stays G0 unless the surfaces are "
                "rebuilt tangent."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "surface": {
                        "type": "string",
                        "description": (
                            "Surface whose border you want: a tree name, or "
                            "'Face.N' from the active body"),
                    },
                    "edge": {
                        "type": "integer",
                        "minimum": 1,
                        "description": (
                            "Take ONE loop of the border instead of all of "
                            "them: the number of the surface-border edge, "
                            "counted within 'surface'. Without it the reply is "
                            "one curve carrying every loop (fill that and you "
                            "rebuild every loop as a separate face). Measured "
                            "on a cone (B30 2026-11-09): edge 1 -> 62.832 mm "
                            "(r=10 loop), edge 2 -> 125.664 mm (r=20 loop); "
                            "the fills were 314.159 and 1256.637 mm2, against "
                            "1570.796 for both loops at once (the two discs "
                            "ADDED, not the lateral area). "
                            "ON AN ARRAY RESULT THIS REFUSES: all 30 border "
                            "edges of a five-patch join failed at "
                            "UpdateObject while the whole-border call on the "
                            "same surface worked. Take the loop from the "
                            "source piece before the join, or let "
                            "catia_gsd_circ_pattern cap the centre."
                        ),
                    },
                    "propagation": {
                        "type": "integer",
                        "enum": [0, 1, 2],
                        "default": 1,
                        "description": (
                            "Only used with 'edge'. 0 returns the whole border "
                            "(all loops, same as omitting 'edge'), 1 the loop "
                            "the chosen edge belongs to, 2 the tangent chain "
                            "from it. 1 and 2 gave identical results on a "
                            "smooth border (measured); they differ where the "
                            "border has corners."
                        ),
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                "required": ["surface"],
            },
        },
        {
            "name": "catia_gsd_intersection",
            "description": "Create the intersection of two elements (e.g. surface ∩ plane).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element1": {"type": "string", "description": "First element name"},
                    "element2": {
                        "type": "string",
                        "description": "Second element: 'xy', 'yz', 'zx', or element name",
                    },
                    "cutter": {
                        "type": "string",
                        "description": "Alias for element2 (the name catia_gsd_split uses)",
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                # element2 left out of required so 'cutter' can stand in - and
                # so a caller who writes it does not get a KeyError that reads
                # as "the surfaces do not intersect".
                "required": ["element1"],
            },
        },
        {
            "name": "catia_gsd_multi_section_surface",
            "description": (
                "Create a Multi-sections Surface (loft) through 2+ section curves "
                "(sketches, circles, splines...), optionally following guide curves. "
                "Sections should be listed in order along the lofting direction. A "
                "section may also be a solid's own topology - 'Edge.3' takes it "
                "straight from the finished body (see catia_list_edges), which is "
                "how you loft from an existing end-face edge without redrawing it. "
                "Set 'ruled' for a STRAIGHT-SIDED loft: it is built as one blend "
                "per section pair, joined, which reproduces a 'loft with no end "
                "tangency' (measured on B30: 73304.7 mm3 vs 73303.8 analytic for "
                "r=10/20/10, against 90059.0 for the smooth loft). The default "
                "smooth loft interpolates THROUGH the sections and bulges between "
                "them, so a spec whose ends are straight cannot be met that way. "
                "Note on tangency: the API does have an end condition - "
                "SetStartSectionTangent / SetEndSectionTangent, one support "
                "surface each - so 'keep the loft tangent to the boss it grows "
                "out of' is possible: pass the surface as start_tangent / "
                "end_tangent. Measured on B30 2026-10-24: a cylindrical surface "
                "through the first section attached as start_tangent updates and "
                "changes the area by -4.9 % (10701.639 -> 10174.914 mm2 on "
                "r=10/20/10), while the same surface attached to the far end "
                "fails to update - the support has to touch that section. What "
                "does NOT exist: a tangent factor, a curvature factor, or a "
                "MaintainTangency switch (every *TangentFactor / MaintainTangency "
                "name is absent from the object; HybridShapeLoft exposes 78 "
                "members on B30, read from its type information 2026-11-10). "
                "TUTORIAL PARAMETERS: 'normal_to_profile', 'tangent_factor' "
                "and 'guide_influence' are accepted as aliases, so a tutorial "
                "recipe gets an answer about the tutorial - a coded refusal "
                "naming the measurement and the route that does work - instead "
                "of 'root: must NOT have additional properties'. "
                "BUILD SENSITIVITY: reported failing on V5-6R2022 (B32) with "
                "'UpdateObject failed' even for two coaxial equal-radius circles "
                "whose pair catia_gsd_blend accepts in the same session "
                "(reported 2026-10-23, 7 configurations, one B32 SP6 session). "
                "Two later B32 SP6 sessions built both the smooth and the ruled "
                "loft and matched B30 to 0.02 mm3 (2026-10-24), so treat this as "
                "SESSION-sensitive, not build-determined: if it fails, retry once "
                "in a fresh session before working around it, and prefer "
                "catia_gsd_blend for the same section pair in the meantime. "
                "ONE CURVE PER SECTION, and 'closed' is not the same as 'one "
                "curve'. Measured on B30 2026-10-25, two sections each: "
                "gsd_circle builds, a SKETCH CIRCLE builds, a closed 3D spline "
                "through the corners builds - but a sketch rectangle (four "
                "edges) fails, and so does its Extract. The rectangle is a "
                "closed loop, yet the sketch stores it as four curves, and a "
                "loft section is ONE curve: CATIA does not associate a loop. "
                "Extracting the profile does not help either, because the "
                "extract is still four cells. So to loft a polygon, pass a "
                "closed catia_gsd_spline through its corners - or draw the "
                "section as a closed catia_sketch_spline, which is one curve "
                "already - that is the only form measured to work, and it is "
                "also why a spec that gives corner coordinates ends up as a "
                "spline section rather than the polygon it describes. "
                "A SPLINE IS NOT THE POLYGON: it interpolates, so it bulges "
                "outward between the corners, and it bulges most across the "
                "SHORT side. Measured on B30 2026-10-25, a closed spline "
                "through the corners of a 20 x 12 rectangle swept "
                "24.04 x 21.46 - +20 % in x and +79 % in y. Expect the same "
                "sign of error whenever a quadrilateral section is replaced by "
                "a spline through its corners; it is a substitution, not a "
                "neutral conversion. "
                "SPAN LIMIT, and it is about the OFFSET, not this tool: a "
                "smooth loft that builds is not a loft that can be thickened. "
                "Because it interpolates through the sections, a rapid change "
                "of section size tightens the curvature BETWEEN two sections, "
                "and that tightened region is what refuses a thin-wall offset "
                "later. Reported 2026-11-03 from a five-petal bottle base: "
                "the six-section span [02..07] of ten built a surface and then "
                "catia_gsd_thick_surface refused 0.3 mm, where every 2-3 "
                "section span of the same sections thickened; the 7 and 10 "
                "section spans did not build at all for that model. So a 6-10 "
                "section span building is not permission to offset it - when "
                "the part needs a thin wall, build 2-3 section pieces and "
                "catia_gsd_join them, and read catia_check_surface before "
                "offsetting. "
                "WHEN THE LOFT REFUSES TO UPDATE ON A REAL PART, check the "
                "ARRANGEMENT before the curve type. This surface interpolates "
                "through the sections and stays inside their hull, so a section "
                "that sits past the turn of its neighbours makes it "
                "self-intersect. Measured on B30 2026-11-03: sections r 2.9 / "
                "3.0 / 8 with the middle one at z -17.58 above both neighbours "
                "(-19 and -25) fail as circles, as 12-point closed splines and "
                "as 90-point closed splines alike, while the same three radii in "
                "a monotone stack build. Changing a circle into a closed spline "
                "is therefore NOT a fix for that failure; keeping the sections "
                "monotone, splitting the loft at the turn, or 'ruled' are. "
                "WHEN ADJACENT SECTIONS HAVE THEIR ANGULAR FEATURES OUT OF "
                "PHASE (lobes, claws or ribs sitting at different angles), a "
                "report from a five-petal bottle base says the loft builds and "
                "catia_gsd_thick_surface then refuses 0.3 mm, because the "
                "interpolation between the two rings makes an S-twist whose "
                "curvature is too tight. Measured on B30 2026-11-03 on an "
                "isolated three-ring lobed loft (r = R + 2*cos(5t + phase), "
                "phases 0/30/0 degrees - a far bigger shift than the 10-12 "
                "degrees in that model): the loft built AND thickened 0.3 mm, "
                "at 40 and at 90 points per section, as did 0/15/0 and 0/0/0. "
                "So a phase shift on its own is not enough to reproduce it. In "
                "the model that reported it, the failing span also crossed "
                "joins between six patches and a split, so before re-cutting "
                "the sections find out whether the refusal is at a JOINED SEAM: "
                "run catia_check_surface with region={'z': [...]} (or r) over "
                "the span and see whether the tight edges cluster at one seam."
                "POINT AND VERTEX SECTIONS ARE NOT SUPPORTED: the automation "
                "loft accepts a datum point and then fails the update, and "
                "refuses a solid Vertex.N outright with 'invalid number of "
                "arguments', even though the CATIA UI lets you pick a vertex as "
                "an end section (measured on B30 2026-11-03, both orders). Both "
                "are now refused before anything is built; end the loft on a "
                "small closed section where the apex would be and cap it with "
                "catia_gsd_fill instead. "
                "WHEN THE SOURCE BULGES PAST ITS OWN SECTIONS: this surface "
                "interpolates through the sections and never runs outside "
                "them, and neither does a spline through the same corners. If "
                "the source part's envelope is larger than its sections, the "
                "extra comes from a tangency condition with a tension factor "
                "(SolidWorks 'maintain tangency, factor 1.0'), and CATIA's GSM "
                "loft has no such control: the two end conditions it does have "
                "are support-surface tangency, which needs a surface touching "
                "the section. The same gap shows up as SolidWorks' 'Normal to "
                "Profile' with a strength/tangent factor (1.5, say): there is no "
                "1:1 equivalent, so following the tutorial produces a different "
                "end curvature and a different bulge - a caller abandoned that "
                "route for exactly this (reported 2026-11-08); it is not a "
                "parameter under another name. "
                "The way through is to model the bulge instead of "
                "asking the loft for it - add sections where the source is "
                "thickest, with area and span read off measured cross-sections "
                "of the source part. Worked example, a propeller blade whose "
                "sections at z=0/19.05/158.75 span x -4.604..16.256 while the "
                "part reaches x +-23.222: add a section at z=30 of 78.0 mm2 "
                "(x span 25.7, y span 13.7) and one at z=70 of 106.4 mm2 "
                "(x span 30.1, y span 14.6), and the envelope lands within "
                "5 %. 'ruled' is not the alternative here: it reproduces a "
                "straight-sided frustum, which came out 67 % short on that "
                "same part."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sections": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 2,
                        "description": "Section curve element names, in lofting order",
                    },
                    "guides": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional guide curve element names. Each guide MUST "
                            "geometrically intersect every section, or the surface fails."
                        ),
                    },
                    "ruled": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Straight sides between consecutive sections "
                            "(piecewise ruled, built from blends and joined) "
                            "instead of one interpolated NURBS surface. Use this "
                            "when the spec says the ends are tangent-continuous "
                            "or the volume must match the analytic frustum - and "
                            "also when the smooth loft refuses to update because "
                            "it would self-intersect: ruled covers all sections "
                            "in one call (10 sections measured at 1.39 s, "
                            "2026-11-03). Both are C0; the only difference is "
                            "whether the tool or the caller joins the pieces."
                        ),
                    },
                    "start_tangent": {
                        "type": "string",
                        "description": (
                            "Element name of a surface (or face) the FIRST section "
                            "lies on; the loft leaves that section tangent to it. "
                            "This is 'keep tangency' in the UI. The support must "
                            "actually touch the section - CATIA accepts the setter "
                            "and then fails the update otherwise. No tangent factor "
                            "is exposed by the API."
                        ),
                    },
                    "end_tangent": {
                        "type": "string",
                        "description": (
                            "Element name of a surface (or face) the LAST section "
                            "lies on; the loft leaves that section tangent to it. "
                            "Same rule as start_tangent: the support has to touch "
                            "the section, and no tangent factor is exposed."
                        ),
                    },
                    "orientations": {
                        "type": "array",
                        "items": {"type": "integer", "enum": [1, -1]},
                        "description": (
                            "Optional per-section orientation, same length/order as "
                            "sections. Set -1 for a section whose curve direction opposes "
                            "the others (otherwise the loft twists or fails). Default: all 1."
                        ),
                    },
                    "name": {"type": "string", "description": "Optional name for the surface"},
                    "tangent_factor": {
                        "type": "number",
                        "description": (
                            "TUTORIAL ALIAS, accepted so the answer is about the "
                            "tutorial and not about JSON Schema. A guide that "
                            "says 'strength 1.5' means CATIA's tension field; "
                            "HybridShapeLoft exposes 78 members on B30 and none "
                            "of them carries a tension (measured 2026-11-10). "
                            "1.0 is accepted and changes nothing - it is the "
                            "only value this API has. Any other value is refused "
                            "with the measurement and the two things that do "
                            "change the shape: an end tangency support, or an "
                            "extra section where the bulge belongs."),
                    },
                    "normal_to_profile": {
                        "type": "boolean",
                        "description": (
                            "TUTORIAL ALIAS for the end condition 'Normal to "
                            "Profile'. The nearest member is start_tangent / "
                            "end_tangent with a support the section lies on, and "
                            "a DATUM PLANE is one (measured 2026-11-10: two "
                            "circles r=10 and r=14 give 3030.971 mm2 open, "
                            "2869.025 with start_tangent='xy', 3202.807 with "
                            "end_tangent='xy'). Note what that means: tangent TO "
                            "the plane, so the surface leaves flat - not the same "
                            "as leaving perpendicular to the section. Setting "
                            "this true without a support named is refused with "
                            "that choice spelled out."),
                    },
                    "guide_influence": {
                        "type": "string",
                        "description": (
                            "TUTORIAL ALIAS for CATIA's 'Guide influence' "
                            "('To Next Guide' / 'To End Points'). Not exposed by "
                            "the API on this build: HybridShapeLoft has "
                            "AddGuide / AddGuideWithTangent / GetGuide and no "
                            "per-guide influence member (78 members read "
                            "2026-11-10). Passing it is refused with that fact "
                            "and the routes that do control where a guide acts: "
                            "an extra section, or moving the guide's own control "
                            "points."),
                    },
                },
                "required": ["sections"],
            },
        },
        {
            "name": "catia_gsd_sweep",
            "description": (
                "Create a swept surface by sweeping a profile curve along a guide curve "
                "(explicit sweep). THE GUIDE MUST BE ONE CURVE (a GSD curve, or a "
                "sketch that holds exactly one curve): measured on B30 2026-12-23, "
                "AddNewSweepExplicit answers 'update failed' when the guide sketch "
                "holds several curves (two tangent arcs + one line failed), while "
                "the same profile sweeps cleanly along a single arc or along the "
                "three curves extracted one by one and joined with catia_gsd_join. "
                "A multi-curve guide sketch therefore needs catia_gsd_extract per "
                "single-curve sketch + catia_gsd_join into one curve first."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": {"type": "string", "description": "Profile curve element name (omit when radius is given for circular sweep)"},
                    "guide": {"type": "string", "description": "Guide curve element name"},
                    "radius": {"type": "number", "description": "Optional circle radius (mm) for native associative HybridShapeSweepCircle (Mode=6)"},
                    "name": {"type": "string", "description": "Optional name for the surface"},
                },
                "required": ["guide"],
            },
        },
        {
            "name": "catia_surface_engrave",
            "description": (
                "Engrave a CONSTANT-DEPTH groove along a curve that lies ON a "
                "surface - the 'cut text into a curved face' step. Depth is "
                "measured along the SURFACE NORMAL everywhere, which is what a "
                "planar pocket cannot do (its depth follows an axis). "
                "HOW IT WORKS, all measured on B30 2026-11-10: a datum plane "
                "normal to the curve, a circle of radius = depth on that plane, "
                "an explicit sweep of the circle along the curve (a tube), "
                "CloseSurface to make it a solid, and catia_boolean(remove). "
                "Because the tube is CENTRED on a curve that lies ON the surface, "
                "exactly half of it is inside the material, so the groove depth "
                "IS the radius. A r=4 trace on a r=40 cylinder gave a 5.9657 mm3 "
                "tube (2*pi^2*R*r^2 = 5.97) and removed 2.974 mm3 - the half. "
                "The reply JUDGES the removed volume against that prediction "
                "instead of merely printing it: under half of it the curve is "
                "called FLOATING (above the material or grazing it, so the "
                "groove is shallow or short), over 1.3x it is called BURIED - "
                "the whole tube was inside, so what was cut is an invisible "
                "cavity under the surface and the model changed while the face "
                "looks untouched - and only in between does the reply say the "
                "depth is the radius. Measured on B30 2026-11-11 on a lofted "
                "face: 5.624 mm3 removed against 2.816 predicted, ratio 2.00, "
                "which is the buried case; the reply used to describe it as a "
                "0.4 mm deep groove. The reply also names the boolean feature, "
                "so a cut that has to come out can be deleted by name. "
                "IT IS A GROOVE ALONG THE CURVE, NOT A FILLED GLYPH. To engrave a "
                "letter, give its OUTLINE (catia_sketch_strokes draws a whole "
                "outline in one call), project it onto the face with "
                "catia_gsd_project, and engrave along the projection. The curve "
                "must LIE ON the target body; the tool cannot make it do so. "
                "CHECK THAT THE PROJECTION KEPT YOUR CURVE: catia_gsd_project "
                "now prints the projected length against the source's and puts "
                "a WARNING in front when most of the element did not land. A "
                "fragment still measures 0.0000 mm to the face - that number is "
                "a MINIMUM - and it engraves NOTHING: measured on a lofted "
                "bottle face (2026-11-10), a 63.947 mm outline projected to "
                "4.000 mm, the tube measured 2.0106 mm3, sat 0.0000 mm from the "
                "body, and removed no material at all. When that happens this "
                "tool now reports the tube's volume, its swept length and its "
                "distance to the body, because the boolean consumes the cutter "
                "and those numbers are otherwise unrecoverable. "
                "WHICH CURVES IT ACCEPTS, measured on B30 2026-11-11 with one "
                "fresh document per case: catia_gsd_line, the extract of a "
                "gsd_line, an OPEN catia_gsd_spline, and a SKETCH outline "
                "projected onto the face. A catia_gsd_circle, the extract of "
                "one, a CLOSED spline, and the projection of any of those are "
                "refused with ENGRAVE_CURVE_UNPARAMETRISABLE - the route needs a "
                "point-on-curve on the guide, and a closed curve will not carry "
                "one. The guide being OPEN is fine: CloseSurface closes the ends "
                "of the swept pipe, measured 2026-11-11 (a 50 mm segment on a "
                "generator, 0.5 mm deep, removed 19.5829 mm3 of a predicted "
                "19.635). "
                "DO THE PROJECTION AND THE ENGRAVE IN ONE SESSION: an engrave "
                "that removed 9.991 mm3 in the session that made its projection "
                "removed NOTHING after the document was saved, closed and "
                "reopened, with the curve still measuring 17.7831 mm and 0.0000 "
                "mm from the body. A condition of the reopened file is what "
                "changes, not the curve - the cause is not known (measured "
                "2026-11-11), so it is measured here and not explained. "
                "WHAT IT LEAVES IN THE TREE, and why it cannot be deleted: each "
                "stroke adds four helpers - the point-on-curve, the normal "
                "plane, the r=depth circle and the swept tube - plus the "
                "CloseSurface and the boolean. They are HIDDEN by default "
                "(helpers='hide'), because they are clutter and nothing else; "
                "measured on B30 2026-11-13, hiding all four leaves the part "
                "updating with the volume unchanged ('Part updated successfully', "
                "23987.4336 mm3 either way). They CANNOT be deleted: in four "
                "separate documents, deleting any ONE of the four left a part "
                "whose update fails for good. They are the boolean's history, "
                "and 'only the boolean references them' is exactly why - the "
                "2026-11-12 report's proposed test was backwards. "
                "BATCH: pass 'curves' instead of 'curve' to engrave several "
                "already-built elements with ONE boolean. Measured on B30 "
                "2026-11-13, three routes, one document each: joining three "
                "disjoint tubes with catia_gsd_join is REFUSED ('UpdateObject "
                "failed', feature removed from the tree), three CloseSurfaces "
                "in ONE tool body then one boolean removed 37.699 mm3, and "
                "three separate engraves removed 37.698 - the same cut from one "
                "boolean instead of three. What that saves is a cutter body, a "
                "boolean feature and an update per curve; it does NOT save the "
                "helpers, because every curve still needs its own point, "
                "plane, circle and tube. One boolean can only be judged on the "
                "TOTAL, so the reply says so instead of dividing by the count; "
                "use curve= when a single curve has to be judged by itself."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "curves": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Several curves to engrave in ONE call: each gets "
                            "its own tube, every tube goes into one cutter "
                            "body, and one boolean removes them together. All "
                            "the names are resolved before anything is built, "
                            "so a typo costs nothing. Same acceptance rules as "
                            "'curve', and one 'depth' for all of them - a "
                            "per-curve depth would need a per-curve boolean."
                        ),
                    },
                    "helpers": {
                        "type": "string",
                        "enum": ["hide", "show", "keep"],
                        "default": "hide",
                        "description": (
                            "What to do with the four helper elements each "
                            "stroke creates (point-on-curve, normal plane, "
                            "profile circle, swept tube). 'hide' (default) sets "
                            "them invisible, which is a display state only - "
                            "measured 2026-11-13, the part still updates and the "
                            "volume is unchanged. 'show' leaves them visible, "
                            "and 'keep' does not touch their visibility at all. "
                            "NONE of the three deletes them: measured 4/4, "
                            "deleting any one of the four breaks the part's "
                            "update for good, because they are the boolean's "
                            "history. A failed engrave still removes everything "
                            "it made - that is a different path."
                        ),
                    },
                    "curve": {
                        "type": "string",
                        "description": (
                            "The curve to engrave along - normally the element "
                            "catia_gsd_project produced. It has to lie ON the "
                            "target body, or the tube misses the material. It "
                            "also has to carry a point-on-curve parameter: a "
                            "gsd_line, an OPEN gsd_spline or a PROJECTED SKETCH "
                            "outline do; a circle, a closed spline and the "
                            "projection of either do not (measured 2026-11-11)."
                        ),
                    },
                    "depth": {
                        "type": "number",
                        "description": (
                            "Groove depth in mm. This is also the sweep radius: "
                            "half the tube ends up inside the material."
                        ),
                    },
                    "target_body": {
                        "type": "string",
                        "description": (
                            "Body to cut. Default: the body that is active now."
                        ),
                    },
                    "position": {
                        "type": "number",
                        "default": 0.5,
                        "description": (
                            "Where along the curve the profile plane sits, as a "
                            "fraction of its length (0.5 = the middle). It only "
                            "orients the circle; a closed guide is closed at "
                            "every position."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": (
                            "Base name for the four elements and the cutter body "
                            "this call creates (the cutter body is consumed by "
                            "the boolean, so only the tree elements survive)."
                        ),
                    },
                },
                "required": ["depth"],
            },
        },
        {
            "name": "catia_solid_tube",
            "description": (
                "A SOLID round tube along a curve - the one call both 0.3.120 "
                "acceptance reports asked for ('six steps to a constant-radius "
                "bend', 'Rib/Tube missing, 18 calls and 380 coordinates for a "
                "handle dome'). It runs the chain that catia_surface_engrave "
                "already used internally and nothing else: datum plane normal "
                "to the curve at 'position', circle of radius 'radius' on that "
                "plane, explicit sweep of the circle along the curve, then "
                "CloseSurface to turn the pipe into a solid. The helpers it "
                "needs (a point-on-curve, the normal plane, the profile circle, "
                "the swept surface) are created and HIDDEN by default; they "
                "cannot be deleted afterwards - measured on B30 2026-11-13, "
                "deleting any one of them leaves a part whose update fails for "
                "good, because the CloseSurface references them. "
                "CONSTANT SECTION ONLY. A radius that varies along the spine is "
                "not offered: it needs one section per station, which is what "
                "catia_solid_loft does with a chain of closed splines (the "
                "route the 2026-11-13 report used for its 17-section handle, "
                "and the one to keep using when the section changes). An "
                "THE SECTION CAN VARY by using catia_solid_sweep_variable, which "
                "places one circle per station and lofts through them. "
                "AN ELLIPSE SECTION is not offered BY THIS TOOL, because it "
                "makes one circle - but the ellipse primitive does exist, in "
                "the SKETCH: catia_sketch_ellipse wraps "
                "Factory2D.CreateClosedEllipse, and catia_solid_loft takes "
                "those sketches as sections. (An earlier version of this text "
                "said no ellipse primitive existed anywhere, which was wrong.) "
                "WHERE THE SOLID GOES: into a NEW body by default (named after "
                "'name'), so nothing merges behind the caller's back - pass "
                "'body' to put it into an existing body, where Part Design "
                "semantics union it with what is already there, the same way a "
                "second catia_solid_loft does. "
                "THE NUMBER IS JUDGED, NOT JUST PRINTED: the reply compares the "
                "measured volume with pi*r^2*length of the guide and says which "
                "way it is off, because a sweep whose profile plane sits at a "
                "skew angle, or a guide with a kink, gives a tube that is "
                "plausible and wrong."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "curve": {
                        "type": "string",
                        "description": (
                            "The spine: an element name (a catia_gsd_line or an "
                            "OPEN catia_gsd_spline). It has to carry a "
                            "point-on-curve parameter, which is the same rule "
                            "engrave lives by: an open line or open spline does, "
                            "a circle and a CLOSED spline do not (measured on "
                            "B30 2026-11-11, one fresh document per case)."
                        ),
                    },
                    "radius": {
                        "type": "number",
                        "description": (
                            "Tube radius in mm. The solid is this radius all "
                            "round the spine, so a tube of radius r is 2r across."
                        ),
                    },
                    "position": {
                        "type": "number",
                        "default": 0.5,
                        "description": (
                            "Where along the spine the profile plane is placed, "
                            "as a fraction of its length. It only has to make "
                            "the circle square to the spine - the radius is the "
                            "same everywhere, so any position gives the same "
                            "tube on a constant-radius bend."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "Existing body to put the tube into. Omit it and the "
                            "tube gets a body of its own, so a caller who wanted "
                            "a separate solid is not surprised by a union."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": (
                            "Base name for the tube's elements and body "
                            "('<name>_N' plane, '<name>_P' profile, '<name>_T' "
                            "swept surface, '<name>.Body'). Default "
                            "'Tube_<curve>'."
                        ),
                    },
                    "helpers": {
                        "type": "string",
                        "enum": ["hide", "show", "keep"],
                        "default": "hide",
                        "description": (
                            "What to do with the four helper elements. 'hide' "
                            "(default) sets them invisible, a display state "
                            "only - measured 2026-11-13, hiding them all leaves "
                            "the part updating with the volume unchanged. "
                            "'show' leaves them visible and 'keep' does not "
                            "touch their visibility. None of the three deletes "
                            "them: deleting any one breaks the part's update."
                        ),
                    },
                },
                "required": ["curve", "radius"],
            },
        },
        {
            "name": "catia_solid_sweep_variable",
            "description": (
                "A solid whose RADIUS CHANGES along the spine - the take on "
                "catia_solid_tube that the 2026-11-13 report (P1-4) needed for "
                "a 'rounded, thick handle with a soft dome' and could only "
                "reach with 17 sections and 380 hand-fed coordinates. "
                "HOW IT WORKS, and it is deliberately not a new CATIA "
                "capability: at each station it puts a point on the spine, a "
                "datum plane normal to it, and a circle of that station's "
                "radius on the plane; then ONE catia_solid_loft runs through "
                "the circles. Measured on B30 (2026-10-25) that a loft through "
                "two circles is the RULED surface between them - r8 at z=0 and "
                "r16 at z=40 gave 18765.8 mm3, exactly pi*h/3*(R^2+Rr+r^2) - so "
                "the reply can compare the volume with that formula instead of "
                "printing it and hoping. "
                "SECTIONS: either [[t, radius], ...] where t is a FRACTION of "
                "the spine's length in 0..1 (strictly increasing, same "
                "convention as catia_gsd_plane_normal_to_curve), or a bare "
                "[r0, r1, ...] spread evenly from t=0 to t=1, or "
                "[[t, rx, ry], ...] for ELLIPTIC stations (rx and ry are "
                "SEMI-axes, not full widths - an earbud stem is 5.4 x 4.8 mm "
                "across, which is rx=2.7 ry=2.4). The three forms mix only "
                "where they carry t: [[0, 8], [0.5, 5, 3]] is a circle that "
                "becomes an ellipse, which is the transition this was built "
                "for. A station with rx == ry is built as a GSD circle, which "
                "is exact and one element; only a real ellipse costs anything. "
                "The first and last station's planes are the end faces; the "
                "result is always a solid. "
                "AN ELLIPTIC STATION IS A CLOSED SPLINE THROUGH 64 POINTS ON "
                "THE ELLIPSE, not an ellipse primitive: GSD has no "
                "AddNewEllipse (measured on B30 2026-11-14 - the factory "
                "answers no to that name, yes to AddNewConic and AddNewSpline, "
                "and a conic is an OPEN curve so a loft through it does not "
                "close). Points that lie on a curve make the spline that curve: "
                "a 10 x 6 ellipse came back 51.0540 mm against the exact "
                "51.0543, and a 10x6 -> 5x3 loft held 1099.56 mm3 against the "
                "analytic 1099.56. rx runs along the FIRST station's plane "
                "axis, and every later station's axes are carried onto its own "
                "plane so the loft does not twist; pass 'major_axis' to choose "
                "that first direction. "
                "THE SPINE HAS TO CARRY A POINT-ON-CURVE PARAMETER: an open "
                "catia_gsd_line or an OPEN catia_gsd_spline does, a circle and "
                "a CLOSED spline do not (the matrix measured on B30 2026-11-11 "
                "and written into the engrave code). A closed spine is refused "
                "before anything is built. "
                "THE HELPERS CANNOT BE DELETED, only hidden: the points, planes "
                "and circles are the loft's history, and removing one leaves a "
                "part whose update fails for good (measured 2026-11-13 on the "
                "engrave chain, same structure). 'helpers' controls their "
                "display state, defaulting to hidden."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "spine": {
                        "type": "string",
                        "description": (
                            "Curve to sweep along, by tree name - an open "
                            "catia_gsd_line or an open catia_gsd_spline. A "
                            "circle or a closed spline cannot carry a "
                            "point-on-curve parameter and is refused."
                        ),
                    },
                    "sections": {
                        "type": "array",
                        "minItems": 2,
                        "description": (
                            "[[t, radius], ...] with t in 0..1 as a fraction of "
                            "the spine's length, strictly increasing - or a bare "
                            "[r0, r1, ...] spread evenly from start to end - or "
                            "[[t, rx, ry], ...] for elliptic stations, where rx "
                            "and ry are SEMI-axes in mm (a 5.4 x 4.8 mm section "
                            "is rx=2.7 ry=2.4). At least two stations. All "
                            "sizes must be positive."
                        ),
                        "items": {},
                    },
                    "major_axis": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 3,
                        "maxItems": 3,
                        "description": (
                            "Optional [x, y, z] direction: where the FIRST "
                            "station's rx points. It is projected onto that "
                            "station's plane, so it only has to be roughly "
                            "across the spine. Omit it and CATIA's own first "
                            "axis is used - stable on a straight spine, but "
                            "CATIA's choice, not yours. Only matters when a "
                            "station is elliptic."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": (
                            "Base name: '<name>_01_P' point, '_N' plane, '_S' "
                            "circle per station, and '<name>.Body' for the body "
                            "when 'body' is omitted. Default 'Sweep'."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "Existing body to build the solid into. Omit it and "
                            "the solid gets a body of its own, so a caller who "
                            "wanted a separate solid is not surprised by a "
                            "union. When the body already holds material, Part "
                            "Design UNIONS the new solid with it - the volume in "
                            "the reply is then the body's total."
                        ),
                    },
                    "helpers": {
                        "type": "string",
                        "enum": ["hide", "show", "keep"],
                        "default": "hide",
                        "description": (
                            "What to do with the station helpers (points, "
                            "planes, circles). 'hide' (default) sets them "
                            "invisible; 'show' leaves them visible; 'keep' does "
                            "not touch their visibility. None of them deletes: "
                            "they are the loft's history."
                        ),
                    },
                },
                "required": ["spine", "sections"],
            },
        },
        {
            "name": "catia_measure_deviation",
            "description": (
                "Sample a curve ALONG its length and report how far each "
                "sample is from a body or a face - the MAXIMUM deviation, "
                "which catia_measure_distance cannot give. That tool returns a "
                "MINIMUM, and a minimum is 0 for any curve that touches the "
                "target once: measured on B30 2026-11-14, a 50 mm line running "
                "from a face up to 3 mm above it measures 0.0000 mm. Sampling "
                "the same line returned 0.0000 / 0.7500 / 1.5000 / 2.2500 / "
                "3.0000 mm at t = 0, 0.25, 0.5, 0.75, 1 - the exact values, "
                "which is why this is a measurement and not an estimate. "
                "HOW IT WORKS: one point per sample "
                "(AddNewPointOnCurveFromPercent, updated) and GetMinimumDistance "
                "from that point to the target; the points are deleted again "
                "unless keep_points=true. Deleting them was measured safe on "
                "B30 2026-11-14 - they are referenced by nothing, so they went "
                "and the part kept updating with its volume unchanged. "
                "'t' IS THE CURVE'S OWN PARAMETER, the same fraction "
                "catia_gsd_plane_normal_to_curve takes; on a straight line it "
                "equals the fraction of the length (0.25 of a 50 mm ramp is "
                "12.5 mm along). LIMITS, STATED BECAUSE THE NUMBER LOOKS MORE "
                "CERTAIN THAN IT IS: the samples are a GRID, so a curve can "
                "leave the target and come back between two of them - raise "
                "'samples' where clearance matters; and 0.0000 mm means ON or "
                "INSIDE the body, because the distance is to a solid. Which "
                "curves can carry a point-on-curve is the same rule engrave "
                "uses: open lines, open splines and projected outlines can, a "
                "circle or a closed spline cannot."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "curve": {
                        "type": "string",
                        "description": (
                            "The curve to sample - typically the projection "
                            "catia_gsd_project made, or a curve you computed "
                            "and want to know the clearance of."
                        ),
                    },
                    "surface": {
                        "type": "string",
                        "description": (
                            "What to measure against: an element name (a face "
                            "'Face.3', a set, a surface) or omitted for the "
                            "active body. Naming a face measures the EXTRACT "
                            "this server makes of it, which is not one face: "
                            "measured on B30 2026-11-16, the extract of "
                            "Face.1 on a 40x30x20 box answers Area 5200.000 "
                            "mm2 - the whole shell - while the face is "
                            "1200.000. The numbers are still distances to a "
                            "real surface (a curve 2 mm inside the body reads "
                            "2.0000 mm against it, 0.0000 against the body), "
                            "but do not read them as \"distance to THIS face\". "
                            "catia_surface_probe takes Face.N directly and "
                            "does report per-face distances."
                        ),
                    },
                    "samples": {
                        "type": "integer",
                        "default": 9,
                        "description": (
                            "How many points to place along the curve, both "
                            "ends included (2-51). Each one is a real element "
                            "CATIA builds and updates, so this is the cost of "
                            "the call as well as its resolution."
                        ),
                    },
                    "tolerance": {
                        "type": "number",
                        "description": (
                            "Optional allowed deviation in mm. Given, the "
                            "reply says whether every sample is within it and "
                            "names the ones that are not; omitted, it reports "
                            "the maximum and judges nothing."
                        ),
                    },
                    "keep_points": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Leave the sample points in the tree (named "
                            "'<curve>_t00' ...) instead of deleting them. They "
                            "are useful to look at, and they are also N extra "
                            "elements per call."
                        ),
                    },
                },
                "required": ["curve"],
            },
        },
        {
            "name": "catia_surface_probe",
            "description": (
                "ASK A SURFACE WHERE IT IS, at points you choose: for each "
                "point it returns the CLOSEST POINT ON THE SURFACE, the "
                "distance, the unit NORMAL there, and - with 'direction' - "
                "the height of the surface along YOUR axis. This is the "
                "primitive the 2026-11-16 report needed to put a shallow dome "
                "on a bottle handle and could not find: 'know the exact y of "
                "the bottle's front at every (z,x) on the spine'. "
                "HOW IT IS MEASURED, and why it is exact: "
                "Measurable.GetMinimumDistancePoints returns the closest point "
                "on each side, read through SystemService.Evaluate. Verified "
                "on B30 2026-11-16 against a cone built from two circles "
                "(r30 at z=0, r12 at z=60), whose answer is analytic: from "
                "(0,-25,30) the closest point came back (-0.0000, -21.3303, "
                "28.8991), whose radius 21.3303 IS the cone's radius at "
                "z=28.8991 (30 - 0.3z) to six decimals; a second station, "
                "same zero. The NORMAL is not estimated: the vector from the "
                "foot to the query point IS the surface normal at the foot - "
                "that is what a foot point is - so no stencil is involved. "
                "EVERY CALL CALIBRATES ITSELF, in the mode it is in: a "
                "nearest call steps the first foot 0.5 mm along its normal and "
                "re-reads it (the same foot and 0.5000 mm is the pass mark); an "
                "along call starts the SAME ray 0.5 mm earlier, where the "
                "expectation is exact on any surface - the hit point cannot "
                "move and the offset must grow by exactly 0.5000 mm. "
                "'calibration.ok' is true or false accordingly, and null only "
                "when NO station gave anything to check against - the "
                "reason then says which of the two it was. "
                "IT IS NOT PINNED TO STATION 1: on a real skin the first "
                "station is the one most likely to sit in the tightest "
                "curvature and miss, so the step runs on the first station "
                "that can carry it and 'calibration.station' says which "
                "(1-based) - a silent calibration on station 1 is not the "
                "same fact as a silent calibration everywhere. "
                "DISTANCE vs HEIGHT: a nearest point is NOT the height on your "
                "axis, and on a sloped face the difference is real - on that "
                "cone a query at (0,-25,30) looking along -y had its nearest "
                "point 1.10 mm away in z. Pass 'direction' (e.g. [0,-1,0]) and "
                "each probe is instead solved by projection iteration until the "
                "line through your point along that direction meets the surface "
                "('offset_mm' is then the signed distance along it, and it is "
                "NEGATIVE when the surface is met BEHIND the start point - "
                "the axis is a line, not a ray). 'converged' is true only "
                "when the solved point is within tolerance_mm of the surface "
                "in EVERY direction, not just along the axis: a step that "
                "stopped moving because the remaining gap is tangential is "
                "NOT a hit, which is the fake hit the 2026-11-16 round-15 "
                "report found. A VANISHED STEP IS NOT A MISSED SURFACE: the "
                "walk can only move by the gap's axial component, so a nearest "
                "point at right angles to the axis stops it while the line "
                "still crosses the surface further along - measured on B30 "
                "2026-11-16 on a r=15 cylinder whose answers are analytic, both "
                "stalled stations were answered converged once the walk "
                "RESTARTED at the distance it had already measured: start "
                "(0,0,25) -> 15.000 with gap 0.0000, start (5,0,25) -> "
                "14.142016 against 14.142136. That restart runs once per "
                "station, forward first, and 'stalled' / 'restart_mm' on the "
                "row say it happened; a restart that does not converge is "
                "reported as a miss. THAT RULE COSTS, and the cost is paid in "
                "the "
                "payload, not in a footnote: a row that did not reach the "
                "surface answers offset_mm, surface_point and along_point as "
                "null, usable as false, and keeps what it did reach under "
                "last_iterate_mm / last_surface_point with gap_mm saying how "
                "far off that is. Six decimals next to a 0.19-0.79 mm gap is "
                "how round 16 found stations that read like hits and were "
                "not; a caller that reads only offset_mm can now never act "
                "on a miss without meeting the null. Without 'direction' the "
                "call is ONE read per point; with it, up to max_iterations. "
                "'start_distance_mm' is that station's own distance to the "
                "target, read for free on the first iteration. START OUTSIDE: "
                "a probe point inside the solid still gives real numbers "
                "against a face, and those rows carry 'inside_solid': true "
                "- not an error, but not a skin offset either. "
                "WHAT DOES NOT WORK, measured the same day so nobody rebuilds "
                "it: AddNewProject(point, surface) is a projection along the "
                "support's normal and landed 0.4128 mm off the true foot; "
                "AddNewIntersection(line, surface) builds but its coordinates "
                "cannot be read back (Evaluate raises); PointCoord.X/Y/Z are "
                "NOT writable, so each probe is its own point (they are deleted "
                "again, 'left_behind' counts any CATIA kept). "
                "TARGETS: a GSD surface, a topological face ('Face.3'), or a "
                "solid body. 'Face.N' IS TAKEN STRAIGHT FROM THE TOPOLOGY "
                "SEARCH, not through the generic resolver - measured on B30 "
                "2026-11-16, that resolver's Extract answers an AREA of "
                "5200.000 mm2 on a 40x30x20 box, which is the whole shell, "
                "while Face.1 is 1200.000; probing through it reports the "
                "nearest point of a DIFFERENT face than the one you named. "
                "The measurable here reports 1200/1200/600/800/600/800 for "
                "that box's six faces, and creates no element in the tree. "
                "A BODY CANNOT TELL INSIDE FROM ON: an inside point "
                "reads 0.0000 mm and hands back the query point as the 'closest "
                "point' (measured on a 40x30x20 box), so those rows carry "
                "'on_surface_or_inside' - use a face or a surface when the side "
                "matters, and there 'inside_solid' answers it. "
                "WHAT 'inside_solid' MEANS, in BOTH modes alike: true when "
                "the query point is in the solid and NOT on the target face; "
                "false when it is outside the solid; null when there is "
                "nothing to ask - the target IS the body, the check itself "
                "failed, or the query point lies exactly ON the target "
                "surface, where 'in the material' and 'on the skin' are "
                "one spot and this tool will not pick. It is the QUERY "
                "point, never the hit. Round 16 caught the along path "
                "answering null for stations whose ray missed - the ray's "
                "verdict standing in for the point's; measured back on B30 "
                "2026-11-16, an inside station 10 mm under the top face of "
                "a 40x30x20 box now reads true in both modes, whether or not "
                "the axis reaches that face. IT ASKS EVERY BODY, and "
                "names them in 'inside_checked_against': 'inside the "
                "material' is a fact about the part, not about one body - "
                "asking part.MainBody alone answered false for a station "
                "inside a second body 100 mm higher (measured the same day), "
                "which reads exactly like a station in thin air. "
                "RELATED TOOL: catia_curve_on_surface snaps a whole outline "
                "onto a body and threads it into a spline, and reports how far "
                "each point travelled; it cannot report WHERE each point landed "
                "or which way the surface faces. Use that one to build, this one "
                "to know."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "surface": {
                        "type": "string",
                        "description": (
                            "What to probe: a GSD surface name, 'Face.N' of the "
                            "active body, or a body name. Naming a FACE is the "
                            "stricter question - a point 2 mm inside the solid "
                            "reads 0.0000 mm against the body and 2.0000 mm "
                            "against the face it was meant to lie on."),
                    },
                    "points": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 200,
                        "items": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                        },
                        "description": (
                            "Model-space points [x, y, z] in mm - the stations "
                            "to ask about. Each one becomes a real element "
                            "CATIA builds and updates, so the count is the cost "
                            "of the call."),
                    },
                    "direction": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 3,
                        "maxItems": 3,
                        "description": (
                            "Optional axis to solve the surface HEIGHT along, "
                            "e.g. [0,-1,0] for 'where is the front skin at "
                            "this (z,x)'. Given, offsets are measured along "
                            "this axis and the answer is the point where the "
                            "line through each probe along it meets the "
                            "surface. Omitted, the answer is the nearest point."),
                    },
                    "tolerance_mm": {
                        "type": "number",
                        "default": 0.001,
                        "description": (
                            "With 'direction': how close the line is required "
                            "to meet the surface before the iteration stops. "
                            "Unconverged probes are reported as unconverged, "
                            "not silently rounded."),
                    },
                    "max_iterations": {
                        "type": "integer",
                        "default": 12,
                        "description": (
                            "With 'direction': the iteration ceiling per probe "
                            "(each one is a point built, updated and read)."),
                    },
                },
                "required": ["surface", "points"],
            },
        },
        {
            "name": "catia_curve_on_surface",
            "description": (
                "PUT A PLANAR OUTLINE ON A CURVED FACE, point by point, and say "
                "how far each point had to move. This is the step the "
                "2026-11-11 report called the one structural gap left after "
                "seven reports: 'computed on the surface' needed the surface's "
                "own equation, so the caller had to know the formula, map the "
                "glyph by hand, guess an offset, and then calibrate by carving, "
                "reading removed/predicted, deleting and re-carving. MEASURED "
                "END TO END on B30 2026-11-11: a 18-point 'C' placed on a plane "
                "in front of a closed lofted bottle was snapped onto the skin "
                "and threaded into one open spline; catia_surface_engrave then "
                "removed 3.026 mm3 against a 3.042 mm3 prediction - ratio 0.99 "
                "with NO offset tuning at all. The glyph that used to need one "
                "fixed offset and came back 0.93/1.45/1.40/1.20/1.42/1.24 needs "
                "one call per stroke now. WHAT THE SNAP ACTUALLY DOES, measured: "
                "each point lands on the NEAREST point of the target body's "
                "surface (a point already on it moved 0.0022 mm). The direction "
                "argument and WHICH face you name were both measured to make no "
                "difference - four directions (+Y/-Y/+Z/+X) and three faces of "
                "one body all moved the same point 26.0052 mm - so this tool "
                "takes no direction and uses the first face of the body. That "
                "also means a point cannot be told which of two nearby walls to "
                "land on: put it closer to the one you mean. A SOLID BODY IS NOT "
                "A VALID SUPPORT (every point fails 'UpdateObject 失败'), which "
                "is why 'support' is resolved to a face."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "strokes": {
                        "type": "array",
                        "description": (
                            "2D polylines in the sketch plane of 'plane', e.g. "
                            "[[[0,0],[10,0],[10,10]], ...]. One spline is built "
                            "per stroke. catia_text_strokes can supply these."
                        ),
                    },
                    "points": {
                        "type": "array",
                        "description": (
                            "One 3D polyline: [[x,y,z], ...]. Use this instead of "
                            "'strokes' when the coordinates are already in world "
                            "mm."
                        ),
                    },
                    "plane": {
                        "type": "string",
                        "description": (
                            "Which plane the 2D 'strokes' are measured in: xy, yz, "
                            "zx. Ignored when 'points' is used."
                        ),
                    },
                    "offset": {
                        "type": "number",
                        "description": (
                            "Distance of that plane from the origin along its "
                            "normal, in mm - so a glyph can be put in FRONT of the "
                            "body rather than cut by it. Default 0."
                        ),
                    },
                    "support": {
                        "type": "string",
                        "description": (
                            "The body, face or surface to land on. A body name is "
                            "resolved to one of its faces (a body reference itself "
                            "is refused by CATIA); omit it for the active body. "
                            "Measured: which face is not what decides the landing."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": "Which solid body, when the part has more "
                                       "than one. Default: the active body.",
                    },
                    "name": {
                        "type": "string",
                        "description": (
                            "Base name for the splines; they get .1, .2, ... when "
                            "there is more than one stroke."
                        ),
                    },
                    "closed": {
                        "type": "boolean",
                        "description": (
                            "Close each spline with SetClosing(1) - a GSD spline can "
                            "do that, unlike a sketch Spline2D. Default false: an "
                            "open stroke is what engraving wants."
                        ),
                        "default": False,
                    },
                    "measure_moved": {
                        "type": "boolean",
                        "description": (
                            "Measure how far each point travelled, and report "
                            "min/max/mean. Default true; it is one measurement per "
                            "point, so a long outline takes noticeably longer."
                        ),
                        "default": True,
                    },
                },
                "required": [],
            },
        },
        {
            "name": "catia_gsd_extrude",
            "description": (
                "Extrude a profile (curve/sketch) into a surface along a direction "
                "vector. limit1/limit2 are the extents on each side (mm). THE PROFILE "
                "MUST BE A 3D GSD CURVE / WIRE: measured on B30 2026-12-23, "
                "AddNewExtrude accepts a GSD circle/spline and an Extract of a "
                "single-curve sketch, but a raw Sketch reference and the Extract of a "
                "multi-curve sketch both fail with a bare 'update failed' (nothing "
                "left in the tree). For a multi-curve outline draw each piece as a "
                "single-curve sketch, extract each (catia_gsd_extract) and join them "
                "with catia_gsd_join into one closed wire first."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": {"type": "string", "description": "Profile element name"},
                    "direction": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 3,
                        "maxItems": 3,
                        "description": "Extrusion direction vector [x, y, z]",
                    },
                    "limit1": {"type": "number", "description": "Length along direction (mm)"},
                    "limit2": {
                        "type": "number",
                        "description": "Length opposite to direction (mm)",
                        "default": 0,
                    },
                    "name": {"type": "string", "description": "Optional name for the surface"},
                },
                "required": ["profile", "direction", "limit1"],
            },
        },
        {
            "name": "catia_gsd_revolve",
            "description": (
                "Revolve a profile curve around an axis line to create a "
                "surface of revolution. Angles in degrees. "
                "angle1/angle2 ARE NOT A START ANGLE AND AN END ANGLE. They are "
                "the typelib's iOffsetDebut / iOffsetFin: how far to sweep from "
                "the PROFILE PLANE toward each side, and the surface spans "
                "angle1 + angle2. The default angle1=360 covers the full turn; "
                "angle1=72 with angle2=72 gives a 144 degree sector centred on "
                "the profile, not a sector from 72 to 72 (measured on B30 "
                "2026-11-04, by STL: the sector covered 144). This matters the "
                "moment a sector has to land at a particular place: the angles "
                "only ever say HOW MUCH, so POSITION COMES FROM WHERE THE "
                "PROFILE IS - draw the profile along the first edge of the "
                "sector you want, or rotate the profile with catia_gsd_rotate "
                "first. Building the same sector five times by rebuilding the "
                "profile five times is the mistake catia_gsd_rotate exists to "
                "remove."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": {"type": "string", "description": "Profile element name"},
                    "axis": {
                        "type": "string",
                        "description": (
                            "Rotation axis: a line element name, or 'x'/'y'/'z' "
                            "(built as a line on first use, like catia_gsd_rotate)"
                        ),
                    },
                    "angle1": {
                        "type": "number",
                        "description": (
                            "Degrees swept from the profile plane (sweep total = "
                            "angle1 + angle2), NOT a start angle"
                        ),
                        "default": 360,
                    },
                    "angle2": {
                        "type": "number",
                        "description": (
                            "Degrees swept from the profile plane toward the "
                            "other side; 0 for a one-sided revolve"
                        ),
                        "default": 0,
                    },
                    "name": {"type": "string", "description": "Optional name for the surface"},
                },
                "required": ["profile", "axis"],
            },
        },
        {
            "name": "catia_gsd_fill",
            "description": (
                "Create a Fill surface bounded by a closed contour of curves "
                "(one closed curve or several connected curves). "
                "CLOSENESS IS NOT CHECKED BEFORE THE FEATURE IS BUILT. A "
                "single open curve can come back as a \"successful\" fill that "
                "is a degenerate face, and CATIA does not complain (measured "
                "2026-11-09: a 25.0000 mm straight edge filled and produced a "
                "surface, while the same edge passed as 'Edge.N' was refused "
                "with \"needs CLOSED boundaries\" - two routes, two answers, "
                "same geometry). The degenerate face then shows up at a "
                "thickening or an export, where it reads as a geometry "
                "problem. Close the contour with catia_gsd_join first, or use "
                "catia_gsd_circ_pattern(cap_center=true) for a ring's centre. "
                "DO NOT PASS IT A catia_gsd_boundary CURVE FROM A SURFACE "
                "WITH A HOLE: one boundary curve carries every loop, so the "
                "fill comes back as a face covering the whole original - "
                "overlapping geometry that joins without complaint and then "
                "breaks the thickening (measured 2026-11-09 on a five-lobe "
                "base: 1714 edges shared by more than two triangles). The "
                "same measurement, on a cone, came to 1570.796 mm2 = pi*400 + "
                "pi*100: one flat face per loop, stacked - not the lateral "
                "area of the surface it came from. "
                "IF YOU NEED ONE LOOP ONLY, ask catia_gsd_boundary for it by "
                "index (edge=N): that curve carries one loop and its fill "
                "covers only that loop (314.159 and 1256.637 mm2 measured, "
                "one per loop). That works on a single feature, not on a "
                "join. "
                "TO CAP A HOLE, cut first: catia_gsd_split(element=surface, "
                "cutter=<circle>) leaves the outer piece with that circle as "
                "its inner border, and filling the CIRCLE then joining the "
                "two shares the edge by construction. Whole chain measured "
                "on B30 2026-11-09: 1600.000 -> split 1486.903 -> fill "
                "113.097 -> join 1600.000 mm2, thickness 0.5 -> 800.0 mm3."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "boundaries": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "description": (
                            "Boundary curve element names, in contour order. "
                            "'Edge.N' is accepted too and is extracted to a "
                            "curve first - a raw topological edge is not one "
                            "(Fill.AddBound answers E_INVALIDARG). On a "
                            "surface in a geometrical set, N counts that "
                            "set's SURFACE-BORDER edges; construction-line "
                            "edges are not counted, because a GSD line's edge "
                            "can measure the same as a border circle "
                            "(measured: both 50.0000 mm on B30 2026-11-09). "
                            "The extract returns the WHOLE border ring of the "
                            "patch, not the single edge (91.1450 mm for a "
                            "four-sided sector, measured), so filling it "
                            "covers that patch's outline - use it when the "
                            "outline is what you want to cap."
                        ),
                    },
                    "name": {"type": "string", "description": "Optional name for the surface"},
                },
                "required": ["boundaries"],
            },
        },
        {
            "name": "catia_gsd_blend",
            "description": "Create a Blend surface connecting two curves.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "curve1": {"type": "string", "description": "First curve element name"},
                    "curve2": {"type": "string", "description": "Second curve element name"},
                    "name": {"type": "string", "description": "Optional name for the surface"},
                },
                "required": ["curve1", "curve2"],
            },
        },
        {
            "name": "catia_gsd_offset_surface",
            "description": "Create a surface offset from an existing surface.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "surface": {"type": "string", "description": "Surface element name"},
                    "offset": {"type": "number", "description": "Offset distance (mm)"},
                    "reverse": {
                        "type": "boolean",
                        "description": "Offset in the opposite direction",
                        "default": False,
                    },
                    "name": {"type": "string", "description": "Optional name for the surface"},
                },
                "required": ["surface", "offset"],
            },
        },
        {
            "name": "catia_gsd_join",
            "description": (
                "Join (assemble) two or more curves or surfaces into one element. "
                "The list argument is 'elements'; 'surfaces' is accepted as a "
                "synonym because every other GSD tool names it after its content. "
                "Join needs a SHARED EDGE between consecutive elements and says "
                "nothing when there is none - the update just fails. That is what "
                "a split causes: cutting away the edge two surfaces shared leaves "
                "the piece with nothing to join on (measured 2026-11-03). Join "
                "first, split afterwards. "
                "WHAT A SHARED EDGE IS NOT: it does not have to be the same curve "
                "OBJECT. Two lofts whose facing sections are separate circles "
                "built from the same parameters join fine (measured on B30 "
                "2026-11-03), and so do two lofts rebuilt from scratch with the "
                "shared section also rebuilt - so a deleted-and-rebuilt piece "
                "does not by itself break a join, whatever the delete did to its "
                "internals. What DOES break the picture is a tree holding two "
                "elements with one name: 'elements' is resolved by name, so a "
                "join can silently take the stale twin of a piece you thought you "
                "had rebuilt. Check with catia_gsd_list_elements when a join "
                "fails for no geometric reason. "
                "WHERE TO PUT THE SEAM ON A THIN WALL: in a CURVED region, not "
                "on a flat or plateau section. The mesh uses its largest triangles "
                "where curvature is near zero, and a 0.3 mm wall is narrow "
                "enough for one of them to bridge the two skins; the resulting "
                "triangle's normal sits between them and catia_check_surface "
                "then reports a 100 deg+ 'fold' that the surface does not have "
                "(reported 2026-11-04: a five-petal base whose seam fell on the "
                "near-flat bottom of its R3 foot read 124.05 deg there and "
                "nothing above 47.59 deg anywhere else; moving the seam off "
                "that radius took the extremes to 27.42 deg). Those edges are "
                "flagged cross_wall, and check_surface raises seam_hint when it "
                "sees them."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "elements": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 2,
                        "description": "Element names to join",
                    },
                    "surfaces": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 2,
                        "description": "Synonym for 'elements'",
                    },
                    "merging_distance": {
                        "type": "number",
                        "description": "Exact merging distance tolerance in mm (passed verbatim to SetDeviation; never auto-widened).",
                    },
                    "check_connexity": {
                        "type": "boolean",
                        "description": "Whether CATIA enforces connexity during join (SetConnex). Defaults to CATIA's built-in True.",
                        "default": True,
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
            },
        },
        {
            "name": "catia_gsd_split",
            "description": (
                "Split an element by a cutting element, keeping one side. "
                "DEFAULT SIDE, measured on B30 2026-11-03 (cylinder r10 "
                "z 0..40 cut by the xy plane at z=10): the default keeps the "
                "side the cutter's NORMAL points to - z 10..40 above the "
                "plane, so splitting a 133 mm bottle at z=100 keeps the "
                "100..133 stub, not the bottle. reverse=true keeps the other "
                "side. The reply names the side it kept. Also worth knowing: "
                "join FIRST and split afterwards when the neighbour shares the "
                "edge you are cutting away - a split piece no longer has that "
                "edge to join on (measured the same day: join then fails with "
                "the generic update error). "
                "THE CUTTER CAN BE A CURVE THAT LIES ON THE SURFACE, and that "
                "is how a hole gets capped: split the surface with a circle "
                "(or any closed curve) drawn over the hole, keep the outer "
                "piece, then catia_gsd_fill that curve and catia_gsd_join - "
                "the two share the edge because the split created it. Measured "
                "on B30 2026-11-09 on a 40x40 patch: split by a r=6 circle "
                "kept 1486.903 mm2 (= 1600 - pi*36), fill gave 113.097, join "
                "gave 1600.000, thickness 0.5 gave 800.0 mm3. THAT PATCH IS A "
                "PLANE, and what it demonstrates is narrower than it looks: "
                "the curve has to LIE ON the surface, not merely cross it. A "
                "planar circle over a CURVED surface touches it at some "
                "points and leaves it in between, so there is no contour to "
                "cut along - measured on B30 2026-11-09, a circle 3 mm above "
                "a patch and a circle over a five-lobe loft both failed with "
                "nothing but 方法 UpdateObject 失败. So this call measures the "
                "closest approach BEFORE building: a cutter that does not "
                "reach the element is refused as SPLIT_CUTTER_MISSES with "
                "that distance, and a refusal at update is reported as "
                "SPLIT_FAILED with the distance and both candidate causes. "
                "Where the centre of a part is not flat, do not split at all: "
                "catia_gsd_circ_pattern(cap_center=true, cap_curve=<the hole's "
                "own edge>) caps the hole in its OWN border shape and needs no "
                "coplanar disc. TRIMMING A NON-PLANAR SURFACE BY A CLOSED "
                "OUTLINE SKETCH: measured on B30 2026-12-23, passing the "
                "outline sketch as the cutter fails; extrude the outline into "
                "a surface (catia_gsd_extrude along the sketch normal, past "
                "both sides) and split by that SURFACE instead. WHICH SIDE IS "
                "KEPT DEPENDS ON THE CUTTER'S ORIENTATION - measured on B30 "
                "2026-12-23 (R105 base surface, convex lens outline extruded "
                "along +Y from y=-60 to +60): reverse=false kept the "
                "OUTSIDE region (thickened 0.9/0.9 -> 26,964.5 mm3, a panel "
                "with a hole around the outline) and reverse=true kept the "
                "INSIDE lens region (3,307.86 mm3 = 2 x 1,837.7 mm2). Read the "
                "result's area before thickening, and flip reverse if the "
                "region is the wrong one. NON-CONVEX OUTLINES ARE NOT CLEAN "
                "ON THIS ROUTE: the same run with an outline that had a notch "
                "at the bottom gave, with reverse=false, a 3-face narrow "
                "strip (thickened 2.2/2.2 -> 32,143.8 mm3) and with "
                "reverse=true a 40,959.4 mm3 sheet that still carried the "
                "base surface's own rectangular border faces - neither was "
                "one clean region. For a notched outline, split by a CONVEX "
                "outline and cut the notches in the solid stage "
                "(closed spline sketch -> catia_pad as cutter -> "
                "catia_boolean(remove)). TWO CUTS IN SERIES: the second "
                "call must name the FIRST RESULT - "
                "catia_gsd_split(element='Base', cutter='C1', name='Cut1') "
                "then catia_gsd_split(element='Cut1', cutter='C2', "
                "name='Cut2'). Running both cuts from 'Base' gives two "
                "surfaces that were each cut once, NOT one surface cut twice. "
                "RUNTIME FACTS (0.3.204): a successful split reports area_mm2, "
                "faces and boundary edge count in the message and data. When "
                "the cutter was built by catia_gsd_extrude in THIS session "
                "from a closed NON-CONVEX spline (through-point test recorded "
                "at creation), data.nonconvex_cutter=true and a WARNING names "
                "the profile and the convex-outline workaround. Convexity of "
                "a curve joined from several pieces or from disk is reported "
                "unknown, not guessed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element": {"type": "string", "description": "Element to split"},
                    "cutter": {
                        "type": "string",
                        "description": "Cutting element: 'xy', 'yz', 'zx', or element name",
                    },
                    "element2": {
                        "type": "string",
                        "description": "Alias for cutter",
                    },
                    "reverse": {
                        "type": "boolean",
                        "description": "Keep the other side",
                        "default": False,
                    },
                    "keep_point": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 3,
                        "maxItems": 3,
                        "description": (
                            "Optional 3D pick point [x, y, z] (mm) to select the kept "
                            "side automatically by comparing distance to both split orientations."
                        ),
                    },
                    "keep_side": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "When keep_point is given: true keeps the side closest to "
                            "keep_point (default); false keeps the opposite side."
                        ),
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                "required": ["element"],
            },
        },
        {
            "name": "catia_gsd_trim",
            "description": (
                "Mutually trim two elements, keeping one side of each. "
                "Use reverse flags to flip which sides are kept."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element1": {"type": "string", "description": "First element name"},
                    "element2": {"type": "string", "description": "Second element name"},
                    "reverse1": {
                        "type": "boolean",
                        "description": "Keep the other side of element1",
                        "default": False,
                    },
                    "reverse2": {
                        "type": "boolean",
                        "description": "Keep the other side of element2",
                        "default": False,
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                "required": ["element1", "element2"],
            },
        },
        {
            "name": "catia_gsd_symmetry",
            "description": "Mirror an element about a plane ('xy', 'yz', 'zx', or plane name).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element": {"type": "string", "description": "Element to mirror"},
                    "plane": {
                        "type": "string",
                        "description": "Mirror plane: 'xy', 'yz', 'zx', or element name",
                    },
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                "required": ["element", "plane"],
            },
        },
        {
            "name": "catia_gsd_rotate",
            "description": (
                "Copy an element and rotate the copy about an axis. The "
                "original stays where it is - that is a property, not a "
                "hidden default: SetCreationMode/GetCreationMode exist on "
                "this interface and were measured on B30 2026-11-05 (a fresh "
                "rotate reads mode 1; SetCreationMode(0) reads back as 2, "
                "modes 1 and 2 read back as 1; the source line stayed in the "
                "geometrical set in all of them). No mode consumes the "
                "original, so none is set - hard-coding a number whose enum "
                "the type library does not name would be inventing a "
                "constant. 'axis' is 'x', 'y' or 'z' (the "
                "origin axis, built as a line on first use) or the name of an "
                "existing line/axis element; 'angle' is in degrees, positive "
                "counter-clockwise looking down the axis toward its origin "
                "(right-hand rule along +x/+y/+z). "
                "THIS IS THE PRIMITIVE BEHIND A GSD PATTERN. A five-lobe "
                "base is one lobe plus four rotations of 72 degrees; "
                "rebuilding the lobe at five positions instead costs five "
                "extra constructions of the same geometry and is what this "
                "tool exists to stop (2026-11-04). For the whole pattern in "
                "one call use catia_gsd_circ_pattern, which calls this "
                "count-1 times and joins the copies - the single-feature "
                "member ShapeFactory.AddNewGSDCircPattern exists but refuses "
                "to update on this build (measured 2026-11-09). "
                "Rotating about an arbitrary axis needs a LINE, not a "
                "direction: pass the name of a line you built."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element": {"type": "string", "description": "Element to copy and rotate"},
                    "axis": {
                        "type": "string",
                        "description": "Rotation axis: 'x', 'y', 'z', or a line/axis element name",
                    },
                    "angle": {"type": "number", "description": "Angle in degrees"},
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                "required": ["element", "axis", "angle"],
            },
        },
        {
            "name": "catia_gsd_circ_pattern",
            "description": (
                "Repeat one surface/curve N times around an axis and join the "
                "copies into a single element - the GSD pattern the tutorial "
                "route needs, in one call instead of count-1 rotations plus a "
                "join. 'total_angle' (default 360) is the span; the step is "
                "total_angle / count, so count=5 total_angle=360 gives 72 "
                "degrees, which is what a five-lobe base needs. "
                "WHAT THIS IS NOT: a single pattern node. The member DOES "
                "exist - on the Part Design factory, "
                "ShapeFactory.AddNewGSDCircPattern, which takes 14 "
                "arguments - and an earlier version of this text said GSD "
                "patterns were not declared anywhere. That was wrong, and "
                "the 2026-11-09 report was right to call it out. What had "
                "actually been measured is only that HybridShapeFactory "
                "declares none: 160 members in all, 131 of them AddNew*, "
                "and not one name contains 'Pattern' (the two numbers count "
                "different things and both are quoted here so a recheck "
                "does not stall on them). "
                "What has been measured NOW (B30 2026-11-09, seven call "
                "shapes): the ShapeFactory member returns an object, and "
                "that object then refuses part.UpdateObject in every "
                "combination tried - iType 0/1/2, completeCrown on and off, "
                "a GSD surface and a Part Design pad as the source, the body "
                "set as the in-work object. A declared member that cannot be "
                "updated is not a capability, so the rotation path below is "
                "not a preference: it is what this build can do. "
                "CAPPING THE CENTRE: cap_center=true closes the hole a full "
                "ring leaves in the middle, which is the tutorial's Step 6. "
                "It does NOT use a circle: a five-sided hole's nearest point "
                "to the axis is 5*cos36 = 4.045, so a circle at that radius "
                "lies wholly inside the hole and splits nothing (measured), "
                "and a circle that does cut it leaves a wavy border no join "
                "will take. It rotates the hole's own edge (cap_curve) count-1 "
                "times and joins those copies - geometry that meets exactly. "
                "So the cap has the HOLE'S OWN SHAPE: a five-sided hole gets a "
                "five-sided cap, and a round cap is not something this build "
                "can produce here (the 2026-11-09 report asked for the "
                "tutorial's circular cover and settled for this - correctly). "
                "Consequences to plan around: the tree gets count-1 rotate "
                "features plus one join instead of one node, editing 'count' "
                "afterwards means calling again, and a join can refuse when "
                "the copies do not share an edge (the reply measures the "
                "distance rather than guessing why). Each copy is a real "
                "element with its own name, so the rotation angles are "
                "readable in the tree, and the copies are NOT removed on "
                "failure: a join that fails leaves the rotations in place "
                "and says so, because deleting them would also delete "
                "whatever the caller built on them."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element": {
                        "type": "string",
                        "description": "Surface or curve to repeat",
                    },
                    "count": {
                        "type": "integer",
                        "description": "Total number of instances, including the "
                                       "original (count=5 makes 4 rotated copies)",
                        "minimum": 2,
                    },
                    "axis": {
                        "type": "string",
                        "description": "'x', 'y', 'z' (origin axis, built as a line on "
                                       "first use) or the name of a line element",
                        "default": "z",
                    },
                    "total_angle": {
                        "type": "number",
                        "description": "Angular span to fill, in degrees (default 360)",
                        "default": 360,
                    },
                    "join": {
                        "type": "boolean",
                        "description": (
                            "Join the copies into one element (default true). Set "
                            "false to get the rotations alone - the way out when the "
                            "join is refused because the copies do not share edges "
                            "pairwise (measured 2026-11-08: three coplanar patches "
                            "all touching the SAME axis line cannot be joined - one "
                            "edge, three faces)"
                        ),
                        "default": True,
                    },
                    "cap_center": {
                        "type": "boolean",
                        "description": (
                            "Close the hole the ring leaves in the middle, in "
                            "the same call (default false). Needs cap_curve and "
                            "a full turn. The cap is built from the hole's OWN "
                            "edge: that curve is rotated count-1 times about "
                            "the same axis, the copies are joined into the "
                            "hole's border, filled, and joined onto the result. "
                            "Measured on B30 2026-11-09 on a five-lobe base "
                            "(2080.436 mm2, hole at r=5): border 29.3893 mm, "
                            "cap 59.441 mm2, closed 2139.877 mm2 - exact. If "
                            "the cap fails, the elements this call built for it "
                            "are deleted again and the array is left alone."
                        ),
                        "default": False,
                    },
                    "cap_curve": {
                        "type": "string",
                        "description": (
                            "The curve that runs along the hole's border on "
                            "'element' - a tree name, required when "
                            "cap_center=true. It has to be the edge of ONE "
                            "period: rotating it count-1 times must close the "
                            "ring (on a five-lobe base, the inner edge of one "
                            "72-degree sector). There is no automatic way to "
                            "pick it - measured: AddNewBoundary(edge, surface, "
                            "1) returns the WHOLE border ring of a filled patch "
                            "(91.1450 mm for a four-sided sector) and so does "
                            "an extract of one of its edges, so the name has "
                            "to come from the caller. "
                            "ON A LOFT THIS CURVE HAS TO BE ONE OF THE "
                            "GUIDES, and the sections' corresponding points "
                            "have to lie on it. A loft's inner border is an "
                            "interpolated curve, not an element; a curve that "
                            "merely touches it (0.0000 mm apart, measured) is "
                            "not the same edge, so the cap is refused even "
                            "though the geometry looks right. Pass it as a "
                            "third entry in catia_gsd_multi_section_surface's "
                            "guides and make the sections start on it - then "
                            "the border IS that curve and the cap shares an "
                            "edge by construction. This is how the 2026-11-09 "
                            "tutorial build succeeded after two failures that "
                            "looked like parameter errors."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": "Name for the joined result",
                    },
                },
                "required": ["element", "count"],
            },
        },
        {
            "name": "catia_gsd_translate",
            "description": (
                "Copy an element and move the copy along a direction. "
                "'direction' is [x, y, z], 'x'/'y'/'z', or the name of a "
                "line element whose direction is used; 'distance' is in mm, "
                "positive along that direction. The original stays - same "
                "measurement as catia_gsd_rotate (B30 2026-11-05): "
                "GetCreationMode reads 1, mode 0 reads back as 2, and the "
                "source line is still in the tree in every mode. "
                "Measured on B30 2026-11-04: a cylinder spanning z 0..20 "
                "translated 30 along +z spans 30..50, so the sign is the "
                "direction's, not a guess. The direction is created as a "
                "Direction element in the geometrical set (the translate "
                "keeps a dependency on it) - that is a real tree element, "
                "not a hidden one."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "element": {"type": "string", "description": "Element to copy and move"},
                    "direction": {
                        "description": "Direction vector, 'x'/'y'/'z', or a line element name",
                        "oneOf": [
                            {
                                "type": "array",
                                "items": {"type": "number"},
                                "minItems": 3,
                                "maxItems": 3,
                            },
                            {"type": "string"},
                        ],
                    },
                    "distance": {"type": "number", "description": "Distance in mm"},
                    "name": {"type": "string", "description": "Optional name for the result"},
                },
                "required": ["element", "direction", "distance"],
            },
        },
        {
            "name": "catia_gsd_thick_surface",
            "description": (
                "Turn a surface into a SOLID by adding thickness (Part Design "
                "ThickSurface). The solid is created in the active body. "
                "IT RETRIES ONCE BY ITSELF, with identical arguments, before it "
                "reports a failure - and the reply says so when the second "
                "attempt is the one that worked. This operator is "
                "session-sensitive the way the loft is: reported 2026-11-04, a "
                "0.3 mm thickening failed on the last step of a 13-step plan, "
                "then succeeded called alone, then succeeded again with the whole "
                "tree visible - same document, same session, same numbers. So a "
                "single failure is not evidence about the geometry; two are. "
                "EACH SIDE'S OFFSET MUST STAY BELOW THE LOCAL RADIUS OF "
                "CURVATURE - not the total. Four measurements on B30 "
                "2026-11-09 agree with that reading and disagree with the "
                "old \"total below twice the radius\" one: 0.5/0 refused (one "
                "side of 0.5 over a 0.355 mm radius), 0.25/0.25 BUILT a "
                "0.500 mm wall (each side 0.25 under 0.355, total above it), "
                "2.54/0 refused on a 2.30 mm section, 1.27/1.27 refused "
                "there too. So when a wall you asked for is refused, the "
                "answer is often not \"thicken less\" but \"split the same "
                "total across both sides\": 0.25/0.25 and 0.5/0 produce the "
                "same 0.500 mm wall on the good side of the limit, and only "
                "the first one is inside it. The failure message carries the "
                "measured radius, so compare it with each side before giving "
                "up a wall thickness the design needs (reported 2026-11-09: "
                "the old text read as \"this wall can never be 0.5 mm\" and "
                "the caller abandoned it). "
                "If a section is thinner than either offset, model the part as "
                "a padded polygon - or better, use catia_solid_loft, which "
                "builds the same shape as a solid in one feature with no "
                "thickness to add and therefore no limit to hit (measured: a "
                "2.30 mm lens section that refuses every offset here lofts to "
                "a 720.5 mm3 solid there). "
                "A SMOOTH LOFT THAT BUILT IS NOT A LOFT THAT CAN BE "
                "THICKENED. A multi-section surface interpolates through its "
                "sections, so where the sections change size quickly the "
                "surface's curvature tightens between them - the very thing "
                "that makes the loft build is the thing that limits the "
                "offset. Reported 2026-11-03 from a five-petal bottle base: "
                "the six-section span [02..07] built a surface and then "
                "refused 0.3 mm, while every 2-3 section span of the same ten "
                "sections thickened; the failure reads \"surface thinner than "
                "offset\" and names nothing about the loft. So for thin walls, "
                "split the loft into 2-3 section pieces and catia_gsd_join "
                "them rather than trusting a 6-10 section span because it "
                "built. The same rule applies to any patch: check "
                "catia_check_surface after building and before offsetting. "
                "SECTIONS WHOSE ANGULAR FEATURES ARE OUT OF PHASE are the "
                "other candidate - reported from the same bottle model - but "
                "measured on B30 2026-11-03 an isolated three-ring lobed loft "
                "with a 30 degree lobe shift still thickened 0.3 mm, so check "
                "the joined seams with catia_check_surface region={} before "
                "re-cutting the sections."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "surface": {"type": "string", "description": "Surface element name"},
                    "thickness1": {
                        "type": "number",
                        "description": "Thickness on the primary side (mm)",
                    },
                    "thickness2": {
                        "type": "number",
                        "description": "Thickness on the other side (mm)",
                        "default": 0,
                    },
                },
                "required": ["surface", "thickness1"],
            },
        },
        {
            "name": "catia_gsd_close_surface",
            "description": (
                "Turn a closed (watertight) surface into a SOLID (Part Design "
                "CloseSurface). The solid is created in the active body."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "surface": {"type": "string", "description": "Surface element name"},
                },
                "required": ["surface"],
            },
        },
        {
            "name": "catia_helix",
            "description": (
                "Create a HELIX (a 3D spiral curve) in the active geometrical "
                "set: the path a thread is swept along. Measured on B30 "
                "2026-12-16: R3, pitch 0.75, height 4.5 (6 turns) gave length "
                "113.1868 mm = sqrt((2*pi*R)^2+pitch^2)*turns. Give 'height' "
                "plus EITHER 'pitch' (mm per turn) OR 'turns' (pitch becomes "
                "height/turns), never both. "
                "The axis passes through 'center' along 'axis'. 'start_angle' "
                "(degrees) places the start point around it: axis z -> "
                "center + radius*(cos a, sin a, 0); axis x -> (0, cos a, sin a); "
                "axis y -> (sin a, 0, cos a). 'clockwise' is CATIA's own "
                "iClockwiseRevolution and 'invert_axis' its iInvertAxis - the "
                "pair sets the hand. "
                "This is a CURVE, not a solid. To CUT along it use "
                "catia_sweep_cut(profile=..., guide=<this helix>): Part Design "
                "Rib/Slot do NOT accept a GSD curve as center curve on this "
                "build (measured 2026-12-16: AddNewSlot/AddNewRib with a GSD "
                "line or helix answer 'type mismatch', and the *FromRef variants "
                "answer 'method failed'), so the cut goes sweep -> CloseSurface "
                "-> boolean remove."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "radius": {"type": "number", "description": "Radius of the base circle (distance from the axis to the start point), mm."},
                    "height": {"type": "number", "description": "Total height along the axis, mm."},
                    "pitch": {"type": "number", "description": "Advance per full turn, mm. Give pitch or turns, not both."},
                    "turns": {"type": "number", "description": "Number of turns; pitch = height/turns. Give pitch or turns, not both."},
                    "axis": {"type": "string", "enum": ["x", "y", "z"], "default": "z", "description": "Axis direction."},
                    "center": {"type": "array", "items": {"type": "number"}, "description": "Point the axis passes through, [x, y, z] mm. Default [0, 0, 0]."},
                    "start_angle": {"type": "number", "default": 0, "description": "Start angle around the axis, DEGREES (see the mapping in the description)."},
                    "clockwise": {"type": "boolean", "default": False, "description": "CATIA's iClockwiseRevolution - flip it (or invert_axis) for the other hand."},
                    "invert_axis": {"type": "boolean", "default": False, "description": "CATIA's iInvertAxis - reverses the direction the helix advances along."},
                    "taper_angle": {"type": "number", "default": 0, "description": "Taper in degrees; 0 is a cylindrical helix."},
                    "taper_outward": {"type": "boolean", "default": False, "description": "CATIA's iTaperOutward."},
                    "name": {"type": "string", "description": "Name for the helix in the tree (e.g. the one catia_sweep_cut will name as guide)."},
                },
                "required": ["radius", "height"],
            },
        },
        {
            "name": "catia_sweep_cut",
            "description": (
                "CUT material by sweeping a closed PROFILE along a GUIDE curve "
                "(a helix from catia_helix, a spline, any curve) and subtracting "
                "the solid it encloses - the 'thread along a helix' route the "
                "2026-12-16 report found missing. Measured on B30 2026-12-16: "
                "20x20x8 block, R3 helix (pitch 0.75, height 6), a triangle "
                "profile -> 3200.0 -> 3150.49 mm3, via GSD sweep + CloseSurface "
                "+ boolean remove. "
                "PROFILE: give 'profile' - the name of an existing SINGLE closed "
                "curve (a circle sketch, a closed-spline sketch, a GSD join) - "
                "OR 'profile_points': [[x, y, z], ...] world mm for a closed "
                "polygon (built as 3D lines joined into one curve). A sketch made "
                "of SEVERAL separate lines is NOT one curve and refuses at "
                "UpdateObject (measured 2026-12-16: a 3-line triangle sketch "
                "failed, the same triangle built from 3D lines and joined "
                "swept) - use profile_points for a polygon. "
                "The cutter is a separate body that the boolean CONSUMES (as "
                "CATIA does). The reply reports the volume before -> after, "
                "names the surface and the feature, and warns when nothing was "
                "removed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": {"type": "string", "description": "Name of an existing single closed curve (sketch with one closed element, or a GSD join/spline)."},
                    "profile_points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}, "description": "Alternative to 'profile': [[x, y, z], ...] world mm corners of a closed polygon; the tool builds 3D lines and joins them into one curve."},
                    "guide": {"type": "string", "description": "Name of the guide curve (the helix from catia_helix, or any curve)."},
                    "target_body": {"type": "string", "description": "Body to cut (default: the active body / main body)."},
                    "name": {"type": "string", "description": "Name for the swept cutter surface (default SweepCut)."},
                },
                "required": ["guide"],
            },
        },
    ]
