"""Tool schemas for SketcherTools."""
from __future__ import annotations
from typing import Any

def get_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "catia_create_sketch",
            "description": (
                "Create a new 2D sketch and open it for editing. The reply names "
                "the axes, because they are NOT the intuitive ones: xy is "
                "H = X / V = Y / normal = Z, yz is H = Y / V = Z / normal = X, and "
                "zx is H = Z / V = X / normal = Y. So a shaft revolved about the "
                "sketch's V axis spins about world Y, Z and X respectively; put a "
                "revolved part on the plane whose V axis is the world axis the "
                "spec names. Note also that CATIA's 'top' plane is zx (normal Y) "
                "while SolidWorks' Top is XZ - the same words point at different "
                "planes. The support "
                "is a main datum plane ('xy', 'yz', 'zx'), optionally offset "
                "along its normal, or a planar face of the solid that already "
                "exists. Close the sketch with catia_close_sketch before "
                "creating 3D features."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plane": {
                        "description": (
                            "Sketch support. Either a main plane name "
                            "('xy' front, 'yz' right, 'zx' top) together with "
                            "the flat 'offset', or one of "
                            "{'type': 'offset', 'base': 'xy', 'distance': 40} "
                            "and {'type': 'face', 'index': 3}. Use the "
                            "offset form for any face parallel to a main "
                            "plane - a spec that says 'on the z=530 face' is "
                            "plane='xy' with offset=530, and its sketch "
                            "coordinates are then the global ones. Use the "
                            "face form only for a face that is not parallel "
                            "to a main plane, or when the sketch must stay "
                            "attached to the solid and follow it; 'index' is "
                            "a 1-based Face.N from catia_list_faces, and the "
                            "coordinates you draw are in that face's own "
                            "frame, which cannot be read back - a wrong "
                            "guess cuts nothing rather than failing. Or "
                            "{'type': 'frame', 'origin': [x,y,z], 'u': [..], "
                            "'v': [..]} for a plane that is not parallel to any "
                            "main plane: the sketch's H axis becomes your u and "
                            "V becomes your v, so the (u, v) numbers from the "
                            "spec are used unchanged (measured, not "
                            "approximated: a frame sketch lands exactly on "
                            "origin + u*du + v*dv). Reach for this instead of "
                            "rotating a main plane - the rotation cannot be "
                            "read back, and 'nearly parallel' is not parallel "
                            "over a long part. A datum plane BY NAME is also "
                            "accepted - any name, not just the three main "
                            "planes: catia_gsd_plane_offset, "
                            "_plane_normal_to_curve, _plane_angle, _plane_"
                            "3points and _plane_2lines all produce one. The "
                            "name is looked up in the tree, and a name that "
                            "is not a plane is refused with the datum planes "
                            "this part does have. Why this matters: an angle "
                            "datum plane is the one support a hand-written "
                            "frame cannot replace cheaply - a frame has to be "
                            "recomputed from cos/sin every time the angle "
                            "changes, and the frame itself is not a tree "
                            "element anyone can see or reuse."
                        ),
                        "anyOf": [
                            {
                                "type": "string",
                                # Deliberately NOT an enum: an enum here made
                                # the sentence above false for two releases.
                                # The schema rejected 'Plane3_36' before the
                                # server ever saw it - "must be equal to one
                                # of the allowed values" - while the
                                # implementation has resolved datum-plane
                                # names since 0.3.83. A caller following the
                                # description was told the description was a
                                # lie (reported 2026-11-09, twice).
                            },
                            {
                                "type": "object",
                                "properties": {
                                    "type": {
                                        "type": "string",
                                        "enum": ["offset", "face", "frame"],
                                    },
                                    "origin": {
                                        "type": "array",
                                        "items": {"type": "number"},
                                        "minItems": 3,
                                        "maxItems": 3,
                                        "description": (
                                            "For type='frame': the plane origin "
                                            "[x, y, z], in GLOBAL coordinates "
                                            "(millimetres, the assembly/document "
                                            "system - not the sketch's own)."),
                                    },
                                    "u": {
                                        "type": "array",
                                        "items": {"type": "number"},
                                        "minItems": 3,
                                        "maxItems": 3,
                                        "description": (
                                            "For type='frame': the sketch's H "
                                            "direction, as a global vector. "
                                            "Does not have to be unit length "
                                            "(it is normalized)."),
                                    },
                                    "v": {
                                        "type": "array",
                                        "items": {"type": "number"},
                                        "minItems": 3,
                                        "maxItems": 3,
                                        "description": (
                                            "For type='frame': the sketch's V "
                                            "direction, as a global vector. The "
                                            "plane NORMAL is u x v, right-hand "
                                            "rule, and the sketch's H/V axes are "
                                            "u and v exactly as given - so a "
                                            "profile drawn at u 0..10, v 0..4 "
                                            "pads 2 mm along u x v. To put the "
                                            "material on the other side, reverse "
                                            "v (or u) rather than flipping the "
                                            "profile: a reversed v flips the "
                                            "normal, while a mirrored profile "
                                            "changes which side of the sketch "
                                            "the geometry occupies. Reported "
                                            "2026-11-01: a side lip landed at "
                                            "+Z where -Z was meant, and nothing "
                                            "in the schema said which way the "
                                            "normal pointed."),
                                    },
                                    "base": {
                                        "type": "string",
                                        "enum": ["xy", "yz", "zx"],
                                        "description": "For type='offset': the plane to offset from. Default 'xy'.",
                                    },
                                    "distance": {
                                        "type": "number",
                                        "description": "For type='offset': mm along the base plane normal. Negative goes the other way.",
                                    },
                                    "index": {
                                        "type": "integer",
                                        "description": "For type='face': 1-based Face.N from catia_list_faces.",
                                    },
                                },
                                "required": ["type"],
                            },
                        ],
                        "default": "xy",
                    },
                    "offset": {
                        "type": "number",
                        "description": (
                            "Offset from that plane along its normal, in mm. "
                            "Negative goes the opposite way. This is how a feature "
                            "at z=362.5 on an xy sketch is placed: plane='xy', "
                            "offset=362.5. Omit for the plane itself. Ignored "
                            "when 'plane' is an object."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": (
                            "Name this sketch instead of letting CATIA number "
                            "it. Why it exists: a new sketch whose default name "
                            "collides is renamed 草图.1#2, which is invisible "
                            "while writing a catia_run_plan - the steps' args "
                            "are static strings, so `sections: ['草图.1','草图.2']` "
                            "written before the run cannot know that the second "
                            "sketch will be called 草图.1#2 (2026-11-15 report, "
                            "R3). Naming it here makes the plan reproducible. A "
                            "name this part already uses is REFUSED with the "
                            "list of names in use (SKETCH_NAME_TAKEN), not "
                            "silently suffixed: a name the caller chose is the "
                            "only thing that parameter is for."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_close_sketch",
            "description": (
                "Close the active sketch and return to Part Design. "
                "Must be called after finishing sketch geometry before applying 3D features."
                "The echo names EVERY loose endpoint and the gap width at each "
                "one, not just the closest pair: point lists rounded to 0.001 mm "
                "break at several joints at once, and CATIA's own error ('open "
                "polyline or an arc chain with a gap') never says where. A gap "
                "of 0.0007 mm is enough to kill the pad - make the shared "
                "coordinate literally identical."
                "SCOPE OF THE ECHO: the Profile line counts what THIS session drew in THIS document. After reopening a file it cannot report the sketch's contents (the coordinates are not readable back), so an empty echo is not an empty sketch - and catia_gsd_spline(element=...) refuses the same sketches for the same reason."
                "TEXT SKETCHES ARE NOT BROKEN CONTOURS. A sketch filled by catia_text_strokes is branched by design: its strokes have free ends and the gaps between them are the gaps between letters. That case is recognised from the drawing record and answered with a NOTE instead of the 'not closed' warning - and a stroke that crosses itself is a NOTE too, because for engraving two grooves simply meet. Set purpose='engrave' to say so yourself; purpose='profile' forces the profile wording even on lettering, and a mixed sketch (glyphs plus a closed loop) stays a profile unless you say otherwise."
                "Set structured=true (the default since 0.6.2) to get the same information as data instead of as a sentence - data.breaks[] holds every loose pair with its gap in mm, and it cannot be truncated (see that argument's description). Pass structured=false for the legacy plain-text reply."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "purpose": {
                        "type": "string",
                        "enum": ["profile", "engrave"],
                        "description": (
                            "What the sketch is FOR, which decides how the "
                            "breaks are reported. 'profile' (and omitting it) "
                            "means a pad/pocket contour: loose endpoints are "
                            "warned about. 'engrave' means lettering or any "
                            "other branched stroke set: the same numbers are "
                            "reported as a NOTE that expects them. Omit it and "
                            "a sketch that is NOTHING but catia_text_strokes "
                            "is treated as 'engrave' on its own, because the "
                            "drawing record says so - a mixed sketch stays a "
                            "profile. Reported back as data.purpose."
                        ),
                    },
                    "structured": {
                        "type": "boolean",
                        "description": (
                            "Return a machine-readable envelope instead of "
                            "the sentence. data.breaks[] lists every loose "
                            "endpoint pair with its gap in mm, in full - the "
                            "sentence is what a client cuts off (1242 chars "
                            "on a six-arc outline, 2026-11-06), so the list "
                            "was unreadable exactly when it mattered. "
                            "data.breaks.closed is true (nothing loose), "
                            "false (see the list), or null (no coordinates "
                            "were recorded in this session - a sketch "
                            "reopened from disk - which says nothing about "
                            "the sketch). Default false keeps the text reply, "
                            "so existing callers are unaffected."
                        ),
                    },
                    "sketch_name": {
                        "type": "string",
                        "description": (
                            "Close THIS sketch by name instead of whatever is "
                            "currently in edition. Omit it and the tool closes "
                            "the active sketch, exactly as before. "
                            "2026-12-13 report, P1-1: the tool was asymmetric "
                            "with catia_create_sketch(name=...) - a batch or "
                            "run_plan could create a named sketch and then had "
                            "no way to close a specific one, so once any other "
                            "call switched the active sketch, the object being "
                            "closed was not controllable. A name that matches "
                            "no sketch in the active part is refused before "
                            "anything is closed."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_sketch_line",
            "description": (
                "Draw a line in the active sketch from (x1, y1) to (x2, y2). "
                "Coordinates in mm. Set construction=true to make it a "
                "construction line - needed for a revolution axis, or any "
                "reference geometry that must not become part of the profile."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "x1": {"type": "number", "description": "Start X coordinate (mm)"},
                    "y1": {"type": "number", "description": "Start Y coordinate (mm)"},
                    "x2": {"type": "number", "description": "End X coordinate (mm)"},
                    "y2": {"type": "number", "description": "End Y coordinate (mm)"},
                    "construction": {
                        "type": "boolean",
                        "description": (
                            "Draw as construction geometry (excluded from the "
                            "profile). Default false."
                        ),
                        "default": False,
                    },
                },
                "required": ["x1", "y1", "x2", "y2"],
            },
        },
        {
            "name": "catia_sketch_rectangle",
            "description": (
                "Draw a rectangle in the active sketch defined by two opposite corners. "
                "Creates 4 lines forming a closed profile. Coordinates in mm. "
                "ONE call draws the COMPLETE rectangle - calling it twice draws a "
                "second rectangle in the same sketch, and overlapping or nested "
                "rectangles self-intersect (a rectangular frame is four "
                "catia_sketch_line calls, not two rectangle calls). "
                "catia_close_sketch warns when the closed loops it recorded overlap."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "x1": {"type": "number", "description": "First corner X (mm)"},
                    "y1": {"type": "number", "description": "First corner Y (mm)"},
                    "x2": {"type": "number", "description": "Opposite corner X (mm)"},
                    "y2": {"type": "number", "description": "Opposite corner Y (mm)"},
                },
                "required": ["x1", "y1", "x2", "y2"],
            },
        },
        {
            "name": "catia_sketch_centered_rectangle",
            "description": (
                "Draw a rectangle centered at (cx, cy) with given width and height. "
                "Coordinates and dimensions in mm."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cx": {"type": "number", "description": "Center X (mm)", "default": 0},
                    "cy": {"type": "number", "description": "Center Y (mm)", "default": 0},
                    "width": {"type": "number", "description": "Width in mm"},
                    "height": {"type": "number", "description": "Height in mm"},
                },
                "required": ["width", "height"],
            },
        },
        {
            "name": "catia_sketch_circle",
            "description": (
                "Draw a circle in the active sketch. Coordinates and radius in "
                "mm. The radius becomes a DIMENSIONAL CONSTRAINT by default "
                "(driven=true), which is what puts it in catia_get_parameters "
                "as '<part>\\<body>\\<sketch>\\<constraint>\\半径' - without one "
                "a user parameter has nothing to drive, which is the hole the "
                "2026-11-14 report measured (set_parameter answered 'changed: "
                "23.8 -> 30' and the volume did not move)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cx": {"type": "number", "description": "Center X (mm)", "default": 0},
                    "cy": {"type": "number", "description": "Center Y (mm)", "default": 0},
                    "radius": {"type": "number", "description": "Radius in mm"},
                    "driven": {
                        "type": "boolean", "default": True,
                        "description": (
                            "Add a radius constraint so the circle can be "
                            "driven by a parameter (default true). Pass false "
                            "for throwaway geometry that would only clutter "
                            "catia_get_parameters."
                        ),
                    },
                },
                "required": ["radius"],
            },
        },
        {
            "name": "catia_sketch_ellipse",
            "description": (
                "Draw a full ellipse in the active sketch: centre, semi-major, "
                "semi-minor, and the angle of the major axis. The 2026-11-11 "
                "report built a slanted handle hole from a 28-point polyline "
                "because 'no ellipse primitive exists' - it does: Factory2D has "
                "CreateClosedEllipse(cx, cy, majorX, majorY, majorR, minorR) and "
                "CreateEllipse with start/end parameters as well (37 members, "
                "read on B30). This wraps the closed one, so the hole is one "
                "curve instead of 28 flat walls. "
                "MAJOR AND MINOR ARE SEMI-AXES, NOT FULL WIDTHS: major=9 gives "
                "an ellipse 18 mm across its long axis. major also sets the "
                "DIRECTION (angle rotates it), so major < minor is REFUSED "
                "rather than silently drawn the other way round - the "
                "2026-11-14 report lost a build step to exactly that "
                "(major=5.2, minor=5.8). "
                "BOTH SEMI-AXES BECOME DIMENSIONAL CONSTRAINTS by default "
                "(driven=true), which is what makes them appear in "
                "catia_get_parameters and lets a user parameter drive the "
                "ellipse; without them a character-for-character correct "
                "parameter still moves nothing (measured 2026-11-14: 7 driven "
                "sections were the difference between 'changed: 23.8 -> 30' "
                "and a volume that did not budge)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cx": {"type": "number", "description": "Centre X (mm)",
                           "default": 0},
                    "cy": {"type": "number", "description": "Centre Y (mm)",
                           "default": 0},
                    "major": {"type": "number",
                              "description": "HALF the long axis, in mm (the "
                                             "semi-major radius). major=9 draws "
                                             "an ellipse 18 mm long."},
                    "minor": {"type": "number",
                              "description": "HALF the short axis, in mm (the "
                                             "semi-minor radius). Must not "
                                             "exceed major."},
                    "angle": {"type": "number",
                              "description": ("Direction of the MAJOR axis, in "
                                              "degrees counter-clockwise from "
                                              "+X. Default 0."),
                              "default": 0},
                    "construction": {"type": "boolean", "default": False,
                                     "description": "Draw as construction "
                                                    "geometry."},
                    "driven": {
                        "type": "boolean", "default": True,
                        "description": (
                            "Add semi-major and semi-minor constraints so the "
                            "ellipse can be driven by parameters (default "
                            "true; ignored for construction geometry, which "
                            "carries no dimension)."
                        ),
                    },
                },
                "required": ["major", "minor"],
            },
        },
        {
            "name": "catia_sketch_arc",
            "description": (
                "Draw a circular arc. Give EITHER start_angle/end_angle (degrees, "
                "counter-clockwise from +X) OR p1/p2 - the two endpoints - plus "
                "direction. The endpoints form is the one reverse-engineered point "
                "lists use: they give 'centre (cx, cy) R r, (x1,y1) -> (x2,y2)' and "
                "no angles at all, and converting by hand is where a 240-degree "
                "major arc gets drawn as a 120-degree minor one (reported "
                "2026-10-25: 1 of 236 arcs in the source data was a 240-degree "
                "arc, and treating it as minor put the boss on the wrong side). "
                "The reply always states the SWEPT angle, because 'from 10 to 250' "
                "does not tell a reader whether it swept 240 or -120 degrees. "
                "BOTH FORMS HONOUR `direction` AND `major`, and without major "
                "the SHORT way round wins: start_angle 90 to end_angle 0 draws "
                "the 90-degree arc the clockwise way (not 270 degrees), and the "
                "reply says which way it went. Pass major=true when the long "
                "arc really is wanted. start_angle equal to end_angle is "
                "refused with DEGENERATE_ARC - that pair is one point, not an "
                "arc, and catia_sketch_circle is the tool for a full circle."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cx": {"type": "number", "description": "Center X (mm)"},
                    "cy": {"type": "number", "description": "Center Y (mm)"},
                    "radius": {"type": "number", "description": "Radius (mm)"},
                    "start_angle": {"type": "number", "description": "Start angle (degrees)"},
                    "end_angle": {"type": "number", "description": "End angle (degrees)"},
                    "p1": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                        "description": (
                            "Start point [x, y] (mm). Use with p2 instead of "
                            "start_angle/end_angle."
                        ),
                    },
                    "p2": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                        "description": "End point [x, y] (mm). Use with p1.",
                    },
                    "direction": {
                        "type": "string",
                        "enum": ["ccw", "cw"],
                        "default": "ccw",
                        "description": (
                            "Which way round the circle the arc runs, from p1 "
                            "to p2 OR from start_angle to end_angle - it "
                            "applies to BOTH forms (until 0.3.93 the angle "
                            "form silently ignored it, reported 2026-11-10). "
                            "Without major the short way round wins, so a "
                            "direction that would go the long way is "
                            "overridden and the reply says so."
                        ),
                    },
                    "major": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Allow an arc longer than a half circle. False by "
                            "default, and deliberately: with p1/p2 given, "
                            "'ccw' from a point at -71 deg to one at -75 deg "
                            "means 355.6 deg the long way round, which is "
                            "almost never what was meant - it is what produced "
                            "a 1608 mm arc where 20 mm was wanted, and the "
                            "shaft built on it failed three steps later with a "
                            "bare 'UpdateObject 失败' (reported 2026-11-01). "
                            "When this flips the arc, the reply says so and "
                            "names both sweeps. It applies to both forms: with "
                            "two angles it keeps the sweep you asked for instead "
                            "of flipping to the short way. Its one real effect "
                            "on a HALF CIRCLE is to change nothing: at exactly "
                            "180 degrees both ways round sweep 180, so the sweep "
                            "is the same either way and `direction` alone "
                            "decides WHICH of the two semicircles is drawn "
                            "(measured 2026-11-23: a slot cap with direction="
                            "'ccw' came out inside out, and 3 of 8 identical "
                            "caps did). The reply prints the arc's bulge apex - "
                            "the point halfway round - so which half it is can "
                            "be read back rather than assumed."
                        ),
                    },
                    "constrain_radius": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "When true, add native sketch constraints for "
                            "parametric radius editing (radius dimension, "
                            "fixed center, and H/V axis incidence for axis-"
                            "aligned endpoints)."
                        ),
                    },
                },
                "required": ["cx", "cy", "radius"],
            },
        },
        {
            "name": "catia_sketch_spline",
            "description": (
                "Draw a spline through a list of control points. "
                "Each point is [x, y] in mm. With closed=true the result is ONE "
                "curve, which is what makes a sketch usable as a loft section "
                "(a polygon of separate lines is several curves and is not). "
                "IT IS NOT A POLYLINE, and the difference is not small: the curve "
                "bulges outward between the points, worst across the short side. "
                "Measured on B30 2026-10-25: a closed spline through the corners "
                "of a 20 x 12 rectangle padded to 24.04 x 21.46 (+20 % / +79 %); a "
                "six-point aerofoil-like outline padded +29.3 % in volume against "
                "+0.48 % for the same six points joined with straight lines. So: "
                "if the profile is a SPECIFICATION (an area, a chord, a thickness), "
                "draw it with catia_sketch_line segments and accept that it will "
                "not loft - or draw the spline and treat the envelope as something "
                "to re-measure, not something to assume. And the bulge can be "
                "cancelled: scale the points toward their centroid by "
                "k = sqrt(target area / measured area) and rebuild once - a "
                "nine-section blade at k=0.76 landed within 2 % of its 11 382 mm3 "
                "target, where the unscaled spline was +70 %. "
                "WHAT THIS CANNOT DO, and what to use instead: one spline cannot "
                "be straight over one stretch and curved over the next - it "
                "interpolates everywhere, so a straight run through intermediate "
                "points comes out bowed. A profile like that is drawn element by "
                "element with catia_sketch_profile (lines where it is straight, "
                "arcs where it is not): measured on B30 2026-11-12, a 60x40 "
                "stadium of two lines and two half circles padded to 36566.37 mm3 "
                "= the analytic area, with no bowing anywhere. "
                "A CONTROL-POINT B-SPLINE IS ALSO ACCEPTED: pass "
                "'control_points' with 'degree' (plus optional 'knots' / "
                "'weights') and the exact curve is evaluated here and drawn as "
                "an interpolating spline through its samples. That is not a "
                "detail - the sketch spline object on B30 answers nothing about "
                "degree, knots or control points, and Factory2D.CreateSpline is "
                "the only sketch-spline constructor, so a control-point curve "
                "cannot be handed to CATIA at all (measured 2026-11-18). What "
                "it costs when the two are confused: measured 2026-11-17, "
                "P06's four cubic Beziers came out +0.9105 % in volume with "
                "the control points interpolated and -0.00105 % when sampled, "
                "P05's two quadratic plus two cubic lobes +4.20 % against "
                "-0.00027 %, and one control point sat 7.37 mm off its curve "
                "while the spec allowed 0.02 mm. So this tool refuses 'points' "
                "and 'control_points' together, and the reply carries both the "
                "sampling error and the measured error of the curve CATIA "
                "actually drew."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "points": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 2,
                            "maxItems": 2,
                        },
                        "description": (
                            "List of [x, y] points the curve is drawn THROUGH, in "
                            "mm - it interpolates these, so they lie on the "
                            "curve. For a B-spline's control points use "
                            "'control_points' instead: a control point is "
                            "usually NOT on its curve, and typing the two as "
                            "the same thing is the +4.20 % volume error of "
                            "2026-11-17. Mutually exclusive with "
                            "'control_points'."
                        ),
                        "minItems": 2,
                    },
                    "max_segment_mm": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": (
                            "Sample the natural cubic spline through 'points' at "
                            "this spacing before drawing, so CATIA stops choosing "
                            "the shape BETWEEN your points. Use it whenever the "
                            "points come from a spec table: an 11-point section "
                            "drawn as given measured 99.796 mm2 against 91.60 mm2 "
                            "for the same points under a natural cubic spline - "
                            "+10.9 % volume on that part, with every face / edge / "
                            "vertex count correct (2026-12-11 report, P1-3). "
                            "Densifying that section to 1.2 mm brought it to "
                            "-0.211 %. The reply says how many points went in and "
                            "how many came out; the ends are preserved, so a "
                            "closed outline still closes."
                        ),
                    },
                    "closed": {
                        "type": "boolean",
                        "description": (
                            "Close the spline into ONE continuous curve by repeating "
                            "its first point (default: false). This matters for lofts: "
                            "a multi-entity outline - several lines, or a spline plus "
                            "a closing line - is accepted by AddSectionToLoft and then "
                            "fails at update. It is NOT a periodic spline: the sketch "
                            "spline object ('Spline2D') has IsPeriodic read-only and "
                            "no SetClosing, so repeating the first point is the only "
                            "way to close one in a sketch (measured 2026-11-10). For a "
                            "genuinely closed curve use catia_gsd_spline(closed=true), "
                            "which calls HybridShapeSpline.SetClosing. Not accepted "
                            "together with 'control_points': a closed B-spline "
                            "repeats its first CONTROL point as the last one."
                        ),
                        "default": False,
                    },
                    "control_points": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 2,
                            "maxItems": 2,
                        },
                        "description": (
                            "Control points of a B-spline / Bezier, [x, y] in mm, "
                            "with 'degree' (and optionally 'knots', 'weights'). "
                            "CATIA's 2D spline takes only points to pass through "
                            "- measured on B30 2026-11-18, 'Spline2D' answers "
                            "nothing about degree, knots or control points and "
                            "Factory2D.CreateSpline is the only constructor - so "
                            "the exact curve is evaluated here and the sketch "
                            "spline is drawn through its samples. Example, the "
                            "report's SP15 quadratic: "
                            "control_points=[[37.214626,336.867322],"
                            "[49.398155,391.693203],[90,454.321087]], degree=2 "
                            "(its curve passes (56.502734, 393.643704) at "
                            "t=0.5, not through the middle control point). "
                            "Needs at least degree+1 points. The reply reports "
                            "BOTH errors: the sampling error (exact curve to "
                            "the sample polyline, arithmetic) and the drawn "
                            "error (exact curve to the curve CATIA drew, "
                            "measured in the session)."
                        ),
                    },
                    "degree": {
                        "type": "integer",
                        "minimum": 1,
                        "description": (
                            "Degree of the B-spline (default 3). A quadratic "
                            "Bezier is degree=2 with 3 control points, a cubic "
                            "degree=3 with 4. With the default clamped knots "
                            "these are exact Beziers: knots 0,0,0,1,1,1 for "
                            "3 points of degree 2."
                        ),
                    },
                    "knots": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": (
                            "Knot vector, count + degree + 1 values, "
                            "non-decreasing. Leave it out for clamped uniform "
                            "knots (a Bezier when there are degree+1 control "
                            "points). Interior repeats control continuity: a "
                            "double interior knot is a C0 break. A vector that "
                            "cannot span the control points is refused rather "
                            "than drawn as a different curve."
                        ),
                    },
                    "weights": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": (
                            "One positive weight per control point, for a "
                            "rational (NURBS) curve. Omit for a polynomial "
                            "B-spline."
                        ),
                    },
                    "samples": {
                        "type": "integer",
                        "minimum": 1,
                        "description": (
                            "Intervals per span used to sample the curve "
                            "(default: chosen to meet 'tolerance'). Every "
                            "sample is a point element left in the sketch and "
                            "GeometricElements has no Remove, so this is the "
                            "clutter/loyalty dial: 16 gives 17 points and "
                            "0.10 mm on the report's SP16 cubic, 64 gives 65 "
                            "points and 0.0067 mm."
                        ),
                    },
                    "tolerance": {
                        "type": "number",
                        "description": (
                            "Largest sampling error to aim for, in mm "
                            "(default 0.03). The sample count doubles from 8 "
                            "until the polyline is within it or it reaches 32 "
                            "per span - every sample is a point element left in "
                            "the sketch and the collection has no Remove, so the "
                            "budget is capped by default (2026-11-18 report, R1: "
                            "0.01 wrote 65-129 points for one curve). The reply "
                            "says which of the two happened, what deviation was "
                            "actually reached, and what a tighter target would "
                            "cost in points."
                        ),
                    },
                    "structured": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Return a structured result: the same sentence in "
                            "'message', plus 'data' with the numbers as numbers "
                            "- sampling_error_mm, sampling_tolerance_mm, "
                            "sampling_tolerance_met, sampling_limited_by "
                            "('cap' = the 32-per-span budget ended the fit, "
                            "'samples' = the count you passed ended it, null = "
                            "the tolerance was met), drawn_error_mm, "
                            "drawn_error_state ('measured' / 'unverified'), "
                            "drawn_error_checked_points, "
                            "sample_points_written, control_points, degree, "
                            "spans, knots. Read drawn_error_mm: null as 'no "
                            "bound is claimed', never as 0 - it means the "
                            "reading could not be verified, and "
                            "drawn_error_reason says why. Inside a plan the "
                            "same object arrives as the step's 'metrics'."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_sketch_point",
            "description": (
                "Create a point in the active sketch. Coordinates in mm. "
                "A point on its own carries no material: catia_pad and "
                "catia_pocket need a closed outline, and catia_hole takes the "
                "bore from a circle. Construction points are the usual "
                "locating/axis aid."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "x": {"type": "number", "description": "X coordinate (mm)"},
                    "y": {"type": "number", "description": "Y coordinate (mm)"},
                    "construction": {
                        "type": "boolean", "default": False,
                        "description": (
                            "Draw as construction geometry. Default false - a "
                            "point that a user pattern should use as a "
                            "locating position has to be real geometry."
                        ),
                    },
                },
                "required": ["x", "y"],
            },
        },
        {
            "name": "catia_sketch_constraint",
            "description": (
                "Add a dimensional constraint to the active sketch. "
                "Supported types: distance, radius, angle, coincidence, tangent, "
                "perpendicular, parallel, horizontal, vertical, fix."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "description": "Constraint type",
                        "enum": [
                            "distance", "radius", "angle",
                            "coincidence", "tangent", "perpendicular",
                            "parallel", "horizontal", "vertical", "fix",
                        ],
                    },
                    "value": {
                        "type": "number",
                        "description": "Constraint value (mm or degrees). Required for distance, radius, angle.",
                    },
                    "geometry_index_1": {
                        "type": "integer",
                        "description": "Index of first geometry element (1-based, from sketch geometry list)",
                    },
                    "geometry_index_2": {
                        "type": "integer",
                        "description": "Index of second geometry element (for relational constraints)",
                    },
                },
                "required": ["type"],
            },
        },
        {
            "name": "catia_set_constraint_value",
            "description": (
                "Change ONE value in a sketch - the tool the 2026-11-14 report "
                "(P0-2) asked for, after finding that 'the section dimension is "
                "wrong' could only be answered by deleting the sketch and "
                "drawing it again. A sketch dimension is a Constraint with a "
                "Dimension, and that Value is writable: measured on B30 "
                "2026-11-14, 6 -> 11 mm on a radius constraint moved the circle "
                "and took the pad from 1131.0 to 3801.3 mm3 (= pi*121*10). "
                "THE REPLY REPORTS WHAT MOVED, not just what was written, "
                "because a constraint can drive something other than the "
                "dimension you had in mind. Use catia_sketch_get_geometry for "
                "the names (it lists value_mm per constraint and marks the ones "
                "with no value). A constraint that already carries a FORMULA "
                "refuses the write - change the parameter instead."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sketch_name": {
                        "type": "string",
                        "description": "Sketch to modify. Omit for the open or "
                                       "last-created sketch.",
                    },
                    "constraint": {
                        "description": ("Constraint name from "
                                        "catia_sketch_get_geometry, or its "
                                        "1-based index."),
                    },
                    "value": {
                        "type": "number",
                        "description": "New value in mm (or degrees for an "
                                       "angle constraint).",
                    },
                },
                "required": ["constraint", "value"],
            },
        },
        {
            "name": "catia_sketch_get_geometry",
            "description": (
                "List a sketch's geometry elements - index, name, type, "
                "construction flag - whether or not the sketch is open. "
                "Omitting sketch_name falls back to the open sketch, then to "
                "the last sketch created in this session. Each curve reports "
                "its own DIMENSION: radius_mm for a circle, major_radius_mm and "
                "minor_radius_mm for an ellipse; the sketch's constraints are "
                "listed with their values. EACH ELEMENT ALSO CARRIES the "
                "coordinates it was DRAWN with, under 'drawn' (a line: x1,y1,"
                "x2,y2; a rectangle: its corners, shared by the four elements it "
                "created). They come from this session's record, not from CATIA - "
                "a Point2D exposes no readable X/Y on this build (measured on B30 "
                "2026-11-14 for the dimensions above) - so an element with no "
                "'drawn' belongs to a sketch this session did not draw (reopened "
                "from disk, or made by another client) and is known by index and "
                "neighbours only. 'drawn' is what was passed IN, not what CATIA "
                "solved to."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sketch_name": {"type": "string", "description": "Sketch to inspect (e.g. '草图.1'). Omit for the open or last-created sketch."},
                    "hide_construction": {"type": "boolean", "default": True,
                                          "description": "Collapse construction geometry (the two construction points every line creates) into a count"},
                },
            },
        },
        {
            "name": "catia_sketch_edit",
            "description": (
                "Reopen a CLOSED sketch for editing so geometry tools append to "
                "it, instead of deleting the sketch and drawing it again. "
                "OpenEdition on a closed sketch is verified on V5-6R2020 B30 "
                "(measured 2026-10-24): existing elements stay, new ones are "
                "appended, and closing the sketch updates the feature that "
                "consumes it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sketch_name": {"type": "string", "description": "Sketch to reopen (e.g. '草图.1'). Omit for the open or last-created sketch."},
                },
            },
        },
        {
            "name": "catia_sketch_delete_element",
            "description": (
                "Delete ONE geometry element from a sketch, by index from "
                "catia_sketch_get_geometry. This is the tool for 'the third line "
                "is wrong': the sketch stays, the rest of the profile stays, and "
                "a pad/pocket built on it survives the repair. Index 1 is the "
                "absolute axis and cannot be deleted. The reply states the "
                "element count before and after, and the sketch is left OPEN "
                "for editing, so a second delete does not need "
                "catia_sketch_edit first. Indices after the deleted one each "
                "move down by one: re-read catia_sketch_get_geometry between "
                "deletes, or you will delete a curve you meant to keep."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer", "description": "Element index from catia_sketch_get_geometry"},
                    "sketch_name": {"type": "string", "description": "Sketch to modify. Omit for the open or last-created sketch."},
                    "recompute": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "Rebuild the features built on this sketch after "
                            "the delete. Default true, which is what makes the "
                            "reply's volume change real. Pass FALSE while a "
                            "profile is mid-repair: a sketch whose consumed "
                            "arc has just been removed cannot rebuild, and the "
                            "failed update is what starts the cascade - the "
                            "2026-12-13 report (P1-3) lost a pad, its sketch "
                            "and a 9-segment outline from one such delete. "
                            "With false the SKETCH is still rebuilt "
                            "(UpdateObject), only the dependent features are "
                            "left stale; finish the profile, then call "
                            "catia_update_part once."
                        ),
                    },
                },
                "required": ["index"],
            },
        },
        {
            "name": "catia_sketch_copy",
            "description": (
                "Re-create a sketch's geometry on ANOTHER plane - the "
                "'Ctrl+C the profile, Ctrl+V on the next plane' step, which this "
                "server had no way to do: the alternative was redrawing the "
                "profile point by point, and two hand-typed copies are never "
                "coordinate-identical (a loft section is sensitive to that). "
                "The 2D coordinates are carried over unchanged and reinterpreted "
                "on the new plane, exactly as a paste onto a different face "
                "does; 'offset' moves them within that plane. "
                "WHERE THE COORDINATES COME FROM: this session's record of what "
                "the sketch tools drew - the sketch itself cannot hand them back "
                "(a Point2D exposes no readable X/Y on this build). So a sketch "
                "that was reopened from a file, or built outside these tools, "
                "cannot be copied and is refused rather than approximated. "
                "A CONSTRAINT THAT MOVED A POINT is also not reproduced: the "
                "copy holds the coordinates that were passed in, not the ones "
                "CATIA solved to. If the source is fully constrained and was "
                "edited afterwards, check the copy with catia_sketch_get_geometry "
                "before making it a loft section."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source": {
                        "type": "string",
                        "description": "Existing sketch to copy (must have been drawn by these tools in this session)",
                    },
                    "plane": {
                        "description": "Plane for the copy: 'xy'/'yz'/'zx', or a frame "
                                       "{type:'frame', origin:[x,y,z], u:[..], v:[..]}, or "
                                       "the name of a datum plane",
                    },
                    "offset": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                        "description": "[dx, dy] shift of the 2D coordinates within the new plane (default [0, 0])",
                    },
                    "name": {
                        "type": "string",
                        "description": "Name for the new sketch (default: a unique 草图.N)",
                    },
                    "target_body": {
                        "type": "string",
                        "description": (
                            "Body to put the copy in. Defaults to the active body. "
                            "This is the 'draw the label on its own solid' case: "
                            "the profile goes where you say instead of into "
                            "whichever body happens to be active, and that body "
                            "is left as the active one so the next "
                            "pad/pocket lands on the copy."
                        ),
                    },
                },
                "required": ["source", "plane"],
            },
        },
        {
            "name": "catia_sketch_strokes",
            "description": (
                "Draw MANY polylines in ONE call. A letter outline is 8-20 "
                "segments and a word is several letters, so the one-element "
                "call is the bottleneck: a 2026-11-10 report spent dozens of "
                "calls per glyph computing control points by hand. This takes "
                "the whole outline at once - the shape of the data any font or "
                "DXF outline arrives in - and draws it as STRAIGHT segments. It "
                "does NOT interpolate: catia_sketch_spline through the same "
                "points rounds the corners (that is what turned a hand-built "
                "'A' into an omega), so a glyph drawn here keeps its corners "
                "exactly as given. Each stroke is a list of [x, y] points in "
                "the sketch's own 2D coordinates; repeat the first point at the "
                "end to close one. Handy companions: catia_sketch_rectangle for "
                "a box, and catia_close_sketch reports the outline it built. "
                "A profile that is straight in places and CURVED in others is "
                "not this tool: every segment here is a chord, so a curve comes "
                "out faceted - use catia_sketch_profile, which draws each "
                "element with the primitive for its own kind."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "strokes": {
                        "type": "array",
                        "description": (
                            "One entry per polyline: [[x0,y0],[x1,y1],...]. Each "
                            "needs at least 2 points; repeat the first point at "
                            "the end to close the loop."
                        ),
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "array",
                                "items": {"type": "number"},
                                "minItems": 2,
                                "maxItems": 2,
                            },
                            "minItems": 2,
                        },
                    },
                    "construction": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Draw as construction geometry: guides that do not "
                            "become part of the profile (excluded from the "
                            "outline echo and from pad/pocket)."
                        ),
                    },
                },
                "required": ["strokes"],
            },
        },
        {
            "name": "catia_sketch_profile",
            "description": (
                "Draw a MIXED profile in one call: straight runs and arcs, each "
                "element drawn with the primitive for its own kind. This answers "
                "the 2026-11-11 report's P0 'a profile cannot be straight on one "
                "side and curved on the other': both halves of that claim are "
                "true (catia_sketch_spline rounds the straight parts, "
                "catia_sketch_strokes leaves the curves faceted) and neither is "
                "the only route. MEASURED on B30 2026-11-12, a 60x40 stadium as "
                "two lines plus two r=20 half circles: catia_close_sketch "
                "answered '2 arc(s), 2 line(s), outline 245.664 mm' and the "
                "10 mm pad came out at 36566.37 mm3 - exactly 60*40*10 + "
                "pi*20^2*10. The reply reports every junction: a profile with a "
                "0.05 mm gap is caught here, with both coordinates named, before "
                "the pad is attempted. Segments are drawn in the order given and "
                "each 'arc' starts at start_angle (or p1) and ends at end_angle "
                "(or p2), so give them in the order the outline runs. It sweeps "
                "along 'direction' and takes the SHORT way round (<= 180 deg) "
                "unless major=true - so a clockwise arc given as start=0, "
                "end=90 with direction cw is drawn 90 deg the other way, not 270. "
                "That case is REFUSED before anything is drawn "
                "(ARC_DIRECTION_REVERSED, naming each segment and the "
                "major=true that keeps it), because a profile drawn half a "
                "turn wrong still closes and still pads - the part is simply "
                "wrong. Pass allow_reversed_arcs=true for the short arc when it "
                "is what you meant. When the endpoints are what you know, pass "
                "p1/p2: they cannot be read backwards the way a start/end pair "
                "can."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "segments": {
                        "type": "array",
                        "minItems": 1,
                        "description": (
                            "The outline, element by element. Each entry is "
                            "{\"type\": \"line\", \"p1\": [x, y], \"p2\": [x, y]} "
                            "or {\"type\": \"arc\", \"center\": [x, y], \"radius\": "
                            "r, \"start_angle\": a, \"end_angle\": b, "
                            "\"direction\": \"cw\"|\"ccw\", \"major\": false} - an "
                            "arc may give p1/p2 instead of the two angles, and when "
                            "it does, 'radius' is OPTIONAL: centre + p1 + p2 fix it, "
                            "so the tool takes the value the two ends agree on and "
                            "says so in the reply (it refuses, naming both "
                            "distances, when the ends are not on one circle). HOW AN "
                            "ARC IS PLACED: it STARTS at start_angle (or p1) and "
                            "SWEEPS toward end_angle (or p2) along 'direction'; it "
                            "takes the SHORT way round (<= 180 deg) unless "
                            "major=true, so a direction that would sweep more than "
                            "half a circle is reversed and the reply says so. "
                            "Angles may be negative or beyond 360. PREFER p1/p2 "
                            "for a profile: the endpoints are what you actually "
                            "know, and the angles are derived from them - the "
                            "2026-11-12 report opened 15 of 21 junctions by "
                            "swapping start/end on the clockwise arcs."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {"type": "string",
                                         "enum": ["line", "arc"]},
                                "p1": {"type": "array",
                                       "items": {"type": "number"},
                                       "minItems": 2, "maxItems": 2},
                                "p2": {"type": "array",
                                       "items": {"type": "number"},
                                       "minItems": 2, "maxItems": 2},
                                "center": {"type": "array",
                                           "items": {"type": "number"},
                                           "minItems": 2, "maxItems": 2},
                                "radius": {"type": "number"},
                                "start_angle": {"type": "number"},
                                "end_angle": {"type": "number"},
                                "direction": {"type": "string",
                                              "enum": ["ccw", "cw"]},
                                "major": {"type": "boolean"},
                                "radius_tolerance_mm": {"type": "number"},
                                "repair_centre": {
                                    "type": "boolean",
                                    "description": (
                                        "Read this arc's centre in the OTHER "
                                        "sign convention when the one given "
                                        "does not fit - i.e. when R does not "
                                        "reach both ends from it, but DOES "
                                        "reach both from (u,-v), (-u,v) or "
                                        "(-u,-v). Measured on the "
                                        "2026-12-12 nail-clipper table: 8 of "
                                        "its arc rows are exactly that, and "
                                        "every one fits to 1e-6 mm with one "
                                        "sign flipped, which is a row "
                                        "written against the other sign "
                                        "from the points beside it. Only "
                                        "applies when the given centre is "
                                        "already off by more than this build "
                                        "calls rounding, so a well-formed row "
                                        "is never moved, and the reply names "
                                        "the centre it used. Without this "
                                        "flag such a row is REFUSED, and the "
                                        "refusal now names the fitting mirror "
                                        "centre."),
                                },
                            },
                            "required": ["type"],
                        },
                    },
                    "pending_curves": {
                        "type": "integer",
                        "default": 0,
                        "description": (
                            "How many curves you still intend to draw in this "
                            "sketch, when this call is not the whole outline "
                            "(splines usually come after the straight runs and "
                            "arcs). n curves can supply 2n ends, so when every "
                            "loose end fits inside that budget the reply says "
                            "what is still missing instead of calling the "
                            "profile open - the 2026-12-04 report got '8 of 168 "
                            "segment end(s) ... widest 14.0724 mm' on a profile "
                            "whose splines were drawn next, and the close and "
                            "the pad then succeeded. Whatever the count, the "
                            "reply also pairs against the lines, arcs and "
                            "splines the sketch already holds."
                        ),
                    },
                    "tolerance": {
                        "type": "number",
                        "default": 0.05,
                        "description": (
                            "A junction gap in mm above which the profile is "
                            "reported as NOT CLOSED, with both coordinates. It "
                            "does not change what is drawn - CATIA closes gaps of "
                            "a few hundredths at update more often than not. "
                            "ORDER DOES NOT MATTER: every segment end is matched "
                            "against every other end, so a profile quoted in its "
                            "source data's row order is not reported as broken "
                            "(2026-11-13 report, problem 6)."
                        ),
                    },
                    "strict_arc": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "When an arc is given as centre + radius + p1/p2 and "
                            "the ends are not exactly on that circle, the default "
                            "KEEPS THE RADIUS and moves the centre by the size of "
                            "the endpoint error, saying so in the reply (a "
                            "0.0027 mm endpoint error moved the centre 0.0028 mm "
                            "on the 2026-11-19 report's web arc, and its R72.367 "
                            "was kept). strict_arc=true refuses that edit instead: "
                            "the call fails with ARC_ENDPOINT_OFF_CIRCLE, names "
                            "the deviation to 1e-6 mm, and draws nothing. Use it "
                            "when the geometry has to be the geometry you wrote - "
                            "the report's 4 ear arcs each moved 0.0008 mm, which "
                            "surfaced later as 0.22 mm3 of volume difference."
                        ),
                    },
                    "offset": {
                        "type": "object",
                        "description": (
                            "Turn this OPEN profile into a closed WALL of the "
                            "given thickness - the 'thin-walled revolve' the "
                            "2026-12-11 report (Q2) had to compute outside this "
                            "server, 17 segments in and 35 out. Everything is "
                            "arithmetic and runs before the first element is "
                            "drawn. RULES, each measured rather than assumed: "
                            "an arc stays CONCENTRIC (R becomes R -/+ distance "
                            "about the SAME centre; a translated arc touches "
                            "the original at one point and drifts everywhere "
                            "else); a corner is MITRED where the wall turns "
                            "toward the offset side and ROUNDED with an arc of "
                            "radius = distance about the corner where it turns "
                            "away - erosion of a corner is sharp and dilation "
                            "is round, and using one where the other belongs "
                            "shifts the area by distance^2(1 - pi/4) per 90 deg "
                            "corner; an arc with R - distance <= 0 COLLAPSES and "
                            "its neighbours are intersected directly, which is "
                            "the report's R3 arc in a 3 mm wall. "
                            "The reply prints the band's segment count, its "
                            "exact area, its bounding box and the volume "
                            "Pappus predicts about each sketch axis, so a "
                            "revolve can be checked against 2*pi*rbar*A "
                            "instead of against the source file. "
                            "REFUSED, because a wrong wall builds without an "
                            "error: a distance larger than a slot it has to "
                            "pass (the offsets cross the profile - "
                            "OFFSET_OVERRUNS_PROFILE, with the point named), a "
                            "band that folds over itself "
                            "(OFFSET_SELF_INTERSECTION), an arc that would pass "
                            "through its own centre (OFFSET_ARC_COLLAPSES), and "
                            "a profile that is already closed "
                            "(OFFSET_CLOSED_PROFILE - two loops with no caps "
                            "and, where the inner one runs out of room, "
                            "self-trimming this build has not got)."
                        ),
                        "properties": {
                            "distance": {
                                "type": "number",
                                "description": (
                                    "Wall thickness in mm, greater than zero. "
                                    "The band covers BOTH sides, so this is "
                                    "the full thickness, not half of it."
                                ),
                            },
                            "side": {
                                "type": "string",
                                "enum": ["left", "right"],
                                "default": "left",
                                "description": (
                                    "Which side the outline starts on, "
                                    "relative to the direction the segments "
                                    "run. The band has both sides anyway; this "
                                    "decides whether it is traversed one way "
                                    "or the other, which shows up only as the "
                                    "SIGN of the reported area. 'left' is the "
                                    "left of travel at the first segment."
                                ),
                            },
                        },
                        "required": ["distance"],
                    },
                    "allow_reversed_arcs": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Off by default, and that is the change 0.3.179 made: "
                            "an arc whose given `direction` would sweep more than "
                            "180 deg is drawn the short way round, so the arc you "
                            "get is NOT the arc you asked for. The call now fails "
                            "with ARC_DIRECTION_REVERSED before drawing anything, "
                            "naming each segment and the \"major\": true that "
                            "would keep it - 13 of 15 draws are fixed by adding "
                            "one key. Set this true to draw the short arcs "
                            "deliberately; the reply then lists every reversed "
                            "arc with its sweep angle and bulge apex. The two "
                            "arcs are different geometry: on the 2026-12-06 "
                            "report, 7 reversed arcs made a 654.6 mm2 profile "
                            "measure 458 (a 34 % part error) with the reversal "
                            "printed at the end of a long reply."
                        ),
                    },
                },
                "required": ["segments"],
            },
        },
        {
            "name": "catia_text_strokes",
            "description": (
                "Draw TEXT into the open sketch, from a font that ships with "
                "this server. This closes the gap the 2026-11-11 report named: "
                "catia_sketch_strokes takes a whole outline, and what was "
                "missing was the outlines - every glyph had to be typed in as "
                "point sets by hand. "
                "The face is the HERSHEY SIMPLEX set, which is a SINGLE-LINE "
                "font: one stroke per stem. That matters more than it sounds. "
                "An outline face gives every stem two walls a fraction of a "
                "millimetre apart, and a groove 0.4 mm deep cannot resolve two "
                "walls that close - it comes out as one ragged slot. It is also "
                "the ancestor of the SHX lettering CATIA's own drafting uses, so "
                "the result reads as engineering lettering. "
                "'height' is the CAP HEIGHT (an H), which is what a drawing "
                "means by '10 mm text', and the baseline lands on 'origin'. "
                "Everything is straight segments, one stroke per line of the "
                "glyph, never a spline - a spline through the same points rounds "
                "the corners, which is how an earlier hand-built 'A' became an "
                "omega. "
                "ASCII 32-126 FROM THAT FACE. A character with no glyph is "
                "SKIPPED and NAMED in the reply, never replaced by a box, "
                "because a box would engrave as something you did not ask "
                "for. "
                "ANY OTHER SCRIPT COMES FROM A REAL FONT'S OUTLINES, read by "
                "this server with no extra dependency. A string with one "
                "character outside ASCII is drawn from a system font in one "
                "piece (Windows: Microsoft YaHei, SimHei, DengXian; macOS: "
                "PingFang; Linux: Noto CJK, WenQuanYi) or from 'font_path'. "
                "Those are CLOSED CONTOURS, not single lines, and the reply "
                "says so: a stem now has two walls, so a 0.4 mm groove down "
                "the middle of one cuts both - engrave the CONTOUR, or pad / "
                "pocket the letters as a profile (which Hershey's single lines "
                "cannot do at all, having no area). 'outline' forces that face "
                "for ASCII too. 'height' stays the cap height, so an ideograph "
                "comes out about 1.25x taller; the reply prints the box it "
                "really occupies. "
                "THE BASELINE RUNS ALONG THE SKETCH'S OWN +H AXIS, and that is "
                "the whole of the layout rule. On 'xy' H is +X, so text reads "
                "left to right. On 'yz' (H = +Y) and 'zx' (H = +Z) it climbs the "
                "vertical direction instead and comes out standing up: measured "
                "2026-11-12, 'CATIA' at height 6 written on 'zx' covered Z "
                "12.5..43.8 and ran straight out of a label area of Z 5..25. "
                "There is no 'rotate' here to rescue that - a rotated baseline "
                "would tip the GLYPHS too. A sketch on a FRAME plane whose u is "
                "the horizontal direction puts the baseline where you want it: "
                "catia_create_sketch(plane={'type': 'frame', 'origin': [x, y, z], "
                "'u': [1, 0, 0], 'v': [0, 0, 1]}) makes H = X and V = Z. "
                "Next steps for engraved text: catia_close_sketch, then "
                "catia_gsd_project onto the face, then catia_surface_engrave."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": (
                            "The text. A newline starts a second line, whose "
                            "baseline sits 'line_spacing' below the first."
                        ),
                    },
                    "height": {
                        "type": "number",
                        "default": 10.0,
                        "description": (
                            "Cap height in millimetres - the height of an H. "
                            "Not the width, and not the point size of any font "
                            "you might be thinking of. The same meaning is "
                            "used for outlines, so an ideograph comes out "
                            "about 1.25x taller than this; the reply prints "
                            "the box the text actually occupies."
                        ),
                    },
                    "font_path": {
                        "type": "string",
                        "description": (
                            "A TrueType .ttf/.ttc to take OUTLINES from - "
                            "needed for any script Hershey simplex does not "
                            "cover (CJK, accented letters) and optional to "
                            "force outlines for ASCII. Omitted, a system CJK "
                            "face is found (Microsoft YaHei, SimHei, DengXian, "
                            "PingFang, Noto CJK, WenQuanYi); a CFF .otf is "
                            "refused, because its outlines are PostScript."
                        ),
                    },
                    "outline": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Use the outline font even for ASCII. Worth it "
                            "when the letters are to be PAD or POCKET as "
                            "regions: Hershey's single lines enclose no area, "
                            "so they cannot be padded at all."
                        ),
                    },
                    "include_points": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Also return the polylines themselves, in mm, so a "
                            "caller can put them ON a surface ("
                            "catia_curve_on_surface) instead of guessing where "
                            "the glyph is. The 2026-11-11 report had to import "
                            "catia_mcp.fonts directly to get these; up to 600 "
                            "points are printed, then a count of the rest. For "
                            "a script, pass structured=true instead: the same "
                            "numbers come back as JSON fields."
                        ),
                    },
                    "structured": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Return a JSON object instead of the sentence: "
                            "{'strokes': [[[h, v], ...]], 'bbox': "
                            "{'h_min','h_max','v_min','v_max','width','height'}, "
                            "'center': [h, v], 'baseline': [h, v], "
                            "'width_mm', 'cap_height', 'glyphs', 'lines', "
                            "'missing'}. Added because the 2026-11-12 report had "
                            "to parse 'bbox 20.100 x 4.500' out of the prose to "
                            "place the text (P2-6). The sentence still has it."
                        ),
                    },
                    "spacing": {
                        "type": "number",
                        "description": (
                            "Clear gap between one glyph's box and the next, in "
                            "mm. Default 20 % of 'height'; the bearings alone are "
                            "1-2 font units, which reads as letters touching."
                        ),
                    },
                    "origin": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                        "default": [0, 0],
                        "description": (
                            "Where the first baseline starts, as [x, y] in the "
                            "sketch's own 2D millimetres. The glyphs sit to the "
                            "RIGHT of it and rise ABOVE it."
                        ),
                    },
                    "center_at": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                        "description": (
                            "Shift the whole text so its BOUNDING BOX is centred "
                            "on this [h, v] point, in the sketch's own mm. Applied "
                            "after 'origin', which it therefore overrides. Measured "
                            "need (2026-11-12): fitting 32.6 mm of text into a "
                            "32 mm pocket took one call to measure and a second "
                            "sketch to re-draw; the box is now returned on every "
                            "call, so one pass decides."
                        ),
                    },
                    "line_spacing": {
                        "type": "number",
                        "description": (
                            "Baseline-to-baseline distance for a second line, in "
                            "mm. Default 1.6 x height."
                        ),
                    },
                    "construction": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Draw as construction geometry: visible guides that "
                            "are excluded from the outline and from pad/pocket. "
                            "Off for text you mean to cut."
                        ),
                    },
                },
                "required": ["text"],
            },
        },
        {
            "name": "catia_sketch_gear",
            "description": (
                "Draw a closed, strictly CCW involute spur gear profile in the "
                "active 2D sketch using pure-math geometry (zero COM reads). "
                "Supports module_mm, teeth, pressure_angle_deg, profile_shift, "
                "backlash_mm, rotation_deg, flank_samples, and optional inner "
                "bore_diameter_mm. Returns exact pitch/base/tip/root diameters "
                "and cross-section area_mm2."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "module_mm": {"type": "number", "exclusiveMinimum": 0, "description": "Gear module m in mm."},
                    "teeth": {"type": "integer", "minimum": 5, "maximum": 300, "description": "Number of teeth z."},
                    "pressure_angle_deg": {"type": "number", "default": 20.0, "minimum": 5, "maximum": 40, "description": "Standard pressure angle in degrees."},
                    "profile_shift": {"type": "number", "default": 0.0, "minimum": -1.0, "maximum": 1.5, "description": "Profile shift coefficient x."},
                    "backlash_mm": {"type": "number", "default": 0.0, "minimum": 0, "description": "Circular tooth-thickness backlash allowance in mm."},
                    "cx": {"type": "number", "default": 0.0, "description": "Gear center H coordinate in mm."},
                    "cy": {"type": "number", "default": 0.0, "description": "Gear center V coordinate in mm."},
                    "rotation_deg": {"type": "number", "default": 0.0, "description": "Tooth-0 angular offset in degrees (CCW from +H)."},
                    "flank_samples": {"type": "integer", "default": 5, "minimum": 2, "maximum": 32, "description": "Involute sample points per tooth flank."},
                    "addendum_factor": {"type": "number", "default": 1.0, "exclusiveMinimum": 0, "description": "Addendum coefficient ha* (default 1.0)."},
                    "dedendum_factor": {"type": "number", "default": 1.25, "exclusiveMinimum": 0, "description": "Dedendum coefficient hf* (default 1.25)."},
                    "bore_diameter_mm": {"type": "number", "exclusiveMinimum": 0, "description": "Optional concentric inner bore diameter in mm."},
                },
                "required": ["module_mm", "teeth"],
            },
        },
    ]
