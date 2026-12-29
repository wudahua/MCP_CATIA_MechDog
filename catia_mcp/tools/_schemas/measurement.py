"""Tool schemas for MeasurementTools."""
from __future__ import annotations
from typing import Any
from catia_mcp.arguments import (
    ELEMENT1_NAMES,
    ELEMENT2_NAMES,
    alias_properties as _alias_properties,
)

def get_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "catia_measure_distance",
            "description": (
                "Measure the minimum distance between two geometry elements. "
                "Returns distance in mm. Elements resolve by tree name "
                "(features, sketches, e.g. 'Pad.1', 'Sketch.2') or by "
                "indexed topology ('Face.N' / 'Edge.N' as enumerated by "
                "catia_list_faces / catia_list_edges on the final solid)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    # The spellings come from the same tuple _pick() reads, and
                    # the list used to be maintained twice: elem1 and elem2 were
                    # accepted by the code and missing from here, so 0.3.43's
                    # unknown-argument check refused a spelling this tool's own
                    # description called accepted (reported 2026-10-31, P2-A).
                    **_alias_properties(
                        ELEMENT1_NAMES,
                        role="the first element",
                        description="Name of first element (feature, face, edge, point)."),
                    **_alias_properties(
                        ELEMENT2_NAMES,
                        role="the second element",
                        description="Name of second element."),
                },
                # Deliberately not required: the aliases above are equally
                # valid, and jsonschema would reject them before the
                # resolver could accept the alternative spelling.
            },
        },
        {
            "name": "catia_get_inertia",
            "description": (
                "Get inertia properties: volume (mm3 and cm3), surface area (mm2 "
                "and cm2), center of gravity (mm), mass in kg/g (if a density is "
                "passed), and - for the active part only - the inertia matrix "
                "(kg.m2, computed from the material density defined in CATIA). "
                "All values are converted server-side from CATIA's internal MKS "
                "measurement units. "
                "On an assembly it aggregates per component: each component's own "
                "volume / area / centre of gravity moved into world space by its "
                "placement, summed volume-weighted, plus a 'components' list. "
                "Sub-assemblies are expanded, not skipped: their leaves appear "
                "with a path ('ASM/PART.1') and their placement composed, so "
                "'components' adds up to the totals. The totals carry 'complete', "
                "'instances' {total, measured, skipped} and, when anything was "
                "left out, 'incomplete_because' - read that before using "
                "volume_mm3 as the whole assembly's mass: it is then a PARTIAL "
                "sum. Surface area is summed too (it is additive for disjoint "
                "solids). The inertia matrix is not aggregated."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "position_unit": {
                        "type": "string",
                        "enum": ["mm", "cm", "m"],
                        "description": (
                            "The unit CATIA's `Position` values are in for THIS "
                            "session, because it is a global option and no API "
                            "reads it on this build: `app.SettingControllers` "
                            "answers Count=84 but Item(i) raises for every "
                            "index, and Document/Part/Product/Application "
                            "expose no unit attribute (measured 2026-12-12). "
                            "mm is what B30 returns - writing (-50,-40,140) and "
                            "reading the twelve components back gives exactly "
                            "that. 'm' is what the 2026-12-12 report's machine "
                            "returned: its instance with a local COG of "
                            "(0,0,0) came back at its own origin divided by "
                            "1000, and every other number in that report "
                            "follows from the same factor. Send 'm' and every "
                            "placement below is multiplied by 1000 before it "
                            "is composed. Default: mm."
                        ),
                    },

                    "density": {
                        "type": "number",
                        "description": "Material density in kg/m3 (optional, for mass calculation)",
                    },
                    "document": {
                        "type": "string",
                        "description": (
                            "Measure THIS document's own Part instead of the "
                            "active one (alias: document_name). This is the "
                            "reliable route on an assembly: whether activating a "
                            "component's part really changes ActiveDocument "
                            "depends on whether that part has a window of its "
                            "own (reported both ways on B32), while naming the "
                            "document is unambiguous. A part that exists only as "
                            "a component is opened by path here. A "
                            "'<assembly>.CATProduct' is accepted too and measured "
                            "through the same per-component aggregation as an "
                            "active assembly. Every part route returns the same "
                            "keys (volume_mm3/cm3, area_mm2/cm2, "
                            "center_of_gravity_mm), whatever the call shape; a "
                            "quantity that could not be read is null with a "
                            "'<name>_error' beside it. Note that the inertia "
                            "TENSOR is only computed for the active document, so "
                            "this route returns volume / area / centroid without "
                            "a matrix."
                        ),
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["main_body", "active_body"],
                        "description": (
                            "Both values mean the same thing - mass "
                            "properties of the whole solid - and the reply "
                            "echoes which word this call ended up using "
                            "('active_body' on the no-argument route, "
                            "'main_body' when document= names a part). "
                            "Accepted because the reply already published "
                            "these words while the schema refused them with "
                            "'must NOT have additional properties' "
                            "(2026-11-21 report, P1-18). There is no other "
                            "scope to ask for: inertia is defined for the "
                            "whole body, never for a face or a sketch."
                        ),
                    },
                    "document_name": {
                        "type": "string",
                        "description": (
                            "Alias of 'document', kept because callers used it "
                            "before the key was spelled 'document'. It is "
                            "declared here rather than only read below, so the "
                            "server's unknown-argument check can tell an alias "
                            "from a key this tool never uses (reported "
                            "2026-10-31, P2: 'component' used to land in that "
                            "gap and was dropped without a word)."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_get_bounding_box",
            "description": (
                "Get the bounding box of the active part in mm. 'auto' (the "
                "default) ALWAYS takes the STL mesh: exact for a solid whose "
                "faces are all planar, a LOWER bound of about 0.5-0.7 % for one "
                "with curved faces, because the mesh chords the curve. "
                "'vertices' is the cheap sweep of the final shape's vertices - "
                "exact only when every face is planar, and wrong by however much "
                "the extremum sticks out when it does not (a cylinder has no "
                "vertex at its diameter at all). 'mesh' is the same route as "
                "'auto', stated explicitly. "
                "With an assembly active it returns the WORLD box: each "
                "component's local box is transformed by its placement and the "
                "results are aggregated, per component as well as overall. Pass "
                "'component' for one instance only - it matches TOP-LEVEL "
                "components, and when the same part number is ALSO installed "
                "inside a sub-assembly the reply reports complete: false, lists "
                "those instances in 'also_nested' and 'skipped', and says the box "
                "covers the top-level one only. With method='vertices' those "
                "per-component boxes are vertex sweeps, so ANY part whose "
                "extremum lies on a curved face is under-reported there - "
                "revolved or not - and every such entry carries "
                "lower_bound: true. The default does not have that problem any "
                "more (0.3.114: on an assembly 'auto' is the mesh route, one "
                "STL per distinct part). The true per-part box comes from "
                "get_bounding_box(document='<part>"
                ".CATPart', method='mesh'), which opens the part by path when it "
                "exists only as a component. "
                "document='<assembly>.CATProduct' works too: the world box never "
                "needed the assembly to be ACTIVE (it is arithmetic on each "
                "component's placement), and naming it is the only unambiguous "
                "route when a second client can change ActiveDocument between "
                "two calls. Each PART is bounded once and only the placement is "
                "repeated, so the cost is per part, not per instance. A "
                "sub-assembly is EXPANDED, not skipped: its parts are bounded as "
                "if they had been placed directly here (the two placements "
                "composed) and every entry says which level it came from with "
                "'path' and 'depth'. "
                "Exactness has a price, and there are TWO regimes. Warm, a part "
                "costs about 200 ms + 3-5 ms per topology cell (B32 SP6, "
                "2026-10-28: 3.2-4.9 ms/cell across the 28 acceptance parts, "
                "after the sweep moved inside CATIA; it was 9.5 ms before). "
                "COLD - the first time a part is touched in a session - the same "
                "work costs 16-90 ms per cell, because CATIA builds that part's "
                "internal representation on the first topology read: on the "
                "28-part acceptance assembly the first call cost 173 s (0.3.31) "
                "and 183 s (0.3.33) against 23 s and 25-26 s for the same call "
                "right after (7.2-7.6x), with cells_scanned, vertices_used and "
                "nls_chars IDENTICAL. Read these as RANGES, not constants: the "
                "same model moved 4.65x -> 7.6x -> 7.24x in three versions with "
                "the same geometry, and quoting one number as the model of the "
                "machine is how a later run gets read as a regression. "
                "'first_measure' per part "
                "in 'parts', 'session_first_parts' and 'elapsed_note' say "
                "which regime a "
                "number came from; compare elapsed_ms across sessions only with "
                "that in view. A 70-instance assembly is MINUTES cold, ~25 s "
                "warm, and the server runs tools one at a time. "
                "BUDGET BY PART, NOT BY INSTANCE - instances are free once "
                "their part is bounded, so the number to plan with is 'how "
                "many distinct parts'. Measured on V5-6R2020 B30 (0.3.154) on "
                "the 2026-11-20 report's own hexapod, 17 instances over 7 "
                "parts: the first touch of a part cost 1.8 s (the small "
                "frame), 3.9-13.6 s (the crank arms and the leg rod) and "
                "19.0 s (the link, which also paid an STL export), so that "
                "assembly answered in 87 s cold and 13 s warm on "
                "method='vertices', and 128 s cold on the default mesh route, "
                "where every part pays an export instead of a topology build. "
                "No route is cheaper than this on this build: Measurable, "
                "Part, Body and SPAWorkbench expose no bounding-box member, "
                "and the STL precision ExportData uses is a global CATIA "
                "setting that cannot be passed per call. That was re-probed "
                "for the 2026-11-23 report (P2-2), which asked for "
                "method='exact': on a 25x45x80 block a Measurable answers "
                "Volume and Area and RAISES for GetBox, GetBoundingBox, "
                "CenterOfGravity, MomentsOfInertia, GetPlane, GetAxisSystem, "
                "Length and Perimeter - the same for the whole body and for a "
                "single face. So 'exact' is not a method this API can be "
                "given, and a curved face's crown still comes from the mesh "
                "(0.5-0.7 % short) or from the geometry that made it. "
                "THE EXACT BOX IS A DIFFERENT TOOL, not a method on this one: "
                "catia_get_extreme_point(axis='all') bisects a plane's minimum "
                "distance to the solid and answers each of the six faces inside "
                "a reported bracket (0.001 mm by default). Use it when a fit has "
                "to be PROVED - a lower bound cannot do that, and on a rotated "
                "ellipse the mesh answer here was 0.0464 mm (0.176 %) short. "
                "So plan around the "
                "cost rather than expecting it to shrink - measure the "
                "instances you need, or pay it once up front with warm_up=true, "
                "which runs "
                "the same measurement and returns the COST instead of the box, so "
                "that first read can be paid when the caller has idle time rather "
                "than inside a call that needs the answer. 'cells_scanned', "
                "'elapsed_ms' (total, and per part in 'parts'), 'parts_ms' and "
                "'overhead_ms' report what it actually cost: overhead_ms is the "
                "part no entry in 'parts' owns, so a share-of-total table built "
                "from 'parts' alone is short by that much - 22-24 % of a warm "
                "70-instance call across versions. Measure the instances you need "
                "with "
                "'component' "
                "rather than the whole assembly when you can. A curved part's "
                "mesh box is read from its SAVED file and reused while that "
                "file's size and modified time are unchanged (its source_note "
                "says 'reused') - that saves one export per curved part (~5-17 s "
                "each). The cache belongs to the COPY route, and the copy route "
                "is what runs when the part has no window of its own - the test "
                "is whether activating it changes ActiveDocument. A part that "
                "DOES change it is exported in place and never cached, because "
                "its loaded state may hold edits that were not saved and no file "
                "identity can describe them. catia_open_document cannot give an "
                "already-loaded component a window (it activates it instead), so "
                "a component always takes the cached route; the in-place route "
                "is for a part opened from disk on its own."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "position_unit": {
                        "type": "string",
                        "enum": ["mm", "cm", "m"],
                        "description": (
                            "The unit CATIA's `Position` values are in for THIS "
                            "session, because it is a global option and no API "
                            "reads it on this build: `app.SettingControllers` "
                            "answers Count=84 but Item(i) raises for every "
                            "index, and Document/Part/Product/Application "
                            "expose no unit attribute (measured 2026-12-12). "
                            "mm is what B30 returns - writing (-50,-40,140) and "
                            "reading the twelve components back gives exactly "
                            "that. 'm' is what the 2026-12-12 report's machine "
                            "returned: its instance with a local COG of "
                            "(0,0,0) came back at its own origin divided by "
                            "1000, and every other number in that report "
                            "follows from the same factor. Send 'm' and every "
                            "placement below is multiplied by 1000 before it "
                            "is composed. Default: mm."
                        ),
                    },

                    "method": {
                        "type": "string",
                        "enum": ["auto", "vertices", "mesh"],
                        "default": "auto",
                        "description": (
                            "On a PART: auto (default) always takes the STL "
                            "mesh, exact for planar-faced solids and a lower "
                            "bound for curved ones; vertices is the cheap "
                            "sweep, exact only when every face is planar; mesh "
                            "is the same as auto, named explicitly. "
                            "ON A PART WITH MORE THAN 200 VERTICES, "
                            "method='vertices' STOPS AT 200 and the box comes "
                            "back short on any side whose extreme lies in the "
                            "vertices it never read - measured on B30 "
                            "2026-11-19 on a 194-point outline with 582 "
                            "vertices: max y 3.1941 where the part reaches "
                            "46.1033, 42.9 mm short, and 41 054 ms to get it "
                            "wrong. The reply says so in its first key "
                            "('summary') and sets bounds_code="
                            "'vertex_sweep_truncated'. That same part through "
                            "method='mesh' took 181 ms and gave 46.1033 - on a "
                            "big part the mesh is both the cheaper and the "
                            "tighter route, which is why auto takes it. "
                            "On an ASSEMBLY they differ, and it matters - AND "
                            "THEY DIFFER IN THE OPPOSITE WAY FROM WHAT 0.3.152's "
                            "TEXT SAID, which the 2026-11-20 report caught (P6): "
                            "auto is the MESH route on an assembly "
                            "(code: force_mesh = method in ('mesh', 'auto'), "
                            "since 0.3.114), one STL per distinct part rather "
                            "than per instance, cached by the part FILE so a "
                            "second call over an unchanged assembly answers "
                            "from the cache instead of exporting again (4.2 s "
                            "of window switching per part per call before "
                            "0.3.72; a part with unsaved edits is never "
                            "answered from the cache). method='vertices' is the "
                            "route that reads each component's VERTICES and "
                            "falls back to a mesh only for a part with no "
                            "vertices at all, so a part whose extremum sits on "
                            "a curved face (a drum-shaped end cap, a spherical "
                            "boss) would be under-reported by however far the "
                            "surface bulges - measured 2.392 mm and 8.99 mm on "
                            "a 20-part bracket, in the two directions its "
                            "acceptance was being checked in - which is exactly "
                            "why auto does not take it. Read 'exact' and "
                            "'bounds_code' in the reply: 'complete' only says "
                            "every instance got a box."
                        ),
                    },
                    "component": {
                        "type": "string",
                        "description": (
                            "Name of one instance in the active assembly "
                            "(see catia_list_components). Omit for all of them."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "PART mode: which body to measure, by name (see "
                            "catia_list_bodies). Omit and the MAIN body is "
                            "measured - and if the main body is empty while "
                            "exactly one other body holds a solid, that body "
                            "is measured instead and the reply's 'scope' says "
                            "so. Two or more other bodies is a REFUSAL that "
                            "lists them, because picking one would be a guess. "
                            "Before 0.3.137 this tool only ever looked at "
                            "Part.MainBody, so a part whose solid sat in "
                            "another body answered 'That part has no solid "
                            "shape yet' while catia_get_inertia read its volume "
                            "(2026-11-15 report C3)."
                        ),
                    },
                    "allow_truncated": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "PART mode only. A vertex sweep reads at most 200 "
                            "vertices, and 200 of 582 is not a lower bound - "
                            "it is the box of a sample, short on any side "
                            "whose extreme lies in the ones not read "
                            "(measured 3.1941 against 46.1033, 42.9 mm, "
                            "2026-11-19). So by default a part with more than "
                            "200 vertices is bounded from its MESH instead "
                            "(tighter, and 181 ms against 41 054 ms on that "
                            "part), and the reply says so in 'method'. Set "
                            "this true to get the 200-vertex sample anyway; "
                            "it is still labelled bounds_code="
                            "'vertex_sweep_truncated' with vertices_missed."
                        ),
                    },
                    "include_curved": {
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "Assembly mode only. A fully curved part has no "
                            "vertex at its extremum, so a vertex sweep cannot "
                            "bound it; with this on (the default) that part "
                            "falls back to its own STL mesh box and the "
                            "instance is marked source='mesh_fallback', which is "
                            "what makes 'complete' mean what it says. Turn it "
                            "off to keep every instance on the vertex route."
                        ),
                    },
                    "warm_up": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Pay the COLD cost on purpose: run the same "
                            "measurement, discard the geometry, and return what "
                            "it cost (parts_measured, session_first_parts, "
                            "per-part times). The first topology read of a part "
                            "costs 4-7x the later ones and lands inside whichever "
                            "call comes first - on the 28-part acceptance assembly "
                            "173-183 s against 23-26 s for the identical call right "
                            "after. "
                            "Warm up after opening an assembly, then measure. "
                            "There is no cheaper warm-up: CATIA's first-read "
                            "setup IS the work, and a per-part vertex box cannot "
                            "be cached from a file identity the way a mesh box "
                            "is (the live part may hold unsaved edits)."
                        ),
                    },
                    "document": {
                        "type": "string",
                        "description": (
                            "Measure THIS document instead of the active one - "
                            "the unambiguous route, and the only way to get a "
                            "true mesh box for a part that lives inside an open "
                            "assembly. A part that exists only as a component is "
                            "not in the Documents collection, so it is opened by "
                            "path here (it stays open; the reply says so). "
                            "A Product document is accepted as well: its world "
                            "box is aggregated from the named document, so no "
                            "activation is involved, and method='mesh' works on "
                            "one - it takes each distinct part's mesh once, not "
                            "once per instance. (Until 0.3.72 this sentence "
                            "said mesh was refused for a Product. It had not "
                            "been since 0.3.45; the text was never updated, and "
                            "a 2026-11-06 report read it and concluded there was "
                            "no way to get a precise envelope for an assembly.) "
                            "Alias: document_name."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_get_extreme_point",
            "description": (
                "The EXACT extreme of the SOLID along one axis, in mm - the "
                "number the mesh cannot give. "
                "WHY IT EXISTS: catia_get_bounding_box takes the STL mesh, and a "
                "mesh chords a curved face, so its bounds are a LOWER bound. "
                "Measured on B30 2026-12-03 on a rotated ellipse (semi-axes 30 "
                "and 10, turned 30 deg, analytic half-width 26.457513): the mesh "
                "answered 26.4111, short by 0.0464 mm (0.176 %). That is the "
                "0.0675 mm the 2026-12-02 report saw on Z, and it is why 'six "
                "extremes within 0.02 mm' could not be checked from this server. "
                "GSD's HybridShapeFactory.AddNewExtremum is NOT the answer: it "
                "builds and updates on a MainBody reference, but its own name "
                "table answers only Direction and ExtremumType (GetIDsOfNames "
                "with no typeinfo, 2026-12-03), so its coordinate cannot be read "
                "at all, and a Measurable over it refuses GetPoint, GetCOG, "
                "GetPlane and GetAxis. "
                "WHAT THIS DOES INSTEAD: places a datum plane OUTSIDE the solid "
                "and asks SPAWorkbench for the plane-to-solid MINIMUM DISTANCE. "
                "Outside the body that distance is exactly (plane - extreme) "
                "with slope 1, for any body, so the extreme is a SUBTRACTION - "
                "measured on a box and on a cylinder: t - gap stays 20.0000000 "
                "from t=25 down to t=20.001. Two plane positions are used and "
                "their agreement is reported - but agreement is CONSISTENCY, "
                "NOT PROOF: on the 2026-12-11 report's wheel (shina.CATPart) "
                "that operator answered a surface at x=400 while the solid ends "
                "at 322.32, with both readings agreeing, and this tool published "
                "the 400 for five versions. As of 0.3.182 every claim is "
                "therefore put against the STL mesh box, whose facets tessellate "
                "the surface and so differ from the real box by the chord sag "
                "alone (0.47-1.52 % of the extent, measured here); a claim "
                "further out than that allowance is REFUSED with "
                "EXTREME_CONTRADICTED and the numbers, never published. On that "
                "wheel +x was refused for 77.875 mm against a 19.328 mm "
                "allowance, and -x answered -322.320000, the design value. "
                "Bisecting "
                "'gap == 0' instead answers 0.001465 mm LARGE on every side, "
                "because the distance solver floors at 0 under a gap of about "
                "0.001 mm - so it is not used. One plane is created and then "
                "MOVED by writing its Offset, so a probe costs 3-5 ms warm and "
                "nothing is left in the tree (measured: the feature list is "
                "unchanged by the run). "
                "IT MEASURES THE SOLID, not the document - a visible surface or "
                "wireframe outside the body is in the mesh box and NOT here, "
                "which is the other thing a mesh box gets wrong. "
                "'axis' takes '+x', '-x', '+y', '-y', '+z', '-z' or 'all'; "
                "'all' answers the six extremes and the box they make, which is "
                "the box a fit check needs (a lower bound cannot prove a part "
                "fits; an interval can). "
                "'tolerance_mm' (default 0.001) is the width of the bracket the "
                "answer is proved to lie in, and the bracket IS reported - read "
                "lower_mm/upper_mm when a comparison is tight, not the rounded "
                "extreme_mm. "
                "COST: about 15-25 probes per axis at 3-5 ms each warm (one "
                "plane, no topology sweep), so the probes themselves are cheap - "
                "plus ONE STL export for the cross-check above, which is the "
                "larger part of the call (measured 814 ms on a 593-face wheel "
                "and about 200 ms on a block). An axis whose claim the mesh "
                "cannot confirm costs the caller the number, and that is the "
                "trade this tool now makes on purpose. "
                "WHERE IT CANNOT ANSWER, IT REFUSES: this route rides on "
                "CATIA's plane-to-solid minimum distance, and that operator "
                "stops telling the truth once the material no longer reaches the "
                "datum planes. Measured 2026-12-03 on a pad built from a sketch "
                "500 mm off PlaneXY: an x-plane 1 mm clear of the body answered "
                "0.0, and the closest point it offered was x=41 on a body that "
                "ends at x=40 - while the same plane on a body at the origin "
                "answered 1.0. In that state this tool raises "
                "DISTANCE_UNAVAILABLE or EXTREME_NOT_FOUND and says so, rather "
                "than returning the zero; catia_get_bounding_box has no such "
                "dependence and answers there, as a lower bound. One solid, "
                "built near the origin, is the case measured exact."
                "PART DOCUMENTS ONLY: for an assembly box use "
                "catia_get_bounding_box, whose per-part routes stay mesh-based - "
                "this tool bounds one solid."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "axis": {
                        "type": "string",
                        "enum": ["+x", "-x", "+y", "-y", "+z", "-z", "all"],
                        "default": "all",
                        "description": (
                            "Which extreme, in the solid's own axis system: "
                            "'+z' is the largest Z, '-z' the smallest. 'all' "
                            "(the default) does the six and returns the box."
                        ),
                    },
                    "tolerance_mm": {
                        "type": "number",
                        "default": 0.001,
                        "minimum": 0.000001,
                        "maximum": 1,
                        "description": (
                            "How wide a bracket the answer may be proved in "
                            "(mm). The bisection halves the bracket each probe, "
                            "so 0.001 costs about 10 probes more than 0.01 and "
                            "buys a 10x tighter interval. The report that asked "
                            "for this tool needed 0.02; the default is 50x "
                            "tighter than that for 0.01 s more."
                        ),
                    },
                    "document": {
                        "type": "string",
                        "description": (
                            "Measure THIS PART document instead of the active "
                            "one. A part that exists only as a component of an "
                            "open assembly is opened by path (it stays open; the "
                            "reply says so). A Product document is refused: the "
                            "extremes of an assembly are not one solid's."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "Name of the body to bound. Omitted, it is the "
                            "body a measurement means (the in-work object, or "
                            "MainBody) and the reply says which."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_shape_audit",
            "description": (
                "Does the SOLID have the SHAPE it was supposed to have? Bins "
                "every mesh vertex by angle about +Z and reports the outer "
                "radius r(theta): its amplitude, where the peaks and troughs "
                "are, how many there are, and - with 'fold' - whether the "
                "repeats agree with each other. "
                "WHY THIS IS NOT catia_get_inertia: volume, area and centroid "
                "can all be right while the shape is wrong. Measured case "
                "(2026-11-10): a five-lug bottle base came out 3.15 % under the "
                "tutorial's volume with the back-computed wall thickness "
                "matching to 0.0001 mm - and the tutorial's own appendix "
                "describes eight earlier versions that passed every such check "
                "and were a smooth shallow bowl. A bowl has a near-constant "
                "outer radius; a five-lug base does not, and that difference is "
                "one number here. "
                "READ IT AS MESH SAMPLES: r is a LOWER bound (the STL chords "
                "curves) and a feature narrower than one bin is smeared across "
                "it, so peak_count is a hint to check against the design, not a "
                "measurement of intent. mesh_properties (volume and area) is "
                "computed from the same triangles, which makes it a cross-check "
                "of catia_get_inertia rather than a second copy of it. "
                "Construction geometry is hidden for the measurement and "
                "restored afterwards, so this reads the SOLID."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "bins": {
                        "type": "integer",
                        "default": 72,
                        "minimum": 8,
                        "maximum": 720,
                        "description": (
                            "Angular bins around +Z (default 72 = 5 degrees "
                            "each). Raise it for a shape with many narrow "
                            "features; lower it when the mesh is coarse."),
                    },
                    "fold": {
                        "type": "integer",
                        "minimum": 2,
                        "description": (
                            "Repeat count to test, e.g. 5 for a five-lug base. "
                            "Compares each bin's outer radius with the same bin "
                            "one repeat around, and reports the worst "
                            "disagreement and where it is. 'bins' is rounded "
                            "down to a multiple of this."),
                    },
                    "top": {
                        "type": "integer",
                        "default": 6,
                        "description": ("How many of the widest and narrowest "
                                        "bins to list."),
                    },
                    "document": {
                        "type": "string",
                        "description": ("Document name, if it is not the active "
                                        "one."),
                    },
                },
                "required": [],
            },
        },
        {
            "name": "catia_get_parameters",
            "description": (
                "List all user-defined and computed parameters of the active part. "
                "Includes dimensions, formulas, and design tables."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "filter": {
                        "type": "string",
                        "description": "Optional name filter (partial match)",
                    },
                    "feature": {
                        "type": "string",
                        "description": (
                            "Optional: only parameters whose full name contains "
                            "this feature name (e.g. '加厚曲面.4'). Added 0.3.203 "
                            "for the 2026-12-23 report C2: finding a GSD "
                            "thickness parameter to bind with catia_set_formula "
                            "was a hunt through the whole tree. Returns the full "
                            "parameter name (path) so it can be pasted into "
                            "catia_set_formula."
                        ),
                    },
                },
            },
        },
        {
            "name": "catia_set_parameter",
            "description": (
                "Set the value of a named parameter in the active part. "
                "Useful for parametric design modifications."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Full parameter name (e.g., 'Part1\\\\Pad.1\\\\FirstLimit\\\\Length')",
                    },
                    "value": {
                        "type": "number",
                        "description": "New value for the parameter",
                    },
                },
                "required": ["name", "value"],
            },
        },
        {
            "name": "catia_update_part",
            "description": "Force update/rebuild of the active part. Recalculates all features.",
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "catia_check_surface",
            "description": (
                "Measure how smooth the active part's mesh is: the dihedral "
                "angle between the two triangle normals across every interior "
                "edge, so a G0 fold or a bad seam shows up as a number instead "
                "of needing a zebra stripe picture. "
                "THE ZEBRA CHECK ITSELF DOES NOT EXIST HERE: CATIA V5 exposes "
                "no zebra, curvature comb, environment mapping or Match object "
                "to automation - measured on B30 2026-11-03, the viewer answers "
                "RenderingMode and returns an unresolvable attribute for Zebra, "
                "EnvironmentMapping and AnalysisMode, and HybridShapeFactory "
                "has AddNewHealing / AddNewBlend / AddNewConnect / "
                "AddNewCurveSmooth / AddNewFill but no AddNewMatch. This tool "
                "answers the same question from geometry. "
                "HOW TO READ IT: fold_deg.median is the mesh's own chording of "
                "curved faces and is NOT a defect - on a smooth cylinder every "
                "facet edge carries a few degrees. What matters is whether any "
                "edge sits far above that: fold_deg.max with worst_creases "
                "gives the angle and the two endpoints of the worst edges. A "
                "fold between surfaces meeting at a right angle reads ~90 and "
                "does not improve by healing (measured: AddNewHealing at "
                "Continuity 0, 1 and 2 all left it at 90.0). "
                "boundary_edges counts edges used by one triangle only: normal "
                "on the open border of a surface patch, a real gap when two "
                "elements should have been joined. "
                "SLIVERS ARE NOT FOLDS, and telling them apart is what "
                "fold_deg_by_side.cross_wall is for: an edge whose two "
                "endpoints belong to OPPOSITE skins (outer and inner) runs "
                "through the wall, which is what a triangulation bridge across "
                "a thin wall looks like, and its dihedral then reads like a "
                "fold that the surface does not have. A real rim fold is "
                "'mixed' but NOT 'cross_wall' - on a 0.3 mm tube all 64 rim "
                "edges read 90.0 deg and none of them is cross_wall (measured "
                "on a synthesised wall, 2026-11-04). These bridges appear "
                "where a joined seam cuts a nearly FLAT region, because the "
                "mesh uses its largest triangles there; "
                "worst_creases[*].cross_wall marks them, and seam_hint appears "
                "with the radius band and what to do about it. On an OPEN "
                "surface patch (boundary_edges > 0) there is one skin, so "
                "cross_wall is withheld and skin_note says why - a border can "
                "otherwise read as a wall crossing. "
                "CURVATURE: the 'curvature' block estimates the smallest radius "
                "of curvature the mesh can resolve, with r/theta/z, and with "
                "'thickness' it says how many edges bend tighter than that - the "
                "question a failed ThickSurface leaves unanswered. NOT EVERY "
                "STEEP DIHEDRAL IS A BEND: edges that fold back (>= 175 deg) are "
                "counted in excluded.fold_back_edges and kept out of both the "
                "radius and the verdict, because two coincident patches with "
                "opposite orientation measure exactly 180.00 deg on every edge "
                "they share (measured on B30 2026-11-04) - that is a duplicated "
                "or double-sided sheet, and it is how a surface got a '0.034 mm "
                "radius' with a 'widen that feature' attached where no feature "
                "existed (reported 2026-11-04, at an open border the split was "
                "about to cut away). Edges shared by more than two triangles "
                "are counted as excluded.ambiguous_edges for the same reason - "
                "these are the edges this same report lists as "
                "non_manifold_edges, counted in the curvature pass only inside "
                "'region' when one is given, so the two numbers can differ. "
                "tightest_edges[*].at_open_border marks a real reading whose "
                "edge ends on a border, and excluded.open_boundary_edges says "
                "how many borders the mesh has. "
                "SCOPE: this now measures the SOLID only. The STL export "
                "contains every VISIBLE element, so construction geometry lying "
                "on top of a solid used to be counted as part of it - reported "
                "2026-11-10: 5 boundary and 3277 non-manifold edges with the "
                "geometrical set on screen, 0 and 0 with it hidden, 11049 "
                "against 4568 triangles, same solid. The tool hides the sets for "
                "the export and puts every flag back afterwards, keeping visible "
                "whatever CARRIES the solid (a ThickSurface lives inside its "
                "set, and hiding that set empties the STL). The reply's 'scope' "
                "says what was excluded and how many flags were restored, so a "
                "number always states what it measured. Pass "
                "include_construction=true to measure exactly what is on screen "
                "instead - and read scope before comparing two runs."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "include_construction": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Measure what is ON SCREEN instead of the solid "
                            "alone. Off (the default since 0.3.99): every "
                            "geometrical set is hidden for the duration of the "
                            "export and restored afterwards, so "
                            "boundary_edges/non_manifold_edges describe the "
                            "solid. On: no hiding at all, which is the old "
                            "behaviour - the numbers then include visible "
                            "construction surfaces, and a set lying on a solid "
                            "reads as thousands of non-manifold edges. Use it "
                            "when the thing you are checking IS a surface patch "
                            "sitting in a set."
                        ),
                    },
                    "brief": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Numbers only: drop how_to_read, side_rule, the "
                            "labelled vertex sample and the other fixed prose, "
                            "keeping document, scope, triangles, "
                            "boundary_edges, non_manifold_edges, fold_deg, "
                            "creases, curvature and warnings. The full report is "
                            "about 4k tokens, which a catia_run_plan pays at "
                            "every self-check step."),
                    },
                    "crease_deg": {
                        "type": "number",
                        "description": (
                            "Edges whose two triangles disagree by at least "
                            "this much are listed as creases (default 25). "
                            "Lower it to see gentle seams, raise it to see only "
                            "hard folds."),
                        "default": 25.0,
                    },
                    "cap": {
                        "type": "integer",
                        "description": (
                            "Read at most this many triangles (default "
                            "600000). A larger mesh is truncated and the reply "
                            "says so."),
                        "default": 600000,
                    },
                    "document": {
                        "type": "string",
                        "description": (
                            "Document name, if it is not the active one. The "
                            "active document is used otherwise."),
                    },
                    "top_creases": {
                        "type": "integer",
                        "description": (
                            "How many of the worst creases to list (default "
                            "8). Raise it when the count is in the thousands "
                            "and you need all of them - 'creases' already "
                            "reports the total, this only limits the list."),
                        "default": 8,
                    },
                    "thickness": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": (
                            "Optional wall thickness in mm. Adds the "
                            "'curvature' block's verdict: how many interior "
                            "edges bend tighter than this, and where the worst "
                            "one is. This is the check a failing "
                            "catia_gsd_thick_surface needs - a ThickSurface fails when "
                            "the surface's concave radius is smaller than the "
                            "offset, and CATIA says only 'update failed'. "
                            "Measured on B30 2026-11-04 against known geometry: "
                            "an extruded r=10 circle reads 9.74 mm (-2.6 %) and "
                            "a r=5 fillet band reads 4.77 (-4.5 %). The "
                            "discrete estimate runs a few percent LOW, so a "
                            "radius within ~5 % of the thickness is the boundary "
                            "case it looks like, not a verdict."),
                    },
                    "region": {
                        "type": "object",
                        "description": (
                            "Restrict BOTH blocks - the fold statistics and the "
                            "curvature estimate - to one place in the model, so a "
                            "tight transition band is not averaged away by a "
                            "smooth wall and 'look at the bottle base' means the "
                            "same place in both answers. Any of the three keys, each "
                            "a [lo, hi] pair (either end may be null): 'r' = "
                            "distance from the Z axis, 'z' = height, "
                            "'theta_deg' = angle from +X in the XY plane, "
                            "0..360, and it WRAPS when lo > hi ([350, 10] is "
                            "the 20-degree wedge across +X). An edge counts "
                            "when its MIDPOINT is inside. Example, the ring a "
                            "report called 'too tight': {\"r\": [24, 28]}. "
                            "boundary_edges and non_manifold_edges stay "
                            "whole-mesh; the reply reports how many edges the "
                            "region excluded, in region_note (fold pass) and "
                            "curvature.region_note (radius pass) separately."),
                        "properties": {
                            "r": {"type": "array", "items": {"type": "number"}},
                            "z": {"type": "array", "items": {"type": "number"}},
                            "theta_deg": {"type": "array",
                                          "items": {"type": "number"}},
                        },
                    },
                },
                "required": [],
            },
        },
        {
            "name": "catia_inspect_editable_parameters",
            "description": (
                "Read-only L4 parameter and constraint inspector for cold-start "
                "discovery (e.g., Phase 3 P3-D second-edit tasks after clearing "
                "session memory). For CATPart documents, enumerates parameters "
                "with inferred value_kind/unit/feature_hint, formula relations, "
                "driven_by/editable flags, and unbound offset-plane "
                "associativity risks. For CATProduct assemblies, recursively "
                "enumerates constraints (with scope_path::name selectors and "
                "dimensions), components, poses, and nested subassemblies."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["auto", "part", "assembly"],
                        "default": "auto",
                        "description": "Inspect mode; 'auto' detects .CATProduct vs .CATPart from active document.",
                    },
                    "filter": {
                        "type": "string",
                        "description": "Optional case-insensitive regex or substring filter on parameter/constraint name.",
                    },
                    "editable_only": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, return only directly editable numeric parameters or active dimensional constraints.",
                    },
                    "include_system": {
                        "type": "boolean",
                        "default": False,
                        "description": "In part mode, include non-numeric/system parameters such as Activity booleans.",
                    },
                    "max_items": {
                        "type": "integer",
                        "default": 200,
                        "minimum": 1,
                        "maximum": 1000,
                        "description": "Maximum number of parameter or constraint entries returned.",
                    },
                },
                "required": [],
            },
        },
        {
            "name": "catia_l4_edit_parameter",
            "description": (
                "Guarded L4 in-place edit for CATPart parameters or CATProduct "
                "constraint dimensions (including nested subassembly scopes and "
                "atomic multi-parameter edits). Enforces pre-write guards "
                "(NotFound, MultipleCandidates, ConflictingIdentities against "
                "expected_before, FormulaDriven) with write_called=false, "
                "coerces integer count parameters (e.g., InstancesCount), "
                "isolates failed regenerations without overwriting the disk "
                "file, optionally saves (including dirty subassemblies), closes "
                "parent-before-child, reopens, and verifies readback + inertia / "
                "component_poses + SHA-256."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Exact parameter or constraint name (mutually complementary with pattern; omit when using edits).",
                    },
                    "pattern": {
                        "type": "string",
                        "description": "Case-insensitive regex/substring selector for parameter or constraint name.",
                    },
                    "value": {
                        "type": "number",
                        "description": "Target numeric value in native CATIA units (mm, deg, or integer count).",
                    },
                    "target_kind": {
                        "type": "string",
                        "enum": ["part_parameter", "assembly_constraint"],
                        "default": "part_parameter",
                        "description": "Whether to target a Part parameter or an assembly constraint Dimension.",
                    },
                    "subassembly": {
                        "type": "string",
                        "description": "Optional nested subassembly scope path (e.g., 'SUB_MODULE.1' or 'A.1/B.1') for assembly_constraint edits.",
                    },
                    "edits": {
                        "type": "array",
                        "minItems": 1,
                        "description": (
                            "Optional atomic batch of edits (mutually exclusive with top-level name/pattern/value). "
                            "All items pass preflight before any write; regeneration runs once; failure rolls back all writes."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "pattern": {"type": "string"},
                                "value": {"type": "number"},
                                "target_kind": {
                                    "type": "string",
                                    "enum": ["part_parameter", "assembly_constraint"],
                                },
                                "subassembly": {"type": "string"},
                                "expected_before": {"type": "number"},
                                "before_tol": {"type": "number", "minimum": 0},
                                "allow_multiple": {"type": "boolean"},
                            },
                            "required": ["value"],
                        },
                    },
                    "expected_before": {
                        "type": "number",
                        "description": "Optional expected current value; mismatch refuses before writing (L4_CONFLICTING_IDENTITIES).",
                    },
                    "before_tol": {
                        "type": "number",
                        "default": 0.001,
                        "minimum": 0,
                        "description": "Tolerance for expected_before comparison.",
                    },
                    "allow_multiple": {
                        "type": "boolean",
                        "default": False,
                        "description": "Allow synchronized multi-parameter edits when pattern matches >1 target.",
                    },
                    "verify_reload": {
                        "type": "boolean",
                        "description": "Save, close (parent-before-child for assemblies), reopen, and verify post-reload state + SHA-256 (defaults true when file exists on disk).",
                    },
                    "file_path": {
                        "type": "string",
                        "description": "Optional save path for reload verification (defaults to active document FullName).",
                    },
                    "discard_on_fail": {
                        "type": "boolean",
                        "default": True,
                        "description": "Close dirty document without saving when regeneration fails to preserve the on-disk file.",
                    },
                    "expect_volume_change": {
                        "type": "boolean",
                        "default": False,
                        "description": "Flag L4_STALE_REGEN if post-reload part volume stays unchanged.",
                    },
                    "expected_volume_mm3": {
                        "type": "number",
                        "description": "Optional expected post-reload part volume (mm3) for silent-loss detection.",
                    },
                    "volume_tol_mm3": {
                        "type": "number",
                        "default": 1.0,
                        "minimum": 0,
                        "description": "Tolerance (mm3) for expected_volume_mm3 comparison.",
                    },
                },
                "required": [],
            },
        },
    ]
