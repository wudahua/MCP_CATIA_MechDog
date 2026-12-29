"""Body, visibility, boolean, and topology PartDesign tool schemas."""
from __future__ import annotations
from typing import Any


def get_dressup_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "catia_delete_feature",
            "description": (
                "Delete a feature by name (e.g. 'Pocket.2') in any body "
                "of the active part, then update the part. Features "
                "depending on it end up in error and are reported. "
                "It also deletes a GSD element or a geometrical set - "
                "'bridging.1', 'loft.1', 'GSD_Set' - which live in "
                "HybridBodies rather than in a solid body's feature list "
                "(reported 2026-10-29, §4: five failed loft pieces stayed in "
                "the tree and polluted the STL envelope). "
                "Undoing the feature you have just created is still one call, "
                "but it now has to be asked for: with neither feature_name nor "
                "index, pass last=true. A bare no-argument call is refused and "
                "names what it would have deleted, because on a long tree the "
                "last created feature is usually the fillet you just added, not "
                "the test sketch you meant (reported 2026-10-25). "
                "CASCADE: points that ARE tree features are not deleted with the "
                "feature that uses them - a six-point spline built with "
                "create_points=true left six Point features behind when it was "
                "deleted (measured 2026-11-03, and a real session grew from 666 "
                "to 801 elements that way), and the reply names them. "
                "cascade=true removes them too. THIS ONLY APPLIES WHEN THE "
                "POINTS ARE IN THE TREE: catia_gsd_spline builds with "
                "create_points=false by default, and then the points are "
                "referenced but not listed, so deleting the curve leaves "
                "NOTHING behind and cascade has nothing to do (measured on B30 "
                "2026-11-16: 6 coordinates -> 1 element -> 0 after the delete; "
                "the same six with create_points=true -> 7 elements -> 6 left). "
                "Only "
                "points created in THIS session are recorded, so the reply says "
                "how many it can account for. BATCH: pass 'names' with a list "
                "to delete several elements in one call - cleaning up after a "
                "rebuild cost 15 calls of 2.0-2.4 s each in that same session. "
                "DUPLICATE NAMES: CATIA lets two elements carry one name, and "
                "assigning Name does not prevent it, so a tree can hold two "
                "'P_04_06'. Deleting one BY NAME then removes an arbitrary one "
                "of them and leaves the other answering to the same name, which "
                "is a state where 'I deleted it and rebuilt it' is true and the "
                "old element is still there - measured on B30 2026-11-03, and "
                "the reason a report spent two hours on a join that kept "
                "failing. Such a delete is now REFUSED with the count, and "
                "names=['P_04_06'] deletes every element carrying that name and "
                "reports how many it took. New elements no longer create "
                "duplicates: a taken name comes back as 'P_04_06.2' with a note. "
                "FRAME SCAFFOLDING: deleting a sketch that was built on a frame "
                "leaves its datum plane and 3 construction points in the tree - "
                "they are NOT its children (measured on B30 2026-11-18). "
                "cleanup_frame_datum defaults to \"auto\" and removes them "
                "unless ANOTHER SKETCH STANDS ON THAT DATUM - a frame datum "
                "can be a shared support, and deleting it under a live sketch "
                "breaks that sketch (measured on B30 2026-11-18: the "
                "survivor then reads 需要修改绝对轴定义以解决这些问题 and the "
                "update fails). Which sketches stand on it is READ from their "
                "own absolute axis systems, not guessed from how many sketches "
                "exist and not inferred from sharing its plane; when it cannot "
                "be read, nothing is deleted. Pass true to force it, false to "
                "keep them. "
                "A SKETCH A FEATURE CONSUMES is refused before anything is "
                "attempted (SKETCH_CONSUMED_BY): the Part Design features "
                "answer .Sketch, so the profile of '凸台.1' is known, and "
                "deleting that sketch is either refused by CATIA or leaves "
                "the pad in error - measured both ways on B30 2026-11-18. "
                "Delete the feature instead, or pass both names to 'names'. "
                "document='<name>' deletes in ANOTHER open part without the "
                "caller having to activate it first - and it DOES activate it, "
                "because every step here resolves names through the active "
                "part; a delete that silently resolved them in the wrong tree "
                "would remove something nobody named. The switch is "
                "verified, and the reply says the active document moved."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "document": {
                        "type": "string",
                        "description": (
                            "Name or full path of an open Part to delete in. "
                            "This ACTIVATES that document (a delete resolves "
                            "names in the active part); if CATIA will not put "
                            "it in front - a part held by an open assembly - "
                            "the call is refused rather than run against the "
                            "wrong document."
                        ),
                    },
                    "feature_name": {
                        "type": "string",
                        "description": "Feature to delete (see catia_list_features)",
                    },
                    "names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Delete several features/GSD elements by name in one "
                            "call. Cannot be combined with feature_name, index or "
                            "last; failures are reported per name. An entry with "
                            "'*' or '?' is a PATTERN, matched against the "
                            "elements that exist now ('*' any run, '?' one "
                            "character) and expanded before anything is deleted - "
                            "the reply prints what it matched. Feature names do "
                            "not survive a rebuild (the same four fillets came "
                            "back as 倒圆角.13/.14/.18/.19, then .37/.38/.42, "
                            "then .61/.62/.66/.67 - 2026-11-23 report), so "
                            "['倒圆角.*'] is the form that keeps working where a "
                            "list typed from a previous call does not. A pattern "
                            "that matches nothing is REFUSED: deleting nothing "
                            "successfully reads as a cleanup that happened."
                        ),
                    },
                    "cascade": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Also delete the construction points this feature "
                            "created (recorded from this session only)."
                        ),
                    },
                    "dry_run": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Answer what this delete WOULD take with it, and "
                            "delete nothing: the sketch a feature's profile "
                            "consumes (CATIA cascades it), whether a sketch is "
                            "consumed at all (that delete is refused), and "
                            "which features come later in the tree as "
                            "CANDIDATES for breaking - a superset, because "
                            "this server has no dependency graph. Needs "
                            "'feature_name' or 'names'."
                        ),
                    },
                    "close_first": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "When the name is the SKETCH THIS SESSION IS "
                            "EDITING, close it and then delete it, in one "
                            "call. Without this the delete is refused with "
                            "SKETCH_IS_OPEN, because CATIA answers a delete "
                            "on an open sketch with a MODAL dialog that no "
                            "automation can dismiss (the call hangs until a "
                            "human clicks OK - measured on B30 2026-11-12, "
                            "and it froze a run_plan rollback). The reply says "
                            "the editing session ended, so a caller that had "
                            "more to draw knows the sketch is closed. The "
                            "2026-12-11 report asked for exactly this: its "
                            "cleanup wanted 'close it and delete it', not two "
                            "round trips."
                        ),
                    },
                    "cleanup_frame_datum": {
                        "type": ["boolean", "string"],
                        "enum": [True, False, "auto"],
                        "default": "auto",
                        "description": (
                            "When the deleted element is a SKETCH, also remove "
                            "the datum plane and the 3 points a frame support "
                            "left in the tree. A frame sketch's scaffolding is "
                            "NOT its child: deleting the sketch leaves "
                            "'<sketch>_FRAME' and '<sketch>_FRAME.O/.U/.V' "
                            "behind (measured on B30 2026-11-18: the plane and "
                            "the 3 points stayed, and deleting them afterwards "
                            "works, plane first). The names are given by "
                            "catia_create_sketch since 0.3.146; a sketch made "
                            "before that carries 'Datum_frame.N' and three "
                            "unnamed points that cannot be tied to it, and the "
                            "reply says so instead of deleting a neighbour's "
                            "support. "
                            "\"auto\" (the default) cleans up unless another "
                            "sketch stands on the same DATUM - the same "
                            "absolute axis system, origin and directions both. "
                            "Two earlier criteria were measured wrong and are "
                            "recorded: \"are there other sketches\" was not "
                            "about the datum at all, so a part full of frame "
                            "sketches (the 2026-11-18 report's P02/P05/P06 "
                            "hold 5-8 each) never cleaned anything up; and "
                            "\"same plane\" (0.3.148) refused on sketches that "
                            "merely share an infinite plane - two frames on "
                            "z = 0 with datum points 50 mm apart are two "
                            "datums, and the reporter measured that the "
                            "cleanup is safe there. Sketch.GetAbsoluteAxisData "
                            "says where each surviving sketch sits, origin "
                            "included; if that cannot be read, nothing is "
                            "deleted. true forces the cleanup (and reports an "
                            "update failure if one follows), false leaves "
                            "everything alone."
                        ),
                    },
                    "index": {
                        "type": "integer",
                        "description": (
                            "1-based position in the active body's feature list, for when "
                            "the name is not known. Ignored when feature_name is given."
                        ),
                    },
                    "last": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Delete the last feature of the active body. "
                            "Required when neither feature_name nor index is "
                            "given."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_list_features",
            "description": (
                "List all features in the active Part Body with their names and "
                "types, plus the sketches in that body ('sketches', not counted "
                "in 'count') and any geometrical sets the tools left behind. "
                "This is how to check whether a sketch still exists after a "
                "failed pad/pocket/hole: those rollbacks take the sketch with "
                "them. ALWAYS an object, even when the body holds no feature: "
                "'count' is 0 and 'features' is empty then, and the sketches "
                "are still listed (a body holding only sketches used to answer "
                "with a bare string, which broke every caller reading "
                "['sketches'] in exactly the situation this tool exists for). "
                "document='<name>' reads another OPEN part's tree without "
                "changing the active document (its MainBody, since a named "
                "document has no 'work body' of its own): useful straight after "
                "opening an assembly, when the next feature call would "
                "otherwise land on the product."),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "document": {
                        "type": "string",
                        "description": (
                            "Name or full path of an open Part to list "
                            "instead of the active one. Reading it does NOT "
                            "activate it. Omit to list the active part."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_new_body",
            "description": (
                "Create a new empty solid body and make it active: every later "
                "pad/pocket/hole/shaft goes into it. A Part can hold several "
                "bodies, which is how a spec that declares 'Merge = false' "
                "(several solids in one part, possibly interpenetrating) is "
                "reproduced without collapsing them into one volume. Switch "
                "back with catia_list_bodies + catia_boolean(assemble)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Optional body name (e.g. 'ArmEnd_1')",
                    },
                },
            },
        },
        {
            "name": "catia_solid_loft",
            "description": (
                "SOLID multi-section loft (Part Design 'Multi-sections solid'): "
                "one feature, one Update, a closed solid from 2+ section curves. "
                "Sections may be sketches, GSD curves or a solid's topology. "
                "THIS IS THE ROUTE FOR THIN SECTIONS, and the reason is measured: "
                "the surface route (catia_gsd_multi_section_surface + "
                "catia_gsd_thick_surface) cannot offset a section that is thinner "
                "than the thickness asked for - a 2.30 mm lens section refused "
                "1.27/1.27 AND 2.54/0 - while this tool builds it in one call. "
                "Verified on B30 2026-10-25 with r8 at z=0 and r16 at z=40: "
                "feature '多截面实体.1', volume 18765.8 mm3, area 4080.97 mm2, "
                "centre of gravity z=24.286 - a solid, not a surface. "
                "Section rule is the same as the surface loft: ONE curve per "
                "section. A polygon of separate sketch lines is several curves "
                "and fails; a closed catia_sketch_spline or catia_gsd_spline is "
                "one. Reported by a user who found AddNewLoft after this server "
                "said no solid loft existed (2026-10-25) - that statement was a "
                "gap in the probing, not a CATIA limit. "
                "THE REPLY NAMES THE SECTIONS CATIA ACTUALLY KEPT, read back with "
                "GetSectionFromLoft after the update: 'CATIA's own section list "
                "holds 3: 草图.1, 草图.2, 草图.3'. So a section that was dropped "
                "is a warning with its name, not something to infer from a "
                "volume that happens to look right - the 2026-11-12 report had 45 "
                "sections in and could only compare its own integral (69976 mm3) "
                "against the reported 70047.2. If the read-back refuses on some "
                "build, the reply says the count is the number SENT, not one "
                "measured."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "sections": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 2,
                        "description": (
                            "Section names in lofting order: sketch names, GSD "
                            "curve names, or 'Edge.N' / 'Face.N'."
                        ),
                    },
                    "start_tangent": {
                        "type": "string",
                        "description": (
                            "Optional support surface the first section is "
                            "tangent to (see catia_gsd_multi_section_surface)."
                        ),
                    },
                    "end_tangent": {
                        "type": "string",
                        "description": "Optional tangency support at the last section.",
                    },
                    "closing_points": {
                        "type": "array",
                        "items": {
                            "anyOf": [{"type": "string"},
                                      {"type": "null"}],
                        },
                        "description": (
                            "ONE PER SECTION, in order: the tree name of the "
                            "point each section's parameter 0 is taken from, or "
                            "null to leave that section automatic. Where the "
                            "sections move sideways, CATIA's automatic choice "
                            "can put parameter 0 on a different side of one "
                            "section than of the next, and the surface then "
                            "twists on that side while the other side stays "
                            "smooth - which is what makes a 24-section head "
                            "look faceted on one half only (2026-11-15 report "
                            "C2). The point must lie ON its section; build it "
                            "with catia_gsd_point. MEASURED on B30 2026-11-15 "
                            "on two eccentric ellipses: a closing point at "
                            "their +Y extreme changed the solid from "
                            "4523.6938 to 4523.8263 mm3, so the argument is "
                            "honoured rather than ignored. What is NOT "
                            "available: SetSectionCoupling exists on the "
                            "object but every call for it answers "
                            "'<unknown>.SetSectionCoupling' on this build "
                            "(direct and dynamic dispatch, all four values), "
                            "and SectionCoupling only reads back."
                        ),
                    },
                    "name": {"type": "string", "description": "Optional feature name"},
                },
                "required": ["sections"],
            },
        },
        {
            "name": "catia_delete_body",
            "description": (
                "Delete a solid body from the active part. Only needed for "
                "cleanup: bodies created for an experiment stay in the tree "
                "otherwise, because catia_delete_feature looks inside bodies and "
                "never sees one, so a part ended up carrying nine empty bodies "
                "(reported 2026-10-25). The MainBody cannot be deleted, and a "
                "body that still holds features is refused unless 'force' is "
                "true - deleting it silently removes those features too."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Body name to delete"},
                    "force": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Delete even when the body still holds features. "
                            "Those features are lost."
                        ),
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "catia_move_body",
            "description": (
                "Move a whole solid body by (dx, dy, dz) millimetres, and prove "
                "the shape did not change: the volume and the surface area are "
                "compared before and after, and the centre of gravity must move "
                "by exactly the vector asked for. Any difference is refused with "
                "MOVE_NOT_RIGID and the two sets of numbers.\n"
                "\n"
                "HOW, because it decides what you get back: CATIA V5 exposes no "
                "transform for a SOLID. Measured on B30 2026-11-23 - Part, Body "
                "and Shape declare no move/translate/position member at all; "
                "ShapeFactory's AddNewTranslate2 and AddNewAxisToAxis2 do build a "
                "feature, but it rebuilds nowhere (body, pad and selection as "
                "in-work object all fail with 'Update', and it exposes no "
                "Distance/Vector to set); and GSD's AddNewTranslate on a body "
                "reference returns the body's BOUNDARY, not the body (its Area "
                "equals the solid's and its Volume raises). So this tool "
                "translates that boundary and closes it back into a solid.\n"
                "\n"
                "WHAT THAT COSTS: the result is a DEAD SOLID - one "
                "CloseSurface feature, no sketch/pad/fillet history - in a NEW "
                "body, and the source body stays in the tree with every feature "
                "it had (by default it is hidden, so the picture and the mesh "
                "envelope show the moved part only). Features that referenced "
                "the source body's faces do NOT move with it. A translated "
                "surface is left in a geometrical set named '<body>_MOVE' "
                "because the closed solid depends on it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dx": {
                        "type": "number",
                        "description": "Millimetres along +X. At least one of "
                                       "dx, dy, dz must be non-zero.",
                    },
                    "dy": {"type": "number",
                           "description": "Millimetres along +Y."},
                    "dz": {"type": "number",
                           "description": "Millimetres along +Z."},
                    "name": {
                        "type": "string",
                        "description": (
                            "Body to move. Default: the active body (the one "
                            "catia_new_body last switched to), else the MainBody."
                        ),
                    },
                    "new_body_name": {
                        "type": "string",
                        "description": (
                            "Name for the body that receives the moved solid. "
                            "Default '<name>_MOVED'."
                        ),
                    },
                    "hide_source": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "Hide the source body after the move, so the part "
                            "looks and measures as one solid. False keeps both "
                            "visible, overlapping."
                        ),
                    },
                    "document": {
                        "type": "string",
                        "description": (
                            "Part document to act on, by name or full path. "
                            "Default: the active document."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_reorder_feature",
            "description": (
                "Move a feature to a different position in its body's history.\n"
                "\n"
                "THIS BUILD CANNOT DO IT, and the call refuses in 0 ms with "
                "UNSUPPORTED_CAPABILITY and modified: false, BEFORE CATIA is "
                "asked, instead of failing halfway. Measured on B30 "
                "2026-11-23: the Shapes collection declares 25 members "
                "(Item, Count, _NewEnum, GetBoundary, Parent - no Insert, "
                "Move or Remove), a Shape 41, a Body 29, a Part 54, and none "
                "of them has an ordering member; Selection DOES have "
                "Copy/Paste, but a pasted feature is APPENDED - the in-work "
                "object set to an earlier feature changed nothing, and the "
                "copy landed at the end of the tree. `Part.InWorkObject` is "
                "the one ordering control that works, and it only places a "
                "NEW feature (measured: [凸台.1, 凹槽.2, 凹槽.1]); an existing "
                "one cannot be moved, by that or anything else.\n"
                "\n"
                "The refusal still does the work of understanding the call: "
                "it validates the names, and reports the feature's current "
                "position, the position asked for and the order that would "
                "have resulted, so the answer is a plan and not a shrug. "
                "It also says what to do instead, and the three answers are "
                "NOT interchangeable (the 2026-11-23 report, P2-N3, caught "
                "this one pointing at catia_move_body without its cost): "
                "(a) a wrong DEPTH or size -> catia_edit_pad, in place, the "
                "tree survives; (b) a wrong POSITION on a body with few "
                "features and nothing built after them -> catia_move_body, "
                "which is a rigid move but produces a DEAD SOLID (one "
                "CloseSurface, no sketch/pad/fillet history) in a new body - "
                "on a 15-feature part that is worse than rebuilding the tail; "
                "(c) a wrong position with features still to come -> delete "
                "that feature, redraw it, and put it back with insert_after "
                "(catia_pad / catia_pocket / catia_hole, 0.3.164) - the tail "
                "is rebuilt, but the history survives. Pass force: true to "
                "re-read this "
                "build's interfaces and see whether a reorder member has "
                "appeared (after a licence or release change)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "feature": {
                        "type": "string",
                        "description": "Feature to move, by tree name.",
                    },
                    "before": {
                        "type": "string",
                        "description": (
                            "Put 'feature' immediately BEFORE this feature "
                            "(same body)."
                        ),
                    },
                    "after": {
                        "type": "string",
                        "description": (
                            "Put 'feature' immediately AFTER this feature "
                            "(same body)."
                        ),
                    },
                    "index": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "1-based position to move it to.",
                    },
                    "last": {
                        "type": "boolean",
                        "default": False,
                        "description": "Move it to the end of the body.",
                    },
                    "force": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Re-read the interfaces instead of refusing: "
                            "reports which ordering members exist NOW, "
                            "without changing anything."
                        ),
                    },
                    "document": {
                        "type": "string",
                        "description": (
                            "Part document to read, by name or full path. "
                            "Default: the active document."
                        ),
                    },
                },
                "required": ["feature"],
            },
        },
        {
            "name": "catia_list_bodies",
            "description": (
                "List every solid body in the active part, with its volume and "
                "feature count, and mark which one is active for new features."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "catia_set_active_body",
            "description": (
                "Make an existing solid body the active one, so later pad / pocket / "
                "hole / fillet features go into it. catia_new_body can only create a "
                "body and make it active; without this there is no way back to a "
                "body you left, which makes any multi-body part unbuildable past the "
                "second body - the drone body is 9 solids. Use catia_list_bodies to "
                "see the names and which one is currently active."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Body name from catia_list_bodies, e.g. '零件几何体'.",
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "catia_set_visibility",
            "description": (
                "Show or hide a tree node: a body, a geometrical set, a single "
                "surface/curve inside one, or a sketch. "
                "GSD surfaces stay visible after catia_gsd_close_surface turns them "
                "into a solid, and they overlay the solid - which reads as a shape "
                "error rather than the drawing-bookkeeping it is. Hide the "
                "geometrical set before taking a screenshot or exporting an STL; "
                "catia_get_bounding_box's mesh method and any STL export include "
                "visible surfaces, so leftovers also corrupt the measured envelope. "
                "On a PRODUCT document it applies to every part under it (one "
                "entry per part, sub-assemblies included) and the active document "
                "does not move - so cleaning a finished assembly before a "
                "screenshot is one call, not one call per part. Visibility is "
                "session state in each part document: save the parts if it has to "
                "survive the session. "
                "When only ONE thing has to come back, call this on that element "
                "by name rather than on the set: measured 2026-11-09 on a "
                "thickened surface inside a hidden set - "
                "set_visibility(name='加厚曲面.1', show=true) brought the solid "
                "back without showing the rest of the set."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": (
                            "Tree name: a body ('零件几何体'), a geometrical set "
                            "('GSD_Set'), an element inside one ('S1', 'Closed'), "
                            "a feature, a sketch - or, in an assembly document, "
                            "a COMPONENT INSTANCE ('P05_leg.3', or a path like "
                            "'ASM/SUB.1/leg.2'). An instance name was refused "
                            "until 0.3.161 ('No tree node named ... in any of "
                            "the 4 part(s)'), which made 'hide that side plate and "
                            "look inside' impossible. An instance is hidden "
                            "through the product's own Selection and the result "
                            "is READ BACK with VisProperties.GetShow - measured "
                            "on B30 2026-11-23, (0, 1) is hidden and (0, 0) is "
                            "shown - so the reply states a reading."
                        ),
                    },
                    "kind": {
                        "type": "string",
                        "description": (
                            "Hide a whole class of tree bookkeeping in one call, "
                            "instead of naming each one: 'sketch' (every sketch in "
                            "every body), 'datum_plane' (the three reference "
                            "planes PLUS every datum element inside a solid body - "
                            "the points and plane a frame sketch creates live "
                            "there, and until 0.3.80 they were left on screen), or "
                            "'construction' (both). These are the "
                            "white frames that clutter a screenshot - a sketch "
                            "outline is not solid geometry, but it is drawn on top "
                            "of the solid and reads as a defect. On a Product this "
                            "walks every part under it and reports how many of how "
                            "many it touched. A geometrical set is NOT descended "
                            "here: a surface in one is usually the design, so use "
                            "the name for those."
                        ),
                        "enum": ["sketch", "datum_plane", "construction"],
                    },
                    "show": {
                        "type": "boolean",
                        "description": "true shows, false hides (default false).",
                        "default": False,
                    },
                },
            },
        },
        {
            "name": "catia_boolean",
            "description": (
                "Combine two solid bodies. The target keeps the result and the "
                "tool body is consumed (as CATIA does), so `target_body` is the "
                "survivor. To keep several solids that may interpenetrate WITHOUT "
                "fusing them, do not use this at all - leave them in separate "
                "bodies created by catia_new_body; a part's volume is then the sum "
                "of its bodies. 'assemble' joins them into one body and does "
                "deduplicate the overlap, so it is not a substitute for that."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["add", "remove", "intersect", "assemble"],
                        "description": (
                            "add = union (overlap counted once), remove = target "
                            "minus tool, intersect = common volume, assemble = "
                            "one body holding both (overlap still counted once, "
                            "so this does NOT preserve a sum-of-solids volume)"
                        ),
                    },
                    "tool_body": {
                        "type": "string",
                        "description": "Body consumed by the operation (from catia_list_bodies)",
                    },
                    "target_body": {
                        "type": "string",
                        "description": (
                            "Body that keeps the result. Defaults to the active "
                            "body; the active body then becomes the target. "
                            "ALIASES so a non-English installation's default "
                            "body name is not needed: 'active'/'current' is the "
                            "body in work, 'first'/'main'/'mainbody'/'partbody' "
                            "is the part's main body (零件几何体 on a Chinese "
                            "B30). Anything else is looked up as a name."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": "Optional feature name",
                    },
                },
                "required": ["operation", "tool_body"],
            },
        },
        {
            "name": "catia_split_solid",
            "description": (
                "CUTS A BODY IN TWO AND KEEPS ONE HALF - it is NOT a local cut, "
                "not an engraving and not a pocket. (CATIA's Chinese UI calls "
                "both this and the surface split '分割'; if you want a hole, a "
                "label or a pattern cut into a face, this is the wrong tool - "
                "use catia_boolean(remove) with a solid tool body.) It takes a "
                "surface or a datum plane and keeps one side (Part Design "
                "'Split'). The body keeps the result; the cutting element stays "
                "where it was, so unlike catia_boolean nothing is consumed. "
                "THE CUTTER MUST DIVIDE THE BODY COMPLETELY. A patch that "
                "covers only part of the cross-section leaves no valid second "
                "half and the update fails (measured on B30 2026-11-10: a "
                "40x200 mm wall failed on a 100x100x10 block, the same wall "
                "extended to 400x200 mm split it into 70000 and 30000 mm3). "
                "Extend the surface past the body on every side, or use one "
                "that closes around it - a local 'cut only here' is not a "
                "Split, it is catia_boolean(remove) with a solid tool body. "
                "WHICH HALF YOU GET: 'front' is the side the cutter's own "
                "normal points to (measured, not assumed: a plane offset +Z "
                "keeps Z below it, an extruded wall keeps the side its normal "
                "faces). The reply reports both volumes, so a wrong half is "
                "visible in the same call instead of three calls later; "
                "catia_delete_feature that node and re-run with the other value."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cutter": {
                        "type": "string",
                        "description": (
                            "Surface or plane to cut with, by tree name - a "
                            "surface in a geometrical set, or a datum plane "
                            "('xy'/'yz'/'zx' also work for the three origin "
                            "planes). It must reach past the body on every "
                            "side of the cut."
                        ),
                    },
                    "keep": {
                        "type": "string",
                        "enum": ["front", "back"],
                        "default": "front",
                        "description": (
                            "'front' = the side the cutter's normal points to, "
                            "'back' = the other side. If the reply's volume is "
                            "the half you did not want, delete the feature and "
                            "run again with the other value."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "Body to split. Defaults to the active body, which "
                            "then becomes the in-work object."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": "Optional feature name",
                    },
                },
                "required": ["cutter"],
            },
        },
        {
            "name": "catia_list_edges",
            "description": (
                "List the edges of the final solid shape with three handles: "
                "'Edge.N' (an enumeration position - it is renumbered by every "
                "feature that changes the topology), the length, and a "
                "'fingerprint' such as 'L17.6112|Pad.6;2|Sketch.7;2' built from "
                "the faces that bound the edge. Pass the fingerprint back to "
                "catia_fillet / catia_chamfer and the reference is re-resolved "
                "at call time, which is what makes a multi-fillet script "
                "survive its own edits. Filter by length or by bounding face "
                "and page the result: a 67-edge part otherwise returns tens of "
                "thousands of characters of NLS text. coords=true gives ONE "
                "point on each edge (to anchor a fillet); samples=N gives N "
                "points spread along it (to rebuild the curve), which works on "
                "open edges and is refused on a closed rim - see 'samples'."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "min_length": {"type": "number",
                                   "description": "Only edges at least this long (mm)"},
                    "max_length": {"type": "number",
                                   "description": "Only edges at most this long (mm)"},
                    "faces": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": ("Only edges bounded by all of these, e.g. "
                                        "['Pad.6;2'] or ['Face.3','Face.7']. Face "
                                        "keys come from 'bounded_by'."),
                    },
                    "offset": {"type": "integer", "default": 0,
                               "description": "Skip this many matches"},
                    "limit": {"type": "integer", "default": 0,
                              "description": "Return at most this many (0 = all)"},
                    "include_nls": {"type": "boolean", "default": True,
                                    "description": "Include each edge's NLS path"},
                    "coords": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Add 'point_on_edge' [x, y, z] to every edge - a "
                            "coordinate that lies ON it: the point closest to "
                            "the body's centre of gravity. That is the midpoint "
                            "on a long straight edge, but on a SHORT edge whose "
                            "body mass sits to one side it lands on an END, "
                            "which is a vertex shared with other edges and is "
                            "refused as an ambiguous anchor (measured "
                            "2026-12-02: a 16 mm rib edge answered -11.5, its "
                            "own end). The same rows carry 'point_at_mid' - the "
                            "middle of THAT edge, read from the edge itself at "
                            "50 % of its length (12/12 on a 30x30x20 block, and "
                            "the 16 mm edge above came back at 8.000 mm past "
                            "the end it had reported): anchor with that one when "
                            "point_on_edge comes back ambiguous. A closed rim "
                            "has no middle and carries 'point_at_mid_unknown' "
                            "with CATIA's own words. Costs one measurement per "
                            "edge. Two POINTS, though: to rebuild the curve "
                            "itself ask for 'samples'."
                        ),
                    },
                    "samples": {
                        "type": "integer",
                        "default": 0,
                        "minimum": 0,
                        "maximum": 50,
                        "description": (
                            "Points to place ALONG each edge (2..50; 0 = none), "
                            "so its curve can be rebuilt instead of only "
                            "located - the 2026-11-13 report's P1-5, which had "
                            "to recompute every contour from side files. They "
                            "come back as 'samples_mm' with the ratios that "
                            "produced them. WORKS ON OPEN EDGES ONLY: measured "
                            "on B30 2026-11-15, 12/12 edges of a padded plate "
                            "and 18/18 of a filleted one (arcs included), with "
                            "five points on a 40 mm edge landing exactly 10.000 "
                            "mm apart; a CLOSED rim - a hole's rim - refuses "
                            "(0/2 on a padded circle, because a point-on-curve "
                            "parameter needs a curve with two ends), and that "
                            "edge carries 'samples_unavailable' with CATIA's own "
                            "words. Every point is a real object in a scratch "
                            "set that is deleted again, and a rebuild of its "
                            "own, so a call is capped at 400 points "
                            "(edges x samples)."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_list_faces",
            "description": (
                "List the faces of a body's final solid shape as indexed "
                "names (Face.N) for catia_measure_distance, shell, draft, "
                "thickness and face-driven drawing views. Defaults to the "
                "main body; pass body_name to enumerate another body. "
                "Each face carries its own CENTROID and, when it is planar, "
                "its PLANE (origin plus two directions) and NORMAL, so a face "
                "can be picked by where it is instead of by guessing area - "
                "the 0.3.120 reports' P1-3, twice. Measured on B30 2026-11-13 "
                "on a 60x40x40 block: GetCOG on a FACE reference answers the "
                "face's own centre (top face (30,20,40), bottom (30,20,0)) and "
                "NOT the solid's (30,20,20) - the 'GetMeasurable reads the "
                "whole body' note of 2026-11-10 applies to HYBRID references, "
                "not to topological cells. There is no per-face BOUNDING BOX "
                "and none is invented here: Measurable exposes 44 members on "
                "B30 and none of them is a box, Inertia on a face reference "
                "has none either, and searching Vertex/Edge under a face cell "
                "returns 0 (all measured 2026-11-13). "
                "TO FIND WHERE A FEATURE'S GEOMETRY IS, read this listing's "
                "'created_by' - every face names the feature that made it - "
                "and look at that face's centroid and area. That chain is the "
                "answer to 'the pit is in the tree but I cannot ask where it "
                "is' without reading sketch coordinates, which this API cannot "
                "read at all."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "body_name": {
                        "type": "string",
                        "description": "Body to enumerate (default: the part's main body)",
                    },
                    "geometry": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "Read each face's centroid (and plane/normal when "
                            "planar). Two extra measurements per face - pass "
                            "false for a quick list of a part with hundreds of "
                            "faces."
                        ),
                    },
                    "group_by": {
                        "type": "string",
                        "enum": ["radius"],
                        "description": (
                            "group_by='radius' answers a CENSUS instead of a "
                            "listing: planar / cylindrical by radius / "
                            "toroidal / spherical / conical / other, each "
                            "with its face count and total area, plus the "
                            "part's own totals. This is the bucket shape the "
                            "2026-12-02 report (§3.3) asked for - it had to "
                            "write a script around catia_list_faces to get "
                            "it, and its source model's own census is in "
                            "exactly this form. Counts alone are not "
                            "comparable across kernels (CATIA merges tangent "
                            "faces: 50 here against 62 in the source model, "
                            "with planar 11=11 and cylindrical 30=30), so "
                            "compare the buckets, not the total."
                        ),
                    },
                    "document": {
                        "type": "string",
                        "description": (
                            "Read this .CATPart instead of the active "
                            "document, WITHOUT activating it. "
                            "catia_get_inertia / measure_topology / "
                            "get_bounding_box already took this; listing "
                            "faces did not (2026-12-13 report, P1-2), so a "
                            "caller had to catia_activate_document away from "
                            "its assembly and back to read one part's faces. "
                            "Accepts a name or a full path, like the other "
                            "readers. The active document is left where it is."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_face_loops",
            "description": (
                "Count the LOOPS of a planar face - the number the 2026-12-04 "
                "report (P2-2) called the one shape criterion it could not "
                "read: its TXT said 'top face 29 loops = 1 outer + 16 "
                "openings + 12 holes' and it had to infer that from a face "
                "count. "
                "WHAT THIS BUILD CANNOT DO, measured 2026-12-04: a Face and an "
                "Edge answer only Name / Type / Value / Reference / "
                "GetCoordinates through GetIDsOfNames - there is no Edges, "
                "Loops, Wires or Boundary member and no face adjacency. So the "
                "loops are RECONSTRUCTED: every edge of the solid is sampled, "
                "the ones lying in the plane within tolerance_mm are kept, "
                "their endpoints are joined within a tolerance, and each "
                "closed component is walked into a cycle. "
                "The answer says which loops are OUTER (contain no other) and "
                "which are INNER (holes), with depth, so an island inside a "
                "hole is visible instead of being flattened into 'hole'. "
                "AREAS ARE SAMPLED POLYGONS: straight edges are exact (two "
                "points), a curved one is densified to about one point every "
                "0.5 mm (at most 96), so a circle's area is short by about "
                "0.2 % at R5 and less as it grows - the reply carries "
                "method='sampled_polygon' and the sample count, and "
                "catia_list_faces gives the face's own exact area to compare "
                "against. "
                "COST: three probes per edge to find which are in the plane, "
                "so on a 300-edge part expect seconds, not milliseconds; pass "
                "at_mm when the plane is known and the reply still has to "
                "sample every edge, because which edges are in it IS the "
                "question. "
                "NOT FOR CURVED FACES: a cylindrical or toroidal face has no "
                "planar loop set, and this tool refuses rather than reporting "
                "a meaningless count."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "axis": {
                        "type": "string",
                        "enum": ["x", "y", "z"],
                        "default": "z",
                        "description": (
                            "Which axis the face's normal runs along. With "
                            "side, this picks the plane: axis='z', side='max' "
                            "is the top face of a part built upwards."
                        ),
                    },
                    "side": {
                        "type": "string",
                        "enum": ["max", "min"],
                        "default": "max",
                        "description": (
                            "Which extreme of the body along 'axis' to use "
                            "when at_mm is not given: the highest (max) or the "
                            "lowest (min) edge endpoint."
                        ),
                    },
                    "at_mm": {
                        "type": "number",
                        "description": (
                            "The plane's position along 'axis', in mm. Use it "
                            "when the face is not at the body's extreme (a "
                            "pocket floor, a step). Overrides side."
                        ),
                    },
                    "tolerance_mm": {
                        "type": "number",
                        "default": 0.01,
                        "description": (
                            "How far off the plane an edge may sit and still "
                            "belong to it, in mm. The default matches the "
                            "seam tolerance this server uses elsewhere; a "
                            "coordinate table straight from a drawing usually "
                            "needs 0.01-0.05."
                        ),
                    },
                    "samples": {
                        "type": "integer",
                        "default": 0,
                        "description": (
                            "Points per CURVED edge when measuring its area. "
                            "0 (the default) picks about one point per 0.5 mm, "
                            "capped at 96. Straight edges always use two, "
                            "which is exact."
                        ),
                    },
                    "body_name": {
                        "type": "string",
                        "description": "Body to read (default: the part's main body)",
                    },
                },
            },
        },
        {
            "name": "catia_resolve_face",
            "description": (
                "Resolve a canonical face fingerprint ('F:planar|...' from "
                "catia_list_faces), a face name ('Face.N'), or a geometric "
                "selector dict to the current Face.N index after a rebuild. "
                "Read-only; fails loudly with SELECTOR_NO_MATCH or "
                "SELECTOR_AMBIGUOUS instead of picking the wrong face."
            ),
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["selector"],
                "properties": {
                    "selector": {
                        "description": "Face fingerprint ('F:...'), 'Face.N', or selector object.",
                    },
                    "body_name": {
                        "type": "string",
                        "description": "Optional body name (default: active body).",
                    },
                    "document": {
                        "type": "string",
                        "description": "Optional open document name to read without activating it.",
                    },
                    "area_tolerance_pct": {"type": "number", "default": 2.0},
                    "position_tolerance_mm": {"type": "number", "default": 0.5},
                    "normal_tolerance_deg": {"type": "number", "default": 2.0},
                    "radius_tolerance_mm": {"type": "number", "default": 0.1},
                    "return_all": {"type": "boolean", "default": False},
                    "alias": {
                        "type": "string",
                        "description": "Optional name stored in session face_aliases (persisted when CATIA_MCP_SIDECAR=1).",
                    },
                },
            },
        },
        {
            "name": "catia_resolve_edge",
            "description": (
                "Resolve an edge fingerprint ('L...' from catia_list_edges), "
                "'Edge.N', or {'length_mm': ..., 'faces': [...]} to the current "
                "Edge.N index after a rebuild. Read-only; reports SELECTOR_NO_MATCH "
                "or SELECTOR_AMBIGUOUS when unresolved."
            ),
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["selector"],
                "properties": {
                    "selector": {
                        "description": "Edge fingerprint ('L...'), 'Edge.N', or {'length_mm', 'faces'} object.",
                    },
                    "body_name": {
                        "type": "string",
                        "description": "Optional body name (default: active body).",
                    },
                    "document": {
                        "type": "string",
                        "description": "Optional open document name to read without activating it.",
                    },
                    "return_all": {"type": "boolean", "default": False},
                },
            },
        },
    ]
