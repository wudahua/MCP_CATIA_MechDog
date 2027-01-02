# CATIA V5 MCP Server — lite fork

> **中文入口见 [README.md](README.md)。** This file is the full English reference: every tool, every measurement behind it, and every known limit.

**1.23.2** · [what changed](CHANGELOG.md) · [examples](examples/) ·
[benchmarks](benchmarks/) ·
[releases](https://github.com/wudahua/MCP_CATIA_MechDog/releases) ·
[known limits](#known-limits)

A trimmed, verification-first fork of
[**daiemon12/catia-v5-mcp-server**](https://github.com/daiemon12/catia-v5-mcp-server)
(MIT, by Adam M'HAMDI). Upstream keeps the whole CATIA surface; this fork keeps
only what builds and checks a **solid from a written spec**, and fixes the
defects that make that loop lie to you. Most of the work since 0.3.0 came from
people rebuilding real assemblies with it: the changelog is a list of things that
produced a plausible number, a wrong number, or no explanation at all.

**177 tools** (upstream 98 + 79 added, and nothing dropped any more: knowledge
came back in 0.3.63 and drafting in 0.3.64, each after its tools were measured on
B30 rather than trusted). Nothing in the COM layer was rewritten — the value of upstream is
the field-verified knowledge in its comments, so this fork is strictly add /
subtract / patch. The count is asserted by `tests/test_readme_tool_counts.py`, so
it cannot drift from the code again.

### Live CATIA V5 Showcase

All renders below were built end-to-end from written specifications, colorized, and captured live on **CATIA V5-6R2020 (B30)** (reproducible scripts under [`examples/`](examples/)):

<p align="center">
  <img src="docs/images/mechdog_77inst_iso.jpg" width="840" alt="MechDog 21-part 77-instance native CATIA V5 assembly">
  <br>
  <em><b>MechDog Quadruped Robot (21 unique parts, 77 leaf instances, nested HC-SR04 sensor)</b> — native CATIA V5-6R2020 (B30) rebuild &amp; tree-free render; <code>V=593,060.35 mm³ (+0.5805%)</code> · <code>A=+0.0849%</code> · <code>COG err=0.4245 mm</code> · 2,926-pair BVH eliminates 136 AABB FPs</em>
</p>

<p align="center">
  <img src="docs/images/stewart_platform_170inst_iso.jpg" width="840" alt="H-845 Stewart Platform 11-part 170-leaf-instance native CATIA V5 assembly">
  <br>
  <em><b>H-845 6-DOF Stewart Platform (11 unique parts, nested Pin Assembly, 170 leaf instances)</b> — 769-face baseplate <code>ΔV=+0.005%</code> · nested PinAssembly <code>ΔV=+0.000%</code> · total <code>V=40,174,265.5 mm³ (-1.7755%)</code> · 14,365-pair BVH eliminates 408 AABB FPs &amp; classifies 139 nominal fits (<code>444.21s</code>)</em>
</p>

| Inline-4 Engine (6 parts, 29 instances) | Cross Joint (6 parts, 19 instances) | Five-Flower Mechanism (5 parts, 13 instances) |
| :---: | :---: | :---: |
| <img src="docs/images/inline4_engine_29inst_iso.jpg" width="280" alt="Inline-4 Engine 29-instance assembly"> | <img src="docs/images/universal_joint_19inst_iso.jpg" width="280" alt="Cross Joint 19-instance assembly"> | <img src="docs/images/five_flower_13inst_iso.jpg" width="280" alt="Five-Flower Mechanism 13-instance assembly"> |
| 589 mm forged crankshaft (`+0.0001%`) + 4 pistons/12 rings/4 rods; `V=5,162,877.54 mm³` (`ΔV=-0.2701%`); cold audit **`11.01s`** (`6/6` cache hits) | `7.248°` working angle; `V=279,131.14 mm³` (`ΔV=-0.0111%`), COG err **`0.0000 mm`**; cold audit **`6.81s`** | `V=1,520.5726 mm³` (`ΔV=-0.0000%`), COG err **`0.00534 mm`**; BVH **`1.63s`**, eliminates `30` AABB FPs, `15` nominal fits / `6` true interferences |

| Involute Spur Gear Pair (`catia_sketch_gear`) | Interference Visual Diagnosis (`interference_closeup_dir`) |
| :---: | :---: |
| <img src="docs/images/involute_gear_pair_iso.jpg" width="420" alt="Involute spur gear pair 5-instance assembly"> | <img src="docs/images/interference_closeup_crossjoint.jpg" width="420" alt="Cross Joint P03 interference pair red/blue closeup"> |
| `m=2.5, z=14, α=20°, a=35.000 mm` + `4×1.8` keyway; **zero gear-to-gear interference**, clearance **`0.0819 mm`** (vs `0.08 mm` backlash); audit **`1.16s`** (`3/3` cache hits) | Auto-isolates Top-K true interference pairs (`UJ_P03_Shaft.2` red `#E53935` vs `UJ_P03_Shaft.4` blue `#1E88E5`, `4.5764 mm` penetration), restores visibility & colors in `finally` |

| Single-Stage Gear Pump v6 (11 parts, 18 inst + L4) | Def Gearbox Differential v1.3 (8 parts, 7 inst + L4) |
| :---: | :---: |
| <img src="docs/images/gear_pump_18inst_iso.jpg" width="420" alt="Single-Stage Gear Pump v6 18-instance assembly"> | <img src="docs/images/def_gearbox_7inst_iso.jpg" width="420" alt="Def Gearbox Differential v1.3 7-instance assembly"> |
| `P01` `192,408.20 mm³` (`ΔV=+0.448%`), `P03`/`P08`/`P09` analytic match **`0.00 mm³`**; BVH eliminates `25` AABB FPs (`11` nominal / `9` true); `0°/9°/18°` sweep + `v1.15.0` L4 gland stroke **`-83.236 → -81.236 → -85.236 mm`** (`translation_z`, reset **`0.0 mm`**) | Appendix I zero-hand-copy rebuild: `Part1`–`Part7` all **`ΔV ≤ 0.77%`** (`Part7` **`0.00%`**), lofted 13-tooth bevel gears `gear1`–`gear3` (22-lobe bore & 15 hub slots); total `V=288,159.04 mm³` (`ΔV=+2.89%`); `0°/10°/20°` sweep + `MATE08` L4 **`1.0 → 2.0 → 0.5 mm`** (`translation_x`, reset **`0.0 mm`**) |

### What it can verify, not just build

* **Every cut is measured.** `pad` / `pocket` / `hole` / `shaft` / `groove` /
  `circ_pattern` report the volume they moved before and after, so a feature that
  silently did nothing is visible on the spot. Volume proves a pattern built its
  **copies**, not that they point anywhere: an 8-blade fan came out with blades
  that were placed at 45° and never turned, at exactly 8× the seed's volume
  (2026-10-30). `catia_circ_pattern` now rotates each copy
  (`radius_aligned=true`, the default) and says which mode it used.
* **Edges have fingerprints, not indices.** `catia_list_edges` returns
  `L17.6112|Pad.6;2|Sketch.7;2`; `fillet` / `chamfer` resolve it at call time, so
  a multi-fillet script survives its own edits.
* **Sketches are editable after the fact.** `catia_sketch_edit` reopens a closed
  sketch, `catia_sketch_delete_element` removes one wrong element, and the part
  rebuilds. A wrong profile is no longer a full rebuild.
* **Assemblies are measurable.** `catia_get_inertia` on a Product aggregates the
  components' volumes, areas and world centroids (verified to 0.009 mm on a
  9-part assembly) and **expands sub-assemblies** — their leaves are reported with
  a path (`ASM/PART.1`) and their placement composed, so `components` adds up to
  the totals. The totals carry `complete`, `instances` and, when anything was left
  out, `incomplete_because`: a partial sum says so instead of wearing the
  assembly's name. `catia_get_bounding_box` reports per-component world boxes and
  expands sub-assemblies the same way, so a nested assembly is bounded rather
  than listed as skipped.
* **Out of range is `UNVERIFIED:`, not a success.** When a measurement cannot be
  made the reply says which one failed and why.

---

## What this fork changes

### Dropped (nothing, since 0.3.64)

Two modules were cut when this fork was made - `drawing` (needs a Drafting
licence) and `knowledge` (parameters / design tables). Both are back, measured:
knowledge in 0.3.63, drafting in 0.3.64. What was dropped was not the capability
but the claim that it worked.

`export` (STEP/STL hand-off) and `http_transport` (remote agent) stay for the
same reason they always did: domain-neutral and cheap. See `FORK.md` §8 if you
want to cut further.

### Added (53 tools over upstream)

Five of them came with the fork, twenty-one were added while building parts
from a spec (0.3.1: three, 0.3.2: four, 0.3.4: one, 0.3.5: one, 0.3.8: two, 0.3.17:
two - `catia_delete_body`, `catia_solid_loft`; 0.3.19: one - `catia_copy_component`;
0.3.51: one - `catia_check_surface`; 0.3.53: one - `catia_gsd_boundary`; 0.3.55: one - `catia_gsd_heal`; 0.3.56: two -
`catia_gsd_fillet_surface`, `catia_gsd_spine`; 0.3.60: two -
`catia_gsd_rotate`, `catia_gsd_translate`; 0.3.82: three - `catia_sketch_copy`,
`catia_gsd_circ_pattern`, `catia_gsd_plane_normal_to_curve`; 0.3.84: one -
`catia_gsd_plane_angle`).
98 + 50 added = 148, plus `catia_server_info` (0.3.127) = 149, plus the two
drawing readers (0.3.128) = 151, plus the two sheet-metal parameter tools
(0.3.133) = 153, plus `catia_surface_probe` (0.3.140) = 154: the 31 below, `catia_apply_design_table` under Knowledgeware,
`catia_drawing_set_sheet` and `catia_drawing_add_frame` under Drafting (0.3.65),
the three colour tools in their own table below (0.3.79), `catia_replace_component` (0.3.80), `catia_split_solid` (0.3.94), `catia_measure_deviation` (0.3.119), `catia_solid_tube` (0.3.121), `catia_gsd_splines` (0.3.122), and
`catia_solid_sweep_variable` (0.3.124, elliptic sections since 0.3.126), and
`catia_set_constraint_value` (0.3.125), `catia_server_info` (0.3.127), and
`catia_read_drawing` / `catia_import_drawing` (0.3.128). 0.3.85 added arguments instead of tools:
`catia_gsd_boundary(edge=N, propagation=…)` takes one loop of a border (a
selector `AddNewBoundaryOfSurface` does not have), `catia_gsd_fill` accepts
`Edge.N`, and `catia_gsd_circ_pattern(cap_center=true, cap_curve=…)` closes the
centre of a full ring. 0.3.20 added
arguments instead of tools: a sketch support given as `origin`/`u`/`v`, edges
given as coordinates, arcs given as their two endpoints, and one plan per
several documents.

| Tool | What it gives you |
|---|---|
| `catia_run_plan` | Runs an ordered `{tool, args}` recipe in **one** call, then asserts volume / area / face / edge / vertex counts / centre of gravity. `dry_run` runs the **tools' own semantic checks**, not just the argument schemas (0.3.126) - a 2026-11-14 plan passed dry_run and then died at step 10 of 21 on `major (5.2) is shorter than minor (5.8)` after nine steps had already built geometry. `rollback: true` deletes what a failed plan had built, newest first, and reads the tree back to say which names are gone - `data.created_features` is reported whether or not you ask for it |
| `catia_measure_topology` | Face, edge and vertex counts — the cheapest guard against a part with the right volume and the wrong shape |
| `catia_set_component_transform` | Absolute placement from a 3×3 in either convention (`matrix` = `P = A·p + T`, `basis` = row i is where local axis i points) or CATIA's native 12 numbers; reads back and reports deviation, det, orthogonality **and where each local axis ended up** |
| `catia_get_extreme_point` | Exact extreme of the solid along one axis (1 um by default) by subtracting a plane's gap to it - the mesh box is a lower bound and GSD's extremum is unreadable on this build |
| `catia_freeze_assembly` | Writes every instance's pose to one JSON and restores it in one call through the verified batch path - the freeze a Fix constraint cannot be on this build (AddMonoEltCst E_FAIL, four rounds, latest 2026-12-03) |
| `catia_get_component_transform` | The same placement in both conventions, plus where local X/Y/Z point in the assembly |
| `catia_rename_component` | A readable assembly tree. `Part.Name` is read-only on V5-6R2020, so every part arrives as `Part1.1 / Part2.1 / …`; the instance name is writable |
| `catia_sketch_copy` | The "copy the profile, paste it on the next plane" step. Replays a sketch's recorded geometry into a new sketch on another plane - a main plane, a frame, or **a datum plane by name** - coordinates unchanged; redrawing by hand is what leaves two copies that are not coordinate-identical, and a loft section is sensitive to that. Refused for a sketch reopened from disk, because the record is the only source of coordinates. **The record now follows a delete** (0.3.90): measured 2026-11-09, two lines with the second deleted still left BOTH in the record, so the copy came back with twice the source's outline - the shape of a report's "2 spline(s)". A shape made of several elements (a rectangle is four lines) cannot be replayed after one side goes, so the record is dropped whole and the reply says `catia_sketch_copy` will refuse that sketch |
| `catia_sketch_strokes` | Draws a whole letter outline (or any set of polylines) in ONE call, as straight segments. A glyph is 8-20 segments and the one-element tools force one call per segment, so a 2026-11-10 report computed control points by hand for dozens of calls per letter. It does not interpolate: `catia_sketch_spline` through the same points rounds every corner - that is what turned their hand-built "A" into an omega. Each stroke that repeats its first point is closed, degenerate segments are refused before anything is drawn, and the segments are recorded as lines so `catia_sketch_copy` can replay them |
| `catia_gsd_circ_pattern` | Repeats one surface/curve N times around an axis and joins the copies in one call. **Not a CATIA GSD pattern**: this build's `HybridShapeFactory` declares 160 members and none contains "Pattern" (measured 2026-11-08), so the tree gets N-1 rotations plus a join, and the reply says so |
| `catia_gsd_plane_normal_to_curve` | Plane normal to a curve with its origin ON that curve at a fraction of its length - the tutorial's "Normal to Curve + Set Origin on Curve". A tree element, unlike the frame sketch that used to be the only way; the point's measured coordinates are reported back |
| `catia_gsd_plane_angle` | A datum plane rotated a given angle about an axis - the tutorial's 36-degree construction and the general 1/N-sector plane. A named, editable, referenceable tree element, unlike a frame sketch. The axis must LIE IN the reference plane (rotating a plane about its own normal leaves it where it was and CATIA answers with a generic failure), and the angle is in degrees |
| `catia_sheetmetal_parameters` | 0.3.133 | The sheet-metal setup, read AND written: thickness, default bend radius, K factor, corner relief. The 2026-11-03 report asked for this and got "the parameters can be read and nothing can be built from them" - which was half wrong, because it looked at `SheetMetalParameters` (read-only, one `GetThickness`) and never at `part.Parameters`, where the same values sit as ordinary parameters and `Value` IS writable. Measured on B30 2026-11-15: `线宽 2.0 -> 1.5` moved `GetThickness()` to 1.5, and the K factor needed `DIN 一般公式\Activity = False` first (it is computed by the standard's rule) - the reply names the rule it switched off. It still cannot make a wall: `SheetMetalFactory` has no `AddNew*` at all |
| `catia_new_sheetmetal` | 0.3.133 | `catia_new_part` plus the parameter set - the report's `new_sheetmetal`. It gives you a document that carries thickness / bend radius / K factor, not a partition: the geometry still has to be extruded and cut |

#### Added while building parts from a spec (39 tools)

| Tool | Version | Why it exists |
|---|---|---|
| `catia_stiffener` | 1.5.0 | Create a Part Design stiffener (rib) from an open profile sketch via `ShapeFactory.AddNewStiffener(sketch)` with configurable `thickness` (mm), `symmetric`, `mode` (`from_side` / `from_top`), and `reverse_direction`; validates positive material delta and powers CrossCAD-IR Profile 1.2.0 `rib` bidirectional support. |
| `catia_var_fillet` | 1.1.0 | Create a variable-radius edge fillet via `ShapeFactory.AddNewEdgeFilletWithVaryingRadius` using geometric `edge_anchors` (mm) and either `start_radius`+`end_radius` or `control_points` (`[{radius, ratio|point}]`). Resolves curve endpoints via `GetPointsOnCurve` and `GetPoint` so `ratio=0` always maps to the curve start and `ratio=1` to the curve end; powers CrossCAD-IR Profile 1.2 `var_fillet` lowering. |
| `catia_export_ir` | 0.13.0 | Export the active `.CATPart` (`PartBody` feature tree) or `.CATProduct` (assembly `component` nodes with canonical `row_major` SI poses, deduplicated child `parts/*.ir.json`, and 8 mapped `CATIAConstraints` → `mate.sides[]` geometric anchors) to a validated CrossCAD-IR Layer 1 graph (`units='meters'`, `source_cad='catia'`, `extrude_direction_basis='sketch_frame'`). Emits `.ir.json` + `.baseline.json` or `crosscad-package/1`. Upgraded to assembly export in 1.6.0. |
| `catia_execute_ir` | 0.12.0 | Validate, compile offline, and execute a CrossCAD-IR Layer 1 graph (`crosscad-ir/1.0`, `1.1`, `1.2`, `1.3`, `1.4`) on CATIA V5 with deterministic direction basis (`auto_flip=False`), S0/S1 rollback hard assertions, `final_reload` save/close/reopen verification (including exact `tight_bbox_mm` via `catia_get_extreme_point`), and `crosscad_ir.baseline.compare()`. Rejects invalid/GAP graphs offline (`native_called=false`). |
| `catia_resolve_face` | 0.6.0 | Resolve a canonical face fingerprint (`F:<kind>\|...` from `catia_list_faces`), `Face.N`, or a geometric selector dict back to the current `Face.N` after a rebuild; supports `alias` persistence in `face_aliases` sidecar and fails loudly with `SELECTOR_NO_MATCH` / `SELECTOR_AMBIGUOUS`. |
| `catia_resolve_edge` | 0.6.0 | Resolve an edge fingerprint (`L...` from `catia_list_edges`), `Edge.N`, or `{"length_mm": ..., "faces": [...]}` back to the current `Edge.N` after a rebuild, returning `SELECTOR_NO_MATCH` / `SELECTOR_AMBIGUOUS` when unresolved. |
| `catia_curve_on_surface` | 0.3.106 | Put a planar outline ON a curved face. This is the step seven reports named as the one structural gap: "computed on the surface" needed the surface's own equation, so the caller mapped the glyph by hand, guessed an offset, then calibrated by carving, reading removed/predicted and re-carving (one word, six ratios 0.93/1.45/1.40/1.20/1.42/1.24, three grooves deleted). Each point is snapped with `AddNewPointOnSurfaceWithReference` and the stroke is threaded into one open spline. **Measured**: an 18-point 'C' snapped from a plane 60 mm in front of a closed lofted bottle moved 26.053-26.137 mm, and `catia_surface_engrave` then removed 3.026 mm3 against a 3.042 mm3 prediction - 0.99, with no tuning. Two measured limits are in the reply: a point lands on the NEAREST part of the surface (four directions and three faces all moved the same point 26.0052 mm), and a SOLID BODY reference is refused outright |
| `catia_sketch_ellipse` | 0.3.106 | A full ellipse - centre, semi-axes, angle of the major axis - from `Factory2D.CreateClosedEllipse`. The 2026-11-11 report built a slanted handle hole out of a 28-point polyline because it believed no ellipse primitive existed; it does (37 members, read on B30), so the hole is one smooth wall instead of 28 flats |
| `catia_split_solid` | 0.3.94 | Cut a solid with a surface and keep one half (CATIA's Split), for the engraving chain a 2026-11-10 report could not finish. `ShapeFactory.AddNewSplit(surface, side)` is declared *and* works - measured on B30 before the tool was written: a 100×100×10 block cut by a plane at Z=3 gave 30000 mm³ with one side value and 70000 with the other, and the same block cut by a 400 mm extruded wall gave 70000 / 30000. Two things a caller cannot guess are in the message instead: **the cutter must divide the body completely** (a 40 mm wall on the same block fails at update, and CATIA only says "method Update failed"), and `side` means "the side the cutter's normal points to", which is why the argument is `keep='front'|'back'` and the reply prints both volumes |
| `catia_new_body` | 0.3.1 | A spec's part is often several solids. `catia_pad` used to always land in the body that was already in work, and there was no way back once work had moved past the second body |
| `catia_copy_component` | 0.3.19 | A 24-instance assembly had to be built by calling `add_component` once per instance - N isolated processes, and N peer components instead of N instances of one reference. `Products.AddComponent(ref)` does it in one call (measured: the new instance's ReferenceProduct is the same product) |
| `catia_solid_loft` | 0.3.17 | The surface route cannot make a thin solid - offsetting a 2.30 mm section by 1.27+1.27 self-intersects - and this server had claimed CATIA had no solid loft at all. `ShapeFactory.AddNewLoft` does exist: two circles gave a 18 765.8 mm³ solid in one update |
| `catia_delete_body` | 0.3.17 | `catia_delete_feature` looks inside bodies and never sees one, so an experimental body could only be emptied, never removed — a part ended up carrying nine empty bodies |
| `catia_list_bodies` | 0.3.1 | Per-body volume and face count — the only way to check a nine-solid part body by body, since `catia_get_inertia` reports just the one in work |
| `catia_boolean` | 0.3.1 | Join / cut / intersect two bodies, for the cases where the spec merges what the source kept separate |
| `catia_set_active_body` | 0.3.2 | `catia_new_body` only moves forward; this is the way back to the main body |
| `catia_set_visibility` | 0.3.2 | A GSD surface stays visible after `close_surface` and overlays the solid, so screenshots and the STL envelope describe a part that does not exist. Measured enum: `SetShow(0)` shows, `(1)` hides, `(2)` is accepted and does nothing |
| `catia_save_as_copy` | 0.3.2 | `SaveAs` is refused once a model has geometry; this saves and then copies, which is the only way to snapshot such a model |
| `catia_activate_document` | 0.3.5 | With a Part and a Product open there was no way back to the Part except closing the Product; this activates by name |
| `catia_sketch_edit` | 0.3.8 | A closed sketch was unreachable: `OpenEdition` on it works, so a wrong profile can be repaired instead of deleting the sketch and rebuilding the part |
| `catia_sketch_delete_element` | 0.3.8 | Removes one element (the wrong third line) and keeps the rest of the profile and the features built on it |
| `catia_set_part_number` | 0.3.4 | Every part cloned from a template carries `Part1`, so a 24-instance assembly of 24 distinct parts reports 24 identical part numbers and CATIA fills the screen with “零件编号 Part1 已存在”. The number, not the instance name, is what the BOM reads |
| `catia_gsd_extract` | 0.3.2 | `catia_gsd_fill` needs a boundary *curve*, and a sketch reference is rejected — without an extract there was no way to cap a lofted surface into a solid |
| `catia_gsd_boundary` | 0.3.53 | A patch with a C0 seam has to be rebuilt from its own border, and `catia_gsd_extract` cannot do it - an extract of a face returns a surface, not the wire round it. `AddNewBoundaryOfSurface` takes one argument and updates: on a 30 mm extrusion of a r=10 circle the boundary measured 125.664 mm, exactly the two circles |
| `catia_gsd_heal` | 0.3.55 | Two surfaces that do not quite meet cannot be joined (a join wants a shared edge) and cannot be lofted together. `AddNewHealing` stitches them: measured on B30 2026-11-03, two lofts 0.05 mm apart went from 48 open seam edges to 0 with merging distance 0.5, while 0.001 changed nothing. It does NOT change continuity - a 0.52 deg seam stayed 0.52 deg - and the same operator had been written off in 0.3.51 because the test never registered a body with `AddBodyToHeal` |
| `catia_gsd_fillet_surface` | 0.3.56 | 0.3.53 called this object unverified and shipped nothing. Verified on B30 2026-11-03: the one orientation pair CATIA accepts on a straight corner, `(-1,+1)`, builds a true rolling-ball fillet - on 60/90/120 deg wedges every mesh vertex sat at exactly 5.0000 mm from the axis for r=5 (min = max) and the area was 314.159 / 418.879 / 209.440 mm² = `(π − θ)·r·L`, and a floor-and-wall corner built in another direction behaved identically. The tool tries the four pairs and keeps the survivor, refuses when none survives (two disjoint cylinders: 0 of 9) and refuses when more than one does (disc + standing cylinder built two different surfaces, 573.4 and 391.3 mm²) instead of choosing for the caller |
| `catia_gsd_spine` | 0.3.56 | 0.3.53 said the typelib "names no way to give it sections". It does: `HybridShapeSpine` declares 40 members including `AddSection`, `AddGuide`, `GetNumberOfSections` and `ModifySectionCurve`, and the old probe had only looked at `dir(spine)`. Measured: sections register, `UpdateObject` succeeds with two or more (one fails), and the curve is the spine - normal to the sections, not through their centres (three parallel rings gave 40.0000 mm and did not bend for a 30 mm sideways offset; a 45° tilted ring made it a 37.9224 mm curve that leaves that axis by 7.05 mm) |
| `catia_gsd_rotate` | 0.3.60 | A five-lobe bottle base is one lobe plus four rotations of 72°, and there was no way to rotate a surface at all - `catia_circ_pattern` is a Part Design feature and wants a solid - so the lobe was REBUILT five times, once per position, which is four extra constructions of the same geometry and a shape whose positions could not be moved later. `AddNewRotate(element, axis, angle)` was in the typelib the whole time. Measured on B30 2026-11-04: a cylinder whose axis sits at (20,0) rotated +90° about z lands at (0,20), so the sign is counter-clockwise by the right-hand rule, and the original stays |
| `catia_gsd_translate` | 0.3.60 | Same gap, same run. `AddNewTranslate(element, direction, distance)` measured on the same day: a cylinder spanning z 0..20 moved 30 mm along +z spans 30..50 and no longer meets z=0. The direction must be the Direction OBJECT, not a Reference - passing the reference raises “type mismatch, argument 2” - while `AddNewRotate` takes a Reference to an axis line, so the two members of one family disagree and neither argument kind is guessed |
| `catia_shape_audit` | 0.3.99 | A five-lug bottle base reproduced a tutorial to within 3.15 % of its volume, with the wall thickness matching to 0.0001 mm, and the shape was still wrong - and the tutorial's own appendix describes eight earlier versions that passed every such check. Volume and area cannot see a shape; r(theta) can: bins every mesh vertex by angle and reports the amplitude, the peak angles and whether N repeats agree |
| `catia_text_strokes` | 0.3.103 | Text into a sketch, from a font that ships with the server. `Factory2D` has no `CreateText` (37 members, measured 2026-11-10), so a glyph can only be geometry; `catia_sketch_strokes` already took a whole outline, and what was missing was the outlines. The face is **Hershey simplex**, single-line - one stroke per stem, because a 0.4 mm groove cannot resolve two walls of the same stem and comes out as one ragged slot. `height` is the cap height; a character with no glyph is skipped and named rather than drawn as a box. **Any script Hershey does not cover - CJK, accented letters - comes from a REAL FONT'S OUTLINES** (0.3.120): a TrueType reader inside this package, no extra dependency, found automatically on Windows/macOS/Linux or named with `font_path`. Those are closed contours, so they pad and pocket as a profile (the reply says so, and `catia_close_sketch` reports such a sketch as a profile rather than as lettering); a stem then has two walls, so a 0.4 mm groove down its middle cuts both. Measured on B30 2026-11-14: `中文` at height 8 is 5 closed contours over 321 segments, and a 2 mm pad over them measures 107.47 mm3. **Then the caller meets this**: engraving a glyph *through a projection* refuses a parameter point depending on how much of it lands - the same `'O'` failed at 81.4 % and passed at 57.2 %, 9 of 12 letters passing at their default placement. The reason is not confirmed; the numbers are in `catia_diagnose`'s ceilings, and the reply repeats them |
| `catia_helix` | 0.3.195 | A helix as a GSD curve (2026-12-16 report, P0-1): the M6x0.25 thread wanted `F 螺旋线` and no tool in the 162 could make a path to sweep a thread profile along. `HybridShapeFactory.AddNewHelix(axis, invert, start, pitch, height, clockwise, startAngle, taperAngle, taperOutward)` from the typelib; measured B30 2026-12-16: R3, pitch 0.75, height 4.5 -> 113.1868 mm = sqrt((2πR)²+pitch²)x6. Give pitch or turns (never both), axis/center/start_angle, handedness via clockwise/invert_axis |
| `catia_sweep_cut` | 0.3.195 | Sweep a closed profile along a guide and subtract the solid: GSD sweep -> CloseSurface -> boolean remove. Part Design Rib/Slot answer 'type mismatch' for a GSD centre curve on this build (measured 2026-12-16: AddNewSlot/AddNewRib with a GSD line or helix), so the cut goes this way. A multi-line sketch is not ONE curve (a 3-line triangle sketch failed UpdateObject), so `profile_points=[[x,y,z],...]` builds the polygon and joins it for you; measured on a 20x20x8 block with an R3 helix: 3200.0 -> 3150.49 mm3 |
| `catia_sketch_gear` | 0.10.0 | Draw a closed, strictly CCW involute spur gear contour (plus optional concentric `bore_diameter_mm`) in the active 2D sketch via pure-math `catia_mcp/gear_math.py` (zero COM reads). Supports `module_mm`, `teeth`, `pressure_angle_deg`, `profile_shift`, `backlash_mm`, `rotation_deg`, `flank_samples`, `addendum_factor`, and `dedendum_factor`; returns exact pitch/base/tip/root diameters and `net_area_mm2`. Live B30 meshing pair (`m=2.5, z=14, a=35.000 mm, backlash=0.08 mm`): zero gear-to-gear interference with `0.0819 mm` measured clearance |
| `catia_add_assembly_constraint` | 0.11.0 | Create verified CATIA V5 assembly constraints via `Product.CreateReferenceFromName` + corrected `CatConstraintType` codes (`fix(0)`, `offset(1)`, `coincidence(2)`, `concentric(2+Axis:())`, `tangent(4)`, `angle(6)`, `parallel(8)`, `perpendicular(11)`, `contact(20)`), verified on B30 SP0 & B32 SP6 including nested sub-assembly siblings (`owner.ReferenceProduct.Connections`) and save/reopen persistence. Reads back `Status`, `Orientation`, `Dimension.Value`, and solved pose (warning on B30/B32 opposite-sign angle convention). Set `CATIA_MCP_ASSEMBLY_CONSTRAINTS=off` to opt out |
| `catia_probe_assembly_dofs` | 1.15.0 | Run a live 6-DOF perturbation probe (`translation_x/y/z`, `rotation_x/y/z`) on an assembly component (top-level or nested `subassembly` / `SUB/PART` path) via VBScript `GetComponents`/`SetComponents`/`Move.Apply`, optionally suppressing one constraint during the probe and restoring both constraint activation and pose in `finally` |
| `catia_inspect_editable_parameters` | 1.15.0 | Read-only cold-start inspector for `.CATPart` parameters (value kind, unit, feature hint, `driven_by`, `editable`, `is_system`), formula relations, and `UNBOUND_OFFSET_PLANE` associativity risks, plus recursive `.CATProduct` constraint (`scope_path::name`), component, pose, and subassembly enumeration |
| `catia_l4_edit_parameter` | 1.15.0 | Guarded L4 in-place editor for CATPart parameters and CATProduct constraint dimensions (including nested `subassembly` scopes and atomic multi-parameter `edits=[...]`): enforces `NotFound`/`MultipleCandidates`/`ConflictingIdentities`/`FormulaDriven` pre-write guards (`write_called=false`), coerces integer counts, discards dirty docs on regen failure (saving dirty subassemblies & closing parent-before-child), optionally reloads with SHA-256 + inertia/`component_poses`, and flags `L4_STALE_REGEN` or `L4_SILENT_LOSS` |
| `catia_check_surface` | 0.3.51 | A surface task's acceptance criteria were "check with zebra stripes that the valley is smooth", and CATIA V5 gives automation no zebra, no curvature comb and no Match object (measured: the viewer answers `RenderingMode` and returns an unresolvable attribute for `Zebra` / `EnvironmentMapping` / `AnalysisMode`). The mesh can answer it anyway: the dihedral angle across every interior edge, so a G0 fold reads as degrees instead of needing a picture |

### Fixed (latent upstream bugs, reproduced on a live V5-6R2020 B30 session)

| Defect | Effect upstream |
|---|---|
| `Position.GetComponents` never fills a Python list (SAFEARRAY out-param does not marshal through late-bound IDispatch) | `catia_move_component` wrote twelve zeros back and **erased the component's rotation**; `catia_list_components` reported every component at `(0, 0, 0)` |
| `doc.Part` / `doc.Product` raise `AttributeError: <unknown>.Part` on a gen_py-typed document | `catia_new_part` and every measurement failed depending on cache state |
| `SaveAs` leaves a modal dialog open, freezing the serial STA worker | Documented upstream as a runtime *limit* ("close the dialog yourself") — but the worker thread that would close it is the blocked one |
| `Topology.Edge` on a body also returns the consumed sketch's lines | A 40×20×10 box counted **16 edges / 12 vertices** instead of 12 / 8 |
| `catia_shaft` / `catia_groove` called `AddNewShaft(sketch)` and assigned `FirstAngle = angle` | The feature could never be updated (E_FAIL), so **no turned part could be built at all** — piston, cylinder-head cover and front cover had no other route |
| `catia_hole` with a finite depth reported success while cutting nothing | The depth is stored on `BottomLimit` but not applied on B30; the tree carried a dead feature that poisoned every later measurement |
| `catia_hole` ignored where the profile was drawn | `AddNewHoleFromSketch` takes the bore's axis from a **point** in the sketch, so a sketch holding one circle was drilled at the sketch origin: circles at (0, 0) and (10, 0) produced bit-identical parts, and a circle outside the material drilled through its middle. The removed volume stayed exactly `pi*r^2*h`, so nothing could see it |

| `catia_hole` with `threaded` set wrote `ThreadingMode = 1`, commented `# catThreaded` | `CatHoleThreadingMode` is **0 = threaded, 1 = smooth**, and 1 is also what a hole in a fresh part already carries - so the write was a no-op on a property nothing read back, and **every hole asked for as threaded since 0.3.0 was smooth** while the reply said it was created. Feature names do not differ (both `孔.1`), so nothing downstream could see it. A hole also **inherits the mode of the hole before it**, so `threaded: false` has to be written as well |
| `catia_sketch_constraint` passed `geometry_index_1` straight to `CreateReferenceFromObject` | `GeometricElements` item 1 is the sketch's **absolute axis**, not the first thing the caller drew (`绝对轴` at 1, `直线.1` at 2). So "my first line" = 1 landed on the axis and CATIA answered a bare `方法 AddMonoEltCst 失败`, a message that names neither. The delete path had refused index 1 for releases; the constraint path had not |

The fixes: reads go through `SystemService.Evaluate` (the same route that fixed
`GetCOG` upstream in 0.2.2); `connection.part_of()` retries via
`dynamic.Dispatch`; `dialogs.py` removes a pre-existing target, retries, and runs
a watchdog thread that answers `#32770` message boxes **while the COM call is in
flight**; topology counts filter `Selection_Wire*` elements. Revolution now goes
through `AddNewShaftFromRef` + `SetProfileElement` + `RevoluteAxis` with
`FirstAngle.Value`, and every cut is measured before it is reported.

### Modelling a written spec: the arguments that were missing

| Argument | Why a spec needs it |
|---|---|
| `catia_create_sketch` → `offset`, or `{"type": "offset", "base", "distance"}` | A spec says "on the z=530 face". Only three datum planes existed, so most features of a real part could not be placed. The offset plane is inserted **into the body** — `AddNewPad` rejects a sketch whose support lives in a geometrical set |
| `catia_create_sketch` → `{"type": "face", "index"}` | For a face that is not parallel to a datum plane. Sketches on a face use **that face's own coordinate frame**, which cannot be read back through automation — prefer the offset form whenever the face is axis-aligned |
| `catia_create_sketch` → `{"type": "frame", "origin", "u", "v"}` | The way specs actually describe an inclined sketch: "O=(17.525, 185.862, 0), u=(0.995584, -0.093875, 0), v=-Z". The datum plane is built through the origin with H = `u` and V = `v`, so the numbers can be typed in unchanged. Without it, ten steps of a 2026-10-25 report could not be modelled at all (8 grooves at 5.39°, 2 faces at 14.04°) |
| `catia_sketch_arc` → `p1`, `p2`, `direction` | Reverse-engineered data gives "centre, R, (x1,y1) -> (x2,y2)" and no angles. Converting by hand is what turns the one 240° major arc of 236 into a 120° minor one. Every arc reply now also states its swept angle |
| `catia_sketch_line` → `construction` | A revolution axis or reference geometry that must not join the profile |
| `catia_pocket` / `catia_hole` → `through_all` | CATIA's "up to last": the cut finds its own extent instead of you guessing a depth taller than the part |
| `catia_shaft` / `catia_groove` → `axis` (`horizontal`/`vertical`) | Which of the sketch's two absolute axes to revolve about. A construction line is accepted by the property setter and then rejected at update time, so it is not offered |
| `catia_fillet` / `catia_chamfer` → `edge_anchors` (+ `anchor_tol`) | The other half of a spec: "fillet R2.5 on the edge at (0, 65, -20)". Each anchor is matched to the edge whose minimum distance to it is smallest, and the reply states the edge name and the distance — an anchor that matches nothing, or two edges equally well, is refused instead of filleting the wrong one |
| `catia_list_edges` → `coords: true` | Adds `point_on_edge` — a coordinate that lies ON the edge (the midpoint for a straight edge, measured) — which is both the value to feed back as an anchor and the thing to compare with a spec sheet |
| `catia_list_edges` → `samples: N` (0.3.131) | N points spread along each edge, so the curve can be REBUILT instead of only located: measured on B30, five points on a 40 mm edge land exactly 10.000 mm apart, and 18/18 edges of a filleted plate accept one (arcs included). A CLOSED rim refuses — a hole's rim, 0/2 on a padded circle — and that edge says so with `samples_unavailable` instead of inventing a point |
| `catia_screenshot` → `zoom` (0.3.131) | 2.0 = twice as close. There is no `crop` on this build (no capture region, and no image decoder in this server); this writes `Viewpoint3D.Zoom`, which is writable and reads back exactly, and puts the camera's zoom back afterwards |

Details, measurements and caveats: **[`FORK.md`](FORK.md)** (Chinese).

### A GSD write moves the in-work object, and fillets then fail for no reason

Any HybridShapeFactory write (a circle, a point, a loft) leaves CATIA's
`Part.InWorkObject` on the geometrical set. A Part Design factory called in that
state answers a bare `E_FAIL` — `AddNewSolidEdgeFilletWithConstantRadius 失败` —
about a perfectly good edge, and the message names nothing useful. Until 0.3.41
this made `catia_fillet(edge_anchors=...)` fail permanently in any document that
had ever touched a GSD tool, while `edge_name='Edge.1'` on the same edge worked:
the anchor path creates a scratch point set to measure distances, and creating
that set is itself a HybridBody write. It now hands the body back when the set is
deleted, and the rollback path (`_safe_update`) no longer raises `NameError`
instead of saying the feature was removed again.

### Fillets on a real part: the edges move

`Edge.N` is an enumeration position, not an identity — every feature that
changes the topology renumbers it. A part with 17 fillets therefore used to need
"fillet one, re-list all 67 edges, fillet the next": 7 listings of ~50 000
characters and 34 calls.

`catia_list_edges` now hands out a **fingerprint** instead, built from the faces
that bound the edge and its length, and `catia_fillet` / `catia_chamfer` resolve
it when the call runs:

```jsonc
{"tool": "catia_fillet", "args": {"radius": 2.54, "edge_names": [
  "L39.8982|Pad.6;1|Pad.6;0",        // paste back what the listing printed
  {"length_mm": 17.6112, "faces": ["Pad.6;2", "Sketch.7;2"]}
]}}
```

Faces decide the match and the length only breaks ties, because a neighbouring
fillet legitimately shortens an edge (measured: 17.6112 → 9.8429 mm while the
bounding faces stayed the same). The listing also filters (`min_length`,
`max_length`, `faces`) and pages (`offset`, `limit`), and `include_nls: false`
keeps the reply small.

### Rounding every edge: the feature reference never built

Omitting `edge_name` used to pass a Reference to the last feature into
`AddNewSolidEdgeFilletWithConstantRadius` and call that "all edges of the last
feature". Measured on B30, that call fails **at construction** on a 2-edge
cylinder, a 12-edge rectangle, a 54-edge polyline and a 246-edge polyline — and
the failure arrives as a bare `COM_ERROR` naming no edge, which is what a
2026-11-11 report hit twice. Four controlled cells rule out the arguments:
feature reference versus whole body, propagation 0 versus 1, four failures.
`AddNewChamfer` behaves the same, measured separately because it is a different
method.

Both tools now **enumerate the body's edges** and build one feature per edge, so
the reply can name what took and what did not:

```text
Every edge of '零件几何体' (12 edge(s)): …
Fillet R1.5: 4/12 edge(s) done (Edge.1 …, Edge.2 …) [applied Edge.1@R1.5, …].
Rejected: Edge.3 (L80.0000|Sketch.1;3|Pad.1;2) -> rebuild failed: …
```

**Four out of twelve is not a radius problem**, and this is the number worth
knowing before trying smaller radii: on an 80×40×20 box at all 12 edges,
R0.25 / 0.5 / 1.0 / 1.5 / 3.0 each took the *same four* 40 mm edges and removed
2.1460 / 8.5841 / 34.3363 / 77.2567 / 309.0266 mm³ — every one exactly
`4·40·(R² − πR²/4)`. The eight that refused are not short (the shortest edge is
20 mm, and `2·R` is 3 mm); edges that share a vertex fight over the same
material. A retry costs a rebuild and a feature per edge — about 0.6 s for an edge
that takes and more for one that refuses — so `max_edges` (default 200) bounds it,
and above that the batch runs once and the reply says which number it stopped at.
**The batch is not the cheap option**: on the 381-edge part from the 2026-11-11
report it took 186 s and rounded nothing, which is why the reply now puts the
short-edge count *before* that paragraph.

What a real outline does to this, measured 2026-11-12 on that same part
(`SiphonBottle.CATPart`: 2 features, 129 faces, 67 278.8 mm³ — and **381 edges**,
which is three times the face count):

| request | took | time | left |
|---|---|---|---|
| R1.5, default `max_edges` | **0 / 381** | 186 s (batch only) | 2 shapes |
| R0.25, `max_edges=400` | **101 / 381** | 458 s | 103 shapes, −3.73 mm³ |

At R0.25 every edge is longer than `2·R`, so length is not what stops it — the
corners are. A 381-edge outline cannot be rounded by picking a radius; it has to
lose corners first (draw the curved stretches as arcs with `catia_sketch_profile`
instead of faceting them into 100 points).


Two related defaults: `propagation` defaults to `none`, so one picked edge is one
fillet instead of its whole tangent chain, and a batch whose rebuild fails is
retried one edge at a time rather than lost.

When the source gives coordinates instead of edge names, skip the listing
entirely:

```jsonc
{"tool": "catia_fillet", "args": {"radius": 2.5,
  "edge_anchors": [[0, 65, -20], [50, 65, -20]], "anchor_tol": 0.5}}
// -> Fillet R2.5: 2/2 edge(s) done [applied Edge.6@R2.5, Edge.9@R2.5]
//    Edge anchors: Anchor [0.0, 65.0, -20.0] -> Edge.6 @ 0.0000 mm; ...
```

`Measurable.GetMinimumDistance` takes a **point reference** — it rejects a
Measurable with "type mismatch" — so the anchors are turned into scratch points
in a temporary geometrical set that is deleted before the reply. An anchor that
lands beyond `anchor_tol`, or exactly where two edges meet, is refused with the
candidates and their distances: a fillet on the wrong edge is a perfectly legal
feature nobody asked for.

Every bad anchor is listed at once, and `on_anchor_miss: "skip"` fillets the ones
that do match while reporting the rest — a 20-row coordinate table should not
cost 20 round trips because one row is wrong:

```jsonc
{"tool": "catia_fillet", "args": {"radius": 0.5, "on_anchor_miss": "skip",
  "edge_anchors": [[0, 5, 4], [999, 999, 999]]}}
// -> Fillet R0.5: 1/1 edge(s) done [applied Edge.1@R0.5]
//    Edge anchors: Anchor [0, 5, 4] -> Edge.1 @ 0.0000 mm;
//    SKIPPED (on_anchor_miss='skip'): 1 anchor(s) beyond anchor_tol=0.5:
//    [999, 999, 999] is 1710.727 mm from the nearest edge (Edge.3, L20.0).
```

### A hole goes where the profile is

CATIA's `Hole` takes the bore's axis from a **point** in the sketch, not from the
circle's centre, so `catia_hole` on a sketch holding one circle drilled at the
sketch origin — six positions, one bore, and the volume matched `pi*r^2*h` every
time. Three things changed:

* A construction point is added **at the circle's centre** before the feature is
  built when the sketch was drawn in this session and holds no point, and the reply
  says so. A point that is *away* from the circle is refused before anything is
  created, with the distance: "holds a point at (0, 0) and a circle centred at
  (10, 0), 10.000 mm apart … Nothing was created."
* The bore is **verified after the cut**, not before it: the centroid of the
  removed material is recovered from the volume and centre-of-gravity readings
  (`V0·G0 − V1·G1 = v·g`), compared with the profile in the sketch plane, and a
  bore that missed is deleted and reported — the one failure mode a volume check
  cannot see. Above 500× amplification (a nick in a heavy part) the check declines
  to accuse instead of inventing an error.
* `depth` is measured **from the sketch plane**. With the sketch on an offset
  datum plane, `depth 5` in a 20 mm block drills 15 mm; the reply converts the
  removed volume into the length it drilled and says which datum it used. There is
  no `reverse` argument because `Hole` exposes no direction property
  (`DirectionOrientation` raises on B30) — a bore that removes nothing on the far
  side of the sketch plane is reported as such, with `through_all` or a sketch on
  the face as the way out.

### A rollback that takes the sketch puts it back

A punch consumes its input sketch, and whether CATIA removes it with the failed
node depends on the document's history — so after `NO_MATERIAL` the same call left
the sketch in place once and gone twice, and a retry answered `SKETCH_NOT_FOUND`
(0.3.30 disclosed this; 0.3.31 closes it). The sketch is now re-created from this
session's own drawing record — same plane, same drawing calls — and the old name is
aliased to the new one:

```text
... It has been re-created from its recorded definition as '草图.3' (same plane,
same drawing calls), and '草图.2' now resolves to it, so retrying the same call
works and nothing else in the part changed.
```

`NO_MATERIAL` therefore always means "the sketch is still there". Measured on B30:
after a failed pad, the retry with the **old** name answered `NO_MATERIAL` again;
a second rollback rebuilt 草图.3 as 草图.4. When the record cannot reproduce the
sketch — a reopened file, a support that is not a datum plane, an arc whose start
angle is not in the record — the message says which of those it is instead of
leaving a sketch-shaped hole.

0.3.32 makes the name mean the same thing everywhere. Every rebuild **re-points**
the entries that pointed at the sketch CATIA took, so three rollbacks leave one
alias (`草图.2 → 草图.5`) rather than a chain that dies on the third retry; the
alias is resolved by the read and edit tools too, not only by Part Design; and it
shows in the places a caller looks for "is my sketch still there":

```text
catia_sketch_get_geometry {sketch_name: "草图.2"}
  -> {"sketch": "草图.5", "found": "by alias '草图.5'", "elements": [...]}

catia_list_features        -> sketches: [{"name": "草图.6",
                               "aliases": ["草图.2", "草图.3", "草图.4", "草图.5"]}]
catia_pad {sketch_name: "草图.99"}
  -> No sketch named '草图.99'. Available: 草图.1, 草图.6 (alias: 草图.2, 草图.3,
     草图.4, 草图.5).
```

The rebuild's own reply also repeats what the sketch held (`It held: rectangle
(-10, -5) .. (10, 5) on plane 'xy' at offset 0`), so the profile is visible even to
a caller that never asks again.

Every tool that takes a sketch name resolves it that way — Part Design, the
sketcher's read/edit calls, GSD's `element=` (measured: `catia_gsd_spline
{element: "草图.2"}` answered "No outline recorded" before 0.3.33 and returns the
4 corners as "草图.2 (rebuilt as 草图.3)" after) and a loft section. And the error
messages are checked against the tool list: every `catia_*` name in a message has
to be a tool this server actually serves, because three of them used to send the
caller to `catia_list_sketches`, which does not exist.


### A pad that adds nothing tries the other side

`catia_pad` now behaves the way `catia_pocket` has since 0.3.4: if the requested
direction grows no material, the same feature is flipped and re-measured, and a
flip that works is kept and reported rather than turned into a diagnosis.

```jsonc
{"tool": "catia_pad", "args": {"height": 40}}   // sketch sits on the bottom face
// -> Pad created: 40.000 mm (reverse). Feature: '凸台.2'
//    Volume 96000.0 -> 100000.0 mm3 (delta +4000.0).
//    (direction auto-flipped to reach material: ...)
```

The failure path no longer builds a second pad to answer "is the direction the
problem?" — that probe was built from a sketch the failed pad had already
consumed, so it answered "nothing either way" for a direction that works, and
removing it deleted the caller's sketch. The same node is flipped instead, and
the reply says whether the sketch survived.

---

### Measuring an assembly without owning ActiveDocument

Two clients can drive one CATIA, and `ActiveDocument` is theirs to change between
your calls. Everything that can name its target should:

```jsonc
{"tool": "catia_get_bounding_box",
 "args": {"document": "M113_asm.CATProduct"}}          // include_curved defaults to true
// -> {"document": "M113_asm.CATProduct", "part_boxes": 28,
//     "part_boxes_by_vertices": 26, "part_boxes_by_mesh": 2, "complete": true,
//     "mesh_fallback": ["P09_cam_lens_body"], "mesh_fallback_instances": 6,
//     "bounds": "mixed: 6 instance(s) …",
//     "instances": {"total": 70, "measured": 70, "skipped": 0},
//     "components": [{"component": "P03_prop", "min": {…}, "max": {…},
//                     "dimensions": {…}, "source": "vertices"}, …],
//     "parts": [{"part": "P03_prop", "source": "vertices", "instances": 10,
//                "vertices_used": 64, "cells_scanned": 214,
//                "points_route": "batched", …}, …]}
```

The world box is arithmetic on each component's placement, so it never needed the
assembly to be active. Each PART is bounded once and only the placement repeated —
70 instances of 28 parts is 28 boxes, not 70. The cost counters (`vertices_used`,
`cells_scanned`, `nls_chars`, `points_route`) are per PART and are published once
in `parts`, not on every instance entry; `cells_scanned` counts CATIA topology
cells before construction geometry was filtered, and the per-part time is dominated
by that filter, not by the vertices. `nls_chars` is the total length of the NLS
paths that filter read (one per cell): a **size** indicator for how much
construction geometry a part carries, not a cost predictor — on 26 parts of one
model `nls/cell` varied 1.31× while `ms/cell` varied 5.49× (r = 0.34), and the part
with the longest paths was the fastest. `component='P24.1'` reads one placement,
not seventy.

A part with no vertex at any extremum (a fully curved part) cannot be bounded by a
vertex sweep. It is bounded from its STL mesh instead — `include_curved: false`
turns that off and reports those instances in `skipped` — and its entry says
`source: "mesh_fallback"` with `mesh_vertices`. **Every mesh vertex is transformed
by the instance's placement**, not the local box's two corners: a diagonal rotated
by 34° is a line with almost no extent across it, which made a disc report
±100.29 / ±21.32 where the truth is ±72.5 / ±72.5 (fixed 2026-10-26; the entry now
matches an independent cloud rotation to 0.00003 mm, while the 8-corner box of a
round part is 2–4 mm too big). A mesh box chords curved faces, so `bounds` says
"mixed: N instance(s) are bounded from their mesh" rather than claiming an exact
envelope. Measured on a 24-instance drone assembly: `complete: true`, 11 of 24
instances from the mesh, 106.8 s.

The STL export behind that route runs with `DisplayFileAlerts` off — on B32 it
otherwise puts up a modal "另存为" that, unanswered, holds the call for 89 s.

### What an exact box costs

The vertex route reads one topology cell at a time, so its price is set by the
*cell* count, not the vertex count — a 16-vertex plate can still have hundreds of
cells. Since 0.3.31 that read happens **inside CATIA**: one `SystemService.Evaluate`
call enumerates the selection, drops the construction cells by their NLS name and
returns the coordinates, instead of a Python→COM round trip per cell (measured:
**827 ms one-call vs 1134 ms per-cell, −27 %**, identical boxes — `sweep_route`
says which one ran, and a build that refuses CATScript still falls back to the
per-cell reader). **And the per-cell cost depends on the session, not only on the
part.** The same 70-instance assembly measured three times in one session:

| call, same session, same `method` | time | per cell |
|---|---|---|
| 1st | **194.7 s** | 53.7 ms (26 vertex parts) |
| 2nd | **41.4 s** | 10.6 ms |
| 3rd | **41.5 s** | 10.6 ms |

`cells_scanned`, `vertices_used` and `nls_chars` were **identical** all three
times, so the work is the same — the first pass pays CATIA's own setup for each
part. Warm the fit is `≈ 200 ms + 3–5 ms × cells` after 0.3.31's one-call sweep
(3.2 ms/cell on 0.3.32's session, 3.8–4.9 on 0.3.34's, 9.5 before the sweep); cold
it is 16–90 ms/cell and grows with the part. **Read these as ranges, not
constants** — the same model moved 4.65× → 7.6× → 7.24× in three versions with the
same geometry, and a single number quoted in a docstring reads as a promise the
next measurement can only break. Every
number in this section that was measured as "one part by name" is a COLD number,
and reading it as a property of the part is what made an earlier release claim
`17–93 ms per cell` as the model. `parts[].first_measure`, `parts[].cold_reason`,
`regime` and `session_first_parts` say which regime a call ran in; compare `elapsed_ms` across
sessions only with that in view.

The 0.3.32 acceptance run on the same model measured **cold 173 s, warm 22.9 s**
— the warm side had been cut in half, so the ratio *grew* to 7.6×; 0.3.33 measured
**183 s cold / 25.2–26.0 s warm (7.24×)** on the same model, and 0.3.34's cold note
quotes the range plus that call's own `parts_ms`/`overhead_ms` instead of any
constant. That is why the
cold pass is now something you can **schedule** rather than something that happens
to you: `catia_get_bounding_box {warm_up: true}` runs the same measurement, throws
the geometry away and returns what it cost, so the next call that needs the box is
warm (`session_first_parts: 0`). There is no cheaper warm-up: CATIA's first-read setup *is*
the work, and a per-part vertex box cannot be cached from a `(size, mtime)` the way
a mesh box is — the mesh box describes a file, the vertex box describes the live
part, which may hold edits that were never saved.

| call | time |
|---|---|
| one part, 24 cells / 16 vertices | ~0.3–0.5 s warm, ~0.5–1.5 s cold |
| one part, 535 cells / 335 vertices (B30) | 5.9 s warm / 36.1 s cold |
| one part, 1 207 cells (acceptance model, B32) | 11.4 s warm / 84 s cold |
| one part, 504 cells (same model, B32) | 5.0 s warm / 47 s cold |
| 24 instances / 11 parts (drone), warm | 94.4 s |
| the same call right after opening the assembly | 130.0 s (1.38×) |
| the same call again, same session (mesh boxes reused) | **16.0 s (8.1×)** |
| 70 instances / 28 parts (acceptance model) | **173–183 s cold / 23–26 s warm** |

Three things dominate, and none of them is "one fixed cost per part":

* **Cold vs warm is the biggest single factor.** 173 → 23 s (−87 %) with
  every work counter unchanged. The gap is per PART and it disappears once that
  part has been touched: `P05` 80.0 s cold / 11.4 s warm (7.0×), `P01` 45.5 /
  5.0 s (9.2×), a 12-cell plate 0.33 s warm. It is not "less work" and not the
  assembly layer — `overhead_ms` says how much of the call no part owns, and it was
  identical cold and warm.
* **Cost concentrates in a few parts — in both regimes.** Cold: `P05` 80.0 s
  (41 %), `P01` 45.5 s, `P07` 15.0 s, `P02` 12.2 s. Warm: `P05` 11.4 s (27 %),
  `P01` 5.0 s, `P02` 2.9 s, `P07` 2.2 s. `elapsed_ms` in `parts` is what makes
  that visible, and `first_measure` is what makes it honest.
* **The mesh fallback costs more than the vertex work when the assembly has curved
  parts.** Parts bounded from STL are in context, so each one is copied to a temp
  file, opened, updated, exported and closed: 12–17 s per part, unchanged by
  warming, and independent of the mesh size. They are now reused from that file's
  identity (path, size, mtime) — that saves one export per curved part (in the
  drone assembly, 5 parts ≈ 74 s), which is why a second call there costs 16 s
  instead of 94 s. In the 70-instance model only 2 of 28 parts are curved, so the
  saving is ~10 s (4.6 %), not a step change. The cache belongs to the copy route,
  and the copy route is what runs when the part has no window of its own — the test
  is whether activating it changes `ActiveDocument`. A part that does change it is
  exported in place and never cached, because its loaded state may hold unsaved
  edits that no file identity can describe; `catia_open_document` cannot put an
  already-loaded component into that state (it activates it instead). If you only
  need `complete: true`, `include_curved: false` is cheaper still and lists those
  instances in `skipped` instead.
* **The "two tiers" were the cold/warm split in disguise.** Every part sat at
  either 17–31 ms/cell or 66–92 ms/cell in one cold pass, and cell count could not
  separate them (`P27` 246 cells at 30.5 vs `P07` 239 at 66.4; `P31`/`P30` both 12
  cells at 34.2 vs 64.7). Warm, the same pairs read 9.1 vs 9.4 and 28.1 vs 30.5 —
  the factor was the first-touch cost, not the geometry. A per-cell figure is
  therefore only meaningful with the regime it came from.
* **Do not use a small part's ~400 ms as a regression baseline.** In that model
  twelve-cell parts sat at 398–424 ms, but `P30` was 776 ms, `P20` 732 ms and `P24`
  635 ms — per-part jitter of +20 % to +90 % on a field that reads like a constant.
* **The most expensive item may not be in `parts` at all.** Adding up
  `parts[].elapsed_ms` to find "the one part that eats the call" was working with
  76.4 % of the number: on the 70-instance model the difference was 5 394.6 ms
  (23.6 % of a warm call), larger than the most expensive part in the table, and it
  appeared nowhere. Every reply now carries `parts_ms`, `overhead_ms` and
  `overhead_breakdown` (`components_doc_ms` / `walk_other_ms` / `report_ms`). On a
  5-instance product measured here: total 1 308.1 ms, `parts_ms` 856.8,
  `overhead_ms` 451.3, of which `components_doc_ms` **413.3** — so the residual is
  dominated by one read of the component tree, not by per-part bookkeeping, which
  is also why it is identical cold and warm.
* **That read was one COM call per instance, and it is not any more.** On the
  70-instance model `components_doc_ms` was 5 036 of 5 563 ms (90.5 % of the whole
  overhead block) — seventy `Evaluate` calls for twelve numbers each, 86 ms apiece
  when timed directly. Since 0.3.34 the unfiltered path reads every child's pose in
  **one** script call (`batch_positions`, with a status byte per instance so a
  refused pose falls back to the per-component reader instead of reporting zeros).
  Measured on B30 with 10 instances: `components_doc_ms` 866 / 851 / 868 ms →
  **267 / 253 / 205 ms**; one instance is unchanged (95 → 101 ms) because there is
  nothing to batch. A narrowed call (`component=...`) still reads exactly one pose
  — batching all of them would bring back the 5.8 s entry fee 0.3.26 removed.
  `poses_route` has three values, one per thing that can happen: `one_call` (the
  whole assembly in one script call), `per_component` (this build refused the
  script, so it fell back to a round trip each) and `single` (the call was
  narrowed). The third one exists because "the key is missing" is not an answer a
  caller can branch on — the same rule `sweep_route: mesh` follows.

### Two documents, one name

`document=` used to return on the first name match, and its own docstring said
why: *"A name is unambiguous."* It is not, and this server is what makes it
ambiguous — `catia_new_part(name=…)` sets the part number, CATIA names the
document after it, so creating a part under a name that is already open leaves
**two documents called `DUP35.CATPart`**:

```
catia_new_part({name: "DUP35", file_path: "…/DUP35.CATPart"}) → pad 40 → 16000 mm³, saved
catia_new_part({name: "DUP35"})                              → pad 60 → 24000 mm³, unsaved

catia_get_inertia({})                              → 24000   ✔ the document in front
catia_get_inertia({document: "DUP35.CATPart"})     → 16000   ✘ the other model
                                                     and the reply says document: "DUP35.CATPart"
```

No error, no hint, a plausible number — the reporter nearly filed it as a
regression of the 0.3.28 sub-assembly work. A name that means two models is worse
than a name that matches none.

Resolution is one function on the connection (`resolve_document`) and it collects
**every** match:

| step | result |
|---|---|
| the argument matches one document's full path | that document — the path is the only thing that tells two same-named copies apart (`catia_list_documents` prints it) |
| exactly one document matches by name or stem | that document |
| more than one | `DOCUMENT_NAME_AMBIGUOUS`, `modified: false`, and `data.candidates` with each copy's `document`, `path`, `active`, `saved` |
| none | `DOCUMENT_NOT_FOUND`, listing what is open |

```json
{"ok": false, "code": "DOCUMENT_NAME_AMBIGUOUS",
 "message": "'v36_dup.CATPart' matches 2 open documents: 'v36_dup.CATPart' at
             'F:\\cat_bench\\v36_dup.CATPart'; 'v36_dup.CATPart' (never saved - no
             path to name it by) (active). This call did NOT pick one …",
 "data": {"candidates": [
   {"document": "v36_dup.CATPart", "path": "F:\\cat_bench\\v36_dup.CATPart",
    "active": false, "saved": true},
   {"document": "v36_dup.CATPart", "path": null, "active": true, "saved": false}]}}
```

The tools that can create the situation say so when it happens:
`catia_new_part` / `catia_new_product` append "⚠ Another open document is already
called 'DUP35.CATPart' … `document='<name>'` is ambiguous and this server refuses
it with `DOCUMENT_NAME_AMBIGUOUS` instead of picking one", `catia_activate_document`
says it activated the first of N, and `catia_list_documents` marks each duplicated
entry with `name_shared_by`.

A document can be both a component of an open assembly and one of two copies with
the same name, and until 0.3.38 that entry carried two notes glued with a space —
one advising `document='<name>'`, the next refusing it:

```
… open it with catia_open_document (or measure it by name with document=) 2 open
documents carry this exact name …
```

The notes are sentences now, and when the name is shared the component advice is
dropped rather than contradicted: for that document only the path works. The two
refusals (`catia_get_inertia` / `catia_run_plan`) also describe a candidate the
same way, through `CATIAConnection.format_matches` — the planner's copy used to
omit "(never saved - no path to name it by)", which is the one fact that decides
whether the advice ("pass the path instead") can be followed at all.

A wrong name is one code on every tool. `catia_activate_document` was the odd one
out: it raised `COM_ERROR` and appended the "CATIA reports most automation
failures as a bare 'method failed' … check `in_work_object`" paragraph, about a
call that never touched a body and had already printed the list of open
documents. It raises `DOCUMENT_NOT_FOUND` with two next actions now, like the
other three.

That warning only means something if it appears when there IS another copy. 0.3.36
compared the handles with `is`, which pywin32 never satisfies (`Documents.Item(i)`
mints a new Python wrapper per access: `Item(1) is Item(1)` is False,
`Item(1) == Item(1)` is True) — so every document was its own twin, every new part
was greeted with "Another open document is already called 'SOLO36.CATPart' (1 of
them)", and a unique name was reported as "2 open documents carry that name" while
the same reply's `catia_list_documents` said 1. One comparison now
(`CATIAConnection.same_document`, COM equality), used by the listing, the warning
and the activation count.

The same name-based restore was hiding in two more places: `_tensor_for` and
`_mesh_export` borrow the active document (the inertia tensor only exists for the
active one) and gave it back **by name** — with a duplicate pair that restored the
wrong twin, so a named `catia_get_inertia` left the other document in front and the
*next* no-argument call measured the other model. Both keep the document object and
re-activate that.

### A listing keeps its shape when it is empty

`catia_list_features` used to answer the bare string `"No features in the active
body"` when a body held sketches and no feature — the one moment its own
description says to call it ("this is how to check whether a sketch still exists
after a failed pad/pocket/hole"), and the moment a caller doing
`resp["sketches"]` gets a `TypeError` instead of its sketch. Reported 2026-10-28,
along with `catia_list_components` doing the same on an empty product and
`catia_list_constraints` answering a bare LIST when full and a STRING when empty.

All three always return an object now:

```json
{"body": "零件几何体", "count": 0, "bodies": 1, "features": [],
 "sketches": [{"index": 1, "name": "草图.1"}], "sketch_count": 1,
 "note": "the active body holds no Part Design feature yet, so 'features' is empty
          and 'count' is 0 - this is not an error, and the sketches in it are
          listed below"}
```

The rule is the one already applied to plan results: **a caller must never have to
branch on the SHAPE of a reply before it can read it.** An empty answer is a value,
not a failure, and it says which of the two it is. `catia_list_documents` follows
it too — `[]` instead of the string `"No documents open in CATIA"`.

An EMPTY PRODUCT is not "every component failed", and the two routes now agree on
that: `empty_assembly: true`, `instances` 0/0/0, `skipped: []`, and the reason in
`incomplete_because` naming the document that was measured. The old placeholder in
`skipped` was named after the *active window*, so an empty `EMPTY35.CATProduct`
measured while `F35S.CATPart` was in front answered with a skipped component called
`F35S.CATPart` — a document the call never mentioned — and counted it as one
instance while `catia_get_inertia` counted zero for the same document.
`instances.skipped == len(skipped)` holds on both.

### One failure, one code — on both paths

0.3.30 gave failures machine-readable codes so a caller could branch on them:
`NO_MATERIAL` means change the offset or profile, `SKETCH_NOT_FOUND` means read
`Available`. 0.3.33 kept those codes inside `catia_run_plan` and lost them on the
bare path, because the server derived the code from the Python exception type
(`COM_ERROR`) while the planner read the message. The same failed pad answered
`NO_MATERIAL` in a plan and `COM_ERROR` on its own — two semantics for one failure,
in one server.

There is one table now, and it prefers what the raise site declares:

| source | example | code |
|---|---|---|
| the exception's own `code` | `FeatureRejected` after a rolled-back pad | `NO_MATERIAL` |
| the exception type | `AttributeError` on a missing API | `UNSUPPORTED_CAPABILITY` |
| the message | CATIA's own refusals | `PART_NOT_LOADED`, … |
| the caller's default | nothing matched | `COM_ERROR` (bare) / `STEP_EXCEPTION` (plan) |

### A rejection before execution has one shape, from any tool

Everything this server refuses **before its first COM call** — an unknown tool,
arguments that fail the tool's own schema, a plan with no steps, a step whose
arguments are wrong, an `expect` that cannot be parsed — answers the same
envelope: `ok: false`, `data.failure_stage: "validate"`,
`effects.modified: false`, **no `recovery` block**, and `data.next_actions`
describing the argument to fix.

It used to be three shapes. `catia_run_plan` built its refusal dict by hand (no
`effects`, no `failure_stage`), a plan with no steps raised `ValueError` and came
back as `COM_ERROR` with "inspect the CATIA model before retrying", and a *writer*
whose arguments failed the outer schema got a full `recovery` block — advice to
repair a model that had not been opened — while the same failure on a reader got
none. `catia_mcp.results.reject_validation` writes all of them now, so the next
refusal cannot ship with two of the three facts.

`expect` is validated like `steps`: a value that is not a number is
`INVALID_EXPECT` **before** the model changes, not `ASSERTION_FAILED` (a verdict
on the model) after it. An `expect` entry that is not an object used to be skipped
silently, so a plan whose assertions were malformed answered `PLAN_OK` with an
empty `assertions` list — a pass that tested nothing.

`recovery` follows the same rule — it is filled from facts, not from a template.
A pad that measured both directions and rolled back reports `rolled_back: true`
and "change the sketch's offset or profile, then retry", because retrying the same
call *is* the call that failed. A tool that cannot write reports no `recovery` block
at all: `catia_get_bounding_box{document: '<a document that is not open>'}` used to
answer "model changes were not verified — inspect the CATIA model" for a lookup
that wrote nothing. What such a tool still publishes are the next actions it can
know — they are about the argument, not the model — in `data.next_actions` beside
the `candidates` they describe. Suppressing the block had been dropping
`DOCUMENT_NAME_AMBIGUOUS`'s two sentences on the one code only read-only tools
raise.

| field | meaning |
|---|---|
| `rolled_back` | `true` the feature this call created was removed again, `false` it could not be removed, `null` no feature was ever created |
| `can_request_rollback` | always `false` — no tool takes a rollback argument (it was called `rollback_supported` until 0.3.35, where a false read as "this failure could not be rolled back" right beside `rolled_back: true`) |
| `rollback_note` | present only when `rolled_back` is not null: the sentence the constants stand in for |
| `next_actions` | what is left to do, written by the raise site when it knows better than the default |

A refusal that happens before anything is written says so: `CodedError` carries
`modified: false` and its own `next_actions`, so `catia_pad{sketch_name: '草图.99'}`
answers `SKETCH_NOT_FOUND` / `modified: false` / "pick a name from `Available` …
this call created nothing" instead of "inspect the CATIA model".

Two follow-ons from the same report. First, that block is absent on **every**
failure of a read-only tool, including argument validation — `is_read_only` used to
be asked only in the `except` branch, so `catia_list_components{names_only: "yes
please"}` answered `INVALID_ARGUMENT` with "inspect the CATIA model before
retrying" about a call that never opened one. `UNKNOWN_TOOL` and
`INVALID_ARGUMENT` carry no `recovery` block at all now.

Second, the message no longer ends with the COM_ERROR sermon when the tool knows
what it refused. `Session state: …` stays (it is a reading); the paragraph telling
you to check whether `in_work_object` is a geometrical set is only added when the
failure actually came from COM — otherwise it sat directly below a line saying the
sketch name does not exist, or, for `DOCUMENT_NOT_FOUND`, sent you to inspect a
body in a document you do not have open.

### A refusal the TOOL makes is the same envelope

The three entry points above are all checks the *server* makes before dispatch.
There is a fourth, and it is the largest: the lookups a tool does for itself once
the schema has passed — `Edge.99 is out of range: the final shape exposes 12
edge(s)`, `was called without 'feature_name'`. Those used to raise a bare
`RuntimeError`, and a bare `RuntimeError` looks exactly like a COM failure to a
server that classifies by what the exception declares.

```
before:  COM_ERROR · failure_stage "execute" · modified null · recovery block
         + "check whether in_work_object is a geometrical set"
after:   ARGUMENT_REJECTED / ARGUMENT_OUT_OF_RANGE · "validate" · modified false
         · no recovery · data.next_actions
```

A refusal that never opened a socket is not a communication failure, and the
sermon about `in_work_object` had no business under a message that had just said
the edge number was too high. `ArgumentRejected` carries `stage = "validate"`
with it, so the server stops deciding that from the exception's Python type.

The case that makes it matter: an out-of-range edge (fix the argument) and a
fillet CATIA rejected and the tool rolled back (the model needs a look) used to
share a code, a stage and a shape. `rolled_back: null` was the only difference,
inside a block that the first case should not have had at all.

### An argument the tool does not read is refused, not dropped

`catia_get_inertia({component: "NP42.1"})` used to answer **5760.0 mm³** — the
*active* part's volume — for a part of 1536.0 mm³, with `isError: false` and no
warning. `component` is declared by `catia_get_bounding_box`, nothing in the
measurement module reads it, and a key nobody reads is a key nobody notices.
A reply of the wrong number in the right shape is the hardest failure there is.

The server now compares the arguments against the tool's own schema and refuses
anything undeclared (`UNKNOWN_ARGUMENT`, with `unknown_arguments` and
`declared_arguments` in `data`). `catia_run_plan` applies the same rule to every
step at validation time, so a dry run reports it too.

Two lessons from the day it shipped, both worth keeping:

**A refusal must not name a spelling the tool accepts.** `catia_measure_distance`
reads `element1`, `elem1_name`, `element1_name` and `elem1` — and its own
description said "Aliases accepted: … elem1." The schema declared two of the four,
so the new check refused a call the documentation called valid. The list now lives
in one place (`catia_mcp/arguments.py`) and `_pick()` and the schema both read it.
Listing the spellings twice fixes today's tools and re-opens the gap on the next
one.

**A declared argument nobody reads is the same defect from the other side.**
`catia_coincidence_constraint` declared `element1` / `element2` and read neither —
it aligns two whole components — so passing one was accepted, ignored, and
answered "constraint created". Those two keys are gone. The check cannot catch
this direction (a schema can only lie about what it declares); reading the
implementation did.

The unknown key is now reported **before** a missing one: a caller who typed
`elem2_name` and therefore has no `element2` is told about the typo, which is the
cause, rather than about the argument it left out, which is its symptom.

### A file name CATIA will not write

`catia_save_document {file_path: "零件.CATPart"}` used to spend six attempts,
pop a modal dialog on each, and answer "could not be saved" — which reads like a
file lock, and no retry can clear it. Measured on V5-6R2020 B30, same folder, same
length, only the name differing:

| path | result |
|---|---|
| `…\ascii_probe.CATPart` | saved |
| `…\中文探针.CATPart` | `DISP_E_EXCEPTION`, 6 attempts |
| `…\中文目录\probe.CATPart` | saved |

The limit is the file **name** — that one is refused before CATIA is asked, at
the validate stage, with that table in the message. A non-ASCII **folder** is a
different story and the measurements disagree from machine to machine: nine
successes here (2026-11-07/08, five then four path shapes) against eight failures
and no success on the 2026-11-09 reporter's machine (0.3.81/0.3.83/0.3.85/0.3.87,
empty session and multi-document alike). What is deterministic on both is
narrower than the folder: it is **the first save of a document that has no path**.
A `catia_save_document` into that same folder succeeds every time on both
machines, because by then the document has a path.

Since 0.3.89 **every** first save takes the staged route: `SaveAs` into `%TEMP%`,
then `SaveAs` onto the path asked for — the second call is exactly the one
measured working on both machines — and the reply says which route ran and whether
the folder is ASCII. 0.3.88 gated that on "the folder is non-ASCII", and a report
then described a path shape (an ASCII ancestor containing a space, Chinese
subfolder) where the route apparently never ran. The test is
`str(path).isascii()` on the whole string — no whitespace split — and that exact
path was measured through the staged route here, so the branch is gone instead of
defended: there is no folder shape left that can miss it. The cost is one extra
`SaveAs` on a document that has no path to lose. If the staged route fails too,
the direct `SaveAs` is still attempted and the failure names both. A save that
fails also says which COM call it was ("this call was a bare `doc.Save()`" vs
"this call was `doc.SaveAs(...)`"), because those are different problems with
different answers — and since 0.3.90 it carries `data.save_route`, every step in
order with the COM answer for each, so "the staged branch never ran" and "its
second step failed" are told apart by reading instead of guessing. Since 0.3.91
that route also separates the staged route's two SaveAs calls (`staging_save`,
`staging_move`) and publishes `data.staging_route` — `tried`, `temp_file_saved`,
`temp_error`, `move_error` — because one flag set before the call had been read as
"the document was saved to %TEMP% and the move was refused too" even when %TEMP%
had refused the file. A folder that cannot be created is now `SAVE_FAILED` with
`data.call = "os.makedirs"` rather than an escaped `OSError` reported as
`COM_ERROR`. Since 0.3.92 the route also opens with `route_decision` — the branch
taken (`bare Save`, `staged first save`, `direct SaveAs`, `refused: …`) and the
four facts behind it (`has_path`, `same_file`, `file_exists`, `holder`) — and a
document with **no path can never be sent to a bare Save**, whatever an
inconsistent `FullName` read says: that call cannot give it a path, so it takes
the staged route (`_same_file` and `_document_at_path` now both require an
absolute FullName). The one
bare-Save branch left in that path ("the target is this document's own file")
compares **FullName**, not `Name`: CATIA gives two open documents the same name,
and a document with no path can never be "the same file".

### A path can only hold one document

`catia_new_part(file_path=X)` twice on the same path used to leave **two**
documents in the session: one holding the file (an empty part, saved before any
geometry existed) and one with no path at all holding everything that was built.
After that every `document="P05"` answered "matches 2 open documents", and the
file on disk looked finished while containing nothing.

The second call is refused now — before the document is created, because there is
no recovery afterwards. `DOCUMENT_ALREADY_OPEN` names the document that holds the
path and the three ways forward. `catia_new_product(file_path=...)` gets the same
guard, and the same argument, which it had been missing: without it "create an
assembly" is two calls, and the one people forget is the one that leaves a product
nothing can be added to.

### An arc between two points takes the short way

```
catia_sketch_arc {cx, cy, radius, p1, p2, direction: "ccw"}
-> swept 355.6117° counter-clockwise, arc length 1608.4415 mm
```

for two endpoints 4.39° apart. `ccw` from −71.0° to −75.4° **is** 355.6°; the
argument was doing its job on a caller who meant "a little bit the other way".
The shaft built on that arc then failed with a bare `UpdateObject 失败`, and the
only clue had been a parenthetical two calls earlier.

`major` is an argument now, default **false**: two endpoints give the short arc,
and the reply names both sweeps so the choice is visible. `major=true` keeps the
240-degree arcs that are legitimate. Two endpoints at the same angle are refused
rather than swept a full turn, and an exact half circle says that direction
decides nothing there.

### An arc's endpoint is where the circle puts it

```
catia_sketch_profile {segments: [73 elements, arc ends 0.004–0.096 mm off their circles]}
-> "every one of the 73 junction(s) meets within 0.0000 mm, so it should close"
catia_close_sketch
-> "not closed - 60 loose endpoint(s) in 30 break(s), smallest gap 0.0043 mm"
```

Both sentences were true about their own arithmetic. CATIA creates an arc from
**centre + radius + angles**, so the point it draws is the *radial projection* of
your `p1` onto that circle; the profile check compared the `p1` it was given,
while `close_sketch` compared what was drawn. A fitted arc whose endpoints sit a
few hundredths off the circle therefore reads as closed in one tool and as 30
seams in the other — and the pad is the one that decides.

`catia_sketch_profile` now rebuilds each arc's circle **through its two endpoints
and its own midpoint**, so the ends that get drawn are the ends you asked for.
Measured on B30 2026-11-12 with ends 0.05 mm off the circle: junction `0.0000 mm`,
`close_sketch` reports `closed: true` with no breaks, and the pad closes at
5736.1 mm³ against a nominal 5716.8 (+0.34 %, the radius having grown
R20.0000 → R20.1720 to take up the error). The reply names every circle it
changed; a change over 5 % is refused as bad data and the reply says where the
ends will land instead. Arc endpoints that already sit on the circle are left
alone and nothing is said.

Measured cost of the change: 0.05 mm of endpoint error costs ~3.4× that in
radius (0.05 → 0.172 mm). For a profile that has to close, that is the cheaper
of the two errors.

### A T junction is not a self-crossing

```
'line #21' ends on 'line #22' at (52.7619, 20.0000)
```

That is the crossbar of the `I` in `CATIA` meeting its own stem — the third time
a report read "THE OUTLINE CROSSES ITSELF" for geometry that crosses nothing. The
check now separates three cases: a point in the interior of **both** segments is
`crossing` (the real defect, and still the hard warning), a point at an endpoint
of **one** is `touch` (a T junction or a hairline overshoot — nothing is crossed,
but the outline is branched, so it is not one closed region for a pad), and a
point at an endpoint of both is a corner and not reported at all. `describe()`
gives each its own sentence, and the structured reply carries `kind` per entry.

### Which way a `frame` normal points

`normal = u × v`, right-hand rule, and the sketch's H/V axes are `u` and `v`
exactly as given; `origin` is in global coordinates. To put material on the other
side, reverse `v` — not the profile, because mirroring the profile changes which
side of the sketch the geometry occupies, which is a different operation wearing
the same result.

### A plan that answers with its own size

A 285-step plan returned 285 step records. The client truncated the reply, and the
two failed steps were inside the cut, so locating them cost a re-run of the whole
plan. `catia_run_plan {summary: true}` returns the failed steps only, plus
`failed_indices`, `steps_omitted` and the totals — `executed`, `measurements` and
`assertions` are unchanged. Without `summary` nothing changes.

Tools run on a single worker thread, so a long box blocks every other MCP call
until it finishes. The reply states `elapsed_ms` (total and per part, `parts[]`),
`first_measure` (was this part touched for the first time in this session),
`regime` / `session_first_parts` / `parts_total` / `cold_reasons` / `after_cold`,
`cells_scanned`,
`sweep_route` (`one_call` / `per_cell`, or `mesh` when no vertex sweep ran),
`poses_route` (`one_call` / `per_component` / `single`),
`parts_ms`, `overhead_ms` and
`points_route` (`batched` / `batched_retried` /
`per_point` for a vertex sweep, `mesh` for an STL extent), so the cost is
attributable instead of surprising. `catia_get_bounding_box {warm_up: true}` pays
the cold pass on purpose and returns only the cost. To bound one instance,
pass `component=` — with
or without an assembly active: if the active document is a Part, the component is
looked up in the open assembly that contains it, and the reply says so
(`measured_in`).

### Regime fields: one function, seven routes, one matrix test

`regime` is `cold` / `warm` / `not_measured`, `after_cold` is three values and
never a missing key: `null` when THIS call was the cold one, `true` on the first
call after a cold pass, `false` in the steady state. `session_first_parts` counts
the parts whose first reading by **this server** happened in this call, out of
`parts_total`, and `cold_reasons` breaks that count down by job
(`topology` / `mesh_export` / `mass_properties`).

All six fields are produced by one function (`catia_mcp.regime.SessionBooks.describe`)
and published by all seven measuring routes: bounding box on an assembly, on an
empty product, and on one part; mass properties on an assembly, on an empty
product, on a named part and on the active part. Before 0.3.39 they were written
out three times and missing from four branches — each acceptance round found one
or two of the empty cells, in the release that had just filled another pair by
hand. `tests/test_route_matrix.py` now asserts the set, the arithmetic and the
cost closure on every route, and reads the `route=` literals out of the source so
a new branch cannot be added without a row in the matrix.

`cold_parts` was renamed `session_first_parts`, and each part carries `cold_reason`.
The old name asserted a cause ("these parts were cold") that the count never
measured: in the 2026-10-29 run 26 of 28 parts were **no slower at all** on their
second reading, and the two that read 21×–26× were paying for an **STL export**,
not for a build. The note beside the count no longer claims a cause either — it
says what the book counts and points at this call's own fields.
`parts[].cold_ms` and `parts[].cold_warm_ratio` give the two regimes per part once
both have been seen (and `parts[].cold_reason` says which job the first reading
paid for). They are the only numbers to quote: **the notes publish no
multiplier at all** (not even a range), because every range this project wrote
down was falsified by the next session — 1.15×–1.81× for 12-cell parts became
1.93×–3.70×, above its own ceiling, one day later. The rule, adopted 2026-10-29:
a range is published only if it holds in three independent sessions; otherwise
mechanism plus the field. A warm call does still quote this session's own
difference against the previous warm call on the same document — **only when both
call measured the same scope**. Until 0.3.39 it quoted one anyway, and a
`component=` narrowing (1 instance) compared against the whole 70-instance
assembly read as −67 %, which is the scope, not the machine. Two different scopes
get a sentence saying so instead of a number.

`component_lookup_ms` (narrowed calls only, published **beside**
`overhead_breakdown` rather than inside it) is the share of `components_doc_ms`
spent matching the name you passed against every component — 303 ms of a
70-instance narrowed call for one pose read, which is three times a single
unfiltered read. It sits outside the block on purpose: that block promises "these
three add up to `overhead_ms`", and a fourth key made
`sum(overhead_breakdown.values())` over-count silently (reported 2026-10-28, P3).
`catia_get_inertia` publishes the same `parts_ms` / `overhead_ms` /
`overhead_breakdown` / `poses_route` vocabulary on the assembly route **and on
both part routes** (`measure_ms`, `tensor_ms`, `parts_other_ms`), so the two
aggregators can be compared on one model, and "174 ms here, 2 117 ms there, same
tool" is answered inside the reply. On the part routes the three terms add up:
`measure_ms + tensor_ms + parts_other_ms = parts_ms`, where the last one names the
remainder (main body, shape count, density arithmetic, building the reply) that
used to be 18–19 % of `parts_ms` with no field to attribute it to.

The assembly inertia route answers the regime question with the same six fields,
plus `parts[]` (per part, with `first_measure`, `cold_reason` and, once both
regimes have been seen, `cold_ms` / `cold_warm_ratio`). Its book is deliberately
separate from the bounding box's — mass properties and the vertex sweep do not
warm up together — so a part can be warm for one and cold for the other.

A narrowed call (`component=`) reads the component list **once**. Until 0.3.38 it
re-read the whole list — placements included — to answer "is this part also
nested in a sub-assembly?", and did it *after* `elapsed_ms` had been stamped, so
the reply was short by that time and the narrowed call could cost more than the
full scan it replaced. On a 10-instance assembly that was 340–360 ms of component
reading against 170–195 ms now, and 247–288 ms of unreported tail against 93–118.
So the advice stands, with its true shape: `component=` saves the per-instance
scan, and it no longer pays a hidden second read for it.

`catia_list_components` filters before reading any placement, and
`names_only: true` skips them entirely (measured: 370 ms → 32 ms on a 5-instance
assembly, 94.4 ms for 24 instances) — "are the instances all there" should not
cost one pose read each. With `names_only`, no entry carries a `convention`: the
key describes a rotation, and there is none in the reply. On a Part document it
says that no assembly is active (and which ones are) instead of "No components
in the active assembly". `occurrence` there is the ordinal within the part
(`occurrence_scope: "per_part"`), which is what `{part_number, occurrence}`
resolves against; `index` is the position in the assembly.

#### Added for looking at the assembly (4 tools)

| Tool | Version | Why it exists |
|---|---|---|
| `catia_assembly_audit` | 0.5.0 | Read-only BOM, volume/area/mass, weighted COG, and pairwise AABB envelope clearance/overlap audit. Runs offline via `NO_SESSION` when literal `components` records are passed, or inspects the active `.CATProduct` live. |
| `catia_colorize_assembly` | 0.3.79 | An assembly built from a text description is checked with a screenshot, and until 0.3.79 every part came out the same grey: `catia_set_visibility` drove `Selection.VisProperties` for the show flag and the other half of the interface was never touched. One colour per **part** by default (instances of one part share it - that is what "colour by part" means), one per **instance** on request. Colours never wrap around the palette: past 12 parts they are generated, because two parts of one colour is the one outcome this tool must not produce. Measured on B30 2026-11-08: two instances of one part carried (220, 30, 30) and (30, 120, 220) at once, both survived save + close + reopen, and the .CATPart itself still read its default. The colours are visible on screen, not only in the property - which took a screenshot and a pixel count to establish, twice |
| `catia_set_color` | 0.3.79 | One target, two meanings, and the reply always says which: in an assembly it is an **instance** colour (stored in the CATProduct, the other instances and the part file untouched), in a part it is a **part** colour (stored in the CATPart, inherited by every feature inside the body). A geometrical set colours its contents too, because a set's colour does not reach them - each element carries its own, exactly like visibility. `Selection.Add(part)` on the Part node is accepted and reads back (0,0,0): the Part node is not a colour target, the body is |
| `catia_get_color` | 0.3.79 | What `colorize_assembly` produced, and which instance did not take. It reports hex + RGB and flags a value matching this build's uncoloured default, measured (210, 210, 255) - not white. That flag is **evidence, not proof**: the interface reports the DISPLAYED colour, so a part deliberately set to that exact value reads the same way, and the reply says so instead of claiming "not set" |

### Colour: the three signatures that are not the documented ones

Measured on V5-6R2020 B30, 2026-11-08. All three are in `catia_mcp/colours.py`
once, so `catia_list_components(include_color=true)` and the colour tools cannot
drift apart:

* `VisProperties.SetRealColor(R, G, B)` is **refused** with 无效的参数数目 ("invalid
  number of arguments"). The build wants a fourth value, and it is **not a
  dummy**: it is a status flag whose **even** values (0, 2) store the colour and
  leave the view untouched, while odd ones (1, 3) apply it. Measured by colouring
  a component red and sampling the screenshot after each: with 0 the histogram
  was byte-identical to the uncoloured one, with 1 the solid came out (174, 24,
  25). `GetRealColor` answers the new value in BOTH cases, so a wrong flag reports
  success on a gray assembly - which is exactly what this feature's first version
  did, and why the acceptance script now reads pixels instead of trusting the
  read-back.
* `VisProperties.GetRealColor()` returns **four** values with the RGB **last**:
  after `SetRealColor(220, 30, 30, 0)` it answers `(0, 220, 30, 30)`. Slicing
  `[0:3]` reports black for every colour - the same trap as `GetShow()` returning
  a 2-tuple whose flag is at `[1]`, which cost a release in 0.3.73.
* An untouched part reads `(0, 210, 210, 255)`, i.e. RGB **(210, 210, 255)**, not
  white. A part-level colour is stored in the **CATPart**; an instance colour in
  the **CATProduct**. Nothing is saved by these tools - both need
  `catia_save_document`, and the replies say so.


## Requirements

* Windows (COM automation; `pywin32` is a hard dependency)
* CATIA V5 installed and licensed — verified on **V5-6R2020 (B30)**, Simplified
  Chinese build. **Two** known build differences:
  1. `catia_gsd_multi_section_surface` fails on **V5-6R2022 (B32)** for every
     configuration (reported 2026-10-23), while the rest of GSD — including
     `catia_gsd_blend` on the same curves — works.
  2. **A threaded hole cannot be cut on B32.** `catia_hole(threaded=true)` sets
     `ThreadingMode` alone, which threads on B30 and does not on B32: there the
     update fails, the feature is removed again and the call answers
     `FEATURE_INCOMPLETE` / `execute` with `rolled_back` and the measured
     `modified` (reported on B32, 2026-11-05/06; also stated at the `threaded`
     argument itself). B30 reports `NO_MATERIAL` before the write instead, so
     the author's machine cannot reproduce it. Registering the limitation is not
     a fix — a real one needs `ThreadStandard`/`Pitch` probing on a B32 seat.

  Everything else in the tool list is B30/B32-agnostic as far as is known.
* Python 3.10+

## Install

```bash
git clone https://github.com/wudahua/MCP_CATIA_MechDog.git
cd MCP_CATIA_MechDog
python -m venv .venv
.venv/Scripts/pip install -e .

# offline test suite, no CATIA needed
.venv/Scripts/python -m pytest tests -q

# the smoke check: 139 tool definitions == 139 routes
.venv/Scripts/python tests/test_server.py
```

Both commands run the same equality assert since 0.3.67. Until then the smoke
script kept its own list of nine modules and reported "108 tools defined but 127
in router" while `pytest` stayed green — the strong check was the one CI never
ran. The scan now reads the server's own module list, so a new module is
covered the moment it is registered (`tests/test_reported_issues_2026_11_05_v0367.py`).

> **Do not install this into the same virtualenv as upstream.** Both provide the
> `catia_mcp` import package, so one silently shadows the other.

### Updating an existing checkout

`git pull` is the safe route. If you update from a downloaded archive instead,
**do not copy it over the old directory with `cp -r src/* dst/`** — a shell glob
(and Windows Explorer) skips every dot-prefixed entry, and four of them carry
things nothing warns you about:

| Path | What its loss costs |
|---|---|
| `.gitattributes` | `setup.sh` is delivered CRLF and dies on line 1 |
| `.github/workflows/ci.yml` | the only CI, i.e. the tool-count consistency tests |
| `.claude/skills/**` | the maintainer / production-operator skill packs |
| `.gitignore` | build output starts showing up as untracked |

Two ways to stay safe:

```bash
# 1. the packaged release (dot-files included, sha256 next to it)
python scripts/package_release.py          # -> dist/MCP_CATIA_MechDog-<ver>.zip[.sha256]
# 2. or copy correctly, from inside the extracted folder
cp -r src/. dst/                           # the "/." is what keeps dot-files
```

`tests/test_release_archive.py` fails if the packaging script ever stops
including them.

Neither route touches a file that a running server holds — which the launcher
`.exe` cannot say for itself: if `pip install -e .` dies on `Device or resource
busy` / `safe-delete`, the client has the old `catia-mcp.exe` open. Close it
first, or switch the client to the `python -m catia_mcp` form below.

## Connect your MCP client

`python -m catia_mcp` is the recommended entry point: it runs the package and
never touches a launcher `.exe`:

```json
{
  "mcpServers": {
    "MCP_CATIA_MechDog": {
      "command": "C:\\path\\to\\MCP_CATIA_MechDog\\.venv\\Scripts\\python.exe",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```

The installed `catia-mcp.exe` is equivalent and works too, with one caveat: on
Windows a running executable is locked, so **upgrading the package while a client
holds the server open fails** — `pip` deletes the old launcher before writing the
new one, and the delete is refused (`safe-delete` / `trash-failed` /
`Device or resource busy`), which aborts the whole transaction and can leave a
`~cp_catia_mechdog-*.dist-info` husk behind. Reported 2026-10-23. Either point
the client at `python -m catia_mcp` (the `.py` files are read into memory at
import, so replacing them under a live process is fine) or close the client
before upgrading:

```json
{
  "mcpServers": {
    "MCP_CATIA_MechDog": {
      "command": "C:\\path\\to\\MCP_CATIA_MechDog\\.venv\\Scripts\\catia-mcp.exe"
    }
  }
}
```

`catia-mcp --http` serves Streamable HTTP at `/mcp` for a remote agent; see
[`docs/remote-access.md`](docs/remote-access.md).

## Usage: verify while you build

A plan is data, not conversation. This one builds a 40×20×10 block and proves it:

```jsonc
{
  "steps": [
    {"tool": "catia_new_part",         "args": {}},
    {"tool": "catia_create_sketch",    "args": {"plane": "xy"}},
    {"tool": "catia_sketch_rectangle", "args": {"x1": -20, "y1": -10, "x2": 20, "y2": 10}},
    {"tool": "catia_close_sketch",     "args": {}},
    {"tool": "catia_pad",              "args": {"height": 10, "direction": "normal"}}
  ],
  "expect": {
    "volume_mm3": 8000, "area_mm2": 2800,
    "faces": 6, "edges": 12, "vertices": 8,
    "cog": [0, 0, 5], "cog_tolerance_mm": 0.01
  }
}
```

```
ok: True | code: PLAN_OK | message: 5 steps executed, 6 assertions passed
```

Counts are compared **exactly**; volume and area get a percentage tolerance.
The asymmetry is deliberate: a volume-only judge passes a part that grew an
isolated boss, cut a pocket the wrong way, or drilled a hole into air — one
field case missed a wrong part by −0.24 % while the face count was 30 instead of 26.

Placement from a spec that quotes `P_asm = A · P_local + T` — pass A row by row,
with the default `rotation_convention`:

```jsonc
{"tool": "catia_set_component_transform",
 "args": {"component_name": "P05_CylinderCap",
          "rotation_rows": [[0, -0.544639, -0.838671],
                            [0, -0.838671,  0.544639],
                            [-1, 0, 0]],
          "translation": [0, 0, 402.5]}}
```

Specs that instead say *"R's three rows are the direction cosines of local X/Y/Z
in global"* — the form CATIA's own position dialog shows — are `P_asm = Rᵀ·p + T`,
so say so and copy the table verbatim:

```jsonc
{"tool": "catia_set_component_transform",
 "args": {"component_name": "drone stand I015",
          "rotation_rows": [[0, 0, 1], [1, 0, 0], [0, 1, 0]],
          "rotation_convention": "basis",
          "translation": [46.551, 388.598, 543.367]}}
```

The reply includes `max_deviation`, `det`, orthogonality **and `basis_rows`** — the
last one is the only field that can catch a wrong convention: the two spellings
are transposes of each other, both keep `det = +1` and both are orthonormal, so a
transposed placement passes every other check (`max_deviation` only proves CATIA
stored what you sent). One field case: a quadcopter's landing stands came out
lying flat and its motors tilted 60° while every self-check reported success.

A batch is one convention, not one per row: `placements=[...]` gives every entry
the top-level `rotation_convention` unless the entry sets its own, and the reply
says how many inherited it (`rotation_convention.inherited_by`). Before 0.3.40
the batch branch returned **before** that argument was read, so a basis table
placed as a batch went in transposed and the per-entry reply still said
`convention=matrix` — true, and useless. One acceptance build placed 32 of 80
instances wrong that way; the 48 mirrored ones hid it, because a mirrored
rotation is symmetric and its transpose is itself.

### Counts, volumes and bounding boxes do not see orientation

Three defects of the last two weeks — a transposed placement (0.3.40), a circular
pattern that translated its copies instead of turning them (0.3.42), and a
bounding box that measured a GSD surface nothing had cut (0.3.39) — share one
property: **the number that was checked stayed correct**. Volume is invariant
under a rigid transpose. A pattern's volume is `count × seed` whether the copies
turn or not. A symmetric seed's envelope is the same whichever way it faces.

So check the invariant the operation is supposed to produce, not the total:

| operation | what to assert | why the obvious check fails |
|---|---|---|
| `catia_circ_pattern` | `bbox_y == bbox_z` and `y_max == -y_min` for an n-fold pattern | volume is `count × seed` in both modes |
| rectangular pattern | `x_max − x_min == (n−1)·pitch + seed_w` | same |
| `catia_set_component_transform` | per-instance centroid, or `basis_rows` from the reply | 48 mirrored instances make a transpose invisible |
| mirror / symmetry | the mirror plane's coordinate is unchanged, the off-plane one flips | volume and face count are identical |

Two rules that follow, and cost nothing to follow:

1. **Use a seed without rotational symmetry.** A cube, a cylinder and a disc
   cannot tell "rotated" from "moved to that angle" apart — their envelope is the
   same either way. A 400 mm bar can. One acceptance probe measured ±505 on a
   cube and looked correct for exactly this reason.
2. **Prefer per-instance readings to aggregates.** An aggregate averages what it
   sums and cancels what it mirrors; a centroid per instance does neither.

These are the checks an acceptance round can run in one call each. They are also
the reason `catia_circ_pattern` now says which mode produced its copies: a reply
that states its own assumptions can be contradicted by the next measurement,
while a reply that only reports success cannot.

## From a drawing to a sketch (0.3.128, extended in 0.3.130)

`catia_read_drawing` answers "what is in this file" without touching CATIA:
format, the file's own units and the resulting millimetres per unit, contour and
element counts, which layers the geometry sits on, how small the smallest contour
is (text and arrowheads are tiny), the bounds in mm, and how much text was drawn
as TEXT and therefore cannot be read. `catia_import_drawing` parses the same way
and draws the result into a sketch at 1:1, one call, closed at the end.

DXF (ASCII), SVG and **vector** PDF are read with no external library and no
rasterising step. Lines stay lines, arcs stay arcs - DXF bulges included - and
circles stay circles, so a pad on the import is not faceted. Measured on B30
2026-11-14: an SVG plate 40 x 20 with a D6 hole padded to **7 717.26 mm³**
against the analytic 7 717.26; a DXF stadium with `bulge=1` caps padded to
**5 570.80** against 5 570.80, where chord-approximating the caps would have
given 4 000; a 1 x 0.5 **inch** rectangle read through `$INSUNITS` landed at
25.4 x 12.7 mm; the same rectangle with `scale=100` (a 1:100 sheet) came out
100 x 50 mm and padded to 10 000.

0.3.135 made the path answer the question the 2026-11-15 reports actually asked -
"can a loft use this?" - at every step where it was silent:

* **`read_drawing` says how many curves a contour IS** (`curves`, `loft_ready`).
  `closed: true, free_ends: 0` only promises a pad; a 110-line outline is closed
  and cannot be a loft section, and nothing in the reply used to distinguish them.
* **`import_drawing(profile_mode=...)`**: `"segments"` (default) keeps the
  primitive each piece deserves; `"spline"` draws each multi-element contour as
  ONE closed spline, so the same sketch feeds `catia_solid_loft` and
  `catia_sweep_variable`. Measured on B30 2026-11-15 on the report's own sheet
  (page 2, region [248,111,266,138]): the import writes one spline through 111
  control points and two sections loft to **4 838.39 mm³** - the value the
  reporter reached by hand with `catia_gsd_spline` (4 838.70). A circle or an
  ellipse is left exact, because it is already one curve.
* **The spline is interpolating**, so the reply reports the sharpest turn and how
  many corners are sharper than 20°: a 20x12 rectangle as a closed spline lofted
  to 24.04 x 21.46 mm (measured 2026-11-03).
* **`plane` now accepts the frame object** (`{"type": "frame", "origin", "u",
  "v"}`) that `catia_create_sketch` takes - the description had promised it since
  0.3.128 while the schema refused an object. A frame is how two orthographic
  views are put on a shared datum.

Two facts about real drawings that this had to accept:

* **A CAD export writes one entity per EDGE, not one per profile.** The A3
  sample in this workspace parses to 672 contours of which 83 are closed - and
  all 83 are 3.4-4.6 mm arrowheads. So the parsers **stitch** edges that share an
  endpoint; where more than one unused edge meets a joint they leave it open and
  report the count rather than guess, because a wrong guess is a profile the
  drawing never had.
* **Text is not converted.** A glyph's outline lives in the font program. A
  drawing exported with its text converted to curves has no text runs and imports
  whole; one with live text imports the geometry and says how many runs it
  skipped. DWG and raster images are refused with the way out - re-save as DXF,
  and a scan has no geometry to read.

0.3.160 closes the four items those reports left open: two are new capability,
one corrects a claim this project kept repeating, one is a refusal that now
carries the measurements closing it.

P2-9: `catia_sketch_get_geometry` had published `drawn_this_session` for several
releases while its own note said the opposite - "a line is known by its index and
its neighbours, not by its coordinates" - so "which line is index 3" had no
answer even when the coordinates were in the same reply. Every element now
carries `drawn`, matched to the LIVE index through the span that draw created:
the four lines of a rectangle answer with its corners, a circle with cx/cy/radius,
the sketch's own frame with nothing. Measured on B30: indices 2-5 rectangle,
6 line, 7 circle, 1 none. The note states what the record is keyed by (document
name + sketch name, so it survives a close/reopen in one process and is absent in
a fresh one) and that it holds what was PASSED IN, not what CATIA solved to.

P1-17: `catia_list_features` and `catia_delete_feature` take `document=`. The
reader does not activate anything (measured: active stayed P17B while listing
P17A); the writer does, because every delete step resolves names in the active
part, and the switch is VERIFIED - a part held by an open assembly refuses, the
holder is named, and nothing is deleted. A delete that silently resolved names in
the wrong tree would remove something nobody named.

P0-2: the feature mirror is still not expressible, but the old description said
`AddNewMirror` "takes only a plane", which is measurably false. Read on B30:
`AddNewMirror(plane)` and `AddNewMirror(feature_ref)` give the SAME answer
(121 000 -> 242 000 mm3, the whole body twice); `AddObjectToMirror` is accepted
but only appends to a list that already holds the body (112 000 -> 224 000); on
a symmetric body it FILLS an off-centre pocket (232 000 -> 240 000); `Object` and
`MirroringObject` both refuse to be set. The refusal and the description now say
that, and the two-call recipe points at the new per-element coordinates, so the
mirrored profile can be typed from numbers instead of from memory.

0.3.159 answers the 2026-11-22 pair: a refusal that argued with its own schema
(P8), the inertia tensor without taking the front window (P2-22), a bevel that
reads its mode back (P1-21), grouped warnings (P9), a close that says what it
checked (P2-23), a probe that counts what it left open (P7), and a rule for 30
against 33 (P2-20).

The most important item there was not a capability.

P8 was a reply that argued with itself. `catia_fix_constraint` refuses at
`validate` with a message that names three measurement rounds and ends "WHICH
LAYER REFUSES IS NOT ESTABLISHED" - and the server envelope then REWROTE it with
"a stale pywin32 gen_py cache may be blocking resolution ... delete the
%TEMP%\gen_py folder ... a missing workbench licence can also lock methods". That
is the paragraph that led the previous report to a licence theory it had to
retract publicly. The schema was corrected in 0.3.154; the runtime constant was
not, because the envelope treated every UNSUPPORTED_CAPABILITY as its own to
explain. It now only explains a failure nobody explained - a bare AttributeError -
and that paragraph no longer names a cause it never measured.

P2-22: `catia_get_inertia(document=...)` answered `tensor: null`. The fix is not
the `borrow_focus` the report suggested - the VBScript takes the DOCUMENT and asks
that document for its SPA workbench, so nothing is activated. Measured on B30
2026-11-22 on a 40x40x40 block: the matrix is identical to the active-document
reading (1.70667e-05 on the diagonal) and ActiveDocument did not move.

P1-21: a 25/20 bevel now reads its feature back. `Mode=0` (catLengthLength) is a
real reading; `Chamfer.Length` and `Chamfer.SecondLength` are NOT - both raise
`Item.Length` through the typed and the dynamic dispatcher - so the reply says the
numbers are what was SENT and reports the volume removed against the ideal
L*a*b/2 (25 000.0 mm3 removed, 25 000.0 ideal on a 100 mm edge). `swap_distances`
flips the two, and is refused before CATIA is touched when there is no length2.

P9: seven in-context parts repeated one 300-character warning seven times; warnings
are now grouped per statement (1 line naming all seven). The note also states what
the flag means, measured: loading a part through its assembly does NOT set
`Saved=false`, so a false flag is a real difference - but a colour sets it too.

P2-23: an unconfirmed close now says what it CHECKED, with a deep walk into open
sub-assemblies, and admits when that walk could not be completed. P7: the probe
reports `documents_left_open` (0 on B30) instead of promising "closed WITHOUT
saving". P2-20: `distinct_vertex_positions` is 30 of 30 on the reporter's P01, so
"30 against 33" is three fewer places, not one place counted twice.

0.3.158 closes the rest of the 2026-11-21 report: three answers, one refusal, and
one note that now carries a control.

P2-8: `catia_diagnose` was 80 219 characters (capability_ceilings 63 752 of them)
and a client truncated it. `brief=true` keeps every section and every ceiling
member with its STATUS, replacing the evidence with `detail_chars` (23 011
characters measured); `sections=['mcp','session']` returned 3 584. Entries are not
dropped in brief mode - a missing member reads as "no such member", which is the
misreading this tool exists to prevent.

P2-20: the reporter's P01 reproduces exactly (33 faces / 65 edges / 30 vertices).
Their hypothesis was that a consumed sketch wire coincides with a solid edge and
the rule discards the real vertex with it; `include_vertex_points=true` answers
with coordinates, and on their own part the answer is no - all 26 dropped
sketch-wire corners are at least 5.0 mm from every counted vertex. A pocket whose
profile corners land exactly ON a block's bottom edge counts the new corners
(10/24/16), the same check from the other side. Both point lists are now published
so a disagreement with another kernel is settled point by point.

P1-13: the mid-plane note is in the reply, but not as the mechanism proposed. The
report's part split into duplicate pairs (37 faces against 33, 28.901 and
1191.621 mm2); a controlled through-cut from the mid-plane of a 100x60x20 block
here gave 10 faces - exactly what the one-sided cut gave. Both numbers are in the
note, because "always splits" and "never splits" are equally wrong.

P2-15: a batch delete of a consumed sketch left its `_FRAME` and three points
without a word - the cleanup loop only walked sketches this call deleted itself,
and quiet mode swallowed the refusal. Cascaded sketches are now in the same loop,
and the reply states what remained, why `auto` refused, and the by-name route that
still works once the sketch's name stops resolving.

P2-19: `hide_spec_tree` cannot exist and neither can an automatic crop. Measured:
18 plausible members on Application/Window/Viewer3D (SpecTreeWidth,
SpecTreeVisible, DisplaySpecifications, ViewportWidth, Layout, ...) all answer
"not found"; Viewer3D.Width/Height answer the CAPTURE size; Window.Width/Height
answer 116/0 for the same 300x400 window; Viewpoint3D exposes no Eye or
SightDirection, so no projection is possible. Hiding the solid and diffing two
captures fails too - the whole viewport redraws, grid included. `crop` stays the
route and the description now carries the measurements.

0.3.157 answers P1-11/P1-12 of the same report: rebuilding a part file leaves
every instance that pointed at it unreadable - the pose still reads, `PartNumber`
throws, and closing and reopening the assembly does NOT mend them. Measured on B30
2026-11-21 on a scene built from nothing (a 100x60x20 block, an assembly with four
posed instances, the file rebuilt as 120x80x30): 4 of 4 broken with every pose
intact, then ONE `catia_replace_component(component_name=[...], keep_name=true)`
call restored all four at `max_pose_difference_mm: 0.0` with their names and a
readable `PartNumber`. `keep_name` is not cosmetic: once the old name is free,
CATIA hands the next insert `.1` again, so all four repairs would have landed as
`A1_Piston_v3.1`.

The warning the report asked for could not go where it asked. With an assembly
open, the parts it references are in `Application.Documents`
(`component_of=<assembly>`) and closing one answers "STILL OPEN ... the close
request was accepted and deferred" - so `catia_new_part(overwrite=true)` is
refused with DOCUMENT_ALREADY_OPEN before any file is written. The sentence lives
in that refusal, because it is both the moment a caller is about to do it and the
last moment the instance names can still be read. `catia_list_components` now
publishes `broken_instances` / `broken_by_part` and names the one call that
repairs each part; the old advice pointed at `catia_add_component`, which keeps
neither the pose nor the name.

0.3.156 answers four of the 2026-11-21 report's twenty items, each measured
before and after; the changelog lists the rest with the reason they are not here.

P0-1: `catia_chamfer` gains `length2` for a two-distance bevel. The capability
was never missing - `AddNewChamfer`'s third argument has always selected
catLengthLength (mode 0), where the sixth argument is a second length. Measured
on a 100 mm cube edge: 25/20 removes exactly 25 000 mm3, against 11 374 mm3 for
25 mm at 20 deg.

P1-14/P1-16: a 1.4e-9 mm gap used to print as `0.000000` while the message said
the arc was off its circle, and the tolerance was a flat 1e-9 mm - 2.5e-11 of
relative accuracy at R40, past what a double holds, so a p1/p2 computed outside
CATIA failed on arithmetic. The tolerance now scales with the radius, small gaps
print in scientific notation, and the refusal states the threshold.

P1-17: a Part-vs-Product refusal names `catia_activate_document`.
P1-18: `catia_get_inertia` accepts the scope words its own reply publishes.

Not done, and why: feature-level mirror (`AddNewMirror.Object` is read-only on
this build), assembly constraints (environment), making `through_all` default to
both directions (it would change geometry for existing callers), edge-table
caching (a stale reference fails silently), and the broken-instance batch repair,
which is the next thing to build.

0.3.155 changes one tool description and no behaviour. 0.3.153 took the
2026-11-20 report's 17-instance assembly from 200 s to 87 s, and 0.3.154 measured
that scene - but neither version told a caller what to expect BEFORE the call.

The budget, from that measurement: 7 parts / 17 instances, the first touch of a
part costing 1.8 s (small frame), 3.9-13.6 s (crank arms and leg rod) and 19.0 s
(link, which also paid an STL export); 87 s cold and 13 s warm on
`method='vertices'`; 128 s cold on the DEFAULT mesh route, where every part pays
an export instead of a topology build. Note which is which: the default is the
slower one.

The same paragraph says why nothing cheaper exists to switch to -
`Measurable`, `Part`, `Body` and `SPAWorkbench` expose no bounding-box member on
this build (probed through the real dispatch), and the STL precision `ExportData`
uses is a global CATIA setting that cannot be passed per call. That is written
down so the next round does not re-probe the same three dead ends.

What a caller can act on is in the same sentence: instances are free once their
part is bounded, so the number to plan with is distinct parts; and `component=`
measures only what is needed.

Four tests pin the budget, the route each number belongs to, and those two
reasons. 2 473 tests.

0.3.154 withdraws one sentence from 0.3.153. That version closed P0 with
"the Fix UI command is not registered either: 'Fix' and 'CreateFix' both answer
'unknown command' while 'Update' is known", and read it as proof that the
Assembly Design constraint package was missing. It never ran a control.

The control: `Application.StartCommand` does not validate its argument on this
build. Measured in one session on B30, 2026-11-20: `Update`, `Fit All In`,
`Hide/Show`, `Fix`, `CATAssembly.CreateFix`, `CATAssembly.CreateFixT` and the
deliberately impossible `ZzzNoSuchCommand` ALL return None, and all but `Update`
open the same `未知命令` box. An unknown name is accepted exactly like a real one,
so the box says nothing about whether a command exists.

That makes this a consistency defect rather than a bad guess: `export.py` has
said since 0.3.151 that StartCommand "does NOT validate the command name (an
unknown one is accepted and then opens a modal 未知命令 dialog ... re-measured
2026-11-19, it hangs the caller)". One file had it right and four had it
inverted.

So the claim and the inference it supported are gone from the
`catia_fix_constraint` description, `_CONSTRAINT_EXPLAIN`, `_CONSTRAINT_CEILING`,
the `capability_ceilings` entry and the probe's verdict. Each now says `WHICH
LAYER REFUSES IS NOT ESTABLISHED`: the assembly constraint collection refuses,
the sketch collection accepts, and that is the whole of what this surface can
see. A licence and a configuration remain equally possible.

With B30 being the machine under test, the licence was checked rather than
described, and it settles nothing: `SystemConfiguration` exposes no
`Licenses`/`License`/`Licence` member on this build (probed through the real
dispatch - `Licenses` raises `AttributeError`, not an empty collection);
`C://ProgramData//Dassault Systemes` holds only `DraftSight`, with no `Licenses`
directory and no nodelock file; and every binary is present
(`CATConstraintModeler.dll`, `CATConstraintModelerItf.dll`,
`CATConstraintModelerUI.dll`, `CATAssemblyCommands.dll`), so an incomplete
install is ruled out.

`catia_probe_assembly_constraints` now runs `'Fix'` and `'ZzzNoSuchCommand'`
together and publishes `ui_command.StartCommand_validates_names`,
`negative_control` and `informative: false`, marking the step `ok: null` -
neither pass nor fail, because a `false` would be read as "the command is
missing", which is the mistake being corrected. Measured: both names return, both
open one box, constraints 0 -> 0, `INDISTINGUISHABLE`.

Seven tests pin the withdrawal, including one that requires the two files
describing StartCommand to state the same fact - the test that, had it existed in
0.3.152, would have kept the sentence from shipping. Nothing changed for callers:
the four mate tools still refuse at the validate stage with `modified: false`,
and `force: true` still reaches CATIA.

0.3.153 answers the 2026-11-20 re-test of 0.3.152. It confirms P1/P3/P4/P5,
leaves P0 and P2 open, and finds one new defect (P6) in a description. Its
sharpest sentence is about the declaration 0.3.152 already carried: the tools were
described as unavailable and still went to CATIA and came back with a COM_ERROR,
so the caller learned nothing at the moment they needed it.

P0 is now answered by refusing: `catia_fix_constraint`, `catia_coincidence_constraint`,
`catia_offset_constraint` and `catia_angle_constraint` return
UNSUPPORTED_CAPABILITY at the **validate** stage with `modified: false`, **0 ms**
and no COM call at all (measured on B30 2026-11-20), and `force: true` is the
documented way back in - it still reaches CATIA and reports CATIA's own
`方法 AddMonoEltCst 失败`.

`catia_probe_assembly_constraints` answers the question once instead of four
times: it builds two THROWAWAY documents (a product with two components and a
part with a sketch), tries Fix, coincidence and the UI command `Fix` - a message
box is answered from a watcher thread while the call is in flight - then runs the
CONTROL, the same AddMonoEltCst on a sketch, and closes both without saving.
Measured: ENVIRONMENT_LIMITED in ~15 s, workbench id `Assembly`, sketch control
creating `固定的.1`, `'Fix'` answering "unknown command" where `'Update'` is
accepted, and the caller's documents untouched.

P2: a part with more than 200 vertices is now bounded from its MESH instead of
from a 200-vertex sample. A 582-vertex part went from **41 054 ms / max y 3.1941**
to **1.0-1.6 s / 46.1033**, and an assembly holding two instances of it from
~140 s to **19.5 s cold, 1.5 s warm** - the rest is the STL export, not the
sweep. `allow_truncated: true` still returns the labelled sample. The route that
would have avoided all of it does not exist on this build: `Measurable` has no
bounding-box member, and neither do `Part`, `Body` or `SPAWorkbench` (probed
through the real dispatch, 2026-11-20).

P6: the `method` parameter said `auto` reads each component's VERTICES on an
assembly; the code has said `force_mesh = method in ('mesh', 'auto')` since
0.3.114. Fixed, with a test that pins the sentence and the source line together.

0.3.152 answers the 2026-11-19 report against 0.3.151 - a hexapod built from a
spec table, 17 instances placed to 4.45e-10 mm, and five things it could not do.
Its P0 was "assembly constraints are unavailable through every route", and this
round found which layer refuses instead of trying a sixth argument shape.

`Application.GetWorkbenchId()` answers **'Assembly'** with the product document
active, so the assembly workbench is up, and `StartWorkbench` is a **no-op** on
this build (None for a name that does not exist; no id change even for 'Part
Design'). So "the workbench was not activated" - a suspicion two earlier rounds
carried - is wrong. With it up, `AddMonoEltCst` still answers E_FAIL for **all 14
constraint type codes**, on the root collection and a child's, in an assembly
built in place and one built from saved .CATPart files, with the element given
as the component, its `ReferenceProduct`, the root product, and
`Selection.Item(1).Reference` - a route the earlier rounds had not tried, and the
only one that returns a Reference here (`Product.CreateReferenceFromObject` does
not exist). `AddBiEltCst` fails the same way.

What makes those failures mean something is a control in the same session:
`AddMonoEltCst(0, Reference)` **on a sketch** creates `固定的.1`. Same method, same
code, same CATIA. And the UI command is not registered either: `'Fix'` and
`'CreateFix'` answer "unknown command" while `'Update'` is accepted. That is the
first evidence in three rounds that points at the Assembly Design constraint
package rather than at this server's arguments.

The four mate tools now say `UNAVAILABLE IN THIS BUILD` in their descriptions,
`catia_diagnose` publishes a `capability_ceilings` entry with the same evidence,
and no pseudo-constraint layer was added: a tool that writes transforms and
calls the result a constraint would blur the one distinction this project spends
its replies on.

P1 - `catia_set_component_transform` takes `transform_13` (nine rotation entries
in COLUMN order, translation, scale) plus `translation_unit`. CATIA's own nine
numbers ARE the columns, so the conversion is a unit change and a scale check,
not a transpose - the first version of it transposed, and the acceptance call
caught it (cell A: a 90 degree turn placed 180 degrees out). Read-backs now also
report `if_read_transposed.differs_by_deg`, and say when the instance is
symmetric and cannot prove the convention at all.

P2/P3 - a vertex sweep that stops at its cap is **the box of a sample, not a
lower bound**. On a 582-vertex part, `method='vertices'` reads 200 and answers
max y **3.1941** where the part reaches **46.1033** - 42.9 mm short, on a side it
never visited - in **41 054 ms**; `method='mesh'` reaches 46.1033 in **181 ms**.
Cold measurables cost ~128 ms each and warm ones 4 ms, per part DOCUMENT (a
second 582-vertex part in a new document paid 71 087 ms again; a 24-cell part
paid 767 ms). Replies now carry `bounds_code: vertex_sweep_truncated`,
`vertices_missed`, `exact_envelope: false`, and a `summary` FIRST key, because
the reply's text is the JSON and "the first sentence" had to become a key.

P4 - `save_as_copy(part_number=...)` rewrites the copy's 零件编号, so inserting
`P06_mir_legrod.CATPart` gives `P06_mir_legrod.1` instead of `P05_legrod.6`.

P5 - `catia_sketch_profile(strict_arc=true)` refuses the silent centre move
(`ARC_ENDPOINT_OFF_CIRCLE`, deviation to 1e-6 mm, both real fixes named) instead
of moving geometry 0.0008 mm per arc.

0.3.151 answers the acceptance of 0.3.150: 8 closed, 3 partial, 1 untouched,
2 declined, and no regression. Two of the three findings share one cause -
**something computed from the caller's input was fed back as if it had been
measured.**

The arc rebuild did exactly that. To close profiles whose endpoints were
fitted a few hundredths off, 0.3.120 fitted a circle through the two ends and
the arc's MIDPOINT - and that midpoint is computed FROM the radius. It added
no information and froze the wrong degree of freedom, so the whole residual
came out as a radius change, amplified by 1/(1-cos(sweep/2)): 34x at 28
degrees, 3.4x at 90. The report's web arc (R72.367, ends 0.0027 mm off) became
R72.4594 with the centre 0.0924 mm away, and two faces the drawing calls
coaxial ended up 0.09 mm apart. The radius is now KEPT and the centre moves by
the size of the error itself - measured on B30 2026-11-19: R72.3670, centre
0.0028 mm away, `radius_mm: 72.367` read back from the sketch.

`ARC_RADIUS_MISMATCH` used to recommend 0.1768 on the dog-bone arc, and 0.1768
was half the chord - the HALF CIRCLE through the two ends, which turns a 90
degree corner into a 180 degree one. It now names the two real fixes (keep the
centre and take R0.2500, or keep R0.3500 and move each end 0.1000 mm) and says
the half circle is neither.

The 10 s that a single-edge chamfer spent in `edges resolved` was
`GetMeasurable`: 91 ms per edge on the first pass over 288 edges (26.2 s),
3.6 ms on the second, because SPA caches measurables itself. `Length`, the
only thing the table wanted, was 312 ms of it. So the table no longer reads
lengths it is not asked for, and naming an edge is 34.1 s -> 4.5 s. The
anchored path cannot skip the pass, so it reports it: `over 288 edge(s),
105 ms each`, plus the hint. Caching the table between calls was declined -
it saves the enumeration and risks handing back pre-rebuild references, which
fail by filleting whatever edge now has that index.

`catia_screenshot` can set the resolution after all: 0.3.103 measured
`Window.Width/Height` on a MAXIMIZED window, where the setter is a no-op, and
generalised to "cannot be done". Measured: 600x877 / 1100x900 / 1600x900
requested, exactly those written, window restored afterwards. A resized window
is not yet a resized VIEW - on a document created in the same call, a capture
0.25 s later still writes the old frame - so the written size is verified and
the capture retried. `crop=[x,y,w,h]` cuts the file with Pillow when it is
installed, and says the image was NOT cropped when it is not. The spec tree
and the axis triad still cannot be suppressed, and that is final.

The face count the 0.3.150 notes blamed on the split extrude was retracted by
the same reporter: one pad and two pads both give 72/191/120. `limit1`/
`limit2` stay for the tree and the volume; the schema no longer claims a face
count.

0.3.150 answered the 2026-11-19 report: one P0, eight P1s, five P2s - twelve
of the fourteen, with the other two named in the changelog rather than
dropped.

`catia_pad` and `catia_pocket` take `limit1`/`limit2`, so an asymmetric
two-sided extrude is ONE feature: measured on B30 2026-11-19, limit1=5 +
limit2=3 on a 20x10 profile gave z -3.000..+5.000 and 1600 mm3 with one shape
in the tree, where the report had to build two pads and measured the cost
(a face at the sketch plane, 72 faces against 47, area +12.48 %). `catia_shaft`
and `catia_groove` take `angle1`/`angle2`: 60/0 and 30/30 both swept
1570.7963 mm3 while the axial extent moved 5.000..20.000 to 8.660..17.320, so
Angle 2 really is the other side of the profile plane.

The single-edge chamfer that took 25-56 s was this tool's own bookkeeping, and
the reply now reports its phases (`edges resolved / features built / rebuild`),
which is how it was found: 17 501 / 16 / 16 ms. Three causes: the edge table
was enumerated a SECOND time after the probe points were deleted, on a belief
that measurement refutes (a reference taken before the probe closed builds a
fillet 38 ms later); the probe points were updated once PER ANCHOR with
`part.Update()` - a whole-document rebuild - instead of once in total with
`UpdateObject(set)`; and the rebuild after one new feature was also the whole
tree. Same call, same block: 17.7 s -> 0.86 s. A residue is stated rather than
hidden: the same call measured 0.72 s and 9.0 s minutes apart, always inside
`edges resolved`, so a slow call now says which phase was slow.

Assembly constraints were probed once more with the five routes the report
suggested (ReferenceProduct, the root product, CreateReferenceFromName with
three path shapes, ApplyWorkMode 0/1/2, StartWorkbench under four names) and
all of them still answer E_FAIL; GenerateConstraints does not exist on the
type. So `catia_new_product` now states that ceiling in its own reply, with
the evidence and the way out, instead of letting a caller find out after eight
components.

An arc whose radius and endpoints disagree is refused once, with both radii
(`ARC_RADIUS_MISMATCH`) - the report's dog-bone was drawn at R0.35 with ends at
R0.25, moved each end 0.1 mm, and only the pad noticed two calls later. A part
with no file_path is refused before it exists. `delete_feature(dry_run=true)`
names what a delete would take. `boolean(target_body=...)` accepts
active/first aliases, so a localized body name is not needed.
`list_features` counts frame-datum elements by owning sketch. `run_plan`
keeps its step trace under `summary` when an assertion fails, but compact.

0.3.149 answered the two findings of the 0.3.148 report, and both were a
criterion whose INPUT was not the thing it claimed to judge.

`cleanup_frame_datum="auto"` compared PLANES, and a plane is infinite: the
reporter's part spreads frame sketches over z = 0 at different origins, so
`auto` refused them all - the same non-cleanup it was introduced to fix, with
a new sentence. It now compares the whole absolute axis system, origin and
directions both, which is what a datum is. Measured on B30 2026-11-18: two
frames on z = 0 with datum points 50 mm apart report origins (0,0,0) and
(50,0,0) with the same H and V, and forcing the first one's cleanup answered
"Part updated successfully"; a sketch built ON `<owner>_FRAME` by name
reports the identical triple (gap 0.000000 mm) and is still refused. The
reply names the sketches that share the plane but not the datum, with the
distance between the origins. The reporter's first suggestion - compare
`Sketch.Reference` - does not exist on this build: `getattr` returns
something for `Reference`, `Support` and `Plane`, and using it fails with
`'NoneType' object has no attribute 'Name'` (probe v0462).

Deleting a sketch a pad consumes was diagnosed as a corrupt file and sent the
caller through an update that could not help. The cause is one sentence long:/nCATIA does not let a consumed sketch go on its own - measured both ways, it
can refuse the delete, and it can accept it and leave the pad failing every
later update. Part Design features answer `.Sketch` (`凸台.1.Sketch.Name` ->
'SK_A'), so the check is a read before the attempt: `SKETCH_CONSUMED_BY`
names the feature, nothing is attempted, `modified` is false. The batch form
then had to learn two things, both found by the acceptance run: put every
consumer BEFORE the sketch it consumes (so `names=["SK_Q", "凸台.2"]`, the
order anyone writes, cannot delete a profile out from under a live pad), and
count a sketch a feature took as removed-with instead of as a failure - the
first run reported a complete success as "Deleted 1 element(s) for 2 name(s)
given. Failed (1)". A GSD element that consumed the sketch is still
invisible to that scan, and the delete-failure reply now says so, with the
count of features it managed to ask, before it mentions a dead reference.

`sampling_limited_by` joins the structured spline data: `"cap"` when the
32-per-span budget ended the fit, `"samples"` when the caller's own count
did, `null` when the tolerance was met - so `sampling_tolerance_met: false`
no longer has to be read as "this curve cannot do it".

0.3.148 fixed an error of my own arithmetic and answered three smaller findings
from the same 2026-11-18 report. The bogus one first: `catia_sketch_spline`'s
"drawn error" reported 99 900 mm for an R=100 quarter circle, because `frame_of`
handed `point_world` the caller's raw direction vector - a frame given as
`u=[1000, 0, 0]` (how you say "along +X") multiplied every sketch coordinate by
1000, so the probes were placed a thousand times too far away and the reading was
the distance to them. The sketch was never wrong: the same curve padded to
78 539.8 mm3 against an analytic 78 539.816. `frame_of` now returns unit axes,
and a reading larger than the span of its own probe points is published as
`unverified` with the number and the reason, never as a bound.

The report's P1 - "the mirror counts an overlapping solid twice" - is refuted by
measurement: its own body sits at z 990..1010 plus a pad at z 0..10, so nothing
crosses the plane and 2x IS the union (132 000 -> 264 000, reproduced). A body
the plane really cuts through answers 36 000 -> 40 000, not 72 000. The reply was
the problem: it said "UNIONED" and left `delta == volume` unexplained. It now
reads the vertex envelope along the plane's normal BEFORE the mirror and says
which case it found, flagging "TREAT THE VOLUME AS SUSPECT" only when the
vertices really do sit on both sides.

`cleanup_frame_datum="auto"` no longer asks "are there other sketches" (true in
every real part, so it never fired) but "is another sketch on MY plane", read
from `Sketch.GetAbsoluteAxisData` through the CATScript route - the plain call
answers 「方法 GetAbsoluteAxisData 失败」. Unknown reads as "might be", never as
"no". And `catia_sketch_spline(structured=true)` returns the two errors as
numbers, which a plan step now keeps as `metrics` instead of dropping.

0.3.147 answers the five residuals of the 2026-11-18 acceptance report. The
sampling default went from 0.01 mm unbounded to 0.03 mm with at most 32 samples
per span - a quadratic now costs 17 point elements and a cubic 33, against 65 and
129 - because those points ARE the curve and `GeometricElements` has no Remove,
and every reply says what a tighter target would cost. A plan's step now keeps
BOTH ends of a truncated result, so the two error numbers survive; the spline
writes them in its first sentence. `cleanup_frame_datum` defaults to `"auto"`
because probe v0457 showed `true` breaks a second sketch built on the same datum
(需要修改绝对轴定义, part update fails), so it cleans up only when that was the
last sketch in the body. `catia_get_color` accepts the historical `structured`
argument (the schema never had it - not a 0.3.146 regression), and a mirror of an
already-symmetric body deletes the node it created and answers `no_change: true`.

0.3.146 finishes the two items 0.3.145 named and left alone. Each needed a
measurement before it could be written, and both changed the answer.

* **`catia_sketch_spline` takes the control points it was always given.**
  `control_points` + `degree` (+ optional `knots`, `weights`) now define a
  B-spline, and the report's own numbers are the reason this is not just a new
  parameter: its P05 lobes came out +4.20 % in volume with the control points
  typed into `points`, −0.00027 % once the real curve was sampled. CATIA cannot
  be handed the curve - measured on B30 2026-11-18, `Factory2D.CreateSpline` is
  the only sketch-spline constructor, it interpolates THROUGH point objects, and
  `Spline2D` answers nothing about degree, knots or control points - so the
  curve is evaluated in `catia_mcp/nurbs.py` (de Boor, rational) and drawn
  through its samples. The reply carries BOTH errors: the sampling error
  (arithmetic) and the error of the curve CATIA actually drew, measured between
  the samples against the `Spline2D` itself (33 points / 0.0063 / 0.000000 mm on
  the report's SP15, 65 / 0.0067 / 0.000000 on SP16). The report's 17-point curve
  is 0.1057 mm on SP16 - over the 0.02 mm local tolerance in its own spec, which
  is why 16 samples is not the default. Passing control points as `points` is
  now refused outright: on the same witness points the two readings are 5.856 mm
  and 0.941 mm apart.
* **A frame sketch takes its scaffolding with it.** `catia_create_sketch` names
  the datum `<sketch>_FRAME` and the three points `.O/.U/.V`, because ownership
  cannot be asked afterwards (measured 2026-11-18: `Sketch.Plane`/`Support` do
  not exist, `AbsoluteAxis` answers no GetAxisData, the plane has no
  FirstPoint/SecondPoint/ThirdPoint, and the points arrive as anonymous 点.N).
  `catia_delete_feature(cleanup_frame_datum=true)` then removes all four, plane
  first. A sketch made before 0.3.146 is reported with the candidates instead of
  guessed at - deleting the nearest-looking datum would take another sketch's
  support with it.

B30: `scripts/b30_v0456_acceptance_spline_frame.py` 15/15, round 18's acceptance
still 10/10 and 11/11. 2339 tests.

0.3.145 answers the 2026-11-17 M113 report - four of its six items, with the two
that need design work named instead of half-done:

* **`catia_mirror` no longer undoes a cut.** It is `AddNewMirror(plane)`, which
  mirrors the WHOLE body and UNIONs the copy: on a box with a pocket 80000 ->
  160000 mm3, and on the report's groove 26228730.962 -> 42188262.4593, the
  pre-groove volume, reported as success. The seed property that would make it a
  feature mirror is read-only (`Property 'AddNewMirror.Object' can not be set`),
  so a cut seed is now refused with the volume in `data`, `feature=` is refused
  with the two-call recipe, and the body operation is behind
  `allow_body_mirror=true` with the volume on both sides.
* **The anchor retry re-matches instead of re-using dead references.** A failed
  batch invalidates every topology reference taken before it, and the anchor path
  was handing its retry exactly those - which is why a batch stuck at 2/4 stayed at
  2/4. A miss now also carries `data.missed[]` with `nearest_edge` and
  `distance_mm`.
* **`catia_close_document` takes the stem**, the same four tiers
  `catia_activate_document` has had since 0.3.32, still refusing ambiguity.
* **`catia_run_plan` keeps its step records when the ASSERTION fails** (no step
  failed, so `summary=true` used to answer with an empty list).

0.3.144 answers a stall that round 17's all-green data exposed: four inside
stations came back with `gap_mm == start_distance_mm` - the walk never moved,
because the nearest point sat at right angles to the axis - while the tip said the
line "does not come within 0.001 mm of the surface". On a r=15 cylinder that is
measurably false:

```
start (0, 0, 25) along -Y   before: not converged, gap 15.0   now: 15.000, gap 0
start (5, 0, 25) along -Y   before: not converged, gap 10.0   now: 14.142016
                            exact answer 14.142136, hit 0.000000 mm from the skin
```

The walk now **restarts at the distance it has already measured** (that number is
how far away the surface was found to be) and keeps going, once per station, with
`stalled` / `restart_mm` on the row. **The direction decides, not the size** - both
ends of a line through a closed shell are crossings, symmetric to within a
millionth on that cylinder, and "smallest gap wins" answered -14.142 for a station
whose requested crossing was +14.142. The tip now says what was measured instead of
claiming the line misses the surface, and a restart that cannot converge is still a
miss with `offset_mm` null. Calibration on a two-crossing station answers
`ok: null` with the hit drift, because "the offset should grow by 0.5 mm" does not
hold when the two calls meet different walls - one-crossing stations are unchanged
(read 0.5000, drift 0.0000).

0.3.143 is one sentence, and it is a CI finding rather than a report one. The
warm-time note in `catia_mcp/regime.py` named the previous call as "**The**
previous warm call … came back as 0 ms" when the clock could not resolve it, and
as "… **for the** previous warm call on this document" when it could - so which
sentence a caller saw was decided by how fast the machine was, and the 3.10 CI
runner went red on a three-week-old test while 3.12 stayed green. Both branches
now use the same words; the zero case still refuses to quote a percentage, and a
new pair of tests pins all three shapes (resolved, zero, no previous call).
Nothing else differs from 0.3.142.

0.3.142 makes a miss in `catia_surface_probe` unable to look like a height, and
stops `inside_solid` meaning two things:

* **A row that did not reach the surface carries no coordinate.** `offset_mm` and
  `surface_point` are now null and `usable` is false, with what the iteration did
  reach under `last_iterate_mm` and `gap_mm` saying how far off. Six decimals next
  to a 0.2-0.8 mm gap is how round 16 got stations that read like hits.
  `stations` / `usable_stations` count them at the top of the reply.
* **`inside_solid` is a fact about the point, not about the ray.** The hedge that
  answers null when the query lies ON the target was fed the ray's convergence, so
  every along row whose line missed came back null while nearest mode said true.
  Measured: station (20,15,10) inside a 40x30x20 box, z=20 face along -Y ->
  0.3.141 null, 0.3.142 **true**.
* **It asks every body, and names them** (`inside_checked_against`). Asking
  `part.MainBody` alone answered false for a station inside a second body 100 mm
  higher - measured, and exactly the three unexplained false rows in the report.
* **Calibration runs on the first station that can carry it**, not on station 1,
  and reports `calibration.station` of `calibration.stations`.
* **The gap now belongs to the iterate it is published with.** `_solve_axis`
  stepped before testing, so `gap_mm` was measured at t_n and the point came from
  t_(n+1): a cylinder station printed `gap 0.000719` while 0.9 mm short. Fixed, and
  the acceptance re-measures the published point with an independent nearest call
  (10.000000 vs 10.000000). The same fix removes a premature stop, so a
  shallow-angle station that 0.3.141 cut off at gap 0.00108 mm now converges at
  0.00048 and reads **18.819016** against the analytic 18.819660.

**Threshold change to know about:** this stricter whole-gap rule means a surface
that reported 16/16 converged under 0.3.140 will report fewer, and the ones that
stop short no longer carry an offset at all. That is the point - a station 0.2 mm
off the skin is not a height - but a pipeline that branched on `converged` will
see different counts.

0.3.141 fixes the two credibility defects round 15 found in the tool 0.3.140 had
just added, and a third one it exposed:

* **Calibration now runs in both modes.** `calibration.ok` was null on every
  `direction` call - the along-mode rows carry no normal, and the nearest-mode
  calibration needs one - while the description promised "every call calibrates
  itself". Along mode now starts the same ray 0.5 mm earlier, where the answer is
  exact: the hit cannot move and the offset must grow by the stencil (measured
  10.999958 -> 11.499958, drift 0.000006 mm).
* **Convergence is the whole gap, not its axial component.** A foot displaced
  tangentially used to stop the iteration and read `converged: true` next to a
  2.4 mm gap - round 15's "fake hit". And rows whose query point is inside the
  part's solid now carry `inside_solid`, on a FACE target too, which is where the
  report needed it.
* **A named face is now that face.** `Face.N` used to go through the generic
  resolver's Extract, which on a 40x30x20 box answers **Area 5200.000 mm2 - the
  whole shell** - against 1200.000 for the face. "Distance to Face.1" was
  therefore the distance to whichever face was nearest. Taken straight from the
  topology search, Face.1 and Face.2 answer 10.5 and 9.5 mm from the same inside
  point, and nothing is added to the tree.

0.3.140 answers the round-14 P0 with a tool, and fixes the two P1s that were
answers the tool list already had and did not say:

* **`catia_surface_probe` (154th tool).** Given a surface and points, it returns
  the **closest point on the surface**, the distance, the **unit normal** there,
  and - with `direction` - the **surface height along your axis**. Verified on a
  cone whose radius is analytic: 5 stations, worst radius error at the foot
  **0.000000 mm**; along +Y the offsets came back 10.999958 and 15.499941 mm
  against 11.0 and 15.5. The normal is the foot-to-probe vector, so it costs no
  extra read, and the call **calibrates itself** (first foot stepped 0.5 mm off,
  re-read, 0.5000 mm) before it quotes anything. It also names what is NOT the
  same thing: a nearest point is not the height on your axis (1.10 mm apart on
  that cone), `AddNewProject` is 0.4128 mm off a true foot, and an inside point
  on a BODY reads 0.0000 and hands back itself, so those rows are flagged
  `on_surface_or_inside`.
* **`catia_delete_feature` on a body's name now points at the tool that can.**
  An empty body left by a failed loft answered "No feature ... named", while
  `catia_delete_body` had existed all along. It is now `BODY_NOT_FEATURE` with the
  feature count and `next_actions`.
* **The two descriptions that disagreed about coordinate points now name the
  condition.** `create_points=false` (default): 6 coordinates -> 1 element -> 0
  after the delete. `create_points=true`: -> 7 elements -> 6 left, `cascade=true`
  removes them. Both measured on B30 2026-11-16.

0.3.139 fixes the one P0 the 2026-11-16 report still found, reported twice before
it was fixed - and the reproduction narrows the cause:

* **`1/2 edge(s) done` is a failure now.** It used to be prose, so a caller that
  branches on status read a half-applied bevel as success and `catia_run_plan`
  counted the step as passed. `done < requested` raises `PARTIAL_EDGES_FAILED`
  (or `EDGES_REJECTED` when none built) with `applied` / `rejected` /
  `rejected_reasons` in `data`, and `modified` tells "this failed" apart from
  "nothing happened". Both fillet and chamfer, because they share the code path.
* **The trigger is a shared VERTEX, not 'a pair of chamfers'.** Measured on a
  plain box: two OPPOSITE top edges 2/2, two ADJACENT top edges 1/2, all four
  2/4. The 2026-11-13 experiment that made this a `NOT_REPRODUCED` ceiling entry
  always used opposite edges - which is why six cells passed while the report kept
  coming back. The ceiling now names the trigger and still says the mechanism is
  unexplained.
* **AND IT IS MEASURED NOW (0.3.166) - because "it built" was not the whole
  story.** The 2026-12-02 report's part has 10 mm wall edges whose upper end lands
  on a tangency seam, and R3 on one of them removed **165.5690 mm3** where the
  edge can account for **19.3142** - 8.57x, 85.7 mm of edge - while the tool
  answered `Fillet created`. Every path now reads the body's volume before and
  after and compares it with `(1 - pi/4) R^2 L`; above 3x the feature is rolled
  back, the batch is retried one edge at a time to name the offender, and the call
  fails with `FILLET_OVERCUT` carrying `removed_mm3` / `predicted_mm3` / `ratio` /
  `chain_mm` / `edge_length_mm`. The threshold is measured on both sides: a
  legitimate fillet that runs into its own end face came to 1.34x and still
  passes, and R5 on a 100 mm edge answers 536.5046 against 536.5046 (1.00x).
  `allow_overcut=true` builds it anyway. See the propagation limit below for why
  CATIA does this at all.

* **The all-edges path still answers in prose**: there the caller named no set,
  and an 8 mm bevel on a 15 mm edge refusing is arithmetic.

0.3.138 went back to the three items 0.3.137 had written off in one sentence each,
and found that two of those sentences were wrong - one in the tool's favour and
one against it:

* **A colour was never on screen until the part updated.** Counting red pixels
  after each step of a body colour: set red, capture -> 0; `refresh_display()`
  -> 0; `part.Update()` -> 122 516. Every reply before this version read the value
  back and called it done. `catia_set_color` now flushes both paths and says so
  when the flush fails.
* **`Face.N` is refused, with numbers.** Setting one face red turns the WHOLE
  solid red (122 516 px), setting a second one green turns it green, and the body
  never moves off `#D2D2FF` - the colour is on the solid's display properties, so
  every face answers with whatever was written last. A local finish needs its own
  BODY: measured red 48 121 / green 49 088 in one capture.
* **The clean-screenshot leftover was a BODY datum, not `Part.OriginElements`.**
  `body.HybridShapes` is `['Datum_xy_30', '多截面实体.1']` - the solid is a member,
  which is why 0.3.126 emptied it and lost the model. It is now walked by name
  against `body.Shapes`, so the datum goes and the solid stays (centre light 0.591
  before and after). The three absolute planes really are not drawn: hiding them
  leaves the capture byte-identical, on a pad part and on a loft part - 0.3.126
  was right, and this version's first probe said otherwise by comparing a 400x300
  frame with a 768x744 one.
* **A spline has no dimension of its own, but its control points take one.**
  `AddMonoEltCst(LENGTH)` works on a LINE and fails on the spline (three argument
  forms, two kinds). `catia_sketch_constraint(type='distance',
  geometry_index_1=2, geometry_index_2=4)` then
  `catia_set_constraint_value(value=140)` moves the pad 165 856.31 -> 199 723.17
  mm3 - so an imported outline can be parametric; it needs a named dimension on a
  chosen pair of control points, not a missing capability.

0.3.137 is what two reports found wrong with 0.3.136, including two of this
project's own mistakes:

* **The multi-view check could say "aligned" about two views 70 mm apart.** It
  compared a plane's NORMAL (Z, which is 0 for every sketch on `xy`) and treated
  a zero-width range as agreement. It now compares only the axes a frame's u/v
  point along, ignores zero-width ranges, and requires every shared axis to
  overlap: "view 1 and view 2 share a sheet direction but do not line up: X
  0.000..60.000 vs 70.000..130.000 mm" - NOT aligned, instead of "is one part".
* **The world boxes printed `min > max`** because the six numbers were unpacked
  in the wrong order. Both numbers and sentence are now checked against each
  other (`X 0.000..15.367 Y 0.000..23.876 Z 0.000..0.000`).
* **A real sheet lays its views side by side, and one anchor cannot close that
  gap.** Each view now takes `placement={'origin_2d': [x, y]}` or
  `align={'view': 1, 'axis': 'x', 'anchor': 'center'}`. Measured: `align` moves
  the second view -70.0000 mm and two pads then share X 0.000..60.000.
* **A refused sketch name deleted nothing** (it said "Nothing was kept" while
  `TopSection_new` stayed in the tree), and **the deviation probes left an empty
  `MCP_Probes`** - `HybridBodies.Remove` does not exist on this build, while
  `selection.Add(set) + Delete()` does (1 -> 0).
* **`catia_get_bounding_box` only looked at `Part.MainBody`**, so a solid in a
  second body answered "no solid shape yet" while `catia_get_inertia` read
  2 577 mm3 from it. It now takes `body=`, falls back to the one body that holds
  a solid and says so in `scope`, and refuses with the list when two do.
* **A plan that only ACTIVATED a document listed 36 pre-existing elements as its
  own** and offered a rollback that would have deleted them. Nothing in a
  switched-to document is attributed to the plan now.
* **A swept solid that folded back on itself reported `ok: true` at 1.4 % from
  the ruled sum.** The reply no longer claims that agreement proves the shape,
  and it now checks the **growth rate** between stations (the report's case
  reaches 2.53 mm of radius per mm of spine) - the one shape signal a sweep owns.
* **`catia_solid_loft(closing_points=[...])`** passes the closing point that
  `AddSectionToLoft` has always taken as a third argument and always got `None`.
  Measured: 4 523.6938 mm3 automatic, 4 523.8263 mm3 with the point at each
  section's +Y extreme. `SetSectionCoupling` exists but every call answers
  `<unknown>.SetSectionCoupling`, which is recorded as a ceiling rather than
  papered over.

0.3.136 finished the two items both 2026-11-15 reports left open - C2, "multi-view
has no datum", and R2, "the conversion's cost cannot be read back":

* **Multi-view, one sheet frame.** `import_drawing(views=[...])` imports several
  regions in one call, one sketch each, all shifted so ONE anchor sits at the
  sketch origin. Per-view `origin='bbox'` - the only thing available before - put
  every view's own corner at (0,0), which is exactly what loses the alignment.
  The shared axis is the views' `u` direction, so a FRONT view is
  `{"type":"frame","origin":[0,0,0],"u":[1,0,0],"v":[0,0,1]}` and a TOP view is
  the same with `"v":[0,1,0]`; both put the sheet's x on world X. Measured on B30
  2026-11-15: a 60 x 40 front view and a 60 x 25 top view padded to an X range of
  **0.000..60.000 in both solids**, and the front view alone is already
  0.000..60.000, so the agreement is not the two boxes covering for each other.
  The reply compares the views' world boxes and names the axes they agree on -
  or says **NO axis** agrees, which is what `xy` + `zx` answers (their u vectors
  are +X and +Z).
* **`deviation_mm`, measured rather than promised.** `import_drawing(
  profile_mode='spline')` and `catia_gsd_spline(element=...)` now probe the
  outline's side midpoints - where an interpolating curve bulges - and three
  corners it must pass through. Measured on B30 2026-11-15, a 60 x 40 rectangle:
  corners **0.0000 mm** (the calibration), side midpoints **18.3594 mm** for the
  sketch spline and **13.8286 mm** for the 3D spline. The two numbers differ
  because they are different curves: on a 100 x 40 rectangle the same midpoint
  reads **33.1387** and **25.6325 mm**, and at the centre 41.1690 vs 45.6325. So
  each side reports the deviation of the object it measured, and neither quotes
  the other's.
* **The probes are coordinate points, not curve samples.** A point-on-curve
  cannot be put on a `Line2D` inside a sketch, nor on a closed spline - both
  answer 「方法 UpdateObject 失败」 (measured 2026-11-15). Nor can a sketch report
  where it is: `GetMeasurable(<sketch>).Length`, `.Area`, `.Volume`, `.GetPoint`,
  `.GetCOG`, `.GetPlane` and `.GetBoundingBox` all fail, which is why the world
  box in a multi-view reply is computed from the frame and the alignment is
  proven by padding.

0.3.130 made the drawing path answer the questions a two-page sheet actually
asks, on that same file (297.011 x 210.016 mm per page, as a PDF reader reports):

* **`page`** picks one page (1..N in write order). Both pages used to land in one
  coordinate system and `source` reported the page's OBJECT id, so a two-page file
  said "page 12". Page 1 is 1 417 contours, page 2 is 878.
* **Geometry outside the page and outside a clip is dropped.** 86 of 86
  rectangular clipping paths applied, 989 painted paths removed on page 1 - the
  imported bounds are 277.75 x 201.45 mm against the page's 297.01 x 210.02, where
  the reply used to say 372 x 271.
* **A PDF's circle is a circle.** The four Beziers every drawing program uses are
  fitted back to a real arc (632 on page 1, 69 genuine free-form curves sampled);
  a 40 x 20 plate with a Bezier D10 hole pads to **7 214.61 mm³** against the
  analytic 7 214.60, where a 16-sided hole would have been 7 234.63.
* **`max_aspect` and a size histogram** because a frame's edge line is closed,
  346 mm long and 0.17 mm thick: 8 closed contours became 7, and the histogram
  puts the size cliff on paper instead of making `min_size` a bisection.

## Tool reference

| Group | Tools | Notes |
|---|---|---|
| Document | 12 | new/open/save/close/list + `catia_save_as_copy`; `catia_save_document` retries around dialogs |
| Sketcher | 20 | lines, rectangles, circles, constraints; reopen a closed sketch and delete one element; `catia_sketch_copy` replays a profile onto another plane; `catia_sketch_strokes` draws a whole letter outline in one call, and `catia_text_strokes` supplies those outlines from a built-in single-line font (it can hand the points back, and always reports the box the text occupies; its baseline runs along the sketch's own +H); `catia_sketch_ellipse` draws a slanted ellipse in one curve AND makes both semi-axes dimensional constraints (so a user parameter drives them - `set_parameter` on 7 undriven ellipses changed nothing, measured 2026-11-14); `catia_set_constraint_value` changes one sketch dimension and reports what moved; `catia_sketch_profile` draws a MIXED outline - straight runs and arcs, each with its own primitive - in one call, and checks the junctions on the endpoints that will be DRAWN (it rebuilds each arc's circle through them); `catia_sketch_gear` draws a closed CCW involute spur gear contour (with optional bore) from pure math |
| Part Design | 34 | pad, pocket, groove, fillet, var_fillet, chamfer, hole, patterns, mirror, shell, solid loft, stiffener, bodies (create / list / delete)… since 0.3.139 a fillet/chamfer that leaves a NAMED edge out is `PARTIAL_EDGES_FAILED` with the applied and rejected lists, instead of a `1/2 edge(s) done` sentence; `catia_face_loops` counts a planar face's outer and inner loops from the topology (closed rims read analytically, open loops sampled); since 0.6.0 `catia_resolve_face` / `catia_resolve_edge` resolve canonical face/edge fingerprints across rebuilds; since 1.1.0 `catia_var_fillet` builds variable-radius fillets; since 1.5.0 `catia_stiffener` builds Part Design ribs |
| Generative Shape Design | 43 | wireframe and surfaces, extract, `boundary`, `heal`, `fillet_surface`, `spine`, `rotate`, `translate`, `circ_pattern` (rotate+join), `plane_normal_to_curve`, `plane_angle`, revolve + close surface, and `catia_surface_engrave` (a constant-depth groove along a curve on a curved face, with `curves=[...]` for a whole word in one boolean); `catia_solid_tube` sweeps one circle along a curve into a closed solid (the six-step bend in one call); `catia_gsd_splines` builds a whole section chain in one call (17 calls become 1, a mid-chain refusal reports what exists instead of rolling back, and `source_file=` reads those sections from a JSON or CSV file); `catia_solid_sweep_variable` sweeps a RADIUS TABLE along a spine - one profile per station, one loft through them, judged against the ruled-cone sum (8 168.2 mm³ against 8 168.1 on a 50 mm cone); since 0.3.126 a station may be an ELLIPSE (`[[t, rx, ry], ...]`, semi-axes), built as a closed spline through 64 points that lie on it because GSD has no ellipse primitive - measured at -0.001 % of the exact perimeter, and 1 099.56 mm³ against the analytic 1 099.56 for a 10x6 -> 5x3 loft; `catia_measure_deviation` samples a curve along its length and reports how far each sample sits from a body or a face; `catia_surface_probe` answers the other direction - given points, it returns the CLOSEST POINT ON THE SURFACE, the distance and the normal there, and with `direction` the surface HEIGHT along that axis (verified against a cone whose radius is analytic, 0.0000 mm; the normal is the foot-to-probe vector, and every call re-reads one foot stepped 0.5 mm off before quoting anything); `catia_helix` builds a helix (pitch or turns, axis, start_angle, handedness) and `catia_sweep_cut` cuts material by sweeping a closed profile along a guide (profile_points builds the polygon and joins it; a multi-line sketch is not one curve); a GSD element or set is removed with `catia_delete_feature` |
| Assembly | **20** | upstream 9 + get/set component transform, rename, list constraints, `catia_add_assembly_constraint` (B30/B32 verified 9 types + nested sub-assemblies), **`catia_probe_assembly_dofs`** (6-DOF perturbation probe incl. nested sub-assemblies & restore), copy component, replace component, relative placement, solve alignment, assembly audit |
| Appearance | **3** | `catia_colorize_assembly`, `catia_set_color`, `catia_get_color` - per-instance colour in an assembly, per-node in a part; since 0.3.138 the write flushes the part (a colour is not on screen until `part.Update()`) and `Face.N` is refused with the measurement, because on this build it colours the whole solid |
| Measurement | **11** | inertia, distance, bounding box\*, **`catia_get_extreme_point`** (exact extremes, no mesh), parameters, **`catia_inspect_editable_parameters`** (cold-start L4 parameter/constraint/risk discovery), **`catia_l4_edit_parameter`** (guarded L4 edit, nested sub-assemblies, atomic batch `edits` + reload verification), `catia_check_surface`, `catia_shape_audit` |
| Export | 4 | STEP / STL / IGES hand-off |
| Knowledge | 6 | parameters, formulas, relations, design tables - upstream's five, measured and corrected, plus `catia_apply_design_table` |
| Drawing | 13 | upstream's drafting module, measured, plus `catia_drawing_set_sheet` and `catia_drawing_add_frame`: new drawing, generative view (plane / face / body), projection, section, detail, text, table, generated and manual dimensions, paper size, border and title block |
| Planner | **4** | `run_plan`, `measure_topology`, `execute_ir`, `export_ir` |
| Diagnostics | 3 | `catia_diagnose` (full probe: factories, type libraries, ceilings), `catia_server_info` (0.3.127 - name, version, tool count, CATIA release; no probes, never connects), `catia_probe_assembly_constraints` (0.3.152 - one call that answers "can this machine create assembly constraints at all?", with a verdict, using two throwaway documents it closes again) |
| Blueprint | 2 | `catia_read_drawing` (0.3.128 - DXF/SVG/vector-PDF to contours, counts, layers, bounds in mm, and since 0.3.135 `curves` / `loft_ready` per contour; never connects), `catia_import_drawing` (0.3.128 - the same, drawn into a sketch at 1:1 and closed; since 0.3.135 `profile_mode="spline"` for ONE curve per contour and a frame `plane`; since 0.3.136 `views=[...]` for several views on ONE sheet frame with `deviation_mm`; since 0.3.137 each view takes `placement`/`align`, and the alignment check only reports axes that really overlap) |
| Sheet Metal | 2 | `catia_sheetmetal_parameters` (0.3.133 - read and set thickness / bend radius / K factor / relief through `part.Parameters`, cross-checked against `GetThickness()`), `catia_new_sheetmetal` (0.3.133 - a part that carries the set). Geometry is NOT here: no wall, flange, bend, unfold or flat pattern, because `SheetMetalFactory` exposes no `AddNew*` |

#### Knowledgeware (6 tools, 0.3.63)

Upstream's five were dropped when this fork was cut, and came back after each was
run on B30 (`docs/upstream-diff.md` §8 explains what that costs). Four things in
upstream's code did not behave as written, so the port is a rewrite:

| Tool | What it gives you | What upstream had wrong |
|---|---|---|
| `catia_create_parameter` | Six types; an existing name gets its value set | `bool("false")` is True in Python, so a boolean sent as text was inverted. Parsed properly now, and unknown text is refused rather than guessed |
| `catia_set_formula` | A formula driving a parameter, by name or by the parameter's full path | The target lookup is exact and LOCALIZED: a Chinese build names a pad's height `零件几何体\凸台.1\第一限制\长度`, so the English path in upstream's own docstring is not found. The failure now lists near matches |
| `catia_list_relations` | Formulas, tables, rules, checks with their bodies | — (a relation's `Value` really is its expression; measured) |
| `catia_delete_relation` | Delete one by name | — |
| `catia_create_design_table` | A table from a sheet, associated to parameters by column header | It could create a table and never apply one - see the next row |
| `catia_apply_design_table` | Switch the part to row N of a table | **New**: upstream calls `ConfigurationName`, which the DesignTable interface does not have. The real member is `Configuration`, it is writable, and writing 2 on a two-row sheet moved the part (LEN 20 → 30) |

**A length column without a unit is read in METRES.** A sheet row reading `30` set
a 20 mm parameter to 30000 mm; `30mm` and `0.03m` both gave 30. Both the create
and the apply reply say so, because the alternative is a part 1000x too large
with a success message.

#### Drafting (13 tools, 0.3.64-0.3.65)

Upstream's module, ported only after all eleven tools were run on B30. Four things
did not survive the measurement, so this is a rewrite of those paths:

| Tool | What it gives you | What upstream had wrong |
|---|---|---|
| `catia_new_drawing` | A `.CATDrawing` with the default sheet and its Main/Background views | — |
| `catia_drawing_add_view` | Generative front view of an open part: by plane (0.3 s for a plate), by **planar face** (~30 s), or one body only | Face-driven projection **could not work here**: it searched `"Topology.Face,sel"`, which is English - a Chinese CATIA raises `方法 Search 失败` and answers `拓扑.面,sel` - and its indices were the last FEATURE's, so `Face.N` meant different geometry to this tool and to `catia_list_faces` |
| `catia_drawing_projection_view` | right/left/top/bottom/rear, placed by the sheet's first- or third-angle method | — (`ProjectionMethod` reads 0 = first angle on a fresh sheet, as assumed) |
| `catia_drawing_section_view` | Section view or cut from a polyline profile, Offset or Aligned | — |
| `catia_drawing_detail_view` | Circular detail at a scale | — |
| `catia_drawing_add_text` / `_add_table` | Text and filled tables, incl. cells and per-column widths | — |
| `catia_drawing_generate_dimensions` | One associative dimension per 3D sketch constraint, `DimStatus 7` = 3d_driven, follows the part | Its "no dimension" note told you to add a `length` constraint, which `catia_sketch_constraint` does not have (a length is `distance` with one element) |
| `catia_drawing_list_dimensions` | Values, type codes, basic_2d vs 3d_driven | — |
| `catia_drawing_list_view_geometry` | Indexed 2D elements of a view | Index 1 is the view's **absolute axis** - the same trap as a sketch |
| `catia_drawing_add_dimension` | A dimension on hand-drawn 2D geometry | Index 1 reached `Dimensions.Add` and CATIA answered a bare `方法 Add 失败`; a pairing the geometry cannot carry (a horizontal line with a vertical one) was forwarded as that same error |
| `catia_drawing_set_sheet` (0.3.65) | A0-A4, landscape/portrait, sheet scale; replies with the size CATIA reports | Paper on a new sheet is `catPaperUser` (13) and `GetPaperWidth` raises until a real size is set; the ANSI names in the enum are refused by CATIA |
| `catia_drawing_add_frame` (0.3.65) | ISO border (20 mm filing margin) + an 8x5 title-block table with merged fields, plus notes above it; labels in **Chinese by default** (0.3.66) | New: upstream stops at "frame/title-block generators are the next step". `Tables.Add` anchors the TOP-left and grows down - the first version put the block below the sheet |

Two limits worth knowing before drawing: a **generative view cannot be**
hand-dimensioned at all - its curves are not addressable through automation, only
`GenerateDimensions` reaches them - and **`Face.N` is session-scoped**. The same
plate gave its hole's cylinder at `Face.1` in one build and at `Face.7` in another,
so list faces and use the index immediately.

**0.3.78: the sign my own audit could not see.** 0.3.77 fixed `dir1_axis` and
verified it by comparing `dimensions` — which cannot see a sign, so a mirrored
pattern grew the same 200 mm and passed 12/12. The acceptance read the box
**endpoints** and found every label inverted. Measured again on endpoints, the
two slots are different: slot 1 takes the plane's H axis, slot 2 its V axis, and
both run backwards — so `axis x+` now really goes to +X. Also from that report:
a new sketch whose name the part already uses is **renamed** (CATIA's numbering
does not check, and every by-name tool then picks one of two), `run_plan` keeps a
warning **untruncated** in `step_warnings` and always publishes that field,
`catia_open_document` reads back which file it actually opened, and
`catia_gsd_create_geoset` gained **`parent`**, without which 0.3.77's recursive
visibility descent could never run. The loft's failure also stopped drifting
between codes: it answers `LOFT_REJECTED`.

**0.3.77: `dir1_axis` was one axis off, and a loft that twists now says so.**
An 85 m frigate built from a text description turned up two silent geometry
defects. `catia_rect_pattern` mapped `x` to `PlaneYZ` on the assumption that a
plane reference gives its normal; measured on B30, a plane reference drives the
plane's **own horizontal axis**, so `dir1_axis='x'` moved the copies along Y —
and the `ok:true` came with a WARNING that had been standing in for a fix since
2026-11-02. The table is the measurement now. And two loft sections holding 59
and 60 points were paired by CATIA **by parameter**, bulging the stern +49.8%
while the volume looked reasonable: `catia_solid_loft` reads the drawing record,
prints every section's curve count, and warns when they disagree. Also: a frame
sketch can be re-created after a rollback (the record said `base`, the resolver
read `type`), `pocket(direction='normal')` flips like `pad` instead of failing,
hiding a geometrical set reaches a set inside it, and a part that cannot be
saved is closed again rather than left pathless.

**0.3.109: the outline's self-crossings, at close time.** `catia_close_sketch`
now reports where the profile crosses itself, computed from the same drawing
record it uses for the outline echo and the break list —
`data.self_intersections`, plus `data.self_intersection_checked` so an empty list
cannot pass for a clean bill of health. Measured on B30, one document per cell: a
four-segment figure-eight answered "THE OUTLINE CROSSES ITSELF in 1 place(s):
'line #1' crosses 'line #3' at (5.0000, 5.0000)" and its pad then reported
UNVERIFIED rather than a volume; the 0.3.108 stadium answered "does not cross
itself (4 segment(s) checked)". Elements are numbered in the order they were
drawn, because that is the only handle a closed sketch gives back.

**0.3.76: the full gap list, as data.** `catia_close_sketch` takes an optional
`structured=true` and answers `data.breaks[]` — every loose endpoint pair with
its gap in mm — because the sentence carrying them was truncated by clients
(1242 chars on a six-arc outline in the 2026-11-06 report). The default is still
the unchanged text reply, so no caller has to change. `data.breaks.closed` is
`true`, `false`, or `null` (no coordinates were recorded in this session — a
sketch reopened from disk, which is not a closed sketch). Measured on B30:
14/14, the 0.0002 mm break came back intact and the pad still gives 4000.0 mm³.

**0.3.75: a non-ASCII file name is refused in both directions.** `catia_save_as_copy`
can write `副本.CATPart`, but `Documents.Open` cannot read it — so the
"save ASCII, rename afterwards" advice this package had given since 0.3.71
produced files CATIA will never open. It is gone from all five places; the reply
now says keep the file name ASCII (the folder may be Chinese) and put the
Chinese wording in the part number. `catia_open_document` refuses such a name
before CATIA sees it, because the failed Open leaves a modal incident-report
window on the automation thread.

**0.3.74: "already open - activated it" was a guess.** `catia_open_document`
called `Activate()` and reported success. `Activate()` also returns for a document
with **no window of its own** — a part edited in context as a component of an open
product — and leaves `ActiveDocument` where it was, so the next tool answered
"ActiveDocument 'Drawing1.CATDrawing' exposes no 'Part'" while
`catia_activate_document` refused the very same part. Both tools now share one
read-back, and the advice they print says what works (close the product, or
measure by `document=`) instead of pointing at the call that cannot help.

The frame sketch's datum plane is no longer a white diamond over the solid: it
gets a free name, is hidden when created, and `catia_set_visibility` can find it
afterwards — the by-name walk used to skip `body.HybridShapes`, where these
features live, and every frame plane was called `Datum_frame` (the reporter's P04
holds four). `set_visibility` sets every node answering to the name and says how
many others there were. A `CATDrawing` also stopped being typed `Other` in
`catia_list_documents`, and the SaveAs message stopped blaming the folder: only
the **file name** matters, measured in all four combinations.

**0.3.73 closed the last two items of the 2026-11-06 batch.** `matches_request`
was `deviation < 1e-6`, which is a bit-equality test: a placement built from
4-decimal unit vectors deviates 1e-5…1e-4 **by construction**, so 13 of 25 correct
placements answered `ok: true` beside `matches_request: false`. It is a tolerance
now (`tolerance`, default 1 micron, published in the reply, inherited by every
entry of a batch), and a tighter value still reports the same deviation honestly.

`catia_set_visibility` answered `PRECONDITION_FAILED` on a Product — "exposes no
'Part'" — so cleaning 11 parts before a screenshot took 33 calls. It walks the
component tree now (sub-assemblies included, one entry per part) and applies the
change through each part's own `Selection`, so the assembly stays in front; the
reply says how many of how many parts it touched.

**0.3.72 made the assembly envelope usable, and made its cache arrive in time.**
`method='mesh'` on a Product has worked since 0.3.45; the schema entry for
`document=` still said it was refused, so a 2026-11-06 report read the text and
concluded there was no official way to get a precise assembly envelope. The text
is fixed and a test holds it to the behaviour.

The reply also stopped being two answers at once: `complete: true` means every
instance got a box, `bounds` said the boxes came from a vertex sweep — true, and
unreadable together. `exact` and `bounds_code` (`mesh_chord` / `vertex_sweep` /
`mixed` / `complete_failed` / `empty`) now say how the numbers can be short. On
the acceptance product `auto` returns x max 205 against a true 220 and says
`exact: false` rather than leaving the caller to reconcile prose.

The per-part mesh cache had existed since 0.3.32 and saved nothing, because the
lookup ran after `part.Update()` and `_edited_in_context` — 4.2 s of window
switching (Activate 2.4 s + restore 1.8 s) around a 10 ms export, paid again on
a call that then answered from the cache in 0.6 ms. It is now consulted before
any COM call and gated on `Document.Saved`: a clean part is answered from its
file in ~16 ms, a part with unsaved edits is measured and explicitly not cached.
Same product, reopened from disk: **32 938 ms → 184 ms**.

**0.3.71 closed the last two exemptions and fixed four replies that lied.** Nine
lookups raised inside an `except` still answered `COM_ERROR` / `execute` /
`modified:null` — including "No active document in CATIA", which is every tool
call of a cold session — and seven `CodedError`s carried `DOCUMENT_NOT_FOUND` /
`SKETCH_NOT_FOUND` at the execute stage for a typo. Both are validate now, and two
static tests hold the line: `except`-block raises that print a list to choose from
must carry a code, and no validate-family code may arrive without
`stage="validate"`.

The other four were replies stating a cause the code never measured: `seam_hint`
was popped for a surface patch and added straight back two lines later (so a reply
carried "cross_wall is NOT reported" beside "38 creases run THROUGH the wall");
`catia_close_sketch` called a plate with a hole self-intersecting because it
compared bounding boxes; a threaded hole that failed the update left a zombie
feature behind and reported `modified:null`; and `document=` spent 790 ms
computing, then explaining, a tensor that route cannot return (11 ms with one
document open). Saving to a non-ASCII path no longer hides inside a successful
reply — `catia_new_part` / `catia_new_product` raise `SAVE_FAILED` with
`modified:true` instead of letting `catia_run_plan` mark the step done.

**0.3.70 finished it in the core layer.** The same scan over the package rather
than its tools directory found eleven more, and they were the ones a caller can
do nothing with: "Duplicate tool: X", "unknown guarded operation", "route= is not
one of the 7 measuring routes", the "unreachable" branch of the topology
enumerator. Reported as `COM_ERROR` they send someone to inspect a model for a bug
that lives here. They carry `INTERNAL_ERROR` and a fourth stage, `internal`, whose
next action is "report the tool and this message" - no recovery block, because
there is nothing to repair.

Two more were states, not failures: "the active document exposes no 'Part'" and
"the active body has no solid shape yet" are `PRECONDITION_FAILED`, and
`dialogs.save_as`/`save` — six attempts around a modal dialog, then a real failure
— is `SAVE_FAILED` at the execute stage. The structural guard now walks
`catia_mcp/**`, so a core-layer `raise RuntimeError` fails CI the way a tool's
does. Zero left.

**0.3.69 finished that sweep: 169 raise sites, no register left.** 0.3.68
converted twenty and registered the other 81 in a JSON baseline; 0.3.69
converted all of them, and the 88 more that the old keyword scan could never
see. The count went **up** because the measurement was wrong, not the work:
"Pass either 'points' or 'element', not both" and "No active sketch" are
refusals too, and they contain none of the words ("must", "unknown", "requires")
the scan matched. Every one of the 169 now answers `ok:false` with
`failure_stage`, `modified`, and what to fix.

Three classes, because the fix differs: `ArgumentRejected` (a typo - change the
value), `PreconditionRejected` (the model is not in that state - build or open
what the message names, and changing the argument will not help), and
`ArgumentOutOfRange` (enumerate first). A failure that really is CATIA's answer
keeps `stage:"execute"` and gets its own code instead of `COM_ERROR`:
`NO_VISIBLE_GEOMETRY`, `COM_RESULT_UNEXPECTED`, `FEATURE_INCOMPLETE`,
`ACTIVATION_FAILED`, `COMPONENT_NOT_ADDED`, `CLOSE_NOT_CONFIRMED`. All three
refusal classes subclass `ValueError` as well as `RuntimeError`, so the handlers
written against the old types keep working.

The guard is structural now, in `tests/test_argument_envelopes.py`: a raise
inside an `except` re-wraps a CATIA failure (execute stage); a raise anywhere
else is a decision the tool made, and a decision carries a code. There is no
baseline to add to, because there is nothing left to register.

One thing this release found the hard way: `sketcher` and `document` raised
`PreconditionRejected` before importing it, and the caller saw `COM_ERROR` /
`execute` with the message `'PreconditionRejected' is not defined` - a `NameError`
wearing an envelope. pytest was green throughout, because no test walked those
two paths; the B30 acceptance script found it. `test_every_class_a_tool_raises_
is_reachable_from_that_module` now parses the package and fails on any raise whose
class is not imported in that module.

**0.3.68 closed the refusal-envelope gap the new modules reopened.** 0.3.43 gave
every pre-execution refusal one shape (`ok:false`, `failure_stage:"validate"`,
`modified:false`, no `recovery`, next actions) by converting fifteen raise sites
by hand — and missed the very call its own table used as the example. Knowledge
(0.3.63) and Drafting (0.3.64–0.3.66) then started from the old shape again.
Thirteen sites in Drafting, five in Part Design, one in Document and the
knowledge parameter path now raise `ArgumentRejected`; what schema can express
(`language` enum, `exclusiveMinimum` on margins and block size) moved there.

The guard is `tests/test_argument_envelopes.py`: an offline matrix asserting the
envelope for every refusal the fix touched, plus a static scan that fails CI when
a **new** bare raise starts talking about an argument. The 81 sites it could not
reach were registered in `tests/argument_rejection_baseline.json` as the honest
remaining count — a register 0.3.69 emptied and deleted (see above); the scan
matches structure now, not wording.

A server-layer inference ("a bare ValueError means a validate-stage rejection")
was tried first and **reverted within the hour**: `test_server_runtime` raises
`ValueError("Wrong sketch")` as its ordinary-failure stand-in, and the inference
reported that as `modified: false`. The envelope is declared by the raise site,
not guessed at the boundary.

**0.3.66 made the sheet furniture Chinese by default.** The English was never
CATIA: the labels were hard-coded and so were the default view names. Field
labels are now 材料 / 比例 / 制图 / 日期 / 审核 / 张次 and views default to 主视图,
右视图, 俯视图, 剖视图, 局部视图 - a view's `Name` is printed on the sheet, so this
is visible output. `language: "en"` restores the ISO wording, and
`labels: {"checked": "校对"}` changes a single field. Chinese view names work as
handles (`parent_view: "主视图"` resolves on B30).

The odd glyphs (`1` looking like `н`, so `1:1` reads as `1|1`) are CATIA's ISO
single-stroke font `SICH`, not a translation problem. Both `SetFontName` and
`TextProperties.FontName` accept `宋体`/`FangSong`/`SimHei` and read them back,
but the exported PDF renders all of them in SICH - four lines set to four fonts
came out identical. Changing it means changing the Drafting standard in CATIA.

**0.3.65 added the frame** (`catia_drawing_set_sheet`, `catia_drawing_add_frame`).
Three things had to be measured rather than assumed:

| What | What CATIA actually does |
|---|---|
| A new drawing's paper | It is `catPaperUser` (13), not A3 - an oversized custom sheet. `GetPaperWidth` **raises** until a real ISO size is set, so a frame drawn first lands on an unmeasured page |
| Paper values | `CatPaperSize` names Letter/Legal/A..F too, and **every one of them raises** on this install (values 0, 1, 7-12). Only A0=2 … A4=6 and User=13 write. `bestfit` orientation is accepted and silently becomes landscape |
| `Tables.Add(x, y)` | Anchors the **TOP**-left corner and grows **downward**. Passing the bottom margin drew the whole title block below the sheet and still printed a position |

The title block is a real table - 8 columns × 5 rows merged into title /
drawing number / material / scale / drawn / date / checked / sheet / footer - so
it stays editable in CATIA: `SetCellString`, `SetCellAlignment`, `MergeCells`,
`SetRowSize` all confirmed. Border margins are ISO 5457 (20 mm filing margin,
10 mm elsewhere). **Zone markings and the ISO corner grid are not drawn**, and
the tool does not move views - it reports the drawing area (`x 20..410`) so the
caller can place them; one view landed on the border when it was not.

\* `catia_get_bounding_box` measures two ways, and `auto` takes the STL mesh:
exact on planar-faced solids, a **lower bound ~0.5-0.7 % small** on curved ones.
`method="vertices"` is the cheap sweep, exact only when every face is planar (a
revolved face has no vertex at its extremum, which is how an `auto` box once came
out 37.5 % small). On an assembly the two routes differ, and it matters:
`auto` / `vertices` read each component's **vertices** and fall back to a mesh only
for a part with no vertices at all, so a part whose extremum sits on a curved face
is under-reported there — measured 2.392 mm and 8.99 mm on a 20-part bracket, in
the two directions its acceptance was being checked in. `method="mesh"` takes
**every part's mesh**, one per distinct part rather than per instance, which is
what you want when a criterion is measuring an envelope: the reply says which
route ran per part (`source: "mesh"`) and why (`mesh_reason`), and the counters
`part_boxes_by_mesh` + `part_boxes_by_vertices` add up to `part_boxes`.

Per-part `document="<part>.CATPart", method="mesh"` still works for one part at a
time — the part is opened by path if it exists only as a component, and exported
from a temporary copy when CATIA refuses to export it while it is edited in
context (that refusal is a modal dialog, and reads as a bare `[WinError 2]`).
Place the result with `catia_get_component_transform`.

## Known limits

* **A partial batch is measured against the edges that built (0.3.169).** One
  call at R5 over two convex rim edges and one concave floor edge: only the
  floor edge builds, and the reply used to compare its 203.8717 mm3 with all
  three edges' 611.6152 - "0.33x", plus a MIXED SIGNS sentence for a group in
  which one edge had a sign at all. Both paths now use the built edges'
  allowance, the mixed-signs sentence needs every requested edge to have built,
  and a group of mixed signs prints its per-edge readings where the retry path
  took them.

* **The order is the whole answer (measured 2026-12-02).** On a 58x34x39 plate with a
  38-wide, 25-deep slot (ceiling at 25, R15 tangent to the wall at 10, so the wall's
  corner edges are exactly 10.0000 mm): R15 first, then R3 on that edge, removes
  **149.1615 mm3** against the edge's own 19.3142 - **7.72x**, rolled back. Reverse it
  - R3 first, while the edge is 25.0000 mm - and BOTH R15s build, the R3 face is
  trimmed to **47.124 mm2** (= 4.712 x 10, exactly 10 mm of R3 arc), and the R15 face
  comes out **659.734 mm2** (= 23.562 x 28): it stops exactly between the two R3s. So
  such an edge is not un-filletable, it is filleted too late; an existing part has no
  reorder, so this is a rebuild-in-that-order answer.
* **A fillet has no "this edge only" mode, and the tool used to say it did.**
  `CatFilletEdgePropagation` has exactly two values, read out of
  `PartTypeLib.tlb` on B30 (2026-12-02): `catMinimalFilletEdgePropagation = 0`
  and `catTangencyFilletEdgePropagation = 1`. There is no third, and 2 is refused
  by the factory call with `E_INVALIDARG`. "Minimal" stops where the radius can no
  longer be held - which, on an edge whose end lands on a tangency seam, is 85.7
  mm past the edge: measured, 165.5690 mm3 against an analytic 19.3142, and
  496.4937 mm3 for the same edge under `tangency`. So `propagation='none'` was
  promising a mode CATIA does not have; it survives as an alias of `'minimal'`,
  the schema now says what the two values do, and the removal is measured so an
  over-cut is rolled back instead of reported. To round such an edge, draw the
  radius in the sketch that creates it, or select the whole chain in ONE call.
* **A bounding box that cannot hold the solid is not a box.** P06_bigshaft
  answered `20 x 3 x 6` for a part of `130 x 25 x 25`: nine vertices for a solid
  of 40 748.7 mm3, because a revolve contributes none and all nine came from the
  flat slot. Every mm3 of material is inside the true box, so
  `box_volume >= solid_volume` is a necessary condition and one comparison tests
  it - both bounding-box routes now fall back to the mesh when it fails
  (`bounds_code: mesh_vertex_box_short`, rejected box in `vertex_box_short`). It
  is not sufficient: a box can be generous on one axis and short on another and
  still hold the volume.

* **A quantity computed from the input is not an observation.** The arc rebuild
  fitted a circle through the ends and the arc's midpoint, and that midpoint is
  computed from the radius - so the fit spent the entire residual on the radius,
  amplified by 1/(1-cos(sweep/2)). The tell is the AMPLIFICATION: 0.0027 mm of
  input error became 0.09 mm of output, which is a statement about which
  degree of freedom was frozen, not about arithmetic. Keep the quantity that
  carries meaning (the radius, the coaxial axis) and move the one that does not
  (the centre); two points plus a radius leave one branch to choose.
* **The expensive call is usually not the one you are reading.** `edges
  resolved` was `GetMeasurable` at 91 ms per edge, not `Length` at 1 ms. The
  whole-body pass existed so a fingerprint could carry a length, so the path
  that does not need a fingerprint stopped paying for it. The cache the report
  suggested was declined: a stale reference does not fail loudly, it rounds the
  edge that now has that index.
* **"Cannot" needs the state it was measured in.** "Window size does not
  change the capture" was true on a maximized window, where the setter is a
  no-op - and false on a normal one. And after resizing, the VIEW lags the
  window by one paint: 0.25 s was not enough, 1 s was, and `Reframe()` did not
  help - so a capture verifies its own size and retries.
* **A plane is not a datum, just as "the south side" is not a street address.**
  A `frame` plane is infinite, so two sketches lying on one plane says nothing
  about standing on one support: measured on z = 0, two datums 50 mm apart
  report the same H and V with different origins, and deleting one datum's
  plane left the other sketch's part updating normally. Comparing whole axis
  systems is what separates them; comparing planes refused every sketch in a
  part like P06, which has one frame per wheel station. The same lesson in
  another costume: **a successful `getattr` is not a member** -
  `Sketch.Reference`, `.Support` and `.Plane` all return a placeholder, and
  using it answers `'NoneType' object has no attribute 'Name'`, so "can this
  be read" had to be settled by using it once.
* **A direction vector's length means nothing - but it used to have consequences.** A `frame` plane is `origin + u + v`, so `u=[1000, 0, 0]` and `u=[1, 0, 0]` describe the same plane. Before 0.3.148 the local 2D-to-world mapping used `u` as a DISPLACEMENT, so every sketch coordinate came back |u| times too far out and the spline's measured error became 999 x radius. Fixed, and a reading larger than its own probe span is no longer published as a deviation.
* **A sketch spline cannot be DEFINED by control points - only drawn through
  samples.** `Spline2D` answers nothing about degree, knots or control points, and
  `Factory2D.CreateSpline` interpolates through point objects (measured 2026-11-18),
  so `catia_sketch_spline(control_points=..., degree=...)` evaluates the exact
  B-spline in Python and draws the sketch spline through its samples. The reply
  reports the sampling error and the measured error of the curve CATIA drew, and the
  samples stay in the sketch as point elements (no Remove). A periodic sketch spline
  is impossible too: `IsPeriodic` is read-only and repeating the first point is the
  only closure - use `catia_gsd_spline(closed=true)` when the curve itself has to
  close. The drawn error this reply carries is a MEASUREMENT of the curve CATIA drew, taken at points between the samples and checked against the span of those probes: a reading larger than the probes themselves is published as `unverified` with its number and no bound, which is what a frame bug produced on 2026-11-18 (99 900 mm for R=100). `structured=true` returns both errors as numbers, and a plan step keeps them as `metrics`.

* **A curve projected onto a CURVED surface cannot split or fill it — but it CAN
  engrave it.** Measured on B30 2026-11-10, three ways: `catia_gsd_split(element=<the
  extracted bottle skin>, cutter=<projected curve>)` fails, the same call with the
  projection's own extract fails, and a projected CIRCLE fails identically;
  `catia_gsd_fill(boundaries=[<that curve>])` answers `FILL_NOT_CLOSED`; and
  `catia_gsd_thick_surface` on the skin fails at every thickness tried (0.4/0,
  0.2/0.2, 0.1/0.1). The same closed curve on a PLANE patch splits cleanly
  (1486.903 mm² kept), so this is the curved case, not the curve. Note also that
  `gsd_split`'s "closest approach" number is a MINIMUM - it is 0.0000 mm for a
  curve that merely touches the surface once, so it cannot tell you whether the
  contour follows it.

  **The route that does work is `catia_surface_engrave`** (0.3.98): a plane normal
  to the curve, a circle of radius = depth on it, a sweep of that circle along the
  curve, `CloseSurface`, and `boolean(remove)`. Because the tube is CENTRED on a
  curve that lies on the surface, half of it is inside the material, so the groove
  depth is the radius — measured along the surface normal everywhere. Numbers from
  B30: a r=4 trace on a r=40 cylinder gave a 5.9657 mm³ tube (2π²Rr² = 5.97) and
  removed 2.974 mm³, which is the half. The curve has to lie on the body — the
  tool cannot arrange that — and it has to carry a point-on-curve parameter:

  | guide | works? | measured 2026-11-11, one fresh document per case |
  |---|---|---|
  | `catia_gsd_line`, or its extract | **yes** | 50 mm segment on a generator, 0.5 mm deep, removed 19.5829 mm³ (predicted 19.635) |
  | an OPEN `catia_gsd_spline` | **yes** | 65.682 mm, removed 25.6436 mm³ (predicted 25.793) |
  | a SKETCH outline projected onto the face | **yes** | the route this tool is built for |
  | `catia_gsd_circle`, or its extract | no | `ENGRAVE_CURVE_UNPARAMETRISABLE` |
  | a CLOSED `catia_gsd_spline` | no | same |
  | the projection of any of those | no | a closed spline's projection refuses too |

  **An OPEN guide is fine** — this used to say the opposite, and that was wrong:
  `CloseSurface` closes the two ends of the swept pipe itself. What refuses is a
  CLOSED curve, because the route needs a point-on-curve and a closed curve will
  not carry one. Note also that "it came from `catia_gsd_project`" is NOT the
  test — 0.3.100's `next_actions` said it was and sent a reporter down a branch
  that fails.

  **Reopening is NOT a reason to keep the calls in one session.** 0.3.101 said it
  was, from one observation: on a lofted r=40 cylinder closed into a solid, a
  projected r=6 circle engraved 0.6 mm deep removed 9.991 mm³, and after
  save/close/reopen the SAME projection (still 17.7831 mm long, still 0.0000 mm
  from the body) removed nothing. Re-measured for 0.3.105 — five cells, two
  geometries, a fresh document each time: a 100×100×20 pad with a line on its top
  face gave **376.9911 mm³ before and 376.9911 mm³ after** the reopen; the lofted
  bottle with a projected 32.111 mm glyph gave **7.9958 mm³ before and
  7.9958 mm³ after**. `part.Update()` first changed nothing either. So the advice
  is withdrawn, `NO_MATERIAL` on a reopened file means what it says, and the
  observation is recorded as *seen once, not reproduced* rather than explained.

* **The first projection in a document answers with a fragment; the second
  answers with the real curve.** Measured on B30 2026-11-11 with eight
  projections in a row in one document, same source and target: a sketch outline
  gave **2.200 mm** and then **32.111 mm** seven times. `catia_gsd_project`
  therefore projects twice and keeps the second, and both numbers appear in the
  reply. The case that makes this a rule rather than a quirk of one bottle: a
  20×20 rectangle onto a plane tilted 45° gave **20.000 mm** on the first pass and
  **68.284 mm** on the second — and 68.284 is exactly `2·(20 + 20·cos45)`. A
  straight cylinder is the one shape where both passes agree (17.783 mm), so the
  second pass has never measured less than the first.

  **What has actually been projected, and onto what** (B30, 2026-11-11 unless
  noted). This table exists because the advice in this file was twice written from
  memory instead of from a measurement — "extract the face and project onto that"
  was offered as a fix for a failure it does not fix, and "move the element closer
  with `catia_gsd_translate`" makes the result worse. Read a row before advising
  anyone:

  | element | support | landed | carries a point-on-curve parameter |
  |---|---|---|---|
  | planar sketch | `xy` / `yz` / `zx`, or a solid's flat face — **including the very face it lies on (0.0000 mm)** | lands: **100 %**, measured 2026-11-12 (the 2026-11-10 note said "refused", and four cells could not reproduce it) | — |
  | planar sketch | an **edge** of a face, extracted as a curve | **refused** — `PROJECT_FAILED`, measured 2026-11-12 | — |
  | 80 mm rectangle | plane tilted 45° (`catia_gsd_plane_angle`) | 20.000 mm, then **68.284 mm** = `2·(20+20·cos45)` | yes |
  | 63.947 mm glyph outline | lofted bottle face | **4.000 mm (6.3 %)** before 0.3.102, **32.111 mm (48.2 %)** after | yes |
  | 26.164 mm glyph | padded cylinder, SOLID face `Face.3` | 13.6 % | yes |
  | 26.164 mm glyph | curve extracted from that same face | 13.6 % on 2026-11-11; an extracted **edge** was refused on 2026-11-12 — the two are not the same curve and the disagreement is unexplained | — |
  | 26.164 mm glyph | lofted bottle, sketch on `zx` offset −40 | 16.0 % | yes |
  | 26.164 mm glyph | lofted bottle, sketch on a `frame` plane | 15.1 % | yes |
  | `catia_gsd_line`, its extract, an OPEN spline | curved face | lands | yes |
  | a CLOSED spline | curved face | lands | **no** — and neither does its projection |
  | `catia_gsd_circle`, its extract | curved face | lands | **no** — same |

  The practical reading: **a curved support always accepts the projection and
  always keeps little of it** (13–48 %), so a glyph that has to be legible on a
  curved face must be COMPUTED on that surface — take the 3D points from the
  surface's own equation and sweep an OPEN spline through them — not projected
  onto it. A solid face needs no `catia_gsd_extract` first; the "surface" the tool
  wants is whatever `_ref` can resolve, and a `Face.N` resolves.

  **Do not move the element with `catia_gsd_translate` before projecting.** A
  translated copy of that sketch landed **3.5 %** where the sketch itself landed
  **48.2 %**, and it stayed at 3.5 % through eight tries; it only becomes usable
  once the sketch it came from has been projected (44.9 %). 0.3.100's low-share
  warning suggested exactly that translation and was measured to make the curve
  worse. Why CATIA answers differently the first time is unknown and is not
  claimed anywhere in the code.

* **What a projection needs is a support with one normal — not an angle.**
  Measured on B30 2026-11-12 on one document, one 40×40 sketch, the file saved,
  closed and reopened, with `InWorkObject` on the geometrical set: the face the
  sketch **lies on** (0.0000 mm away) took it at **100 %**, that same face
  extracted as a **surface** at **100 %**, and a plane **parallel** to the sketch
  at **100 %**. An **edge** extracted as a curve was refused. So the older rule
  ("parallel or perpendicular is degenerate", 2026-11-10) did not reproduce in any
  of those four cells, and `catia_gsd_project` no longer states it: a parallel
  plane is a plain translation of the element, not a collapse. Reopening the file
  and pointing `InWorkObject` at a geometrical set changed nothing either — 84.0 %
  before, 84.0 % after, 84.0 % with the set.
  `scripts/b30_v0410_audit.py` is the acceptance case that separates those
  variables, and it exists because a 2026-11-11 report blamed a reopen for three
  `PROJECT_FAILED`s it never isolated.

* **A measurable taken on a hybrid surface measures the enclosing SOLID.**
  Measured on B30 2026-11-10: `SPAWorkbench.GetMeasurable(<reference to a hybrid
  shape>)` answers `Area` = 24000 mm² for a 100×100 face of a 100×100×10 block,
  and its COG is the block's (0, 0, 5) — not the face's. So "compare the centroid
  before and after" measures the same body twice, and `catia_gsd_offset_surface`
  cannot name inside/outside that way. It reports the flag it used, the measured
  gap (0.4000 mm for a 0.4 mm offset, both directions) and the route that does
  answer it: cut toward the surface and read the volume.

* **A projection can keep a sixth of the element and still report success — it
  now reports the number.** `AddNewProject` runs along the support's own normal,
  so on a curved support part of the element can miss it entirely. Measured on
  the 2026-11-10 bottle part (a copy, never saved): a 63.947 mm glyph outline
  onto a lofted body face gave a **4.000 mm** curve — 6.3 %, one segment of seven.
  `catia_measure_distance` then answered `0.0000 mm`, which is a MINIMUM and only
  says the fragment touches; `catia_surface_engrave` swept a 2.0106 mm3 tube along
  those 4 mm and removed nothing, correctly. The reply now begins with
  `WARNING: ONLY PART OF THE ELEMENT LANDED` below a 25 % share, and always prints
  the projected length against the source's. 25 % and not 50 % because a CLOSED
  curve on a round support legitimately keeps about half (measured: 47.2 % on the
  0.3.98 acceptance cylinder, which engraves fine).
  The other routes to a curve that lies on such a face do not reach the chain
  either, all measured the same day: an **intersection** is a real curve on the
  face (37.699 mm, 0.0000 mm) but all four point-on-curve overloads refuse it, and
  `AddNewSweepCircle` + `SetRadius(1, r)` — a tube with no profile at all — is
  accepted and never updates.

* **A projection can keep a sixth of the element and still report success — it
  now reports the number.** `AddNewProject` runs along the support's own normal,
  so on a curved support part of the element can miss it entirely. Measured on
  the 2026-11-10 bottle part (a copy, never saved): a 63.947 mm glyph outline
  onto a lofted body face gave a **4.000 mm** curve — 6.3 %, one segment of seven.
  `catia_measure_distance` then answered `0.0000 mm`, which is a MINIMUM and only
  says the fragment touches; `catia_surface_engrave` swept a 2.0106 mm3 tube along
  those 4 mm and removed nothing, correctly. The reply now begins with
  `WARNING: ONLY PART OF THE ELEMENT LANDED` below a 25 % share, and always prints
  the projected length against the source's. 25 % and not 50 % because a CLOSED
  curve on a round support legitimately keeps about half (measured: 47.2 % on the
  0.3.98 acceptance cylinder, which engraves fine).
  The other routes to a curve that lies on such a face do not reach the chain
  either, all measured the same day: an **intersection** is a real curve on the
  face (37.699 mm, 0.0000 mm) but all four point-on-curve overloads refuse it, and
  `AddNewSweepCircle` + `SetRadius(1, r)` — a tube with no profile at all — is
  accepted and never updates.

* **A loft's end conditions are a support, not a strength, and a datum plane is
  one.** `HybridShapeLoft` exposes 78 members on B30 (read from its own type
  information, 2026-11-10) and not one of them carries a tension, a factor, a
  weight or a per-guide influence — so a tutorial's "Normal to Profile, strength
  1.5" and "To Next Guide" cannot be set. What can: `start_tangent` /
  `end_tangent`, and a PLANE is a legal support, which the schema used to
  understate. Measured: two circles r=10 at z=0 and r=14 at z=40 loft to
  3 030.971 mm² with no condition, 2 869.025 mm² with `start_tangent='xy'` and
  3 202.807 mm² with `end_tangent='xy'`. Read that literally — tangency TO the
  plane, so the surface leaves flat; "normal to profile" asks for the opposite
  direction. `catia_gsd_multi_section_surface` accepts the three tutorial names as
  aliases and refuses each with these numbers (`NO_TANGENT_FACTOR`,
  `NO_NORMAL_TO_PROFILE`, `NO_GUIDE_INFLUENCE`) instead of leaving JSON Schema to
  answer for the API.

* **A sketch has no readable coordinates, so it cannot be read back.** `Point2D`
  exposes no `X`/`Y` through automation and a sketch's own frame cannot be read
  either (2026-11-10). Consequences, stated rather than hidden:
  `catia_sketch_copy` replays the coordinates this session recorded when it drew
  the sketch, so a sketch that came from disk, or one whose constraints solved to
  other positions, cannot be copied faithfully — the reply says which case it is.
  Ask CATIA about the built geometry instead: `catia_measure_distance`,
  `catia_list_edges`, `catia_get_bounding_box`, `catia_shape_audit`.

* **A mesh measurement is about what is VISIBLE, which is a choice the tool has to
  make for you.** `catia_check_surface` and `catia_shape_audit` now hide the
  geometrical sets, keep visible whatever carries the solid, and restore every
  flag afterwards — so the numbers describe the SOLID. Measured on B30
  2026-11-10: the same solid read 108 triangles and 0 non-manifold edges on its
  own, and 540 triangles with 162 non-manifold edges with its construction
  surfaces on screen. `include_construction=true` gives the second reading back,
  and `scope` says which one you got. The screenshot side of the same problem:
  `catia_screenshot(clean=true)` does the hiding, but the specification TREE
  cannot be hidden from automation — `Viewer3D` has 58 members, no `HideTree`,
  and `Width`/`Height` are read-only, so the picture is the 3D window's client
  area whatever size was asked for. Press F3 in the UI for a report image.

* **A loft's end conditions are a support, not a strength, and a datum plane is
  one.** `HybridShapeLoft` exposes 78 members on B30 (read from its own type
  information, 2026-11-10) and not one of them carries a tension, a factor, a
  weight or a per-guide influence — so a tutorial's "Normal to Profile, strength
  1.5" and "To Next Guide" cannot be set. What can: `start_tangent` /
  `end_tangent`, and a PLANE is a legal support, which the schema used to
  understate. Measured: two circles r=10 at z=0 and r=14 at z=40 loft to
  3 030.971 mm² with no condition, 2 869.025 mm² with `start_tangent='xy'` and
  3 202.807 mm² with `end_tangent='xy'`. Read that literally — tangency TO the
  plane, so the surface leaves flat; "normal to profile" asks for the opposite
  direction. `catia_gsd_multi_section_surface` accepts the three tutorial names as
  aliases and refuses each with these numbers (`NO_TANGENT_FACTOR`,
  `NO_NORMAL_TO_PROFILE`, `NO_GUIDE_INFLUENCE`) instead of leaving JSON Schema to
  answer for the API.

* **A sketch has no readable coordinates, so it cannot be read back.** `Point2D`
  exposes no `X`/`Y` through automation and a sketch's own frame cannot be read
  either (2026-11-10). Consequences, stated rather than hidden:
  `catia_sketch_copy` replays the coordinates this session recorded when it drew
  the sketch, so a sketch that came from disk, or one whose constraints solved to
  other positions, cannot be copied faithfully — the reply says which case it is.
  Ask CATIA about the built geometry instead: `catia_measure_distance`,
  `catia_list_edges`, `catia_get_bounding_box`, `catia_shape_audit`.

* **A mesh measurement is about what is VISIBLE, which is a choice the tool has to
  make for you.** `catia_check_surface` and `catia_shape_audit` now hide the
  geometrical sets, keep visible whatever carries the solid, and restore every
  flag afterwards — so the numbers describe the SOLID. Measured on B30
  2026-11-10: the same solid read 108 triangles and 0 non-manifold edges on its
  own, and 540 triangles with 162 non-manifold edges with its construction
  surfaces on screen. `include_construction=true` gives the second reading back,
  and `scope` says which one you got. The screenshot side of the same problem:
  `catia_screenshot(clean=true)` does the hiding, but the specification TREE
  cannot be hidden from automation — `Viewer3D` has 58 members, no `HideTree`,
  and `Width`/`Height` are read-only, so the picture is the 3D window's client
  area whatever size was asked for. Press F3 in the UI for a report image.

* **`AddNewSewSurface` is declared, accepts the call, and never updates.** Same
  shape of failure as the GSD pattern above, measured on B30 2026-11-10 before a
  tool was written for it: `ShapeFactory.AddNewSewSurface(iSewingElement,
  iSewingSide)` returns a feature that appears in the tree, and `part.Update()`
  then fails in **every** geometry tried — a 400×400 mm planar wall and a 40×200
  mm patch against a 100×100×10 block, a wall standing on the top face, a cap
  hanging over it, and a datum plane, with `iSewingSide` as `1`/`0` and as
  `True`/`False`. Eight attempts, three topologies, both argument types. So the
  engraving route a 2026-11-10 report asked for does not go through Sew Surface on
  this build; the two that do work are `catia_split_solid` (a cutter that divides
  the body completely) and a solid tool body through `catia_boolean(remove)`.
  `catia_diagnose` publishes these conclusions as `capability_ceilings` — one
  status per member (`UNSUPPORTED_ON_B30`, `NOT_IN_TYPELIB`,
  `DECLARED_NOT_MEASURED`, `AVAILABLE_WITH_LIMIT`) — so "is this declared or does
  it work" is a lookup instead of a report.

* **There is no text in a V5 sketch.** Not a missing feature of this fork: the
  `Factory2D` a sketch hands back declares 37 members and none of them creates
  text (`CreatePoint`, `CreateLine`, `CreateCircle`, `CreateSpline`,
  `CreateEllipse`, `CreateParabola`, …). Letter outlines have to arrive as
  geometry — a DXF import, or curves drawn elsewhere and projected — which is why
  "engrave a label" is a curve-projection problem here and not a text problem. A
  report in 2026-11-10 described this as a font gap; it is an object-model gap.

* **A single-feature GSD pattern is declared and not callable here.** The member
  exists — `ShapeFactory.AddNewGSDCircPattern`, 14 arguments, and it returns an
  object — but `part.UpdateObject` refuses that object in every shape tried on
  B30 2026-11-09: `iType` 0/1/2, `completeCrown` on and off, a GSD surface and a
  Part Design pad as the source, with the body set as the in-work object.
  `catia_gsd_circ_pattern` therefore builds count−1 rotations plus a join, which
  is why editing `count` means calling again and why a join can refuse when the
  copies share no edge. Two versions of this project stated that wrongly in
  opposite directions before this was measured: 0.3.81's report said the member
  was on `HybridShapeFactory` (it is not — that factory has 160 members, 131 of
  them `AddNew*`, none with "Pattern"), and 0.3.82's description concluded from
  that it was declared nowhere. `catia_diagnose` now prints both factories' own
  method tables, so the next question of this kind is a lookup.

* **Capping a hole in a surface: use the hole's own edge, not a circle.** One
  `catia_gsd_boundary` curve carries every loop, so filling it rebuilds the whole
  face over the original and the duplicate then breaks a thickening (measured
  2026-11-09 on a five-lobe base: 1714 edges shared by more than two triangles;
  on a cone the same call gave 1570.796 mm² = π·400 + π·100, one flat face per
  loop stacked, not the lateral area). Three routes exist and they differ by
  geometry:

  * `catia_gsd_boundary(edge=N)` returns ONE loop — 62.832 and 125.664 mm on a
    cone's two circles, against 188.496 for both — and a fill on it covers only
    that loop (314.159 / 1256.637 mm² measured). This works on a single feature.
    On a JOIN result (an array) all 30 border edges of a five-patch base failed
    at update, so pick the loop BEFORE the join. It also refuses on some SINGLE
    features: a four-sided flat fill and a five-section loft both failed at
    `UpdateObject` (2026-11-09), so "it is not a join" does not mean it will work
    — the reply names both possibilities rather than guessing.
  * `catia_gsd_circ_pattern(cap_center=true, cap_curve=<the hole's edge on the
    source piece>)` closes the centre in the same call: that curve is rotated
    count−1 times, the copies joined into the hole's border, filled, and joined
    onto the base. Measured 2080.436 + 59.441 = 2139.877 mm² on a five-lobe base
    — exact, because the cap shares the hole's edge by construction. ON A LOFT
    THE CURVE HAS TO BE ONE OF THE GUIDES, with the sections' corresponding
    points on it: a loft's inner border is interpolated, not an element, and a
    curve that merely touches it (0.0000 mm apart) is not the same edge, so the
    cap is refused even though the geometry looks right. That is how the
    2026-11-09 tutorial build closed its centre after two failures that read
    like parameter errors.
  * `catia_gsd_split` with a circle, then fill, then join — 1600.000 → 1486.903 →
    113.097 → 1600.000 mm², thickness 0.5 → 800.0 mm³. Works, but a circle has to
    be big enough to reach the border: a five-sided hole's nearest point to its
    axis is r·cos36 (4.045 for r=5), so a circle at the "boundary distance" lies
    wholly inside the hole and cuts nothing (measured 2026-11-09). Splitting
    twice on the same element does not stack: do both cuts from the original.
    **And the patch in that measurement is a PLANE.** On a curved surface a planar
    circle crosses the surface without lying on it, which cuts nothing: measured
    2026-11-09, a circle 3 mm above a patch and a circle on a 45° support both
    failed. Since 0.3.89 the call measures the closest approach first
    (`SPLIT_CUTTER_MISSES`, with the distance) and reports it after a refusal at
    update too (`SPLIT_FAILED`, `modified: false`, both candidate causes named).
    Where the centre is not flat, cap it with the hole's own edge instead — that
    is the only cap this build can make, so a five-sided hole gets a five-sided cap.

  `catia_gsd_fill` measures what it built (0.3.87). Before that, an open
  boundary answered "Fill surface created" while the `Edge.N` route was refused
  for not being closed — two routes, two answers, and the silent one left a
  zero-area face that only surfaced later as non-manifold edges when the result
  was thickened. The area is now published ("Its area measures 100.0000 mm2,
  which is what says the boundary really closed a region"), and below 0.001 mm²
  the fill is deleted again and the call raises `FILL_DEGENERATE` with the
  number: `catia_gsd_boundary(edge=N)` can return ONE SEGMENT of a border
  (25.0000 mm of a 91.1450 mm four-sided border), and filling a segment does not
  fail on this build — it makes that face.

* **A sketch frame cannot be READ back — but a rotated plane's can be
  reconstructed and checked.** `Sketch.GetAbsoluteAxisData` takes an out-array
  pywin32's late binding cannot deliver (the same wall as `Measurable.GetPoint`),
  and so do `HybridShapePlaneAngle`'s own `GetOrigin` / `GetFirstAxis` /
  `GetSecondAxis` / `GetPosition` — measured 2026-11-09 on a 44-member typeinfo
  dump, every call answers 「方法 … 失败」. So a plane built by
  `catia_gsd_plane_angle` in THIS session records what it was built from, and a
  sketch on it gets a frame reconstructed from that record (the reference plane's
  frame rotated about the axis by the angle). Because that is a reconstruction
  and not a reading, one corner is placed as a real point element and its
  distance to the sketch is measured: 0.0000 mm on B30, i.e. the frame matches
  CATIA — and a mismatch refuses with `SKETCH_FRAME_MISMATCH` and the gap. What
  still has no frame: a plane that came from disk, one rotated about a NAMED
  element, and any sketch on a FACE. For those, check the placement
  geometrically — `catia_measure_distance` between a copy and its original is the
  chord between the two supports, 2r·sin(A/2) for a copy on a plane rotated by A
  degrees (measured 7.0534 mm against 7.053 for r=6 at 72°) — or pass the
  corners explicitly as `points`.

* **Hiding a geometrical set does not hide the solid — measured twice.** One pad
  in the body and one surface in the set: STL triangle count 63 with the solid
  alone, 73 with the surface added, 73 after hiding the construction geometry,
  63 after hiding the set. It lands exactly on "solid alone". Two reports saw an
  empty 3D view after hiding a set; the likeliest explanation is a 0.5 mm plate
  seen edge-on. If the view does go empty, what you were looking at is an element
  INSIDE that set — show the set again (`show=true` on the same name), not
  `零件几何体`, which holds none of it.

* **A surface fillet only where the two surfaces form a plain corner, and a
  spine only from two or more sections.** 0.3.53 wrote that neither could be
  driven; 0.3.56 measured both and that was wrong twice over, in the same way -
  a declared call was tried in one arrangement and its failure read as a
  property of the object. `catia_gsd_fillet_surface` drives
  `AddNewFilletBiTangent` across the four orientation pairs and keeps the
  survivor - always (o1 = −1, o2 = +1) on the corners measured, whichever
  direction the supports were built in. That pair builds a true
  rolling-ball fillet (every mesh vertex at exactly r from the axis, area
  `(π − θ)·r·L` to 0.001 % on 60/90/120° corners), but it refuses when
  none survives - two surfaces that do not share an edge, which is what the two
  disjoint cylinders were - and it refuses when more than one does, because those
  are different surfaces (a disc with a cylinder standing on it gave 573.4 and
  391.3 mm²). `catia_gsd_spine` drives `AddNewSpine` with
  `AddSection`/`AddGuide`, which the typelib has always declared: 40 members, and the 0.3.53 probe had only looked
  at `dir(spine)`. It still needs two sections (`UpdateObject` fails on one) and
  its curve follows the sections' NORMALS, not their centres. Where neither
  applies, round the edge in the geometry you build (an arc in the profile, as
  the five-petal bottle base ended up doing with its R3), or fillet a SOLID edge
  with `catia_fillet` if the wall is thick enough for the radius. **Read
  `typeinfo` as "declared", never as "usable"** - that is how `AddNewHealing`
  cost a release (declared with one argument, and unusable until `AddBodyToHeal`
  was called) - **but read it properly before calling something unusable**: a
  40-member interface is not absent because `dir()` showed nothing.
* **A sliver along a seam reads as a fold, and `cross_wall` is how to tell.**
  On a thin wall the mesh uses its largest triangles where curvature is near
  zero, and one of them can bridge the two skins; its normal sits between them,
  so `catia_check_surface` reports 100 deg+ on a surface that is continuous.
  Those edges are now split out as `fold_deg_by_side.cross_wall` (a subset of
  `mixed`: the edge itself runs from the outer skin to the inner one), each
  `worst_creases` entry carries `cross_wall`, and `seam_hint` names the radius
  band and says what to do. Measured on a synthesised 0.3 mm tube: 0 cross-wall
  edges on a clean wall - its 64 rim folds at 90.0 deg stay `mixed` and nothing
  else - and exactly 1 (169.98 deg) once one triangle was made to bridge. On an
  OPEN patch (`boundary_edges > 0`) the split means nothing - one skin, and a
  border can look like a wall crossing - so `cross_wall` is withheld there and
  `skin_note` says why: a 2026-11-04 report had a surface-only model flagged at
  its skirt's top edge (r=33, z=110) with a hint to exclude r=33, which on a
  66 mm bottle excludes everything. The real case: a five-petal base whose seam fell on the near-flat bottom of its R3
  foot read 124.05 deg at r=25 and nothing above 47.59 deg anywhere else, and
  moving the seam off that radius took the region to 27.42 deg. Keep seams in
  curved regions on thin walls.
* **A 180 deg dihedral is not a bend, and a duplicated sheet is where it comes
  from.** The curvature estimate divides a length by an angle, so an edge whose
  two triangles face opposite ways reports a radius of "facet size / pi" - which
  is how a surface was told its tightest radius was 0.034 mm at the open top
  border of a skirt, with "widen that feature" attached, where the split was
  about to cut the border away and there was nothing to widen (reported
  2026-11-04). Measuring the mechanism first mattered: a plain open patch does
  NOT read 180 deg at its border (a 30 mm open tube's worst fold is 22.50 deg,
  its own chording; a flat patch's is 0.00), so "the surface ends here" was not
  the cause. Two COINCIDENT patches with opposite orientation do - every edge
  they share measures exactly 180.00 deg (B30 2026-11-04), which is what a
  split-and-copied surface leaves visible. `catia_check_surface` therefore
  judges fold-back (>= 175 deg) before anything else: those edges, and any
  shared by more than two triangles, are counted in `excluded` and kept out of
  both the radius ranking and the thickness verdict, `min_radius_at_open_border`
  and `tightest_edges[*].at_open_border` flag a real reading that ends on a
  border, and the thick-surface failure message repeats the count so a number
  cannot silently vanish either. A genuine zero-radius knife edge reads exactly
  the same, and the reply says so rather than choosing. `region` now scopes BOTH
  blocks - before 0.3.59 it scoped the fold statistics only, so "exclude the
  skirt and look at the base" changed the angles and left the radii whole-mesh.
  `excluded.unresolvable_edges` is the THIRD channel, added 0.3.61: a radius
  smaller than a tenth of the edge it was measured across is smaller than this
  mesh can resolve, not a measurement, and the verdict is decided by the 5th
  percentile rather than by the single smallest edge - a minimum is one triangle,
  a verdict is about a surface. Both were needed before a surface CATIA had just
  thickened by 0.3 mm stopped answering "cannot be built": reproduced on B30
  2026-11-04 with 0.0888 mm across a 3.3218 mm edge (2.7 %, 7.16 deg of fold,
  i.e. a bend of ~27 mm). A too-tight reading that is only a MINORITY now says
  INCONCLUSIVE and names its `radius_over_edge` instead of prescribing a
  redesign.
* **A `.CATPart` written by a newer CATIA may not open on an older one.**
  Measured 2026-11-04: B30 `Documents.Open` on a file written by V5-6R2022
  (B32 SP6) fails with a bare "method Open failed" - no version message, nothing
  about the release - which reads like a corrupt file. Files do travel between
  installations in a report chain, so check the writing release before believing
  that. STL exports of the same part stayed readable on the older release, and
  re-saving in a release both sides share avoids it. The reverse direction is
  the same story.
* **`set_view` works in the ABSOLUTE axis system, not the part's.** `front` means
  "look along −Y with +Z up" in the document's axes whatever the model's own
  orientation, so a part rotated in the tree (or a component placed with a
  transform) will not line up with any of the named views. No automation call
  reports the current view's right/up vectors the way the UI's "Normal to" does,
  so the seven names are the whole vocabulary. Build in the axes you want to look
  at, or take the screenshots before placing the component.
* **CATIA allows two elements to share a name, and this server used to produce
  them.** Assigning `Name` checks nothing, so building `P_04_06` twice left two
  elements with that name; `FindObjectByName` returns one of them and a delete
  removes one of them, which means "I deleted it and rebuilt it" can be true
  while the old element is still answering to the name. Measured 2026-11-03 —
  and it is the state a report read as "delete + rebuild breaks the loft
  topology", where every join failed while the geometry was identical. New
  elements now take a free name (`P_04_06.2`) and say so; deleting by a
  duplicated name is refused with the count; `names=[…]` removes every element
  carrying the name. **Join itself does not care**: two lofts whose facing
  sections are separate objects built from the same parameters join fine, and
  so do pieces rebuilt with their shared section also rebuilt (both measured the
  same day, four rebuild orders, 60/90/120/180/600 point sections).
* **No zebra stripes, curvature comb or Match surface.** CATIA V5 does not expose
  them to automation at all — measured 2026-11-03 on B30: the viewer answers
  `RenderingMode` and returns an unresolvable attribute for `Zebra`,
  `EnvironmentMapping` and `AnalysisMode`, and `HybridShapeFactory` has
  `AddNewHealing`, `AddNewBlend`, `AddNewConnect`, `AddNewCurveSmooth` and
  `AddNewFill` but no `AddNewMatch`. `catia_check_surface` answers the same
  question from the mesh (dihedral angle across every interior edge), and it is
  honest about what that means: the median is the mesh's own chording, so the
  number to read is the max and the crease list, not the median.
  **`AddNewHealing` STITCHES, it does not SMOOTH** — and the first measurement of
  it here was invalid, which is worth writing down. `HybridShapeHealing` exposes
  `AddBodyToHeal(iBody)`, `SetMergingDistance`, `SetTangencyAngle`,
  `SetDistanceObjective`, `SetSharpnessAngle` and `ReplaceToHealElement`; the
  0.3.51 probe set a `Continuity` and registered NO body, so the feature was a
  pass-through and every Continuity value gave a byte-identical mesh. Measured
  again with the body registered on B30 2026-11-03 (every state isolated in its
  own STL):

      two lofts 0.05 mm apart        112 tris,  0 interior edges, 112 open
      heal C1, merging 0.5           112 tris, 24 interior edges,  64 open
      heal C1, merging 0.001         112 tris,  0 interior edges, 112 open
      two lofts sharing a section   0.52 deg before, 0.52 deg at C1 and C2
      two walls at 90 deg           90.0 deg before and after, 4 tris either way

  So: it closes gaps smaller than the merging distance, and it changes nothing
  about continuity. `catia_gsd_heal` ships with those numbers in its description.
  A seam that is already joined and has to be smooth needs the surfaces rebuilt
  tangent (`catia_gsd_blend`, `catia_gsd_connect`, or sections that meet
  properly); there is no smoothing operator in this automation.
* **Dimension VALUES are not read off a drawing.** `catia_read_drawing` reports
  `text_runs`, and on a drawing whose text was converted to curves that number is
  **0** - measured on the 2026-11-15 report's own file, where 23.8 / 4.8 / 7.9
  exist only as outlines. There is no OCR here and no font-outline digitiser, so
  a dimension has to come from the geometry (`bounds_mm` and a known dimension)
  or from the caller. What the tool does give is the millimetres-per-unit and the
  bounds, so a measured value can be written into a parameter with
  `catia_create_parameter` - the link is manual, not traceable to the callout.
* **`clean` hides the sketches inside bodies, not geometrical sets.** A GSD
  element stays visible in a screenshot and can overlay the solid; hide it with
  `catia_set_visibility` first. (The 2026-11-15 report saw "a black curve" on a
  lofted part whose own reply listed `GSD_Set` with one SHOWN element.)
* **No sheet-metal GEOMETRY (Generative Sheetmetal Design).** There is no wall,
  flange, bend, unfold or flat-pattern tool, and there cannot be one from here:
  `Part.SheetMetalFactory` has 23 members, 22 of them the COM base, and the only
  real method is `CreateSheetMetalParameters()` — **no `AddNew*` of any kind**
  (measured on B30 2026-11-15). A sheet-metal part therefore has to be modelled
  as extrude + cut with the bend geometry worked out by hand, which is why a
  bracket that is 57 faces in SolidWorks comes out 76 here (+19 faces, +0.49 %
  volume — measured 2026-11-03 on a 2 mm bracket with two bends): the extra
  faces are the prismatic substitutes for the bends.
  **The parameters, though, are reachable (0.3.133)** — read *and* written, which
  this page denied until that release. They live in `part.Parameters` as ordinary
  parameters (`钣金参数.1\线宽`, `弯曲半径`, `K 因子`, `拐角止裂槽半径长度/轴长度`,
  `Minimum Bend Radius`) and `Parameter.Value` there is writable: thickness
  2.0 → 1.5 moved `SheetMetalParameters.GetThickness()` to 1.5, and the K factor
  takes a value once the standard's `DIN 一般公式\Activity` switch is off (it is a
  computed value, and the reply says which rule it switched off).
  `catia_sheetmetal_parameters` is that reader/writer and
  `catia_new_sheetmetal` is a part that starts with the set. `catia_diagnose`
  reports whether the workbench's DLLs are installed beside the running CATIA;
  no probe can read the licence.
* **A loft section cannot be a point or a vertex** — measured 2026-11-03: a datum
  point is accepted by `AddSectionToLoft` and then fails the update, and a solid
  `Vertex.N` is refused by the same call with "invalid number of arguments",
  although the CATIA UI lets you pick a vertex as an end section. Both are now
  refused before anything is built. End the loft on a small closed section and
  cap it with `catia_gsd_fill` instead.
* **A smooth loft refuses to update when the section arrangement folds back** —
  the surface interpolates through the sections and stays inside their hull, so a
  section that sits past the turn of its neighbours forces a self-intersection.
  Measured the same day: sections r 2.9 / 3.0 / 8 with the middle one above both
  neighbours fail as circles, as 12-point closed splines and as 90-point closed
  splines alike, while the same radii in a monotone stack build. Changing the
  curve type is not the fix; keep the sections monotone, split the loft at the
  turn, or use `ruled=true`, which covers every section in one call.
* **The mesh bounding box is the envelope of the whole visible document**, not of
  the solid: the STL export includes every shown surface and wireframe element,
  and neither `Part` nor `Body` exposes `ExportData`, so the export cannot be
  narrowed. A 10 mm pad with a construction surface at z 30..35 measured z max 35
  with the set shown and 10 hidden. Since 0.3.50 the reply carries `box_scope`
  (no sets / all hidden / some shown) and warns only when a set is actually shown;
  hide the sets (or use `method='vertices'`) before trusting the numbers.
* **`rect_pattern`'s directions are measured, and they are not the obvious
  ones.** Omit all four axis arguments and this build drives dir1 along **−Y** and
  dir2 along **−X** (the origin planes are PlaneYZ and PlaneZX). `dir1_axis='x'`
  does move the copies to +X, and `reverse_dir1` / `reverse_dir2` flip exactly the
  slot they name. Measured 2026-11-08 by reading the body's box **endpoints** -
  0.3.77's audit measured the box SIZE, which cannot see a sign, and so passed a
  wrong table for four releases. If you need to confirm a direction yourself,
  record min and max, not the difference. `circ_pattern` and `user_pattern` were
  measured the same way and are exact.
* No lump-count check (upstream has none either) — the only reliable detector for
  an isolated floating boss.
* Assembly **inertia tensors** are not aggregated (volumes, areas and centroids
  are); a tensor would have to be rotated into world space per component. The
  tensor is also only computed for the ACTIVE document, and with the part's
  material density - `get_inertia(density=...)` does not change it, which is why
  the reply reports both masses.
* `catia_get_inertia` expands sub-assemblies; `catia_get_bounding_box` does too
  since 0.3.29. Both compose the two placements and report every leaf with a
  `path` (`ASM/PART.1`) and a `depth`, so one part is still bounded and measured
  once however many levels it appears at. `component=` still matches TOP-LEVEL
  components only — a nested instance has to be asked for through its
  sub-assembly, and the refusal says so. When the same part number exists BOTH at
  the top level and inside a sub-assembly, the narrowed reply reports
  `complete: false`, `scope: "top_level_only"` and the instances it left out in
  `also_nested` / `skipped`, so a partial box cannot pass for the part's whole
  envelope.
* A part that CATIA is editing **in context** (loaded inside an assembly, no window
  of its own) cannot be exported to STL. The mesh box falls back to a copy of the
  saved file, so it measures the file, not unsaved edits; the reply says when that
  happened.
* `catia_add_component` runs the insert in a **separate process** attached to the
  same CATIA. It is the one call that can raise CATIA's own file prompt on the
  automation thread, and that prompt is not a `#32770` message box the watchdog
  may answer - one reporter's session sat there for 2 h 14 min. The child is
  killed after `CATIA_MCP_GUARD_TIMEOUT` (default 60 s), the prompt is cancelled,
  and the reply reports the component count so you can see whether the insert
  happened anyway. `CATIA_MCP_GUARD=0` turns the isolation off. Killing the child
  frees the *server*; if CATIA itself is wedged behind a native dialog that no
  button answers, a human still has to look at it.
* **`catia_replace_component` cannot re-point an instance at a byte copy of a
  document that is OPEN in the session.** This build identifies a document by an
  internal id, not by its path, so the insert answers with the already-loaded
  document: the count grows, the pose matches, and the instance still points at
  the original (measured on B30 2026-11-08 - asked for `B\PZ81A.CATPart` with
  `A\PZ81A.CATPart` open, the instance resolved to `A\PZ81A.CATPart`). The tool
  reads `ReferenceProduct.Parent.FullName` back and refuses with
  `REPLACE_REFERENCE_MISMATCH` rather than reporting success, and it removes the
  instance it just added so the assembly is left as it was. Making an assembly
  self-contained is therefore TWO steps: copy the files, **close the originals**
  (`catia_close_document(document=<full path>)`), then replace. A copy that is
  not open in the session resolves to its own path and works in one step.
* **Rebuilding a part file gives it a new internal document id**, so every instance
  that pointed at it becomes unreadable: the pose still reads, `PartNumber` and
  `ReferenceProduct` throw, and closing and reopening the assembly does not mend
  them (measured on B30 2026-11-21, 4 of 4). The file cannot be freed while its
  assembly is open - CATIA keeps the referenced part in `Documents` and answers
  "STILL OPEN ... the close request was accepted and deferred", which is why
  `catia_new_part(overwrite=true)` is refused with DOCUMENT_ALREADY_OPEN and that
  refusal names the instances that would be affected. The repair is ONE call per
  part: `catia_replace_component(component_name=[...], file_path=<the rebuilt
  file>, keep_name=true)` - it rebuilds each instance at its own pose and takes
  the old name back. The constraints that referenced the old instances are NOT
  restored; nothing on this surface can.
* **The specification tree cannot be hidden from automation, and its width cannot
  be measured** (B30 2026-11-21). `catia_screenshot` therefore takes `crop` in
  pixels: `Viewer3D.Width/Height` report the capture size rather than the viewport,
  `Window.Width/Height` report 116/0 for a 300x400 capture, `Viewpoint3D` exposes no
  Eye/SightDirection (so the model's box cannot be projected into pixels), and 18
  plausible members across Application / Window / Viewer3D (SpecTreeWidth,
  SpecTreeVisible, DisplaySpecifications, ViewportWidth, Layout, ...) all answer
  "not found". Hiding the solid and diffing two frames does not isolate it either -
  the whole viewport redraws. The tree band depends on the language pack and font
  size, so it is a caller decision.
* **A message that contradicts itself is worse than a short one.** The envelope
  used to rewrite every `UNSUPPORTED_CAPABILITY` with the gen_py-cache and
  workbench-licence paragraph, including the four assembly-constraint tools whose
  own message ends "which layer refuses is not established". A site that declares
  its code now keeps its message; only a bare `AttributeError` gets the generic
  explanation, and that one names no unmeasured cause (measured on B30
  2026-11-22, P8).
* **The inertia tensor does not need the active document.** `Inertias.Add(body)`
  through the part's OWN `GetWorkbench("SPAWorkbench")` returns the same 3x3
  matrix as the active-document route; `CATIA.ActiveDocument` was the only reason
  the `document=` route said it could not (B30 2026-11-22, `1.70667e-05` on the
  diagonal, focus unchanged).
* **`Chamfer.Mode` reads back; `Chamfer.Length` and `.SecondLength` do not** (both
  raise `Item.Length`, typed and dynamic dispatch, B30 2026-11-22). So a
  two-distance bevel is confirmed by its mode and by the volume it removed, and
  the two distances in the reply are what was sent - which the reply now says.
* The watchdog answers `#32770` message boxes only; CATIA's own `CATDlgDialog`
  panels are left alone so a human working alongside the agent is not interrupted.

## Practical workflows (v0.4+)

### 1. Toolset filtering (`--profile` / `CATIA_MCP_PROFILE`)

Loading all 166 tool schemas increases token overhead. Select a narrower profile
to keep only the relevant groups (default: `full`):

```powershell
# Choices: full (default, 166 tools), core, solid, surface, assembly, drawing
python -m catia_mcp --profile solid
# or via environment variable
$env:CATIA_MCP_PROFILE = "assembly"; python -m catia_mcp
```

`catia_server_info` echoes the active `profile` and explicitly reports
`connection_attempted: false` when disconnected.

### 2. Step output references & unified success envelopes

All **166/166** public tools now return the unified `success_result` envelope
(`ok`, `code`, `message`, `data`, `effects`), reducing the legacy `bare_tools`
baseline from **111 → 0** under a permanent zero-baseline AST guard.
`catia_run_plan` can reference upstream outputs via `$<step_id>.data.<path>`,
`$<step_id>.created.0`, and `$<step_id>.result` to eliminate localized feature
name hard-coding (`Pad.1` vs `凸台.1`):

```jsonc
{
  "steps": [
    {"id": "sk",  "tool": "catia_create_sketch",    "args": {"plane": "xy"}},
    {"tool": "catia_sketch_rectangle", "args": {"x1": -20, "y1": -10, "x2": 20, "y2": 10}},
    {"tool": "catia_close_sketch",     "args": {}},
    {"id": "pad", "tool": "catia_pad",              "args": {"sketch_name": "$sk.created.0", "height": 10}},
    {"id": "in",  "tool": "catia_get_inertia",      "args": {}},
    {"id": "ed",  "tool": "catia_list_edges",       "args": {}}
  ],
  "expect": {"volume_mm3": 8000, "faces": 6, "edges": 12, "vertices": 8}
}
```

`dry_run: true` statically rejects duplicate IDs, forward references, and
invalid roots; unresolved paths at runtime fail with
`UNRESOLVED_STEP_REFERENCE` without calling downstream tools.

### 3. Pure-math alignment solver (`catia_solve_alignment`)

Because COM assembly constraints fail on B30/B32, use `catia_solve_alignment`
to compute exact rigid transforms (`mate`, `align`, `coaxial`, `offset_mm`,
`spin_deg`, `flip`, `target_pose` composition) and optionally apply them
directly via `apply_to_component`. When neither `target_component` nor
`apply_to_component` is passed, it runs fully offline (`NO_SESSION`).

### 4. Opt-in sidecar persistence & Golden Live Suite

* **Sidecar metadata (off by default):** set `CATIA_MCP_SIDECAR=1` to persist
  session metadata atomically to `<doc_path>.catia_mcp.meta.json` with
  `size_bytes` + `mtime_ns` staleness checks. `SaveAs` renames migrate cached
  session keys unconditionally via `rename_document_entries()`.
* **Golden Live Suite (15 scenarios):** run
  `.\.venv\Scripts\python.exe -u scripts\golden_suite.py --json out.json --md out.md`
  against a live CATIA V5 instance. Every scenario uses fresh temporary
  documents, closes them without saving in `finally`, and asserts
  `documents_before == documents_after`.

## License and attribution

MIT. Upstream copyright is retained in [`LICENSE`](LICENSE)
(Adam M'HAMDI, Ondřej Schiller, Chong Zhu). This fork's changes are additions to
and modifications of that work; `README.md` and `FORK.md` state what they are.

If you send improvements back, upstream is the right home for anything that is
not specific to this fork — it accepts contributions.
