# Changelog

All notable changes to this project are documented here.

## [1.8.1] — 2026-12-28 · Lock `crosscad-ir@v1.2.1`, Creo Handoff Lowering Fixes & `creo -> catia` 2/2 (9/9 Matrix)

A PATCH release locking `crosscad-ir` to **`v1.2.1`**, fixing two lowering bugs
surfaced by the official Creo 10 native handoff packages (`handoff/creo/`), and
certifying **`creo -> catia: 2/2`** (`6/6` metrics `PASS_CORE_STRICT`, zero
warnings) on CATIA V5-6R2020 (B30 SP0).
Public tools: **174** (`core`: **82**). `bare_tools`: **0**.
`scan_bare_raises`: **0**. Official CrossCAD-IR L0–L2 conformance: **38/38**.

### Fixed

* **`lower_hole` `on` + `center` datum placement**
  (`catia_mcp/crosscad/lowering/hole.py`):
  * Previously ignored `hole.on` + `hole.center` when `point`+`axis` were absent
    (used by `handoff/creo/creo_plate_with_hole_fillet`).
  * Added canonical datum frames (`front`/`top`/`right`) and `_resolve_hole_on_frame`
    to emit self-contained 4-step `catia_create_sketch` + `catia_pocket` cuts
    with `direction="reverse"` when `offset > 0` (`auto_flip=True`).
* **`lower_chamfer` radians → degrees conversion**
  (`catia_mcp/crosscad/lowering/dressup.py`):
  * Converted `chamfer.angle` from IR radians (per `EXCHANGE_PROFILE.md §3.2`)
    to `catia_chamfer` degrees via `rad_to_deg(...)` (fixes `pi/4` → `45.0°` on
    `handoff/creo/creo_revolved_flanged_shaft`).

### Changed

* **Dependency lock**: upgraded `crosscad-ir` pin in `pyproject.toml` from
  `@v1.2.0` to **`@v1.2.1`**.
* **`scripts/crosscad_replay_handoff.py`**: bumped default `--server-version`
  to `"1.8.1"`.
* **Tests**: added `tests/test_crosscad_v181_creo_handoff_lowering_2026_12_28.py`
  (**5 tests**) and updated `package_version` assertion in
  `tests/test_crosscad_phase1_and_constraints_2026_12_27.py` to `"1.2.1"`.
  Full suite: **`3,284 passed`**.

### Verified on CATIA V5-6R2020 (B30 SP0)

* **`handoff/creo/creo_plate_with_hole_fillet`** (`crosscad-ir/1.1`, +90° Z-rotated `sketch.frame`):
  `PASS_CORE_STRICT` (`warnings=[]`, `final_reload`),
  `volume_rel=2.66e-9`, `surface_area_rel=2.85e-9`, `bbox_abs_m=0.0`,
  `cg_dist_m=2.31e-8 m`, `principal_inertia_rel=4.77e-7`, `principal_axis_deg=1.56e-5°`.
* **`handoff/creo/creo_revolved_flanged_shaft`** (`crosscad-ir/1.2`, 180° split `kind="arc"` anchors):
  `PASS_CORE_STRICT` (`warnings=[]`, `final_reload`),
  `volume_rel=6.70e-10`, `surface_area_rel=4.48e-9`, `bbox_abs_m=3.11e-18 m`,
  `cg_dist_m=1.75e-8 m`, `principal_inertia_rel=5.09e-6`, `principal_axis_deg=0.0°`.
* **`DOCS: 0 -> 0`**. Official `CrossCAD-IR v1.2.1` L0–L2 conformance: **`38/38`**.

## [1.8.0] — 2026-12-28 · Multi-Level Nested Sub-Assembly `catia_export_ir`/`catia_execute_ir`, Datum Plane Mates & B30 Forward-Close Fix

A MINOR release strictly aligned with frozen **CrossCAD-IR Profile 1.2.0**
(zero invented node types or non-standard fields) bringing recursive
multi-level `.CATProduct` sub-assembly export/replay, origin & GSD offset datum
plane mate export/lowering/resolution, and lowest-common-ancestor (LCA)
cross-level assembly constraint support.
Public tools: **174** (`core`: **82**). `bare_tools`: **0**.
`scan_bare_raises`: **0**. Official CrossCAD-IR L0–L2 conformance: **38/38**.

### Added

* **Datum plane enumeration, matching & LCA cross-level constraints**
  (`catia_mcp/assembly_refs.py`, `catia_mcp/tools/assembly/constraints.py`,
  `catia_mcp/tools/assembly/__init__.py`):
  * Added `PLANE_INFO_SCRIPT` (`SPAWorkbench.GetMeasurable(ref).GetPlane`, verified
    live on B30 SP0 to return 9 values in **mm**: `[ox, oy, oz, ux, uy, uz, vx, vy, vz]`),
    `_enumerate_part_datum_planes` (origin `PlaneXY`/`PlaneYZ`/`PlaneZX` + recursive
    GSD `HybridBodies` planes with `hb_path`), and `match_datum_plane_anchor`
    (`near` + optional `dir` normal filter, unique scoring, `ANCHOR_UNRESOLVED` on
    miss or tie).
  * Added `resolve_lca_owner` so sibling mates inside a sub-assembly stay on
    `sub.ReferenceProduct.Connections("CATIAConstraints")` while cross-level mates
    (e.g. `BASE.1` ↔ `SUB.1/BLOCK.1`) attach to their lowest common ancestor
    (`TOP.Product.Connections("CATIAConstraints")`, verified `Status=0` on B30 SP0).
  * Extended `make_assembly_reference` with `kind="datum_plane"`, canonical plane
    aliases (`front`→`xy`, `top`→`zx`, `right`→`yz`), GSD `anchor` resolution, and
    `owner_override`.
* **Datum plane & nested component path lowering**
  (`catia_mcp/crosscad/lowering/assembly.py`):
  * Rewrites nested paths such as `"sub_1/block_1"` to
    `"$sub_1_add.data.component/block_1"` for recursive resolution at replay time.
  * Normalizes `kind="datum_plane"` with `anchor: {near, dir}` to fast origin
    `plane` refs when sitting at `[0,0,0]` along a principal axis, and preserves
    the metric-to-mm `anchor` for GSD offset datum planes.
* **Recursive multi-level sub-assembly & datum plane export**
  (`catia_mcp/crosscad/assembly_exporter.py`, `catia_mcp/tools/planner.py`):
  * Upgraded `_parse_display_name_path` to parse arbitrary-depth
    `<root>/<seg1>/.../<leaf>/!<tail>` paths while preserving backward-compatible
    `_parse_display_name`.
  * Added `_match_datum_plane_by_display_name` (supports English, Simplified
    Chinese `xy 平面`, and `HybridBody/Plane` readbacks, guarded against `Brp:(`
    solid face false hits), checked before BRep face fallback; emits standard
    Profile 1.2.0 `datum_plane` anchors with `origin_anchor_verified=True` at `[0,0,0]`.
  * Replaced flat single-level export with recursive `_export_product_to_graph`:
    deduplicates nested `.CATProduct` sub-assemblies into `assemblies/<slug>.ir.json`
    with cycle guard (`SUBASSEMBLY_CYCLE_DETECTED`) and empty guard
    (`EMPTY_SUBASSEMBLY`), writes `subassembly_count` into `crosscad-package/1`
    `manifest.json`, and supports multi-level `assemblies/` + `parts/` layouts.
* **Recursive multi-level sub-assembly replay** (`catia_mcp/crosscad/executor.py`):
  * Added `_is_assembly_json_file` and `_resolve_nested_comp_path` (with
    `comp_sub_maps` across 3+ levels).
  * Extended `_execute_assembly_ir` / `execute_ir` with shared `_shared_parts_dir`,
    `_child_cache`, and `_is_nested_call` lifecycle so sub-assemblies compile to
    `.CATProduct` with shared deduplicated leaf `.CATPart`s and only the root call
    cleans up the temp directory.
* **Tests**: updated `tests/test_crosscad_v160_assembly_export_and_sweep_2026_12_28.py`
  (`EMPTY_SUBASSEMBLY`) and added
  `tests/test_crosscad_v180_nested_subasm_and_datum_mates_2026_12_28.py` (**9 tests**
  covering multi-level parsing, origin/GSD datum matching, anchor miss/tie, lowering,
  LCA, 3-level dedup export + official `crosscad-ir validate` CLI `rc=0`, cycle
  guard, 3-level ref resolution, and recursive replay). Full suite: **`3,279 passed`**.

### Fixed

* **CATIA B30 `.CATProduct` forward-close fix** (`catia_mcp/crosscad/executor.py`):
  * On B30 SP0, calling `d.Close()` on a child `.CATProduct` while its parent
    `.CATProduct` is still open silently returns `S_OK` without decrementing
    `app.Documents.Count`, causing reverse-index close loops to spin without ever
    closing the root container. `_close_product_then_parts` now iterates forward
    with a `tried_prods` set and `after < count` check so root containers close
    first and cascade cleanly.
  * Hardened `final_reload`, error rollback, and `finally:` to close
    `all_built_paths` across the entire recursive `child_cache`.

### Verified on CATIA V5-6R2020 (B30 SP0)

* **2-level nested sub-assembly round-trip** (`TOP`: `BASE.1` + deduplicated
  `SUB.1`/`SUB.2`, origin datum plane mates within `SUB` and cross-level `TOP`
  `distance=8 mm` on `xy` planes):
  * Export: `gaps=[]`, `subassembly_count=1`, `parts=3`; official
    `crosscad-ir validate <pkg_dir>` returned **`rc=0`** (`5/5 [VALID]`).
  * Replay (`catia_execute_ir`, `verify_mode="final_reload"`): `8 step(s), 2 mate
    stage(s)`, `solved_poses_mm={'BASE.1': [0,0,0], 'Product1.1': [12,0,8],
    'Product1.2': [-16,4,8]}`, `constraints_count=2`.
  * Baseline comparison: **`PASS_CORE_STRICT`** (`volume_rel=0.0`,
    `surface_area_rel=0.0`, `bbox_abs_m=0.0`, `cg_dist_m=0.0`).
* **GSD offset datum plane (`OffsetPlane15`, `z=+15 mm`) export**: `gaps=[]`,
  emitted `near=[0.0, 0.0, 0.015], kind="datum_plane", dir=[0.0, 0.0, 1.0]`,
  `crosscad-ir validate` **`rc=0`** (`3/3 [VALID]`).
* **Cleanup**: `CATIA_OPEN_DOCS: 0`.

## [1.7.0] — 2026-12-28 · Subpackage Splits (`< 3,000` Lines), MCP Prompts/Resources & `catia-mcp audit-step` CLI

A MINOR release clearing the remaining `< 3,500`-line source file debt (every
file under `catia_mcp/` is now **`< 3,000` lines**), adding standard **MCP
Prompts (6) and Resources (6)**, and shipping the one-command external STEP
audit CLI **`catia-mcp audit-step`**.
Public tools: **174** (`core`: **82**). `bare_tools`: **0**.
`scan_bare_raises`: **0**. Official CrossCAD-IR L0–L2 conformance: **38/38**.

### Changed / Refactored

* **Split `dressup.py` (3,367 lines → 3 files)** and **`sketch_features.py` (3,267 lines → 2 files)**:
  * `catia_mcp/tools/part_design/dressup_anchors.py` (`773` lines): edge anchor resolution & fingerprint matching (`PartDesignDressupAnchorsMixin`).
  * `catia_mcp/tools/part_design/dressup.py` (`1,884` lines): fillet core & overcut-budget rollback (`PartDesignDressupMixin`, re-exporting `_canonicalize_edge_endpoints` for backward compat).
  * `catia_mcp/tools/part_design/chamfer_and_var_fillet.py` (`811` lines): chamfer & `var_fillet` (`PartDesignChamferVarFilletMixin`).
  * `catia_mcp/tools/part_design/sketch_features.py` (`2,364` lines): pad & pocket (`PartDesignSketchFeaturesMixin`).
  * `catia_mcp/tools/part_design/revolve_and_stiffener.py` (`953` lines): `shaft`/`groove`, rollback/sketch recovery & `catia_stiffener` (`PartDesignRevolveStiffenerMixin`).
  * Fixed one stale mixin self-reference in `revolve_and_stiffener.py:288` (`PartDesignRevolveStiffenerMixin._axis_direction`).

### Added

* **6 MCP Prompts & 6 MCP Resources** (`catia_mcp/prompts_and_resources.py`,
  `catia_mcp/server.py`):
  * Prompts: `part_from_spec`, `assembly_build_and_audit`, `crosscad_roundtrip`, `audit_step_assembly`, `involute_gear_pair`, `debug_catia_failure`.
  * Resources (`ReadResourceContents`, zero deprecation warnings): `catia://server/capabilities`, `catia://guides/modeling-playbook`, `catia://guides/assembly-constraints`, `catia://guides/crosscad-ir`, `catia://guides/error-codes`, `catia://profiles/summary`.
* **External STEP one-click audit CLI: `catia-mcp audit-step`**
  (`catia_mcp/step_audit.py`, `catia_mcp/cli.py`):
  * Opens `.stp`/`.step`, auto-detects single `.CATPart` vs `.CATProduct` assembly (checking `Part` first since CATIA `PartDocument` also exposes `.Product`), saves temporary copies of unsaved STEP-imported child `.CATPart`s so BVH narrow-phase interference & red/blue closeups work out of the box, writes `.md`/`.csv`/`.json`/closeup outputs, closes only newly opened documents (containers before child parts), and returns exit code `2` on true interference (`0` clean, `1` error).
* **Tests**: added `tests/test_v170_splits_prompts_resources_step_audit_2026_12_28.py` (**9/9 passed**).

### Verified on CATIA V5-6R2020 (B30 SP0)

* **Split smoke test**: `pad` + `fillet` + `chamfer` + `shell` + `stiffener` (`7,529.3026 mm³`) & `shaft` (`7,476.9905 mm³`, exact analytic match).
* **Interfering 2-part STEP assembly (`catia-mcp audit-step`)**: `exit_code=2`, `TRUE_INTERFERENCE`, `true_interferences=1`, `engine=bvh`, `temp_saved=2`, generated `.md` / `.csv` / `.json` and `interference_1_BLOCK_INT.1_vs_PIN_INT.1.jpg`, `DOCS: 0 -> 0`.
* **Single-part STEP (`catia-mcp audit-step`)**: `exit_code=0`, `volume_mm3=7200.0`, `area_mm2=2400.0`, generated `.md` / `.json`, `DOCS: 0 -> 0`.

## [1.6.2] — 2026-12-28 · CrossCAD-IR PR #25 Review Fixes (`rib`, `merge_result`, `document_type`, `-0.0`)

A PATCH release fixing 3 cross-kernel interoperability items raised in
`wudahua/CrossCAD-IR#25` review and refreshing all 3 B30 SP0 handoff packages.
Public tools: **174** (`core`: **82**).

### Fixed

* **Canonical `rib` export & `from_top` default**
  (`catia_mcp/crosscad/exporter.py`, `catia_mcp/crosscad/lowering/extrude.py`):
  removed non-canonical `"mode"` from exported `rib` nodes and switched
  `lower_rib` default to `"from_top"` (CATIA `FromTop` / SW `Normal to Sketch`
  / Creo `Trajectory Rib`). Rebuilt `catia_shelled_rib_bracket` now produces
  a vertical rib down to `z=0.003 m` (`V=2.04830796e-5 m³`, `COG_x=0.0`,
  **`PASS_CORE_STRICT` 6/6 exact `0.0`**).
* **Multi-body tool body `"merge_result": false`**
  (`catia_mcp/crosscad/exporter.py`): tags solid-producing nodes inside
  boolean tool bodies (`extrude`/`revolve`/`sweep`/`loft`) with standard
  Schema field `"merge_result": false`. Refreshed
  `catia_loft_combine_adapter` (`pad_1.merge_result=false`, baseline unchanged,
  **`PASS_CORE_STRICT` 6/6 exact `0.0`**).
* **Assembly `"document_type": "assembly"` & `-0.0` normalization**
  (`catia_mcp/crosscad/assembly_exporter.py`, `catia_mcp/crosscad/exporter.py`):
  emits top-level `"document_type": "assembly"` and normalizes `-0.0` to `0.0`
  in `_round_m`, `_round_dir`, and `_catia_pose_to_row_major_m`.

## [1.6.1] — 2026-12-28 · Official `assemblies/*.ir.json` Package Layout, Replay Notes Fix & 3 New Handoff Packages

A PATCH release aligning assembly `crosscad-package/1` output with
`crosscad-ir validate <pkg_dir>` (`assemblies/*.ir.json` + `parts/*.ir.json`),
fixing `scripts/crosscad_replay_handoff.py` to emit `var_fillet` notes only
when a graph actually contains `var_fillet`, and archiving 3 newly built &
B30-verified handoff packages under `benchmarks/crosscad_exports/`.
Public tools: **174** (`core`: **82**).

### Fixed

* **Canonical `crosscad-package/1` assembly layout**
  (`catia_mcp/crosscad/assembly_exporter.py`,
  `catia_mcp/crosscad/executor.py`): writes entry graph to
  `assemblies/<slug>.ir.json` (with `kind: "assembly"`, `assemblies[]`,
  `parts[]`, LF line endings) and lets `_resolve_child_ir_path()` resolve
  `parts/*.ir.json` relative to the package root when executing an entry file
  under `assemblies/`.
* **Conditional `var_fillet` note in replay script**
  (`scripts/crosscad_replay_handoff.py`): only includes the `var_fillet` ratio
  ordering note when `"var_fillet"` appears in the fixture's nodes.

### Added

* **3 new native B30 SP0 handoff packages** (`benchmarks/crosscad_exports/`):
  * `catia_shelled_rib_bracket` (`shell` + `rib` + `fillet`, **`PASS_CORE_STRICT` 6/6 exact `0.0`**)
  * `catia_loft_combine_adapter` (`ellipse` + `loft` + `arc_3point` + `combine`, **`PASS_CORE_STRICT` 6/6 exact `0.0`**)
  * `catia_block_pin_assembly_v16` (`assemblies/block_pin.ir.json` + `parts/{block,pin}.ir.json`, `gaps=[]`, `final_reload` `reloaded=True`, `constraints=3`, `PIN.1=[0,0,20.0]`)

## [1.6.0] — 2026-12-28 · Assembly-Level `catia_export_ir` (`.CATProduct`), Multi-Segment Sweep & `slot_cut` 6/6

A MINOR release completing **full bidirectional CrossCAD-IR Profile 1.2.0
part + assembly roundtrips** by adding `.CATProduct` assembly export to
`catia_export_ir`, fixing `lower_component`'s `row_major` rotation matrix
transpose, enabling multi-segment sketch guides in `catia_gsd_sweep`, and
hiding helper GSD geometry in `catia_sweep_cut` so STL envelopes match the
true solid (`slot_cut` **6/6 exact `0.0`**). Public tools: **174** (`core`:
**82**). `bare_tools`: **0**. `scan_bare_raises`: **0**. Official CrossCAD-IR
L0–L2 conformance: **38/38 passed, 0 failed, 0 skipped**.

### Added

* **Assembly-level `catia_export_ir` (`.CATProduct` → CrossCAD-IR Profile 1.2.0)**
  (`catia_mcp/crosscad/assembly_exporter.py`, `catia_mcp/crosscad/exporter.py`,
  `catia_mcp/tools/planner.py`):
  * Refactored `_export_part_doc_to_graph(app, part_doc, ...)` so child
    `.CATPart` documents export directly without switching active documents.
  * Auto-dispatches `.CATProduct` documents to `export_assembly_to_ir()`,
    converting CATIA column-major mm poses to canonical `row_major` meters
    13-tuples, deduplicating unique child parts under `parts/<slug>.ir.json`,
    emitting all `component` nodes before any `mate` node, and resolving
    `CATIAConstraints` BRep `DisplayName` references via
    `_enumerate_part_faces()` for all 8 mapped types (`lock`, `concentric`,
    `coincident`, `distance`, `parallel`, `perpendicular`, `tangent`, `angle`),
    setting `origin_anchor_verified=True` on exact `[0,0,0]` anchors.
  * Reports honest gaps for nested sub-assemblies
    (`SUBASSEMBLY_EXPORT_NOT_SUPPORTED`), unmapped constraint codes, or
    unresolvable anchors. Supports `format="package"` (`assembly.ir.json`,
    `parts/*.ir.json`, optional `baseline.json`, and SHA-256 `manifest.json`).
* **Tests**: added `tests/test_crosscad_v160_assembly_export_and_sweep_2026_12_28.py`
  (**6/6 passed**).

### Fixed

* **`component.transform` `row_major` transpose**
  (`catia_mcp/crosscad/lowering/assembly.py`): transposes the 3×3 rotation
  block when `rotation_order` is `"row_major"` (the CrossCAD-IR default) before
  calling `catia_set_component_transform(transform_13=...)`, keeping
  `"column_major"` verbatim.
* **Multi-segment sketch guide fallback in `catia_gsd_sweep`**
  (`catia_mcp/tools/gsd/sweeps_and_engrave.py`): rebuilds multi-segment 2D
  sketch guides (`Line2D`, open `Circle2D` arcs via `SetLimitation(2)`,
  `Spline2D`) into one joined 3D GSD wire when `AddNewSweepExplicit` rejects a
  raw multi-segment sketch (`rib_sweep_multi` B30 roundtrip **6/6 exact `0.0`**).
* **Helper GSD surface hiding in `catia_sweep_cut` & tight-bbox fallback**
  (`catia_mcp/tools/gsd/sweeps_and_engrave.py`,
  `catia_mcp/crosscad/executor.py`, `catia_mcp/crosscad/exporter.py`):
  hides helper GSD sweep/profile geometry with `SetShow(1)` after boolean
  removal and falls back to `catia_get_bounding_box` when
  `catia_get_extreme_point` returns `box=None` (`slot_cut` upgraded from 5/6
  to **6/6 exact `0.0`**).

### Verified on CATIA V5-6R2020 (B30 SP0)

* **`rib_sweep_multi`** (`line + arc + line` guide): **`PASS_CORE_STRICT` 6/6 exact `0.0`**.
* **`slot_cut`** (`AddNewSlot` → `sweep(cut)`): **`PASS_CORE_STRICT` 6/6 exact `0.0`**.
* **`assembly_block_pin`** (`fix` + `concentric` + `coincident(anti_aligned)`):
  `gaps=[]`, `errs=[]`, `final_reload` `reloaded=True`, `constraints=3`,
  `BLOCK.1=[0,0,0]`, `PIN.1=[0,0,20.0]`.
* **`assembly_rotated_distance`** (`fix` + `distance(15 mm)` + `parallel`):
  `gaps=[]`, `errs=[]`, `rotation_order="row_major"`, `final_reload`
  `reloaded=True`, `constraints=3`, `BASE_PLATE.1=[0,0,0]`, `TOP_BAR.1=[0,0,25.0]`.

## [1.5.0] — 2026-12-28 · CrossCAD-IR Profile 1.2.0 Batch 1 & Batch 2 Bidirectional Support + `catia_stiffener` (#174)

A MINOR release completing **Batch 1 and Batch 2** bidirectional CrossCAD-IR
support strictly within frozen **Profile 1.2.0** (zero invented nodes, fields,
or dialects; standalone `Draft` remains excluded until upstream Profile
standardizes it). Public tools: **174** (`core`: **82**, Part Design: **34**).
`bare_tools`: **0**. `scan_bare_raises`: **0**. Official CrossCAD-IR L0–L2
conformance: **38/38 passed, 0 failed, 0 skipped**.

### Added

* **Tool #174: `catia_stiffener`** (`catia_mcp/tools/part_design/sketch_features.py`,
  `catia_mcp/tools/_schemas/part_design.py`, `catia_mcp/tools/part_design/__init__.py`):
  creates Part Design stiffeners (ribs) via `ShapeFactory.AddNewStiffener(sketch)`
  with `thickness` (mm), `symmetric`, `mode` (`from_side` / `from_top`), and
  `reverse_direction`, verifying positive material delta and rolling back on
  zero-delta failure. Included in `core` profile (`81 -> 82`).
* **Batch 1 — Sketch curves, shell, sweep, split, and revolve axis**:
  * `lower_sketch` (`catia_mcp/crosscad/lowering/sketch.py`): canonical
    `arc_3point`, `arc` (`cx, cy, x1, y1, x2, y2, dir`), D3 `ellipse`, D18
    `spline` (flat/nested points with closed trailing-duplicate stripping, or
    NURBS `control_points`/`knots`/`degree`/`weights` strictly separated so
    `catia_sketch_spline` never hits `CONTROL_POINTS_AND_POINTS`), and D2
    `slot` (expanded to 2 lines + 2 semicircles).
  * `lower_shell` + `topology.py` `near` selector
    (`catia_mcp/crosscad/lowering/dressup.py`,
    `catia_mcp/tools/part_design/topology.py`): reads canonical `remove_faces`
    (fallback `faces_to_remove`) and matches face centroids within
    `near_tolerance`.
  * `exporter.py` (`catia_mcp/crosscad/exporter.py`): exports open `Circle2D`
    arcs (`arc_3point`), `Ellipse2D` (`ellipse`), `Spline2D` (48-segment
    sampling, dropping repeated closing point when `closed=True`),
    `Shell.remove_faces` (via `cx_cog`), `Split`
    (`sketch` + `surface_planar` + `surface_cut`), `Rib`/`Slot` (`sweep`,
    handling COM `Sketch` directly or via `.Name`/`.DisplayName`), and
    `Shaft`/`Groove` 2D line-dict `axis`. Reports an honest
    `CLOSE_SURFACE_SWEEP_UNREADABLE` gap for GSD `CloseSurface` backed by
    `HybridShapeSweepExplicit` (`E_NOINTERFACE` on B30 R30 Automation).
* **Batch 2 — `loft`, `rib`, and multi-body `combine`**:
  * `lower_loft` (`catia_mcp/crosscad/lowering/surface.py`) + exporter `Loft`
    support via `owner_body.HybridShapes.Item(name)` + `GetSectionFromLoft`.
  * `lower_rib` (`catia_mcp/crosscad/lowering/extrude.py`) + exporter
    `Stiffener` support mapped to `catia_stiffener`.
  * `lower_combine` + `compiler.py` multi-body pre-scan
    (`catia_mcp/crosscad/lowering/combine.py`,
    `catia_mcp/crosscad/compiler.py`): maps canonical `combine_type`
    (`add`/`subtract`/`intersect`/`common`), auto-creates/activates tool bodies
    (`Body_<id>`), returns to `PartBody` for `combine`, and exports
    `Add`/`Assemble`/`Remove`/`Intersect` booleans.
* **Tests**: added `tests/test_crosscad_v150_batch1_batch2_2026_12_28.py`
  (**18/18 passed**).

### Verified on CATIA V5-6R2020 (B30 SP0)

* **11/11 `PASS_CORE_STRICT` (6/6 metrics)**: `arc_dshape`, `ellipse`, `shell`,
  `split`, `shaft_axis`, `rib_sweep_single`, `loft`, `stiffener`,
  `combine_remove`, `combine_add` (all exact `0.0`), and `spline`
  (`volume_rel=4.94e-7`, `surface_area_rel=2.69e-6`, `bbox_abs_m=8e-8`).
* **`slot` D2 lowering** (`final_reload`): `4.730973400e-06 m³` vs analytical
  `4.730973355e-06 m³` (`rel = 9.45e-09`).
* **`slot_cut` (`AddNewSlot` -> `sweep(cut)`)**: exported with 0 gaps and
  replayed 5/6 exact `0.0` (`bbox_abs_m` not reported on source).
* **Known B30 replay note**: multi-segment `sweep` paths export with 0 gaps
  (valid for SolidWorks/Creo), while B30 GSD `AddNewSweepExplicit` rejects
  multi-segment sketch guides (`SWEEP_GUIDE_NOT_SINGLE_CURVE`).

## [1.4.2] — 2026-12-28 · 2D `revolve.axis` Line-Dict Lowering & SW PR #23 Hand-off Replay

A PATCH release teaching `lower_revolve` to resolve CrossCAD-IR 2D line-dict
`revolve.axis` specifications (`{x1, y1, x2, y2}`), verified live on CATIA
V5-6R2020 (B30 SP0) against both newly added SolidWorks hand-off packages from
CrossCAD-IR PR #23 (`sw_revolved_flanged_shaft` and
`sw_bolt_circle_surface_cut_flange`).
Public tools: **173** (`core`: **81**, Part Design: **33**). `bare_tools`:
**0**. `scan_bare_raises`: **0**.

### Fixed

* **2D line-dict `revolve.axis` lowering**
  (`catia_mcp/crosscad/lowering/revolve.py`): maps on-origin vertical/horizontal
  `{x1, y1, x2, y2}` axis dicts to `"vertical"` / `"horizontal"` and projects
  off-origin or tilted 2D axes through the referenced `sketch.frame` into world
  3D `axis_point` (mm) + unit `axis_vector` args accepted by `catia_shaft` /
  `catia_groove`. Added unit coverage in
  `tests/test_crosscad_v140_conformance_and_layer1_2026_12_27.py`.

## [1.4.1] — 2026-12-28 · Canonical `var_fillet` Ratio Ordering, `equal_spacing=false` & SW Hand-off Replay

A PATCH release aligning `catia_var_fillet` `ratio` ordering with CrossCAD-IR
PR #16 (`spec/EXCHANGE_PROFILE.md §2.2.1` lexicographical `(x, y, z)` ascending
endpoints), bundling the `circular_pattern.equal_spacing=false` fix and the
`0.1 + 0.2` float-flake test fix, and adding a reusable cross-CAD hand-off
replay driver (`scripts/crosscad_replay_handoff.py`) verified live on CATIA
V5-6R2020 (B30 SP0) against both SolidWorks `handoff/solidworks/` packages.
Public tools: **173** (`core`: **81**, Part Design: **33**). `bare_tools`:
**0**. `scan_bare_raises`: **0**.

### Fixed

* **Canonical `var_fillet` ratio edge direction**
  (`catia_mcp/tools/part_design/dressup.py`): added
  `_canonicalize_edge_endpoints()` sorting non-closed edge endpoints
  lexicographically by `(x, y, z)` ascending (tolerance `1e-6 mm = 1e-9 m`) and
  automatically inverting interior `AddNewPointOnCurveFromPercent` ratios
  (`1 - ratio`) when CATIA's native edge orientation is descending.
* **CI test stability** (`tests/test_reported_issues_2026_10_28_v0334.py`):
  already committed on `main` (`3e95edc`), rounding
  `parts_ms + overhead_ms` to 0.1 ms to prevent `0.1 + 0.2 == 0.3` flakes.
* **`circular_pattern.equal_spacing=false`**
  (`catia_mcp/crosscad/lowering/pattern.py`): already committed on `main`
  (`d2e7b5d`), passing `angle_deg` directly as `angular_spacing` when
  `equal_spacing=false`.

### Added

* **Reusable external hand-off replay script**
  (`scripts/crosscad_replay_handoff.py`): runs `catia_execute_ir` with
  `verify_mode="final_reload"` on `handoff/<source_cad>/<pkg>/` packages,
  compares via `crosscad_ir.baseline.compare()` (auto-handling
  `solidworks_engineering` vs `physics` inertia product signs), records strict
  `fixture_sha256` + `baseline_sha256`, and validates with
  `crosscad_ir.evidence.verify_file()`.

## [1.4.0] — 2026-12-27 · Pure Layer-1 SI Assembly Lowering, PR #16 `region_anchors` Alignment & L0–L3 Conformance Gate

A MINOR release eliminating CATIA Layer-0 leakage from portable assembly IRs
(`mate.sides[]` + SI meter anchors), aligning `lower_extrude` with CrossCAD-IR
PR #16 `region_anchors[]` 2D alias rules (`spec/EXCHANGE_PROFILE.md §5.5`),
and upgrading the CI offline adapter gate to cover both valid and invalid
L1/L2 cases for full official 38/38 L0–L3 conformance certification.
Public tools: **173** (`core`: **81**, Part Design: **33**). `bare_tools`:
**0**. `scan_bare_raises`: **0**.

### Added

* **Pure Layer-1 SI assembly lowering**
  (`catia_mcp/crosscad/lowering/assembly.py`): `lower_mate` now reads the
  official Layer-1 `sides[]` array, resolves bare component node IDs (e.g.
  `"block_inst"` → `"$block_inst_add.data.component"`), converts SI meter
  `anchor.near` / `tol` to mm, maps portable `anchor.kind`
  (`cylinder`/`cone`/`sphere`/`plane`) to CATIA `geometry_name` (`4`/`5`/`6`/`7`),
  infers element `kind` (`component`/`axis`/`face`) when omitted, drops
  `origin_anchor_verified` before COM lookup, and converts SI `value` (meters
  or radians for `angle`). Legacy `element1`/`element2` + `geometry_name` /
  `tol_mm` inputs remain 100% backward compatible.
* **PR #16 `region_anchors[]` 2D alias support**
  (`catia_mcp/crosscad/lowering/extrude.py`): normalizes both equivalent 2D
  alias pairs (`point_2d` ↔ `interior_point`, `excluded_regions` ↔
  `exclude_points`) in meters → mm with 2D sketch-frame priority over 3D
  `center`/`near` fallback (`expect["region_anchors_mm"]` +
  `REGION_ANCHORS_2D_NORMALIZED`).
* **Enhanced CI L1/L2 adapter gate** (`.github/workflows/ci.yml`): verifies
  both valid (`L1 accept, compiled=False`, `L2 accept, compiled=True`) and
  invalid (`FAKE_ZERO_ANCHOR`, `L1/L2 reject`, `native_called=False`) cases via
  `python -m catia_mcp.crosscad.adapter`.
* **Upgraded portable assembly handoff bundle**
  (`scripts/export_catia_assembly_handoff.py`,
  `benchmarks/crosscad_exports/catia_block_pin_assembly/`): emits pure Layer-1
  SI `crosscad-ir/1.2` (`sides[]`, meter anchors, `origin_anchor_verified: true`
  on the pin's bottom face at `[0, 0, 0]`, zero `$..._add` or `geometry_name`
  leakage), verified live on CATIA V5-6R2020 (B30 SP0) via `final_reload`.
* **Regression tests**
  (`tests/test_crosscad_v140_conformance_and_layer1_2026_12_27.py`): covers
  Layer-1 `sides[]`, legacy mate compat, `region_anchors[]` aliases, adapter
  L1/L2 valid/invalid cases, and pure Layer-1 bundle validation/compilation.

## [1.3.0] — 2026-12-27 · One-Shot Pure-IR Assembly Execution & Live Full-Feature Exporter Roundtrip Verification

A MINOR release enabling single-call pure-IR assembly execution with
`final_reload` verification in `catia_execute_ir`, verifying and fixing all 6
newly added `catia_export_ir` feature types live on CATIA V5-6R2020 (B30 SP0),
and archiving a 4th rich part hand-off bundle (`catia_bolt_circle_flange`).
Public tools: **173** (`core`: **81**, Part Design: **33**). `bare_tools`:
**0**. `scan_bare_raises`: **0**.

### Added

* **One-shot pure-IR assembly execution (2A)**
  (`catia_mcp/crosscad/executor.py`): when an assembly IR's
  `component.source.path` points to `.ir.json` child files (relative or
  absolute), `catia_execute_ir` recursively builds and caches each unique child
  `.CATPart` into a temporary directory, solves the 5-stage mate pipeline,
  supports `verify_mode="final_reload"` (save → close `.CATProduct` BEFORE
  child `.CATPart`s → reopen → read back `solved_poses_mm` &
  `constraints_count`), and cleans up temporary files/docs cleanly. Live B30
  SP0 test on `catia_block_pin_assembly/assembly.ir.json`: `ok=True`,
  `built_parts=2`, `saved_file_reloaded_and_verified=True`,
  `BLOCK.1=[0,0,0]`, `PIN.1=[0,0,20.0]`, `constraints_count=3`,
  `DOCS: 0 -> 0`.
* **4th part hand-off bundle (`catia_bolt_circle_flange`)**
  (`scripts/export_catia_handoff_packages.py`, `benchmarks/crosscad_exports/`):
  Ø60×10 mm flange + Ø6 mm through-all hole + 4×90° circular pattern (4 nodes,
  0 gaps), archived alongside `catia_plate_with_hole_fillet`,
  `catia_stepped_flange_block`, and `catia_block_with_var_fillet` — all **4/4
  bit-exact `0.0` across all 6 metrics** (`PASS_CORE_STRICT`).
* **New test suite**
  `tests/test_v130_assembly_ir_and_exporter_roundtrip_2026_12_27.py`.

### Fixed

* **Live B30 SP0 full-feature exporter & lowerer sweep (2B)**
  (`catia_mcp/crosscad/lowering/pattern.py`, `exporter.py`, `executor.py`):
  * `lower_linear_pattern`: fixed tool args (`dir1_count`, `dir1_spacing`,
    `dir1_axis`, optional `reverse_dir1`/`dir2_*`, `$node.<id>` feature refs).
  * `lower_circular_pattern`: fixed tool args (`count`, `angular_spacing`,
    `axis` mapped from `axis.datums`, `reverse=True` for right-hand CCW,
    `$node.<id>` feature refs).
  * `lower_mirror`: maps canonical datum (`front`/`top`/`right` → `xy`/`zx`/
    `yz`) and omits `feature_name` (avoids `MIRROR_SEED_UNSUPPORTED`).
  * `executor.py`: adds `_resolve_node_refs` to resolve `$node.<id>` refs in
    part execution plans.
  * `exporter.py`: updated from live B30 COM probes — `Shaft`/`Groove`
    Chinese/English `RevoluteAxis.DisplayName` detection (`纵向` → `vertical`),
    `Hole` (`GetOrigin` + `GetDirection` + `through`), `RectPattern`
    (`GetFirstDirection`/`GetSecondDirection`), `CircPattern` (reads
    `PatternAxis` hybrid shape direction), and `Mirror` (`GetPlane` normal +
    earlier feature node-ID reference instead of `"MainBody"`).
  * Live B30 SP0 roundtrip results: `hole_rect_pattern` (**6/6 `0.0`**),
    `circ_pattern` (**6/6 `0.0`**), `mirror_yz` (**6/6 `0.0`**),
    `shaft_groove` (**5/5 `0.0`**, `bbox_abs_m: None`).

## [1.2.0] — 2026-12-27 · `document/` Subpackage Split, 15/15 CrossCAD-IR L0 Coverage, Expanded Exporter & First Assembly Hand-Off Bundle

A MINOR release eliminating the last >3,000-line single file (`document.py`),
reaching **15/15 (100%)** offline compilation on CrossCAD-IR's valid L0
conformance suite, expanding `catia_export_ir` to revolve/hole/var_fillet/
pattern/mirror features, and shipping the first cross-CAD **assembly**
`crosscad-package/1` hand-off bundle (`catia_block_pin_assembly`). Public tools:
**173** (`core`: **81**, Part Design: **33**). `bare_tools`: **0**.
`scan_bare_raises`: **0**. Largest file in `catia_mcp/tools/document/`: **994
lines**.

### Added

* **`document/` subpackage split** (`catia_mcp/tools/_schemas/document.py`,
  `catia_mcp/tools/document/{__init__,lifecycle,storage,session}.py`): splits
  the 3,416-line `document.py` monolith into focused modules (517 / 96 / 911 /
  977 / 994 lines) with full backward compatibility and zero tool changes.
* **15/15 (100%) CrossCAD-IR L0 valid fixture coverage**
  (`catia_mcp/crosscad/lowering/surface.py`, `compiler.py`, `profile_gate.py`,
  `executor.py`):
  * Adds `lower_surface_revolve` (`catia_gsd_revolve`) and `lower_sweep`
    (`catia_gsd_sweep` + `catia_gsd_close_surface`, `catia_solid_tube` for
    `circular_diameter`, `catia_sweep_cut` for `operation="cut"`).
  * Updates `lower_box` to honor explicit `ref: {datum: front|top|right, offset}`
    per `CrossCAD-IR` PR #15 (`spec/UNITS_AND_FRAMES.md` §2.1).
  * Supports surface-only `final_reload` verification in `executor.py`
    (`surface_only=True` when `baseline is None` and `catia_get_inertia` reports
    no solid mass).
  * Offline sweep: **15/15** valid compile, **23/23** invalid rejected. Live
    B30 SP0: `sweep_non_adjacent_sketch.json` (`V = 3,926.9908 mm³`,
    `A = 1,727.8760 mm²`, `COG = [0, 0, 25] mm`) and
    `surface_1_1_revolve.json` (`surface_only=True`, `reloaded=True`) both pass
    `final_reload` (`DOCS: 0 -> 0`).
* **Expanded `catia_export_ir`** (`catia_mcp/crosscad/exporter.py`): adds
  `Shaft`/`Groove` (`revolve`), `Hole` (`hole`), `VarRadEdgeFillet`
  (`var_fillet` using B30-verified `EdgesToFillet` + `ImposedVertices` +
  `GetPoint`), `RectPattern` (`linear_pattern`), `CircPattern`
  (`circular_pattern`), and `Mirror` (`mirror`).
* **3rd part hand-off bundle** (`scripts/export_catia_handoff_packages.py`):
  adds `catia_block_with_var_fillet` (3 nodes, 0 gaps) alongside
  `catia_plate_with_hole_fillet` (5 nodes) and `catia_stepped_flange_block`
  (7 nodes) — all **3/3 bit-exact `0.0` across all 6 metrics**
  (`PASS_CORE_STRICT`).
* **First cross-CAD assembly hand-off bundle**
  (`scripts/export_catia_assembly_handoff.py`,
  `benchmarks/crosscad_exports/catia_block_pin_assembly/`): exports `BLOCK` +
  `PIN` parts and validated `crosscad-ir/1.2` `assembly.ir.json` (5-stage
  mates: `lock` + `concentric` + `coincident`), live-verified on B30 SP0 with
  `PIN` solved to `[0, 0, 20.0] mm`.
* **New test suite**
  `tests/test_v120_l0_complete_exporter_and_document_pkg_2026_12_27.py`.

## [1.1.1] — 2026-12-27 · Fix Stale Assembly Constraint Capability Contract, Chinese README Version Guard & Legacy Launcher Compat

A PATCH release closing all findings from the two v1.1.0 external acceptance
reviews (P0/P1 capability contract consistency, P2-1 Chinese README version &
tool-count guard, P2-2 legacy `catia-mcp.exe` launcher delegation, P3-1/P3-2
documentation & skip clarity), plus the 12th CrossCAD-IR L3 fixture
(`surface_cut_var_fillet`). Public tools: **173** (`core`: **81**, Part Design:
**33**). `bare_tools`: **0**. `scan_bare_raises`: **0**.

### Fixed

* **P0/P1 — Single source of truth for assembly constraint availability**
  (`catia_mcp/assembly_refs.py`, `tools/assembly/constraints.py`,
  `tools/diagnostics.py`, `tools/assembly/placement.py`,
  `tools/assembly/__init__.py`, `tools/assembly/components.py`,
  `tools/document.py`): adds `assembly_constraints_enabled()` (True unless
  `CATIA_MCP_ASSEMBLY_CONSTRAINTS=off`) and rewrites all stale pre-v0.11.0
  "assembly constraints UNAVAILABLE" ceilings/descriptions/receipts so
  `catia_diagnose.capabilities`, `catia_probe_assembly_constraints`
  (`what_to_do_next` on `AVAILABLE`), `catia_new_product`,
  `catia_set_component_transform` (`constraints_available`),
  `catia_freeze_assembly`, `catia_solve_alignment`, and `FIXED_STATE_NOTE` all
  agree with the live B30 SP0 & B32 SP6 reality (9 constraint types + nested
  sub-assemblies via `Product.CreateReferenceFromName`).
* **P2-1 — Chinese `README.md` version/tool-count drift & CI guard**
  (`README.md`, `tests/test_readme_tool_counts.py`): updates title, badge,
  intro version (`1.1.1`), tool count (`173`), Release link, and contradictory
  assembly constraint sections; adds
  `test_the_chinese_readme_states_the_package_version()` so CI prevents drift.
* **P2-2 — Legacy `catia-mcp.exe` launcher delegation** (`catia_mcp/server.py`):
  `catia_mcp.server.main()` now delegates `doctor`, `init`, `--doctor`, and
  `--version` to `catia_mcp.cli.main()`, preventing `unrecognized arguments`
  when an older locked `Scripts\catia-mcp.exe` still points to the legacy entry
  point after an in-place `git pull` upgrade; documents upgrade steps in
  `README.md`.
* **P3-1 / P3-2 — Test count & skip clarity** (`README.md`,
  `tests/test_mechdog_example_2026_12_27.py`): updates stale `3100`/`3106`
  test counts to `3,200+` and clarifies the optional external MechDog spec skip
  message.
* **CrossCAD-IR 12th L3 evidence** (`scripts/crosscad_evidence.py`,
  `benchmarks/crosscad_evidence/evidence/20261227-surface_cut_var_fillet-hand_authored-catia.json`):
  adds `surface_cut_var_fillet` under Issue #11 Option A (`PASS_CORE_STRICT`,
  6/6 metrics non-null; submitted in `CrossCAD-IR` PR #13).

## [1.1.0] — 2026-12-27 · Profile 1.2 (`catia_var_fillet` + Surface Cut), 6-Metric Inertia Tensor & CATIA Hand-Off Packages

A MINOR release completing CrossCAD-IR Profile 1.2 lowering on live CATIA
V5-6R2020 (B30 SP0), closing the last two `null` L3 evidence metrics
(`principal_inertia_rel`, `principal_axis_deg`), and archiving two verified
CATIA-native `crosscad-package/1` hand-off bundles for `catia -> creo` and
`catia -> solidworks` testing. Public tools: **173** (`core`: **81**,
Part Design: **33**). `bare_tools`: **0**. `scan_bare_raises`: **0**.

### Added

* **Tool #173 `catia_var_fillet`** (`_schemas/part_design.py`, `part_design/dressup.py`,
  `part_design/__init__.py`): wraps `ShapeFactory.AddNewEdgeFilletWithVaryingRadius`
  with geometric `edge_anchors` (mm) and Option A radius spec (`start_radius`+`end_radius`
  OR `control_points` with `ratio`/`point`), reading `GetPointsOnCurve` and `GetPoint`
  so `ratio=0` always maps to the curve start and `ratio=1` to the curve end.
  Supports interior control points via `AddNewPointOnCurveFromPercent` + `AddImposedVertex`.
* **CrossCAD-IR Profile 1.2 lowering** (`catia_mcp/crosscad/lowering/surface.py`,
  `lowering/dressup.py`, `compiler.py`, `profile_gate.py`): lowers `box`,
  `surface_planar` (datum planes via `catia_gsd_plane_offset` / `catia_gsd_plane_3points`),
  `surface_cut` (`catia_split_solid` with B30-calibrated `side="positive" -> keep="back"`,
  `side="negative" -> keep="front"`, flipped when sketch normal opposes canonical plane),
  and `var_fillet`. Offline sweep: **13/15** valid fixtures compile (`surface_revolve`
  and `sweep` remain out of scope), **23/23** invalid rejected. Live B30 SP0
  `conformance/valid/core/surface_cut_var_fillet.json` passed `final_reload`
  (`V = 7.19923008e-05 m³`, `COG_z = 0.0074998 m`, exact `tight_bbox_m`, full
  `inertia_com_kg_m2`, saved to `benchmarks/crosscad_evidence/catia_b30_surface_cut_var_fillet_probe.json`).
* **6-metric principal inertia tensor baselines & L3 evidence refresh**
  (`catia_mcp/crosscad/baseline.py`, `scripts/crosscad_evidence.py`): wires
  `catia_get_inertia`'s `inertia_matrix_kg_m2` (`"inertia_product_sign": "physics"`,
  uniform `1000 kg/m³`) into `inertia_com_kg_m2` and adds exact closed-form analytic
  physics inertia tensors (including 2D corner spandrel subtraction on
  `dual_verified_plate`). Refreshed all **11/11** L3 evidence JSONs to
  `PASS_CORE_STRICT` with **all 6 metrics non-null** (`verify_dir count=11 errors=0`,
  `principal_inertia_rel <= 4.98e-7`, `principal_axis_deg <= 1.60e-7°`).
* **CATIA-native `crosscad-package/1` hand-off bundles**
  (`scripts/export_catia_handoff_packages.py`, `benchmarks/crosscad_exports/`):
  exports and independently `final_reload`-roundtrips `catia_plate_with_hole_fillet`
  (5 nodes, 0 gaps) and `catia_stepped_flange_block` (7 nodes, 0 gaps) — both
  **bit-exact `0.0` across all 6 metrics** (`PASS_CORE_STRICT`).
* **New test suite** `tests/test_crosscad_v110_profile12_and_inertia_2026_12_27.py`.

### Fixed

* **`catia_mcp/tools/part_design/bodies_and_booleans.py`** (`_set_active_body`):
  locale-independent fallback to `part.MainBody` when `"PartBody"` is requested on
  non-English CATIA installs (e.g. `'零件几何体'` on Chinese V5-6R2020).
* **`catia_mcp/crosscad/compiler.py`**: passes `{"name": "PartBody"}` on the
  GSD -> Part Design `catia_set_active_body` reactivation guard (previously `{}`).
* **`catia_mcp/crosscad/lowering/dressup.py`** (`lower_chamfer`): passes `"length"`
  instead of `"length1"` to match `catia_chamfer`'s schema (caught live while
  exporting `catia_stepped_flange_block`).

## [1.0.1] — 2026-12-27 · Fix `canonical_datum` outward-offset backface rule (SW-08 `F6`)

A PATCH release fixing the genuine cross-CAD direction divergence caught
during `CrossCAD-IR` PR #9 review: implements the outward-offset backface
bifurcation rule from `spec/UNITS_AND_FRAMES.md` §3 (`offset * (n_f · n_d) > 0`),
adds `allow_zero_delta` to `catia_pad` for valid buried bosses, and refreshes
all **11/11** B30 SP0 L3 evidence records plus raw BR-03 measurements. Public
tools: **172** (14 modules). `bare_tools`: **0**. `scan_bare_raises`: **0**.

### Fixed

* **`catia_mcp/crosscad/units.py`**: Adds `resolve_extrude_direction(...)`
  handling `canonical_datum` outward-offset backface (`offset_m * (n_f · n_d) > 0`)
  by keeping `n_f` and emitting `"CROSSCAD_OFFSET_FACE_FLIPPED_FRAME_KEPT"`
  (keeps `effective_extrude_direction` backward-compatible).
* **`catia_mcp/crosscad/compiler.py`, `lowering/sketch.py`, `lowering/extrude.py`**:
  Propagates `ref.offset` through `ctx["sketch_offsets"]`, emits
  `CROSSCAD_OFFSET_FACE_FLIPPED_FRAME_KEPT`, and passes `allow_zero_delta=True`
  on `catia_pad` when the rule triggers.
* **`catia_mcp/tools/_schemas/part_design.py`, `part_design/sketch_features.py` & `crosscad/executor.py`**:
  Adds optional `allow_zero_delta` (default `False`) on `catia_pad` so a cleanly
  updated buried boss keeps its feature and emits `"zero_material_delta"`
  instead of rolling back with `ZERO_MATERIAL` (update errors still roll back).
* **`scripts/crosscad_evidence.py`**: Fixes `F6` analytic baseline to the
  canonical buried solid (`V=9.6e-5 m³`, `A=0.0152 m²`, `COG=[0, 0, 0]`,
  `bbox_z=[-0.010, +0.010]`), records runtime warning codes in evidence JSONs,
  and writes `benchmarks/crosscad_evidence/catia_b30_br03_raw_measurements.json`.

### Tests

* Added BR-03 unit coverage (`F3`, `F5`, `F6`, `N1`, `N4`) and `F6` warning
  assertions in `tests/test_crosscad_phase4_assembly_and_evidence_2026_12_27.py`.

## [1.0.0] — 2026-12-27 · CrossCAD-IR `v1.2.0` Phase 4 GA (5-stage mates, 11/11 L3 evidence & B30 `3σ` calibration)

A MAJOR GA release completing the entire **CrossCAD-IR Phase 0–4** integration
roadmap (`CA-01` through `CA-10`) and syncing to frozen **`crosscad-ir@v1.2.0`**
(PR #8, commit `8ed7937`, Profile 1.2.0 / 38 nodes).
**`catia_server_info.crosscad.conformance_level`** is now **`L3`**, backed by
**11** `crosscad-evidence/1` real-machine records (`dual_verified_plate` + all
10 BR-03 `F1`–`F6` & `N1`–`N4`) all achieving **`PASS_CORE_STRICT`**
(`verify_dir` `11/11, 0 errors`). Public tools: **172** (14 modules).
`bare_tools`: **0**. `scan_bare_raises`: **0**. All files `< 3,500` lines
(`document.py`: 3,432).

### CrossCAD-IR `v1.2.0` Sync

* **`pyproject.toml`**: Bumps dependency pin from `@v1.1.2` to
  `crosscad-ir @ git+https://github.com/wudahua/CrossCAD-IR@v1.2.0`.
* **`catia_mcp/crosscad/profile_gate.py`**: Removes redundant temporary
  `_scan_edge_index` loop (now built into `crosscad_ir.validate()`), aligns
  deferred/unsupported node GAP codes to `codes/codes.json`
  **`GAP_UNSUPPORTED_NODE_V1`**, and notes frozen `v1.2.0` `surface_cut.side` /
  `var_fillet` Option A semantics.
* **Offline 38-fixture sweep**: `12/12` core/assembly/BR-03 frame fixtures pass
  L1 & L2 (`gaps=[]`), `surface_cut_var_fillet.json` passes L1 and reports
  `GAP_UNSUPPORTED_NODE_V1` at L2, and `23/23` invalid fixtures rejected at L1.

### Deterministic Assembly Mate Pipeline (`CA-06`)

* **`catia_mcp/crosscad/lowering/assembly.py` & `compiler.py`**:
  - Aligns with CrossCAD-IR schema `mate_type` enums (`coincident → coincidence`,
    `distance → offset`, `lock → fix`, `coaxial → concentric`).
  - Orders mates deterministically across stages: `0 = fix/lock`,
    `1 = concentric/coaxial`, `2 = coincident/contact`,
    `3 = distance/offset/parallel/perpendicular`, `4 = angle/tangent/other`.
  - Normalizes `concentric` cylindrical face elements (`kind="face" → "axis"`).
* **`catia_mcp/crosscad/executor.py`**:
  - Executes assembly IR graphs (`catia_new_product`, component placement with
    `$step_id.data.component` resolution, staged mate solving with `Status==0`
    checks, and per-stage constraint rollback on failure).
  - Fixes `save_path` persistence when `verify_mode="memory"`.
  - **Live B30 SP0 verification (`docs: 0 -> 0`)**: `BLOCK + misplaced PIN`
    (`50, 40, 60` mm) solved via stages `0 (m_fix) → 1 (m_coax) → 2 (m_contact)`
    to exact **`[0.0, 0.0, 20.0]` mm** (`det=1.0`, `orthogonality_error=0.0`).

### Multi-Feature Tight Bounding Box Fix

* **`catia_mcp/crosscad/{executor,exporter}.py`**: On multi-feature solids
  (SW-08 `F5`/`F6`), `catia_get_extreme_point` cites `tip_feature` (only the last
  boss `[-10,-10,-25]..[10,10,-10]`) while `cross_checked_against_mesh` carries
  the full solid STL bounds (`[-40,-30,-25]..[40,30,10]`). Takes the component-wise
  outer hull so both curved single-feature extremes and planar multi-feature
  solids report the exact bounding box.

### L3 Conformance Evidence & B30 `3σ` Noise Calibration (`CA-10`)

* **`scripts/crosscad_evidence.py`**: Live B30 SP0 runner comparing
  `final_reload` measurements against exact closed-form SI analytic baselines.
* **`benchmarks/crosscad_evidence/evidence/`**: **11** verified
  `crosscad-evidence/1` records (`dual_verified_plate` + all 10 BR-03
  `F1`–`F6` & `N1`–`N4`; `hand_authored` vs `solidworks` `source_cad` matching
  CrossCAD-IR PR #7/#8; `crosscad_ir_package: "1.2.0"`),
  **`11/11 PASS_CORE_STRICT`**, `crosscad_ir.evidence.verify_dir()`
  **`count=11, errors=0`**.
* **`benchmarks/crosscad_evidence/catia_b30_noise_calibration.json`**: 3 fixtures
  × 3 `final_reload` runs (`9/9 PASS_CORE_STRICT`), empirical `3σ` noise floors:
  - `volume_rel`: `8.28e-10` (limit `1e-4`)
  - `surface_area_rel`: `5.23e-09` (limit `1e-4`)
  - `bbox_abs_m`: `6.36e-18` m (limit `1e-5` m)
  - `cg_dist_m`: `4.40e-08` m (limit `1e-5` m)
* **`catia_mcp/tools/diagnostics.py`**: Bumps
  `catia_server_info.crosscad.conformance_level` from `"L2"` to `"L3"`.

### Tests

* Added `tests/test_crosscad_phase4_assembly_and_evidence_2026_12_27.py` and
  updated `tests/test_crosscad_phase1_and_constraints_2026_12_27.py` (`L2 -> L3`).

## [0.13.0] — 2026-12-27 · CrossCAD-IR Phase 3 (`CA-07`, `catia_export_ir` #172 & bit-exact B30 roundtrip)

A MINOR release completing **CrossCAD-IR Phase 3**: adds the deterministic
Layer 1 exporter **`catia_export_ir`** (tool #172, Planner `3 -> 4`,
`core` `79 -> 80`), fixes `lower_extrude` for `end="through_all"`, and achieves
bit-exact (`0.0` delta) roundtrip verification on B30 SP0 for both
`dual_verified_plate` and SW-08 `F1`. Public tools: **172** (14 modules).
`bare_tools`: **0**. `scan_bare_raises`: **0**. All files `< 3,500` lines.

### CrossCAD-IR Exporter (`CA-07`, tool #172)

* **`catia_mcp/crosscad/exporter.py`**: Implements `export_part_to_ir(...)`:
  - Walks `part.MainBody.Shapes` using locale-independent VB `TypeName` via
    CATScript (`Pad`, `Pocket`, `ConstRadEdgeFillet`, `Chamfer`, `Shell`),
    reporting unsupported features explicitly in `gaps` (never silently dropped).
  - Reads exact sketch frames via `sketch_frames.read_absolute_axes`
    (`GetAbsoluteAxisData`), extracts `Line2D` / `Circle2D` directly from COM
    without relying on session memory, and detects axis-aligned closed
    rectangles cleanly.
  - Extracts geometric edge midpoint anchors via `SPAWorkbench.GetMeasurable`
    + `GetPointsOnCurve` (never emits topology indices or zero anchors).
  - Emits `units="meters"`, `source_cad="catia"`,
    `extrude_direction_basis="sketch_frame"`, optional SI baseline
    (`catia_get_inertia` + `catia_get_extreme_point`), bare `.ir.json` or
    `crosscad-package/1` output, and mandatory `crosscad_ir.validate()` before
    writing.
* **`catia_mcp/tools/planner.py`**: Registers **`catia_export_ir`** in
  `NO_SESSION` and marks it non-nestable inside `catia_run_plan`.

### Bug Fix

* **`catia_mcp/crosscad/lowering/extrude.py`**: Omits `height`/`depth` when
  `end == "through_all"` so `catia_pocket` keeps `through_all=True` instead of
  falling back to a zero-depth cut.

### Live B30 SP0 Roundtrip Verification (`docs: 0 -> 0`)

* `dual_verified_plate` (`sketch → extrude → sketch → extrude(through_all) → fillet`):
  `export_val_ok=True`, `gaps=[]`, L1/L2 pass, re-execute `final_reload`
  **`PASS_CORE_STRICT`** (`volume_rel=0.0`, `surface_area_rel=0.0`,
  `bbox_abs_m=0.0`, `cg_dist_m=0.0`).
* `sw08_f1`: `export_val_ok=True`, `gaps=[]`, L1/L2 pass, re-execute
  `final_reload` **`PASS_CORE_STRICT`** (`0.0` across all 4 metrics).

### Tests

* Added `tests/test_crosscad_phase3_export_ir_2026_12_27.py` and updated tool
  count assertions (`171 -> 172`, `core` `79 -> 80`).

## [0.12.0] — 2026-12-27 · CrossCAD-IR Phase 2 (`CA-04`, `CA-05`, `catia_execute_ir` & SW-08 F1–F6 live B30)

A MINOR release completing **CrossCAD-IR Phase 2**: adds the deterministic
Layer 1 executor **`catia_execute_ir`** (tool #171, Planner `2 -> 3`,
`core` `78 -> 79`), exposes `auto_flip` and `axis_ref` on Part Design sketch
features, and passes all 7 live B30 SP0 `final_reload` runs (`dual_verified_plate`
and SW-08 `F1`–`F6`) with exact volume, center of gravity, and tight bbox.
Public tools: **171** (14 modules). `bare_tools`: **0**.
`scan_bare_raises`: **0**. All files `< 3,500` lines (`document.py`: 3,432).

### CrossCAD-IR Executor (`CA-04`, tool #171)

* **`catia_mcp/crosscad/executor.py`**: Implements `execute_ir(...)` with:
  - Strict `ir` / `ir_file` mutual exclusion (`IR_INVALID_INPUT`), 16 MiB file
    limit, `.analysis.json` wrapper support, and sibling `.baseline.json`
    auto-discovery.
  - Offline compile gate returning `CROSSCAD_REJECTED` with
    `native_called: false` before contacting CATIA.
  - Pre-/post-execution `S0`/`S1` structural snapshot diffing (Appendix L P1-4),
    reporting `rollback_incomplete` and `document_discarded` while preserving
    the original error code.
  - `verify_mode="final_reload"` (save → close → reopen → `catia_get_inertia` +
    exact `catia_get_extreme_point(axis="all")` `tight_bbox_mm` →
    `catia_inertia_to_baseline` → `crosscad_ir.baseline.compare()`).
* **`catia_mcp/tools/planner.py`**: Registers **`catia_execute_ir`** in
  `NO_SESSION` and marks it non-nestable inside `catia_run_plan`.

### Deterministic Direction & Lowering (`CA-05`)

* **`catia_mcp/tools/_schemas/part_design.py` & `sketch_features.py`**: Adds
  `auto_flip` (default `True` for backward compat) to `catia_pad` /
  `catia_pocket` and `axis_ref` to `catia_shaft` / `catia_groove`.
* **`catia_mcp/crosscad/lowering/{sketch,extrude,hole,dressup}.py`**: Aligns
  with CrossCAD-IR wire schema (`kind`, `cx`/`cy`/`width`/`height`, `end`),
  lowers self-contained 3D `hole` nodes with `auto_flip=False`, and emits
  mm edge anchors (`[[x, y, z], ...]`).

### Live B30 SP0 Verification (`docs: 0 -> 0`)

* `dual_verified_plate`: `ok=True`, `reloaded=True`,
  `V=9.439058e-5 m³`, `COG_z=+0.010000 m`.
* SW-08 `F1`–`F6` (`sketch_frame` & `canonical_datum`, normal & flipped,
  backface offset `-0.01 m`): **6/6** exact volume and Z-axis sign match;
  re-verified `F1` tight bbox `min=[-0.02, -0.02, -0.02] m`,
  `max=[0.04, 0.02, 0.0] m` (`docs: 0 -> 0`).

### Tests

* Added `tests/test_crosscad_phase2_execute_ir_2026_12_27.py` and updated tool
  count assertions (`170 -> 171`, `core` `78 -> 79`).

## [0.11.0] — 2026-12-27 · CrossCAD-IR Phase 1 (`CA-01`, `CA-03`, `CA-08`, `CA-09`) & verified B30/B32 assembly constraints

A MINOR release launching **CrossCAD-IR** integration (pinned to
`crosscad-ir @ git+https://github.com/wudahua/CrossCAD-IR@v1.1.2` per ADR-008)
and unlocking native **CATIA V5 assembly constraints** on both R2020 (B30 SP0)
and R2022 (B32 SP6). Public tools: **170** (14 modules, Assembly `18 -> 19`).
`bare_tools`: **0**. `scan_bare_raises`: **0**. All files `< 3,500` lines
(`document.py`: 3,432 lines).

### Verified CATIA V5 Assembly Constraints (`CA-01`, tool #170)

* **`catia_mcp/assembly_refs.py`**: Translates logical element descriptors
  (`component`, `datum`, `face`, `axis`) into
  `Product.CreateReferenceFromName(...)` references using B30/B32-verified
  `CatConstraintType` codes (`fix=0`, `offset=1`, `coincidence=2`,
  `concentric=2 + Axis:(<cyl_face_nls>)`, `tangent=4`, `angle=6`, `parallel=8`,
  `perpendicular=11`, `contact=20`; never `code 3`) and `Orientation` codes
  (`aligned=0`, `anti_aligned=1`, `undefined=2`).
  - Supports nested sub-assembly siblings via
    `owner_product.ReferenceProduct.Connections("CATIAConstraints")`.
  - Enumerates solid faces inside the owning Part document (EN/ZH
    `topo_search`), normalizes `Measurable.Area` (`m² -> mm²`), reads `GetCOG`
    (`mm`) and `GeometryName`, and raises `ANCHOR_UNRESOLVED` on zero hits or
    ambiguous ties.
* **`catia_mcp/tools/assembly/constraints.py` & `__init__.py`**:
  - Adds **`catia_add_assembly_constraint`** (tool #170) with `Status`,
    `Orientation`, `Dimension.Value`, and solved-pose readback (warns on
    B30/B32 opposite-sign angle convention).
  - Fixes legacy `catia_fix_constraint`, `catia_coincidence_constraint`,
    `catia_offset_constraint`, and `catia_angle_constraint` to delegate via
    `CreateReferenceFromName` + corrected codes (`CATIA_MCP_ASSEMBLY_CONSTRAINTS=off`
    provides explicit opt-out).
* **`catia_mcp/tools/diagnostics.py`**:
  - Updates `catia_probe_assembly_constraints` to test the working
    `CreateReferenceFromName` route (reports **`AVAILABLE`** on B30 SP0).
  - Adds `crosscad` capability block to `catia_server_info`
    (`package_version: "1.1.2"`, `profiles_supported: ["1.2", "1.1", "1.0"]`,
    `export_default: "1.1"`, `extensions_namespace: "catia"`,
    `conformance_level: "L2"`).
* **Live B30 SP0 verification (`docs: 0 -> 0`)**:
  - `catia_probe_assembly_constraints`: **`AVAILABLE`**, `documents_left_open: 0`.
  - `BLOCK` + misplaced `PIN` (`fix` + `concentric Axis:()` + `contact code 20`):
    all 3 **`resolved`**, solved precisely to **`(0.0, 0.0, 20.0)`** with
    `z_axis = [0.0, 0.0, 1.0]`.

### Clean-Room `catia_mcp/crosscad/` Subpackage & L1/L2 Adapter (`CA-03`, `CA-08`)

* Zero-COM pure-Python modules: `units.py` (exact ADR-003/SW-08
  `sketch_frame` vs `canonical_datum` direction math), `guards.py` (`S0/S1`
  rollback snapshot diff & `InWorkObject` guard), `profile_gate.py` (wraps
  `crosscad_ir.validate`, forward-compatible with CrossCAD-IR PR #7 banning
  singular `edge_index` and reporting `surface_cut`/`var_fillet` as Batch-1
  GAPs, enforces `EXTENSION_REQUIRED_UNSUPPORTED` / `EXTENSION_IGNORED:<ns>` /
  `GAP_NO_SHEET_METAL_GEOMETRY`), `lowering/` (13 Batch-1 solid & assembly
  node lowerers emitting `auto_flip=False` and `$<id>.data.*` refs),
  `compiler.py`, `baseline.py`, `exporter.py` (Phase 3 stub), and black-box
  `adapter.py` CLI (`python -m catia_mcp.crosscad.adapter --level L1|L2`,
  `native_called: false`).
* Evaluated against all 30 fixtures in `CrossCAD-IR`: all **8/8** core,
  assembly, and SW-08 `F1`–`F6` fixtures pass L1 & L2 (`gaps=[]`); **19/19**
  invalid fixtures rejected.

### Tests, Docs & CI

* Added `tests/test_crosscad_phase1_and_constraints_2026_12_27.py` (7 tests)
  and updated `tests/test_reported_issues_*` and tool-count assertions
  (`169 -> 170`, Assembly `18 -> 19`, Added `71 -> 72`).
* Added mandatory AG-01 CrossCAD-IR rules to both `.claude/skills/*/SKILL.md`.
* Updated `.github/workflows/ci.yml` ruff lint targets and added an offline
  `CrossCAD-IR` L2 adapter smoke test.

## [0.10.0] — 2026-12-27 · Involute spur gear generator (`catia_sketch_gear` #169) & interference visual diagnosis

A MINOR release adding pure-math involute spur gear generation (**tool #169**,
Sketcher `19 -> 20`) and automatic Top-K red/blue interference visual diagnosis
for `catia_assembly_audit` (100% read-only when omitted). Public tools: **169**
(14 modules). `bare_tools`: **0**. `scan_bare_raises`: **0**. All files
`< 3,500` lines (`document.py`: 3,432 lines).

### New Pure-Math Involute Spur Gear Generator (`catia_sketch_gear`, tool #169)

* **`catia_mcp/gear_math.py`**: Zero-COM pure-math module providing
  `spur_gear_geometry(...)`, `center_distance_mm(...)`, `polygon_area_mm2(...)`,
  and `involute_spur_gear_points(...)` generating strictly CCW,
  non-self-intersecting closed involute spur gear contours with support for
  `module_mm`, `teeth`, `pressure_angle_deg`, `profile_shift`, `backlash_mm`,
  `rotation_deg`, `flank_samples`, `addendum_factor`, and `dedendum_factor`.
* **`catia_mcp/tools/sketcher/` (`schemas.py`, `profiles.py`, `__init__.py`)**:
  - Registers **`catia_sketch_gear`** (Sketcher `19 -> 20`) drawing the closed
    gear loop plus optional concentric `bore_diameter_mm` (recording
    `sweep_rad=2*pi` so `catia_close_sketch` computes exact perimeter cleanly)
    and returning structured `success_result` geometry (`pitch_diameter_mm`,
    `base_diameter_mm`, `tip_diameter_mm`, `root_diameter_mm`, `net_area_mm2`).
  - Wraps invalid geometry exceptions cleanly as `ArgumentRejected`.
* **`examples/09_involute_gear_pair_and_pump.py`**:
  - Builds a Gear-Pump P07-spec meshing pair (`m=2.5, z=14, α=20°,
    backlash=0.08 mm, Ø12 mm bore + 4×1.8 mm keyway, width=18 mm`), two
    `Ø12×44 mm` shafts, and an `88×50×8 mm` baseplate at exact center distance
    `a = 35.000 mm` with `180/14°` phasing rotation.
  - Live CATIA V5-6R2020 (B30) verification (`docs: 0 -> 0`):
    - Gear solid: `V = 14,390.15 mm³`, `D_p = 35.000`, `D_a = 40.000`,
      `D_f = 28.750 mm`.
    - 5-instance assembly: `V = 72,123.3042 mm³`, audit **`1.16s`**
      (`cache={'hits': 3, 'misses': 0, 'cached_parts': 3}`).
    - **`GP_Gear.1 vs GP_Gear.2`**: **zero interference** (`near`, measured
      clearance **`0.0819 mm`** vs designed backlash `0.08 mm`!).
    - Hero render captured & visually inspected:
      `docs/images/involute_gear_pair_iso.jpg`.

### Interference Visual Diagnosis (`interference_closeup_dir`)

* **`catia_mcp/tools/assembly/` (`__init__.py`, `audit.py`) &
  `catia_mcp/assembly_audit.py`**:
  - Adds optional `interference_closeup_dir` and `interference_closeup_top_k`
    (default `3`, range `1..10`) to `catia_assembly_audit`; omitting
    `interference_closeup_dir` keeps `catia_assembly_audit` **100% read-only**.
  - Recursively walks leaf components (supports both flat and nested
    sub-assemblies), snapshots original `Show`/`NoShow` and RGB colors via
    `catia_mcp.colours.read_rgb` (4-tuple safe on B30), isolates each Top-K
    `true_interference` pair in red (`#E53935`) vs blue (`#1E88E5`), reframes
    and captures a tree-free `1400×900` JPEG, and **always restores visibility
    and RGB colors in `finally`**.
  - `render_assembly_audit_markdown` emits `## Interference Visual Diagnosis`
    with embedded Markdown images.
  - Live B30 verification on the 6-part, 19-instance Cross Joint
    (`docs: 0 -> 0`): isolated `UJ_P03_Shaft.2` (red) vs `UJ_P03_Shaft.4`
    (blue) at **`4.5764 mm`** penetration, **`SHOW_MISMATCHES: []`**,
    **`RGB_MISMATCHES: []`**, captured & visually inspected
    `docs/images/interference_closeup_crossjoint.jpg`.

### Tests, Docs & CI

* Added `tests/test_gear_math_and_interference_vis_2026_12_27.py` (7 tests).
* Updated tool counts (`168 -> 169`, Sketcher `19 -> 20`, Added `70 -> 71`,
  outer Added table `44 -> 45`, spec subsection `30 -> 31`) across `README.md`,
  `README.en.md`, `examples/README.md`, `.claude/skills/`, and existing
  tool-count/profile tests (including `core` `77 -> 78` in
  `tests/test_eval_agent_2026_12_27.py`).
* Added `catia_mcp/gear_math.py` and `examples/09_involute_gear_pair_and_pump.py`
  to `.github/workflows/ci.yml` ruff lint targets.
* Offline verification: `compileall` OK, `tests/test_server.py`
  **169/169 tools ready**, `pytest tests -q` **`3,187 passed`** (0 failures,
  both zero-baseline AST gates green).

## [0.9.0] — 2026-12-27 · Namesake 21-part, 77-instance MechDog flagship & Feature Graph IR replayer

A MINOR release delivering the repository's namesake flagship assembly —
**`小小机器狗` (MechDog)**: **21 unique parts (`P01`–`P21`), 77 leaf instances**
(flattening nested `A01` `HC-SR04` ultrasonic sensor 14 inst + `A02` `AssemX`
63 inst) compiled live from Appendix R Feature Graph IR
(`mechdog-txt-exact-ir/1.0`) onto **CATIA V5-6R2020 (B30)** with a cohesive
robot-dog color palette and tree-free hero render. Public tools: **168** (14
modules). `bare_tools`: **0**. `scan_bare_raises`: **0**. All files `< 3,500`
lines.

### New Feature Graph IR Replayer & Flagship Assembly

* **`examples/mechdog_ir_replayer.py`**:
  - Parses `<<<APPENDIX_R_JSON_BEGIN>>> ... <<<APPENDIX_R_JSON_END>>>` and
    embeds authoritative D001–D021 + assembly ground truth.
  - Orthonormal 3D-to-CATIA sketch frame projection (`front -> xy`,
    `right -> yz`, `top -> zx`) with automatic handedness tracking, arc split
    for sweeps `>= 175°`, `mid_plane` full-width `symmetric=True`, `blind`
    opposite-direction retry on `NO_MATERIAL`, `up_to_surface` signed projection,
    `linear_pattern`, `mirror` (preserving reflected handedness without double
    arc flips), off-origin `revolve` via `catia_gsd_line`, `move_copy_body`
    pre-rotation, and fingerprint-matched fillets/chamfers.
  - Composes nested `A02 * A01` transforms in **row-major** order
    (`P_root = A @ P_local + T`) into all 77 leaf placements (`det = +1`).
* **`examples/08_mechdog_assembly.py`**:
  - Rebuilds all 21 `.CATPart` files (supporting `--save-dir` +
    `--reuse-parts`), places all 77 leaves, runs BVH `catia_assembly_audit`
    across all **`2,926`** pairs before colorizing, exports Markdown / BOM CSV
    / JSON, colorizes by mechanical role (MechDog orange legs, titanium slate
    chassis, pearl-white cover, cobalt-blue SG90 servos, emerald green HC-SR04
    PCB + brushed silver transducers), and captures tree-free hero render
    `docs/images/mechdog_77inst_iso.jpg` (`hide_tree=True, clean="solid_only"`).

### Live CATIA V5 B30 Verification (`docs: 0 -> 0`)

* **18 / 21 unique parts within `< 1%`** (**13 parts at `0.000%`** with `0`
  warnings: `P01`, `P02`, `P06`, `P08`, `P10`, `P11`, `P12`, `P13`, `P14`,
  `P15`, `P16`, `P17`, `P18`, `P20`).
* **77-instance total assembly**:
  - Volume: **`593,060.353 mm³`** (`+0.5805%` vs OutSolid `589,637.217 mm³`).
  - Surface area: **`395,221.604 mm²`** (`+0.0849%` vs OutSolid `394,886.432 mm²`).
  - COG: **`(-8.7320, -27.5973, 43.9866) mm`** vs `(-8.3702, -27.8193, 43.9873)`
    -> **Euclidean error `0.4245 mm`** (`Z` error `0.0007 mm`!).
  - Audit (`2,926` pairs, `634` candidates): **`136`** AABB false positives
    eliminated, **`23`** nominal fits, **`17`** true interferences (4-fold leg
    symmetry preserved), `46` contacts, `43` near, `2,797` clear;
    pre-warmed full-session run **`17.93s` total** (`bp=5.91s, bvh=7.78s,
    cache={'hits': 21, 'misses': 0}`).
* Promoted `docs/images/mechdog_77inst_iso.jpg` to the #1 hero showcase slot in
  `README.md` and `README.en.md`.

### Tests

* Added `tests/test_mechdog_example_2026_12_27.py` (5 offline unit tests).

## [0.8.1] — 2026-12-27 · Unique-part STL broadphase unification & Windows 8.3 cache-key fix

A PATCH release that eliminates Stage 1 COM `_assembly_box()` broadphase
traversal on `catia_assembly_audit`, pre-warms `audit_mesh_cache` on standalone
`.CATPart` save, and fixes a Windows 8.3 short-path (`ADMINI~1` vs
`Administrator`) cache-key mismatch. Public tools: **168** (14 modules).
`bare_tools`: **0**. `scan_bare_raises`: **0**. All files `< 3,500` lines.

### Performance & Reliability

* **Unified unique-part STL broadphase + narrow-phase cache**
  (`catia_mcp/tools/assembly/audit.py`):
  - Added `_unique_verts`, `_bbox_from_transformed_verts`, and
    `_load_unique_part_meshes`. When `include_clearance=True` and
    `bbox_method in ("auto", "mesh")`, `_assembly_audit` walks leaf poses once,
    loads at most one local STL per unique `ReferenceProduct` document, computes
    all rotated world AABBs in pure Python (zero per-instance COM
    `_assembly_box()` calls), and reuses the same loaded triangles in Stage 2
    BVH narrow-phase (zero second STL export).
  - Clean fallback to `meas._assembly_box` when a leaf fails STL export or
    `bbox_method="vertices"` is explicitly requested.
  - Added `broadphase_elapsed_s`, `bbox_source`, `unique_parts_exported`, and
    `mesh_cache` diagnostics to `clearance_summary`.
* **Automatic `.CATPart` save pre-warming**
  (`catia_mcp/tools/measurement/mesh_analysis.py`, `catia_mcp/tools/document.py`):
  - Added `warm_audit_mesh_cache_from_doc(...)` and wired it into all
    `catia_save_document` return paths (including the ASCII staging first-save
    branch and bare save) so freshly built parts populate `audit_mesh_cache`
    immediately with zero impact on save semantics.
* **Windows 8.3 short-path cache-key fix**:
  - Replaced `os.path.abspath` with `os.path.realpath` in both
    `warm_audit_mesh_cache` and `_load_unique_part_meshes` so `%TEMP%` paths
    like `ADMINI~1` resolve identically to `Administrator` across
    `catia_save_document` and `catia_add_component`.

### Live CATIA V5 B30 Benchmarks (`docs: 0 -> 0`)

* **Inline-4 Engine (29 inst, 6 unique parts)**:
  - Cold first-run audit: **`91.57s -> 11.01s`** (**8.3× faster**),
    `bvh=7.14s`, `cache={'hits': 6, 'misses': 0}`.
  - Warm re-run: **`10.99s`** (`broadphase_elapsed_s=2.16s` vs legacy COM
    `vertices` `41.94s` — **19.4× faster broadphase**; tighter STL AABBs also
    caught **`16`** vs `11` `nominal_fits`).
* **Universal Joint (19 inst, 6 unique parts)**:
  - Cold first-run audit: **`83.98s -> 6.81s`** (**12.3× faster**), identical
    verdict & `V=279,131.14 mm³` (`-0.0111%`), `COG err=0.0000 mm`.

### Tests

* Added `tests/test_audit_unique_part_fastpath_2026_12_27.py` (4 tests covering
  rotated world AABBs, single export per unique part + cache hit, `vertices` /
  export-failure fallback, and `warm_audit_mesh_cache_from_doc`).

## [0.8.0] — 2026-12-27 · Flagship 6-part, 29-instance Inline-4 Engine Crankshaft-Piston showcase

A MINOR release shipping a third full industrial mechanism E2E example — the
6-part, 29-instance **Inline-4 Engine Crankshaft-Piston Mechanism**
(`直列四缸发动机曲柄活塞机构`, `examples/07_inline4_engine_assembly.py`) rebuilt
verbatim from `v1.7` written specifications and verified live on CATIA V5 B30
with 100% cold-start STL mesh cache hit rate (`6/6`) and `6.20s` BVH
narrow-phase audit across all 406 pairs. Public tools: **168** (14 modules).
`bare_tools`: **0**. `scan_bare_raises`: **0**.

### Flagship Inline-4 Engine showcase (`examples/07_inline4_engine_assembly.py`)

* Rebuilds all 6 native parts (`P01`–`P06`) with zero CAD/IR dependency:
  - `P01` Piston (`4×`): 11-point dome spline + 3 ring grooves + pin bore +
    internal cavities + exact `S13` open-bottom arch window (`V=155,835.99 mm³`
    / `+0.0295%`, `A=58,171.58 mm²` / `+0.0008%`).
  - `P02` Crankshaft (`1×`): 589 mm forged shaft, 5× Ø72 main journals, 4× Ø54
    crank pins (±44 mm), 8× lens counterweights, Ø144 flange with 6× Ø10 holes,
    and **18/18 R3 fillets** via edge fingerprints (`V=3,221,712.53 mm³` /
    **`+0.0001%`**, `A=352,010.22 mm²` / **`+0.0001%`**).
  - `P03` Piston Ring (`12×`): `V=3,323.18 mm³` (`-0.0001%`), `A=3,761.11 mm²`
    (`+0.0001%`).
  - `P04` Connecting Rod Cap (`4×`): R27 half-bore + 25/20 asymmetric chamfers
    + 2× R10 + `S12` slots + Ø9 holes + R3 fillets (`V=120,861.46 mm³` /
    `-0.1294%`, `A=20,222.60 mm²` / `-0.4691%`, `COG x = -0.153 mm`).
  - `P05` Wrist Pin (`4×`): Ø33.8 × 82 mm + 2×45° chamfers (`V=73,168.17 mm³`
    / `-0.0000%`, `A=10,242.56 mm²` / `-0.0004%`).
  - `P06` Connecting Rod (`4×`): `S06` (major `A13` split into 2×134.9° arcs)
    + `S14` (`R22.5` top arc) + `S08` slots + D-bosses + Ø9 holes + `D059` R3
    fillets (`V=125,456.10 mm³` / `-0.6390%` vs v1.7 CATIA reference).
* Places all 29 instances (`c1`–`c29`) verbatim using column-major
  `transform_13` (`translation_unit="m"`), verifying `det=+1` and `12/12`
  piston-ring coaxiality (`max_axis_dist = 0.000001 mm`).
* Runs `catia_assembly_audit` before colorizing to keep saved docs clean:
  - Total volume: **`5,162,877.54 mm³`** (`ΔV = -0.2701%` vs SW `5,176,860.96`).
  - Audit (406 pairs, 112 candidates): **`91.57s` total**, **`6.20s` BVH
    narrow-phase**, **`cache={'hits': 6, 'misses': 0}`**, `22` AABB FPs
    eliminated, `16` nominal fits, `16` true interferences, `1` contact, `3`
    near, `370` clear (`docs: 0 -> 0`).
* Captured and visually inspected tree-free hero render
  `docs/images/inline4_engine_29inst_iso.jpg` (`hide_tree=True,
  clean="solid_only"`) and promoted it to lead the showcase gallery in
  `README.md` and `README.en.md`.
* Added `tests/test_inline4_engine_example_2026_12_27.py`, updated
  `examples/README.md`, and wired `examples/07_inline4_engine_assembly.py` into
  `.github/workflows/ci.yml`.

## [0.7.2] — 2026-12-27 · Pure-Python AABB-BVH narrow-phase, BOM CSV export & tree-free `catia_screenshot`

A PATCH release accelerating `catia_assembly_audit` narrow-phase geometry
checks with a pure-Python binary AABB-BVH, adding atomic BOM CSV export
(`bom_csv_path`), and productizing B30-verified tree-free / wireframe-free
assembly captures (`hide_tree=True`, assembly `clean="solid_only"`, and
narrow-window `sliver_warning`). Public tools: **168** (14 modules).
`bare_tools`: **0**. `scan_bare_raises`: **0**.

### Pure-Python AABB-BVH narrow-phase & BOM CSV (`catia_mcp/assembly_audit.py`)

* Added `_MeshBVH` (median split along longest centroid extent, `leaf_size=8`)
  with dual-tree overlapping-pair traversal, ray-BVH parity testing, best-first
  point-to-mesh distance, and dual-tree best-first minimum-distance branch-and-bound.
  BVHs are built once per candidate instance and reused across pairs;
  `clearance_summary` now reports `narrowphase_engine: "bvh"` and
  `narrowphase_elapsed_s`.
* Fixed penetration-depth vertex sampling to collect vertices strictly from
  overlapping triangle pairs (`overlap_pairs`) instead of all triangles touching
  the opposing global AABB, restoring 5-fold symmetry on `5花开合机构`
  (`0.0132 mm ×5`, `0.0004 mm ×5`, `0.0152–0.0154 mm ×5`) and catching two
  previously masked `0.0642` / `0.0980 mm` pin-yoke penetrations on the 19-inst
  Cross Joint (`true_interferences=16, nominal_fits=8`).
* Live B30 narrow-phase compute times: **19-inst Cross Joint `4.18s`**
  (`53` candidates, `171` pairs); **13-inst Five-Flower `1.63s`** (`68`
  candidates, `78` pairs).
* Added `render_assembly_bom_csv()` and optional `bom_csv_path` parameter on
  `catia_assembly_audit` (plus `--bom-csv` in `examples/05` and `examples/06`).

### `catia_screenshot` tree-free mode, assembly clean & sliver guard (`catia_mcp/tools/export.py`)

* Added **`hide_tree`** (default `false`): temporarily switches
  `ActiveWindow.Layout = 1` (`catWindowGeomOnly`), repaints, and restores the
  prior layout in `finally` (with full exception safety).
* Enhanced **`_clean_view`** on `.CATProduct` documents to search and hide
  visible construction geometry (`CATGmoSearch.Line/Point/Plane`, plus
  `CATPrtSearch.Sketch/Plane` for `clean="solid_only"`) and restore only items
  that were originally visible.
* Added **`sliver_warning`** when an uncropped capture is narrower or shorter
  than `240 px` (e.g. a docked/shrunk CATIA window).
* Re-captured tree-free live B30 renders for `universal_joint_19inst_iso.jpg`
  and `benchmark_p01_yoke_iso.jpg` via `hide_tree=True, clean="solid_only"`.

### Verification

* Added `tests/test_bvh_narrowphase_and_screenshot_2026_12_27.py` (6 tests
  covering canonical BVH cases, high-triangle speed, BOM CSV, `hide_tree`
  restore-on-error, `sliver_warning`, assembly `_clean_view`, and zero-baseline
  AST gates).
* Live B30: `05_universal_joint_full_assembly.py` and
  `06_five_flower_mechanism_assembly.py` both passed (`docs: 0 -> 0`).

## [0.7.1] — 2026-12-27 · Assembly `NOMINAL_FIT` grading, 1D Sweep-and-Prune broadphase, live B30 visual gallery & 5-part 13-instance Five-Flower Mechanism showcase

A PATCH release refining assembly narrow-phase interference grading with
`NOMINAL_FIT` + `penetration_depth_mm` + `interference_tol_mm` (default
`0.05 mm`), accelerating broadphase pair culling with 1D Sweep-and-Prune,
adding a live colorized CATIA V5 B30 visual showcase gallery to both READMEs,
and shipping a second full industrial mechanism E2E example (`5花开合机构`, 5
parts / 13 instances). Public tools: **168** (14 modules). `bare_tools`: **0**.
`scan_bare_raises`: **0**.

### Assembly `NOMINAL_FIT` grading & 1D Sweep-and-Prune broadphase

* **`catia_mcp/assembly_audit.py`**, **`catia_mcp/tools/assembly/audit.py`**,
  **`catia_mcp/tools/assembly/__init__.py`**:
  - Added `interference_tol_mm` (default `0.05`, minimum `0`) and
    `penetration_depth_mm` estimation across both `triangle_crossing` and
    `enclosed_*` narrow-phase branches (with inclusive boundary checks and
    face-centroid sampling), grading chordal/sagitta micro-overlaps as
    `nominal_fit` (`NOMINAL_FIT` verdict tier) instead of true deep clashes.
  - Upgraded broadphase pair generation to **1D Sweep-and-Prune** along the
    widest-spread axis (`broadphase_algorithm: "sweep_and_prune"`,
    `candidate_pairs_evaluated`).
  - Added `Penetration (mm)` column and `nominal_fits` count to
    `render_assembly_audit_markdown()`.
* Added **`tests/test_audit_nominal_fit_and_sap_2026_12_27.py`** covering
  micro-overlap grading, strict `0.0` tolerance, coplanar `y/z` micro-overlap,
  deep clashes, rotated coaxial cylinders, a 100-instance Sweep-and-Prune
  stress test, and both zero-baseline AST gates.

### Live CATIA V5 B30 visual showcase gallery & Cross Joint upgrade

* Upgraded **`examples/05_universal_joint_full_assembly.py`** to use stable
  edge fingerprints (`e["fingerprint"]`) for `P01 OP06` R3 fillets and added
  `--colorize`, `--screenshot`, `--p01-screenshot`, and `--interference-tol`.
  Re-verified live on B30 (`docs 0 -> 0`): `V=279,131.14 mm³` (`-0.0111%`),
  COG error **`0.0000 mm`**, `pairs=171, candidates=53,
  true_interferences=14, nominal_fits=10, aabb_fp_eliminated=17, contacts=4,
  near=4, clear=139` (4 main `4.5519–4.5764 mm` `P03 vs P03` clashes surfaced
  at the top; 10 coaxial micro-overlaps downgraded to `nominal_fit`).
* Captured and visually inspected 3 live B30 renders under `docs/images/`
  embedded in `README.md` and `README.en.md`:
  - `docs/images/universal_joint_19inst_iso.jpg`
  - `docs/images/five_flower_13inst_iso.jpg` (`1544×797`, geometry-only layout
    with construction wireframes/sketches/planes hidden, `clean="solid_only"`)
  - `docs/images/benchmark_p01_yoke_iso.jpg`

### Second full industrial mechanism showcase (`examples/06_five_flower_mechanism_assembly.py`)

* Rebuilds all 5 native parts (`P01`–`P05`) and places all 13 instances
  (`I001`–`I013`) from `5花开合机构_跨软件三维建模自然语言说明 v1.2.txt`, with
  `--colorize`, `--screenshot` (`clean="solid_only"`), `--interference-tol`,
  `--report`, and `--json`.
* Live CATIA V5 B30 verification (`docs 0 -> 0`):
  - `P01`: `35.2517 mm³` (`-0.0003%`), `P02`: `79.5216 mm³` (`+0.0000%`),
    `P03`: `884.6960 mm³` (`+0.0000%`), `P04`: `310.3600 mm³` (`-0.0000%`),
    `P05`: `13.9473 mm³` (`+0.0002%`).
  - **13-instance assembly**: `V=1,520.5726 mm³` (`-0.0000%`), COG
    `(-0.0092, -0.1021, 0.4185) mm` (**`0.00534 mm` error**), audit
    `pairs=78, candidates=68, true_interferences=6` (5× adjacent `FF_P01_Blade`
    `0.1274 mm` + `P04 vs P03` `0.1114 mm`), `nominal_fits=15`
    (`0.0003–0.0383 mm`), `aabb_fp_eliminated=30, contacts=11, near=15,
    clear=31`.
* Added `tests/test_five_flower_example_2026_12_27.py`, updated
  `examples/README.md`, and wired `examples/06_five_flower_mechanism_assembly.py`
  into `.github/workflows/ci.yml`.

## [0.7.0] — 2026-12-27 · Multi-provider LLM auto-evaluation driver & 6-part, 19-instance Cross Joint E2E showcase

A MINOR release adding an end-to-end LLM auto-evaluation driver for the
CATIA AI Modeling Benchmark Suite (`benchmarks/eval_agent.py`) and a full
6-part, 19-instance Cross Joint (`十字接头万向节`) industrial assembly showcase
(`examples/05_universal_joint_full_assembly.py`) verified live on CATIA V5 B30
with `0.0000 mm` assembly COG closure error. Public tools: **168** (14
modules). `bare_tools`: **0**. `scan_bare_raises`: **0**.

### Multi-provider LLM auto-evaluation driver (`benchmarks/eval_agent.py`)

* Supports **`openai`** (OpenAI-compatible Chat Completions), **`anthropic`**
  (Messages API), **`gemini`** (`generateContent` with recursive JSON Schema
  sanitization), and deterministic **`mock`** providers using `httpx` with
  stdlib `urllib.request` fallback (zero new dependencies).
* Mounts live `CATIAMCPServer(profile=...)` tool schemas, enforces max turns,
  truncates oversized tool replies safely, tracks turns/tool errors/token usage,
  and collects objective CATIA measurements directly before cleanup so reports
  feed straight into `benchmarks/run_benchmark.py --compare`.
* Verified live on CATIA V5 B30 (`--provider mock --profile core --tasks
  T01,T04`): **2/2 PASS**, `errs=0`, `docs 0 -> 0`.
* Added `tests/test_eval_agent_2026_12_27.py`, updated `benchmarks/README.md`,
  and wired `benchmarks/eval_agent.py` into `.github/workflows/ci.yml`.

### Full 6-part, 19-instance Cross Joint showcase (`examples/05_universal_joint_full_assembly.py`)

* Rebuilds all 6 native parts (`P01`–`P06`, including the complex `P01` fork
  yoke with analytical R17 semicircular arm tips, R15 convex/concave fillets,
  tangency-propagated R3 fillets, Ø19/Ø12 bores, and 4×Ø6 radial hub holes)
  and places all 19 instances (`I001`–`I019`, preserving the 7.248° working
  angle) from `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt`.
* Live CATIA V5 B30 verification (`docs 0 -> 0`):
  - `P01`: `74,358.51 mm³` (`-0.0206%`), `17,613.37 mm²` (`+0.0032%`)
  - `P02`: `2,154.99 mm³` (`-0.0059%`), `2,266.94 mm²` (`-0.0036%`)
  - `P03`: `4,801.99 mm³` (`-0.0000%`), `1,843.20 mm²` (`-0.0001%`)
  - `P04`: `11,741.12 mm³` (`+0.0002%`), `5,415.99 mm²` (`+0.0001%`)
  - `P05`: `508.94 mm³` (`+0.0000%`), `490.09 mm²` (`+0.0001%`)
  - `P06`: `40,748.71 mm³` (`+0.0000%`), `9,532.33 mm²` (`+0.0000%`)
  - **19-instance assembly**: `279,131.14 mm³` (`-0.0111%`), `78,683.82 mm²`
    (`+0.0014%`), COG `(6.7981, 53.1545, 39.3944) mm` (**`0.0000 mm` error**).
  - Two-stage narrow-phase audit (171 pairs): `17` AABB false positives
    eliminated, `4` contacts, `4` near clearances, `139` clear, `24` nominal
    zero-clearance fit / source-geometry overlaps reported transparently.
* Added `tests/test_universal_joint_example_2026_12_27.py`, updated
  `examples/README.md`, and wired `examples/05_universal_joint_full_assembly.py`
  into `.github/workflows/ci.yml`.

## [0.6.2] — 2026-12-27 · AI modeling benchmark suite, cold-start audit STL cache pre-warming & `catia_close_sketch` default envelope

A PATCH release adding a 10-task tiered CATIA AI Modeling Benchmark Suite
grounded in 32 real cross-software TXT modeling specifications, pre-warming the
session STL mesh cache during assembly bounding-box sweeps so cold
`catia_assembly_audit(verify_overlaps=True)` exports each saved part only once,
and aligning `catia_close_sketch` to return the standard `operation_result`
envelope by default. Public tools: **168** (14 modules). `bare_tools`: **0**.
`scan_bare_raises`: **0**.

### CATIA AI Modeling Benchmark Suite (`benchmarks/`)

* **`benchmarks/corpus_analysis.md`**: inventory & feature-family gap analysis
  of all 32 real cross-software TXT modeling specifications.
* **`benchmarks/tasks/T01..T10.json`** & **`benchmarks/README.md`**: 10 tiered
  tasks (`L1`–`L4`) grounded in SolidWorks measurements (`十字接头万向节`,
  `5花开合机构`, `指甲刀`), covering stepped shafts/bushings, circular patterns,
  stadium slots, ordering traps, 3-axis orthogonal bores, cross-rebuild
  `@alias` thickness + STEP export, §8 3×3 pose placement + narrow-phase false
  positive elimination, and cached two-pass clash audit.
* **`benchmarks/run_benchmark.py`**: unified CLI (`--list`, `--mode live`,
  `--mode grade`, `--compare`) reporting first-pass rate, ΔV%, ΔA%, COG error,
  topology match, average tool calls, elapsed time, and profile schema
  footprint. Live B30: **10/10 PASS** (`full`, mean ΔV `0.0007%`, mean ΔA
  `0.0005%`, `docs 0 -> 0`); `solid` 8/10, `core` 7/10, `assembly` 2/10
  (prebuilt parts).
* Added `tests/test_benchmark_suite_2026_12_27.py` and wired
  `benchmarks/run_benchmark.py` into `.github/workflows/ci.yml` `ruff` checks.

### Cold-start `catia_assembly_audit` STL cache pre-warming

* **`catia_mcp/tools/measurement/mesh_analysis.py`**: added
  `warm_audit_mesh_cache()` sharing the exact `(normcase_abs_path, mtime_ns,
  size_bytes, max_triangles)` key used by `catia_mcp/tools/assembly/audit.py`.
* **`catia_mcp/tools/measurement/bbox.py`**: pre-warms `conn.audit_mesh_cache`
  right after `_stl_scan()` succeeds in both the direct clean export path and
  `_mesh_from_copy()`, eliminating redundant second STL exports on cold
  `catia_assembly_audit(verify_overlaps=True)` runs.

### `catia_close_sketch` default structured envelope

* **`catia_mcp/tools/sketcher/__init__.py`**, **`lifecycle.py`**,
  **`schemas.py`**: flipped default `structured` from `false` to `true` so
  `catia_close_sketch({})` returns the standard `operation_result` envelope
  (`code="SKETCH_CLOSED"`, `data.breaks[]`, `effects.modified`). Pass
  `structured=false` explicitly for legacy plain-text output.
* Added `tests/test_v062_polish_2026_12_27.py`.

## [0.6.1] — 2026-12-27 · Sketcher subpackage split, narrow-phase STL mesh cache, `@alias` face reuse & assembly E2E example

A PATCH enhancement bundle shipping the `e96d378` `batch_positions` import fix,
eliminating the last >3,500-line file in `catia_mcp/` (`sketcher/__init__.py`),
caching STL meshes across repeated assembly narrow-phase audits, wiring
`@<alias>` semantic face reuse through Part Design & Sketcher, and adding a
multi-part assembly E2E example. Public tools: **168** (14 modules).
`bare_tools`: **0**. `scan_bare_raises`: **0**.

### `catia_mcp/tools/sketcher/` subpackage split (zero >3,500L files repo-wide)

* Split `catia_mcp/tools/sketcher/__init__.py` (5,828 lines) into 6 cohesive
  modules alongside `schemas.py` (1,447L) and `strokes.py` (143L):
  `helpers.py` (563L), `planes.py` (1,318L), `lifecycle.py` (1,008L),
  `profiles.py` (1,134L), `curves.py` (1,104L), `constraints.py` (845L), and
  slim `__init__.py` (222L).
* Re-exported all **28** historical module-level helpers/constants plus
  `SketcherTools` from the package root; zero MRO duplicates.

### `@<alias>` semantic face reuse

* **`catia_mcp/topo_search.py`**: added `is_face_alias()` and
  `resolve_face_alias()` (checks `<doc>::<alias>`, active doc, bare key, and
  unique suffix; raises `ALIAS_NOT_FOUND` / `ALIAS_AMBIGUOUS` cleanly).
* **`catia_mcp/connection.py`**: initialized and disconnect-cleared
  `face_aliases` and `audit_mesh_cache`.
* **`catia_mcp/tools/part_design/topology.py`** &
  **`catia_mcp/tools/sketcher/planes.py`**: `@<alias>` (and `{"alias": ...}`)
  now work directly in `catia_resolve_face`, `catia_shell`, `catia_draft`,
  `catia_thickness`, and `catia_create_sketch` (and thus `catia_hole` via a
  sketch placed on `@<alias>`).

### Session-level STL mesh cache for `catia_assembly_audit`

* **`catia_mcp/tools/assembly/audit.py`**: cached parsed local STL triangles on
  `conn.audit_mesh_cache` keyed by `(normalized_path, mtime_ns, size_bytes,
  max_triangles)` (capped at 64 entries) for saved, unmodified parts; dirty
  unsaved parts always bypass cache and export fresh. Publishes
  `clearance_summary.mesh_cache` (`hits`, `misses`, `cached_parts`).

### Multi-part assembly E2E example & fixes

* Added `examples/04_assembly_align_and_audit.py` (`--info`, `--report`,
  `--keep-open`) and updated `examples/README.md` + CI `ruff` check list.
* Includes `e96d378` (`fix(assembly): import batch_positions in placement mixin`).
* Added `tests/test_v061_enhancements_2026_12_27.py`, expanded
  `tests/test_subpackage_splits_2026_12_27.py` to all 5 subpackages (including
  `sketcher`), and enhanced `scripts/golden_suite.py` `s17` (`@top_face` sketch
  & thickness) and `s18` (`mesh_cache.hits >= 2`).

## [0.6.0] — 2026-12-27 · Cross-rebuild face fingerprints, two-stage assembly interference audit & `assembly/` subpackage

A MINOR milestone completing **Direction 1**: canonical cross-rebuild face
fingerprints and resolvers (`catia_resolve_face`, `catia_resolve_edge`),
two-stage AABB + exact triangle-mesh narrow-phase interference verification in
`catia_assembly_audit` (eliminating L-bracket/concave AABB false positives),
and splitting `catia_mcp/tools/assembly.py` into a 6-module subpackage. Public
tools: **166 → 168** (14 modules; Part Design **30 → 32**). `bare_tools`:
**0**. `scan_bare_raises`: **0**.

### Face Fingerprints & Cross-Rebuild Resolution (tools #167 & #168)

* **`catia_mcp/topo_search.py`**: added `canonical_normal()`,
  `face_fingerprint()` (`F:<kind>|...`), `is_face_fingerprint()`,
  `parse_face_fingerprint()`, and `match_face_fingerprint()` (undirected line
  normal comparison, area/centroid/radius/angle tolerances, parent-feature
  tie-breaking).
* **`catia_mcp/sidecar.py`**: added `face_aliases` to `_TABLE_NAMES` for
  optional `CATIA_MCP_SIDECAR=1` persistence.
* **`catia_mcp/tools/part_design/`**:
  - `catia_list_faces` now emits `kind` and canonical `fingerprint` on every
    face row.
  - `_select_faces` supports `F:...` strings and `{"fingerprint": "F:..."}`
    dicts, keeping `SELECTOR_NO_MATCH` / `SELECTOR_AMBIGUOUS` strict.
  - Added `catia_resolve_face` and `catia_resolve_edge` (both in
    `READ_ONLY_EXTRAS`).
  - Wired `F:...` / selector dict support into `catia_draft` (`face_name`,
    `neutral_face`), `catia_thickness` (`face_name`), and `catia_shell`
    (via `_select_faces`).
* **`catia_mcp/tools/sketcher/__init__.py`**: `_resolve_support` now accepts
  `plane="F:..."`, `{"type": "face", "fingerprint": "F:..."}`, and
  `{"type": "face", "selector": {...}}`, verifying planarity before returning
  the face reference.

### Two-Stage Exact Narrow-Phase Assembly Interference Audit

* **`catia_mcp/assembly_audit.py`** (zero-COM pure math):
  - Added exact 3D triangle-mesh primitives (`_point_triangle_dist_sq`,
    `_segment_segment_dist_sq`, `_segment_intersects_triangle`,
    `_triangles_intersect`, `point_in_closed_mesh`, `mesh_pair_clearance`).
  - `audit_assembly_records(..., verify_overlaps=True)` now checks Stage 1
    candidate pairs (`overlap`, `touching`, `near`) with Stage 2 exact mesh
    distance, crossing, and enclosure tests — distinguishing
    `TRUE_INTERFERENCE`, `CONTACT`, `NEAR_CLEARANCE`, and `CLEAR` while
    counting `aabb_false_positives_eliminated`.
  - Added `render_assembly_audit_markdown()` for structured `.md` reports.
* **`catia_mcp/tools/assembly/audit.py`**: added `verify_overlaps` (default
  `true`) and `report_path` (`.md` / `.json`) to `catia_assembly_audit`. Live
  audits export one temporary STL per distinct candidate part, transform to
  world space, run Stage 2 checks, and clean up temp STLs in `finally:`.

### `catia_mcp/tools/assembly/` subpackage split

* Split `catia_mcp/tools/assembly.py` (4,298 lines) into 6 focused modules:
  `__init__.py` (1,139L), `helpers.py` (386L), `components.py` (1,344L),
  `constraints.py` (301L), `placement.py` (1,150L), and `audit.py` (242L).
  Zero MRO duplicate methods; all historical exports preserved.

### Tests & live verification

* Added `tests/test_face_fingerprint_and_narrowphase_2026_12_27.py`.
* Updated `tests/test_subpackage_splits_2026_12_27.py` (now covering all 5
  subpackages), 2 assembly source-reading tests, and tool-count assertions
  (`166 → 168`).
* Extended `scripts/golden_suite.py` to 18 live B30 scenarios
  (`17_face_fingerprint_cross_rebuild_and_sketch`,
  `18_assembly_audit_l_bracket_narrowphase`, plus `s16` explicitly pinning
  Stage 1 `verify_overlaps=False`).

## [0.5.1] — 2026-12-27 · One-command onboarding CLI, CI/Release automation & industrial examples

A PATCH milestone focused on **3-minute onboarding and automated releases**:
one-command MCP client config writing (`catia-mcp init` / `doctor --write-config`),
three live-verified locale-independent industrial `catia_run_plan` templates,
CI linting/wheel gates plus a tag-triggered GitHub Release workflow, and stale
documentation cleanup. Public tools: **166** (14 modules). `bare_tools`: **0**.
`scan_bare_raises`: **0**.

### One-command onboarding CLI (`catia_mcp/cli.py`)

* Added `default_client_config_path()` (`claude` / `cursor` / `workbuddy` /
  `generic`) and `write_client_config()` with JSON merging (preserving sibling
  `mcpServers` and unrelated top-level keys), timestamped `.bak.*` backups,
  atomic temp-file `os.replace`, `--dry-run`, and refusal on malformed JSON.
* Extended `catia-mcp doctor` with `--write-config`, `--config-path`,
  `--server-name`, and `--dry-run` while preserving 1-arg `doctor(version)`
  backward compatibility.
* Added `catia-mcp init` subcommand (default `--client workbuddy`).

### Industrial E2E `catia_run_plan` examples (`examples/` & `scripts/run_example.py`)

* Added three locale-independent templates using `$<step_id>.data.*` step
  references, all verified on live CATIA V5 B30 (`PLAN_OK`, exact `0.0%` volume
  match, pinned COG & topology):
  - `examples/01_motor_flange.json`: NEMA-17 mounting flange (`8,110.184 mm³`,
    `faces=11, edges=22, vertices=8`, `cog=[0, 0, 3]`).
  - `examples/02_l_bracket_with_mount_holes.json`: L-bracket with corner boss
    & 2× Ø8 mm holes (`31,402.690 mm³`, `faces=15, edges=34, vertices=20`,
    `cog=[23.1178, 23.1178, 6.5499]`).
  - `examples/03_stepped_bearing_housing.json`: Stepped bearing housing
    (`30,336.224 mm³`, `faces=10, edges=14, vertices=0`, `cog=[0, 0, 8.454]`).
* Added `scripts/run_example.py` (`--list`, live run, optional `--save`,
  `--screenshot`, `--keep-open`) and `examples/README.md`.

### CI & automated Release pipeline

* Upgraded `.github/workflows/ci.yml` with `ruff` checks (fatal rules across
  `catia_mcp/` & `scripts/`, full `E,F,W` on modernized modules), wheel build
  validation (`pip wheel --no-deps --no-build-isolation`), and `catia-mcp doctor`
  smoke verification.
* Added `.github/workflows/release.yml` triggered on `v*` tags (and
  `workflow_dispatch`) to verify tag-vs-`__version__`, run `pytest`, build
  source `.zip` + `.zip.sha256` + `.whl`, extract notes from `CHANGELOG.md`,
  and create/update the GitHub Release via `gh release`.

### Docs & regression tests

* Cleaned stale `165/165`, `15-scenario`, and `Remaining: explicit
  session-health state machine` entries in
  `.claude/skills/catia-v5-mcp-maintainer/references/repository-contract-gaps.md`.
* Synced version strings to `0.5.1` (`__init__.py`, `pyproject.toml`,
  `README.md`, `README.en.md`, `FORK.md`, `docs/server-runtime.md`,
  `.claude/skills/`).
* Added `tests/test_onboarding_and_examples_2026_12_27.py` (5 tests).

## [0.5.0] — 2026-12-27 · Enriched data contracts, 3 monolith subpackage splits, session-health recovery, enhanced doctor CLI & `catia_assembly_audit`

A MINOR milestone completing **Directions A, B, C, and D**: additive
structured `data` contracts with synced skills, decomposition of the three
largest monolith modules into same-name subpackages, an explicit session-health
state machine with COM disconnect recovery, an enhanced `catia-mcp doctor` CLI
with client config generation, and the new `catia_assembly_audit` BOM / mass /
COG / pairwise AABB clearance tool. Public tools: **165 → 166** (14 modules;
Assembly **17 → 18**). `bare_tools`: **0**. `scan_bare_raises`: **0**. Offline
tests: **3110 → 3130** (+20). Golden live B30 suite: **16/16 PASS** (`314.99s`,
docs `0 → 0`).

### Direction A — Enriched structured `data` contracts & `.claude/skills/` sync

* Additive `data` enrichment across `catia_mcp/tools/part_design/`,
  `catia_mcp/tools/export.py`, `catia_mcp/tools/sketcher/__init__.py`, and
  `catia_mcp/tools/assembly.py` while keeping existing human-readable `message`
  strings intact.
* Closed 2 hidden bare-string branches (`_chamfer` anchor path and
  `_set_visibility` component path).
* Synced `.claude/skills/` maintainer & operator references to the unified
  envelope and `$<step_id>.data.<path>` / `step["metrics"]` planner contract.
* Upgraded `scripts/golden_suite.py` (`$sk.data.sketch_name`,
  `pad_step["metrics"]`, `data.instances`, `set_view` `matched`/`sight_angle_deg`,
  export `bytes == size_bytes`).
* Added `tests/test_structured_data_contracts_2026_12_26.py` (6 tests).

### Direction B — Monolith decomposition into same-name subpackages

* `catia_mcp/tools/measurement.py` (7,812 lines) →
  `catia_mcp/tools/measurement/` (7 files, max `bbox.py` 2,785 lines).
* `catia_mcp/tools/gsd.py` (7,994 lines) → `catia_mcp/tools/gsd/` (5 files,
  max `sweeps_and_engrave.py` 2,771 lines).
* `catia_mcp/tools/part_design.py` (15,373 lines) →
  `catia_mcp/tools/part_design/` (8 files, max `sketch_features.py` 3,170 lines;
  removed dead shadowed duplicate `_sketch_axes`).
* Removed the old monolith `.py` files while re-exporting all **48** historical
  symbols at package roots (`measurement`: 34, `gsd`: 7, `part_design`: 7) with
  zero MRO duplicates and monkeypatch-safe lazy root helpers
  (`read_measurable_points`, `topology_cells`, `failing_elements`).
* Upgraded 11 single-file / whole-class source-reading tests to scan all
  subpackage `*.py` files without weakening assertions.
* Added `tests/test_subpackage_splits_2026_12_27.py` (5 tests).

### Direction C — Explicit Session Health state machine & COM disconnect recovery

* **`catia_mcp/connection.py`**: added `HEALTH_DISCONNECTED`, `HEALTH_HEALTHY`,
  `HEALTH_DEGRADED`, `HEALTH_RECONNECTING`, `COM_DISCONNECT_CODES`
  (`0x800706BA` / `0x80010108` / `0x80010105` / `0x800706BE`),
  `is_com_disconnect_error()`, `clear_session_handles()`, `mark_health()`,
  `handle_com_disconnect()`, and `health_report()`.
* **`catia_mcp/server.py`**: catches COM disconnect errors at the tool execution
  boundary, clears stale handles, returns `code="COM_DISCONNECTED"` with
  `data.session_health` and `next_actions`, and skips `self._session_state()`
  when `disconnected=True` to prevent silent auto-reconnect from masking
  `degraded` back to `healthy`.
* **`catia_mcp/tools/diagnostics.py`**: exposes read-only `session_health` in
  both `catia_server_info` (never touches COM) and `catia_diagnose`.

### Direction D — Enhanced `catia-mcp doctor` CLI & `catia_assembly_audit` (tool #166)

* **`catia_mcp/cli.py`**: preserved 1-arg `doctor(version)` backward
  compatibility; added `--json`, `--check-catia` (read-only `GetActiveObject`,
  never launches CATIA), `--profile <name>`, and
  `--client claude|cursor|workbuddy|generic` MCP config generation.
* **`catia_mcp/assembly_audit.py`** (new zero-COM pure-math module):
  `aabb_pair_clearance()` (accepts both `[x,y,z]` and `{"x","y","z"}` bbox
  dicts) and `audit_assembly_records()` (BOM grouped by `part_number`,
  volume/area/mass totals, mass- or volume-weighted COG, pairwise AABB
  clearance/interference verdicts `CLEAR` / `NEAR_CLEARANCE` / `INCOMPLETE` /
  `INTERFERENCE_SUSPECTED`).
* **`catia_mcp/tools/assembly.py` & `catia_mcp/results.py`**: registered
  `catia_assembly_audit` (added to `NO_SESSION` and `READ_ONLY_EXTRAS`),
  supporting both offline literal `components` and live `.CATProduct` audits.
* Synced `README.md`, `README.en.md` (keeping `### Added (42 tools over upstream)`
  aligned with its 42 rows), `.claude/skills/`, and tool-count assertions
  (`165 → 166`, Assembly `17 → 18`).
* Added `tests/test_session_health_and_dir_d_2026_12_27.py` (9 tests) and live
  golden scenario `16_assembly_audit_bom_and_clearance`.

## [0.4.2] — 2026-12-26 · Zero bare tools (all 165/165 tools on unified success envelopes) & permanent zero-baseline AST gate

A PATCH milestone eliminating all **71 remaining `bare_tools`** (Wave 2 + Wave 3)
so every public MCP tool returns the unified `success_result(...)` operation
envelope, locked down by a permanent zero-baseline AST gate. Public tools:
**165** (14 modules). `bare_tools` legacy baseline: **71 → 0**
(`BASELINE = frozenset()`). Offline tests: **3106 → 3110** (+4). Golden live
B30 suite: **15/15 PASS** (`230.08s`, docs `0 → 0`).

### Wave 2 + Wave 3 — Remaining 71 tools migrated (`bare_tools` 71 → 0)

* **Batch A (15 tools)**:
  - `document.py` (7): `catia_new_part`, `catia_new_product`,
    `catia_open_document`, `catia_save_document`, `catia_save_as_copy`,
    `catia_activate_document`, `catia_close_document`
  - `export.py` (3): `catia_export`, `catia_screenshot`, `catia_set_view`
  - `knowledge.py` (5): `catia_create_parameter`, `catia_set_formula`,
    `catia_delete_relation`, `catia_create_design_table`,
    `catia_apply_design_table`
* **Batch B (22 tools)**:
  - `drawing.py` (10): `catia_new_drawing`, `catia_drawing_set_sheet`,
    `catia_drawing_add_frame`, `catia_drawing_add_view`,
    `catia_drawing_projection_view`, `catia_drawing_section_view`,
    `catia_drawing_detail_view`, `catia_drawing_add_dimension`,
    `catia_drawing_add_text`, `catia_drawing_add_table`
  - `assembly.py` (7): `catia_add_new_part`, `catia_copy_component`,
    `catia_move_component`, `catia_fix_constraint`,
    `catia_coincidence_constraint`, `catia_offset_constraint`,
    `catia_angle_constraint`
  - `gsd.py` (5): `catia_gsd_create_geoset`, `catia_gsd_set_active_geoset`,
    `catia_gsd_splines`, `catia_gsd_close_surface`, `catia_gsd_thick_surface`
* **Batch C (14 tools)**:
  - `sketcher/__init__.py` (13): `catia_create_sketch`, `catia_sketch_copy`,
    `catia_sketch_line`, `catia_sketch_profile`, `catia_sketch_rectangle`,
    `catia_sketch_circle`, `catia_sketch_ellipse`, `catia_sketch_arc`,
    `catia_sketch_point`, `catia_sketch_constraint`,
    `catia_set_constraint_value`, `catia_sketch_edit`,
    `catia_sketch_delete_element`
  - `sketcher/strokes.py` (1): `catia_sketch_strokes`
* **Batch D (20 tools)**:
  - `part_design.py` (20): `catia_pad`, `catia_edit_pad`, `catia_shaft`,
    `catia_groove`, `catia_fillet` (via `_fillet_impl` + `_wrap_ok`),
    `catia_chamfer` (via `_wrap_ok`), `catia_hole`, `catia_rect_pattern`,
    `catia_circ_pattern` (via `_circ_pattern_many` + `_wrap_ok`),
    `catia_user_pattern`, `catia_mirror`, `catia_shell`, `catia_draft`,
    `catia_thickness`, `catia_solid_loft`, `catia_move_body`,
    `catia_reorder_feature`, `catia_set_visibility`, `catia_boolean`,
    `catia_split_solid`
* All existing human-readable reply strings are preserved verbatim inside
  `message`.

### Envelope unwrapping helper & internal callers

* **`catia_mcp/results.py`**: added `envelope_message(result: Any) -> str` to
  unwrap both plain strings and `success_result` dicts cleanly.
* Unwrapped internal chained callers in `document.py` (`_new_part`,
  `_new_product`), `sheetmetal.py` (`_new_sheetmetal`), `blueprint.py`,
  `diagnostics.py`, `gsd.py` (`catia_boolean`, `catia_solid_loft`), and
  `sketcher/__init__.py` (`_draw_centered_rectangle`, `_draw_text` calling
  `_draw_strokes`).

### Permanent zero-baseline AST gate & tests

* `tests/test_server_gate_offline_tools_2026_12_12.py`: tightened to
  `BASELINE: frozenset[str] = frozenset()` (**0 / 165** bare tools across all
  14 modules).
* Updated existing offline tests solely at call sites (`["message"]` unwraps or
  `_fillet_impl` / `msg = (` source inspection) with zero weakened assertions.
* Added `tests/test_zero_bare_tools_2026_12_26.py` (4 tests covering the
  permanent zero-baseline gate, Wave 2/3 `structuredContent` envelopes through
  `CATIAMCPServer._execute_tool`, `$sk.data.sketch_name` /
  `$pad.data.feature_name` planner chaining, and `envelope_message`
  compatibility).

## [0.4.1] — 2026-12-26 · Wave 1B structured envelopes (32 tools), 15-scenario Golden Suite, B30 fillet/export fixes & v0.4+ workflow guide

A PATCH milestone completing Wave 1B structured success envelopes, expanding
the live B30 Golden Suite from 10 to 15 scenarios, and fixing two real B30
defects caught by the expanded suite. Public tools: **165** (14 modules).
`bare_tools` legacy baseline: **103 → 71** (−32; five modules now at **0** bare
tools). Offline tests: **3100 → 3106** (+6). Golden live B30 suite: **15/15 PASS**.

### Wave 1B — Structured success envelopes (`bare_tools` 103 → 71)

* **32 query, inspection, and measurement tools migrated to `success_result(...)`**:
  - `appearance.py`: `catia_set_color` (**module now 0 bare**)
  - `blueprint.py`: `catia_read_drawing` (**module now 0 bare**)
  - `diagnostics.py`: `catia_diagnose` (**module now 0 bare**)
  - `sheetmetal.py`: `catia_sheetmetal_parameters`, `catia_new_sheetmetal` (**module now 0 bare**)
  - `document.py`: `catia_list_documents`
  - `measurement.py` (9 tools, **module now 0 bare**): `catia_measure_distance`,
    `catia_get_inertia`, `catia_get_bounding_box` (incl. `_warm_up_report`),
    `catia_get_extreme_point`, `catia_check_surface`, `catia_shape_audit`,
    `catia_get_parameters`, `catia_set_parameter`, `catia_update_part`
  - `part_design.py`: `catia_list_features`, `catia_list_bodies`,
    `catia_list_faces`, `catia_list_edges`
  - `assembly.py`: `catia_list_components`, `catia_get_component_transform`,
    `catia_set_component_transform` (incl. `_apply_placements`),
    `catia_list_constraints`
  - `gsd.py`: `catia_gsd_list_elements`, `catia_measure_deviation`,
    `catia_surface_probe`
  - `knowledge.py`: `catia_list_relations`
  - `drawing.py`: `catia_drawing_list_view_geometry`,
    `catia_drawing_generate_dimensions`, `catia_drawing_list_dimensions`
  - `sketcher/__init__.py`: `catia_sketch_get_geometry`, `catia_text_strokes`
* **Envelope & planner plumbing** (`catia_mcp/results.py`,
  `catia_mcp/tools/planner.py`): `success_result(...)` now accepts optional
  `warnings: list[str] | None`; `catia_run_plan` propagates dict `warnings` to
  `entry["warnings"]` / `step_warnings`; `_measure_part()` unwraps
  `catia_get_inertia`'s `success_result` envelope. Fixed internal envelope
  unwrapping in `part_design._draft` (`_list_faces`) and
  `assembly._apply_placements` (`_set_component_transform`).

### Real B30 defects fixed (caught by expanded Golden Suite)

* **`catia_fillet` single-edge `overcut_budget_mm3`** (`catia_mcp/tools/part_design.py`):
  `_fillet()` now forwards `budget_override=float(args["overcut_budget_mm3"])`
  to `_fillet_one()` (only when non-None, preserving default call shape), and
  `_fillet_one()` enforces the override while skipping geometric dihedral
  refinement when an explicit ceiling was supplied.
* **`catia_export` DXF support & universal post-export disk check**
  (`catia_mcp/tools/export.py`): added `"dxf"` to `FORMAT_MAP` and schema `enum`
  (verified **162,475 B** on B30), added `"pdf"` to schema `enum`, and added a
  post-export existence/non-empty check for all formats. On B30,
  `CATDrawing.ExportData(..., "pdf")` returns silently with no file written;
  `catia_export` now raises `EXPORT_FILE_MISSING` (`modified=False`) and points
  callers to `format="dxf"` or saving `.CATDrawing`.

### Expanded Golden Live Suite & docs

* **`scripts/golden_suite.py` (10 → 15 live B30 scenarios)**: updated `s01`–`s10`
  to unwrap Wave 1B `data` payloads and added:
  - `11_fillet_overcut_rollback` (`FILLET_OVERCUT`, `volume_unchanged: 4000.0`)
  - `12_drawing_projection_dxf_and_pdf_guard` (`dxf_bytes: 162475`, `pdf_outcome: refused:EXPORT_FILE_MISSING`)
  - `13_assembly_replace_component_file_path_map` (`repaired: 1`, `tree_order_changed: false`, `remaining_broken: []`)
  - `14_gsd_helix_and_sweep_cut` (`226.195 → 221.023`, removed `5.171 mm³`)
  - `15_end_to_end_plan_align_sidecar_wave1b` (`plan_vol: 8000.0`, `sidecar_outlines: 1`, `aligned_translation: [23.0, 0.0, 5.0]`, `det: 1.0`)
  - Live B30 result: **15/15 passed in 264.55s** (`docs 0 → 0`).
* **`README.md` / `README.en.md`**: added a `v0.4+` practical workflow guide
  covering `--profile`, `$id.data.*` step references + Wave 1B envelopes,
  `catia_solve_alignment`, `CATIA_MCP_SIDECAR=1`, and `scripts/golden_suite.py`.

### Tests

**3106 passed** (was 3100): updated 40 test files for Wave 1B envelopes
(preserving all assertions), reduced `bare_tools` `BASELINE` from `103` to
`71`, and added `tests/test_wave1b_envelopes_2026_12_26.py` (+6 tests covering
server-level `structuredContent`, `success_result(..., warnings=...)`,
planner Wave 1B step refs + warning propagation, `catia_export` `dxf`/`pdf`
enum + `EXPORT_FILE_MISSING`, and `_fillet_one` `budget_override`).

## [0.4.0] — 2026-12-26 · Phase 1–3 hardening, modularization, step refs, sidecar, profiles, alignment solver & golden suite

A MINOR milestone implementing the full three-phase roadmap from the
2026-12-26 architecture review. Public tools: **164 → 165** (Assembly 16 → 17,
fork additions 66 → 67). `bare_tools` legacy baseline: **111 → 103**. Offline
tests: **3065 → 3100** (+35). Golden live B30 suite: **10/10 PASS**.

### Phase 1 — Hardening & doc sync

* **`catia_get_extreme_point` tip-feature reference** (`catia_mcp/tools/measurement.py`):
  prefers the target body's tip (last) solid feature reference over the raw
  `Body` reference so unconsumed sketches inside the body cannot contaminate
  plane-to-solid distance readings; falls back cleanly to `body` when
  `Shapes.Item` is unavailable or fails. Reports `reference_source` and
  `reference_feature`. Verified on B30 (`tip_feature` / `凸台.1`, `y: -10..10`
  with an unconsumed sketch reaching `y=-50`).
* **`catia_get_bounding_box(body=..., method="mesh")` sibling body isolation**
  (`catia_mcp/tools/measurement.py`): added `_hide_other_bodies()` so visible
  sibling solid bodies are temporarily hidden for STL export and restored in
  `finally` (even if export raises), without marking `conn.visibility_dirty`.
  Reports `sibling_bodies_isolated` and updates `box_scope`. Verified on B30
  two-body part (`MainBody` `x:[0,10]`, `Body2` `x:[100,120]`, both restored
  visible, `visibility_dirty=set()`).
* **`catia_server_info` / `catia_diagnose` / `catia_set_view`**
  (`catia_mcp/tools/diagnostics.py`, `catia_mcp/tools/export.py`):
  `catia_server_info` now reports `connection_attempted: false`, an explicit
  disconnected explanation note, and the active `profile`; `catia_diagnose`'s
  `_capability_summary()` adds `known_release_differences` (B32 vs B30 for
  `catia_gsd_multi_section_surface` and `catia_hole(threaded=true)`) with
  `applicable_to_this_install` resolved by release; `catia_set_view` retries
  once when the first readback exceeds angle tolerance (`sight > 0.5°` or
  `up > 1.0°`) and appends a retry note.
* **Doc sync**: updated `FORK.md`, `docs/server-runtime.md`, and
  `.claude/skills/catia-v5-mcp-maintainer/references/repository-contract-gaps.md`
  to match the current architecture.

### Phase 2 — Architecture & protocol consistency

* **AST guard upgraded for sub-packages** (`tests/test_server_gate_offline_tools_2026_12_12.py`):
  `bare_tools()` now scans directory sub-packages and follows `self.<helper>()`
  delegation across mixin files; added
  `test_subpackage_cross_file_mixin_delegation_is_caught`.
* **Monolith slimming & sub-package split**: extracted 6,098 lines of static
  tool schemas into `catia_mcp/tools/_schemas/{part_design,gsd,measurement}.py`
  (`part_design.py` 17,613 → 14,997, `gsd.py` 10,565 → 7,937,
  `measurement.py` 8,559 → 7,705, preserving original file paths for tests
  that inspect source directly) and converted `catia_mcp/tools/sketcher.py`
  (7,197 lines) into `catia_mcp/tools/sketcher/{__init__,schemas,strokes}.py`
  (5,635 + 1,447 + 137) with zero import breakage.
* **`bare_tools` Wave 1A migration (`BASELINE` 111 → 103)**: converted
  `catia_fit_all`, `catia_get_active_document_info`, `catia_set_part_number`,
  `catia_get_color`, `catia_rename_component`, `catia_new_body`,
  `catia_set_active_body`, and `catia_delete_body` to `success_result(...)`.
* **`catia_run_plan` step output references** (`catia_mcp/tools/planner.py`):
  supports `$<step_id>.data.<path>`, `$<step_id>.created.0`, and
  `$<step_id>.result` (native-type replacement for full-string matches,
  embedded string interpolation, JSON-string parsing for legacy tools, static
  duplicate-ID/forward-ref/root validation in `dry_run`, deferred-ref schema
  error filtering, and `UNRESOLVED_STEP_REFERENCE` `CodedError` at runtime
  without calling downstream). Verified live on B30 (`$sk.created.0` →
  `草图.1`, `PLAN_OK`).
* **Optional session sidecar persistence + SaveAs key migration**
  (`catia_mcp/sidecar.py`, `catia_mcp/tools/document.py`): opt-in via
  `CATIA_MCP_SIDECAR=1` (off by default); writes
  `<doc_path>.catia_mcp.meta.json` atomically with `size_bytes` + `mtime_ns`
  staleness checks. Also fixes a real SaveAs bug caught by the Golden Live
  Suite: `rename_document_entries()` now migrates `old_name::*` metadata keys
  to `new_name::*` when SaveAs renames a document.

### Phase 3 — Productization & Golden Live Suite

* **Declarative pure-math alignment solver `catia_solve_alignment`**
  (`catia_mcp/alignment.py`, `catia_mcp/tools/assembly.py`): added to
  `NO_SESSION` so offline solves require no CATIA connection. Supports
  `mode='mate'|'align'|'coaxial'`, `offset_mm`, `spin_deg`, `flip`,
  secondary-axis roll lock, `target_pose` composition, live `target_component`
  read, and optional `apply_to_component` write via
  `catia_set_component_transform`. Verified live on B30 (`Part1.2`,
  `translation=[0,0,15.0]`, `det=1.0`, `orthogonal=True`).
* **`--profile` / `CATIA_MCP_PROFILE` toolset filtering**
  (`catia_mcp/server.py`): supports `full` (default, 165 tools), `core`,
  `solid`, `surface`, `assembly`, and `drawing` profiles to reduce LLM schema
  overhead.
* **Golden Live B30/B32 Regression Suite** (`scripts/golden_suite.py`):
  10 self-cleaning end-to-end live scenarios with `--json` / `--md` reports
  and `documents_before == documents_after` guard. Live B30 result:
  **10/10 passed in 107.81s** (`docs 0 -> 0`).

### Tests

**3100 passed** (was 3065): +9 in `test_phase1_hardening_2026_12_26.py`, +1 in
`test_server_gate_offline_tools_2026_12_12.py`, +5 in
`test_planner_step_refs_2026_12_26.py`, +5 in `test_sidecar_2026_12_26.py`,
+6 in `test_alignment_solver_2026_12_26.py`, +9 in
`test_profiles_2026_12_26.py`.

## [0.3.204] — 2026-12-24 · catia_gsd_split runtime facts and non-convex cutter warning

The 2026-12-23 report (GSD surface split anomalies) left one functional item
open after 0.3.203: the description had the non-convex warning, but the runtime
reply carried neither the result's measurements nor the cutter's provenance.

### Result facts on every successful split

`catia_gsd_split` now measures the split surface after the update and appends
to the message and `data`:

    area_mm2   Measurable.Area x 1e6 (mm2)
    faces      Topology.Face cells found on the split result
    edges      Topology.Edge (boundary) cells found on the split result

Measured on B30 2026-12-24 in a fresh part: a 100x100 plane split by a notched
closed spline extruded +/-20 gave 6689.4983 mm2, 1 face, 5 boundary edges;
a convex 8-point control gave 706.8430 mm2, 1 face, 1 boundary edge.

### Non-convex cutter warning (A1 runtime)

`catia_gsd_spline(closed=true)` records whether its through-point loop is
convex (Newell plane + consistent turn test), `catia_gsd_extrude` copies that
record onto the extruded surface, and the split looks the cutter up:

* closed non-convex spline extrusion -> `data.nonconvex_cutter=true`,
  `data.cutter_profile={profile, closed, convex}`, a WARNING in the message and
  `warnings[0]` naming the profile, the 2026-12-23 measured failure (3-face strip,
  40,959.4 mm3 sheet keeping the base's own border), and the workaround
  (convex outline split + notches in the solid stage via catia_pad ->
  catia_boolean(remove));
* convex control -> `nonconvex_cutter=false`, no warning;
* joined multi-piece curve, open spline, or a cutter from an earlier session /
  reopened file -> no claim is made (`cutter_profile` absent).

Scope kept honest: convexity is judged on the SPLINE'S THROUGH POINTS, not on
evaluated curve samples; recording is session-scoped (CATIA has no reverse
dependency query); the guard WARNS and measures rather than auto-selecting a
`keep_region` inside/outside region - no reliable CATIA API for that was
measured.

### Tests

3065 passed (was 3058): +7 in `tests/test_split_nonconvex_guard_2026_12_24.py`.

## [0.3.203] — 2026-12-23 · GSD split facts, planner orphans, fillet fingerprint, delete-batch refusal

The 2026-12-23 report on 0.3.202 (GSD surface split anomalies and toolchain
boundary defects) is a long list. What was fixed here:

### A2 (P0) catia_run_plan orphans no longer name the succeeded steps' work

`orphans` / `orphans_call` were built from every name that appeared between the
start and the end of the plan, so a pocket that failed at step 19 named three
ThickSurface features that steps 1-18 had built correctly, and offered
`catia_delete_feature(names=['加厚曲面.6', ... '加厚曲面.4'])` for them; a
fillet at step 4 listed the 8 fillets of other successful steps. Each step now
takes a snapshot before and after itself, and the reply splits the data:
`residual_from_failed_step` (only what the failed step(s) created and is still
present), `orphans` / `orphans_call` (built ONLY from that residual, omitted
when empty), and `kept_features_from_succeeded_steps` (the successful steps'
features, named as NOT orphans and not offered for deletion). rollback=true
still rolls the whole plan's work back, as before, only when asked for.

### A3 (P1) plan_file's stop_on_error is read; ran-to-end status is accurate

A `plan_file` holding `stop_on_error:false` was ignored (only a top-level
argument counted), so a 12-step plan stopped at step 2. It merges like
auto_save now (explicit argument wins). When stop_on_error=false ran every
step and some failed: the message reads "K of N planned steps failed; all N
step(s) ran to the end (stop_on_error=false): ...", and
`saved.status` is `partial_success_unsaved` (still not auto-saved by default)
instead of `skipped_plan_failed`.

### A1 / A4 catia_gsd_split description matched to B30 measurements

The schema said the extruded-outline route "keeps the region whose projection
lies inside the outline, reverse=true keeps the other side". On B30
2026-12-23 it was the opposite for the reported part: reverse=false kept the
OUTSIDE (thickened 0.9/0.9 -> 26,964.5 mm3), reverse=true kept the INSIDE lens
region (3,307.86 mm3). The description now gives those numbers, says the side
depends on the cutter orientation, warns that a NON-CONVEX outline came back
as mixed regions on that route (documented workaround: split by a convex
outline and cut notches in the solid stage), and replaces the contradictory
"Splitting twice" sentence with a two-call example (the second call names the
first result).

### B1 solid loft LOFT_REJECTED names closing_points

Two same-shaped 72-point closed GSD splines refused a solid loft and the
message only suggested "not one curve" and "session-sensitive". When no
section is multi-element and closing_points was not passed, the refusal now
names closing_points=[...] (one tree point per section at the same angular
station, e.g. the +Y extreme) and the measured workaround.

### B2 NO_MATERIAL material span is the solid, not the sketch

WHERE THE MATERIAL IS measured a plane-to-BODY distance, which on B30 also
sees the body's unconsumed sketches: the sketch on y=-60 made the material
span read y -60.000..20.103, turning a real miss into "the plane is INSIDE
that range". The hint now uses the body's tip (last) feature reference (the
accumulated solid, no sketch wires), states that the envelope is the solid's,
and prints the sketch's world origin and normal. catia_create_sketch now also
echoes the world origin of a datum-support sketch (the runtime
GetAbsoluteAxisData takes by-ref arguments this automation interface cannot
call, so it comes from the placement the server applied).

### B3 fillet fingerprint tolerance 0.01 -> 1e-4 mm

Two symmetric edges 90.551617 and 90.551775 (fingerprints L90.5516... and
L90.5518...) both matched either fingerprint because the tie tolerance was
0.01 mm. The stamp is rounded to 4 decimals (max 5e-5), so 1e-4 separates
them; a length that moved (neighbour fillet) still falls back to nearest.

### B4 fillet leftovers and the segmented-outline diagnosis

`leftovers()` returned every feature created during the call, including the
fillets the call had just built and reported in `done` - partial_ok=true with
4/8 built printed "ALSO LEFT BEHIND: 倒圆角.23 ... even though no edge was
reported done" and put those good features in data.features_left. It now
excludes the created features, `data.applied_features` names them, and the
sentence only appears for true strays. The SEGMENTED OUTLINE paragraph fired
for `ThickSurface.7|Sketch.4` (the most frequent face name was the
ThickSurface). With the part in hand the hint now fires only when the owner
IS a Sketch object whose GeometricElements.Count > 1 - a ThickSurface owner or
a single closed spline gets no such advice.

### B5 delete_feature batch refuses when a name was not deleted

names=['Frame_Body','Lens_L_Body','Lens_R_Body'] (solid bodies) returned a
plain ok:true string ("Failed (3): ... is a solid BODY"), run_plan marked the
step ok and summary:true hid the whole step, bodies stayed and the next
catia_new_body made duplicate names. A batch with any undeleted name now
raises: BODY_NOT_FEATURE when a body name was the reason (points at
catia_delete_body force=true), DELETE_INCOMPLETE otherwise, with
data.deleted / failed / failed_messages and modified = whether anything went.

### B6 catia_get_bounding_box(body=..., method='mesh') hides GSD sets

The STL export includes every visible element of the document, so body=
'Frame_Body' returned y -100..60 from the trimming surface. With a body named,
the visible geometrical sets are hidden for the export (solid-carrying
elements stay, same helper as catia_check_surface) and restored afterwards;
box_scope says so and the old warning is skipped when it worked.

### C1 catia_set_color transparency (0-100)

VisPropertySet has no SetTransparency: the type library member is
SetRealOpacity(iOpacity, iInheritance) / GetRealOpacity (measured on B30
2026-12-23: SetRealOpacity(128, 1) reads back (0, 128), default (0, 255)).
catia_set_color takes an optional transparency 0..100 (mapped to opacity
round((100 - t) * 255 / 100)), writes it on every coloured node (product
instances, part bodies/nodes, set contents) and reports the read-back
transparency per target or that it was not taken.

### C2 catia_get_parameters(feature=...)

A feature-name substring filter (e.g. feature='加厚曲面.4') so the full
parameter path for catia_set_formula can be found without dumping the whole
tree.

### Not changed in this round (recorded)

C3 clean screenshot (tree/grid/axis off), C4 Match Surface (absent from the
B30 type library), C5 blend continuity/tension parameters, the stale
server_info connected flag and the set_view retry are not addressed here.

### Tests

3058 passed (was 3045): +13 in tests/test_feedback_2026_12_23_round.py; 5
existing tests updated for the new wording/refusal.

## [0.3.202] — 2026-12-23 · the shared guard learns two-level delegation; 26 tools get the operation envelope

The 2026-12-22 and 2026-12-23 acceptance reports (P2, open since 0.3.191) showed
`tests/test_server_gate_offline_tools_2026_12_12.py::test_no_tool_dispatch_returns_bare_text`
walked only ONE delegation level and read only literal returns, so the repo's
two-level shape (`execute -> _finish -> _completed`, `execute -> _fillet ->
_fillet_many -> _apply_fillets`) was outside its view: an injected
`execute -> _a -> _b -> json.dumps({"ok": True})` probe passed CI for ten
versions, and 29 real tools answered success as bare text while every refusal
came back as an envelope.

### The guard: recursive, alias-aware, with a negative-injection test

`bare_tools()` in the test file follows `self.<method>()` recursively (visited
set, depth limit 8), resolves `return <name>` through the assignments in the
function, and counts `operation_result(...)` / `success_result(...)` as dict
envelopes. `test_two_level_delegation_probe_is_caught` drives the same analysis
against a probe file: a two-level and a three-level bare probe must be found,
and the operation-envelope control must not.

The first run with the stricter analysis found 111 bare tools: the 76 the weaker
guard pinned (minus `catia_gsd_circ_pattern`, now an envelope), the 29 reported
ones, and 33 legacy tools (catia_new_part, catia_create_sketch, catia_sketch_arc,
catia_export, ...) that were bare all along and invisible to the one-level scan.
BASELINE is now those 111 names; new tools still have no entry.

### 26 of the 29 reported tools now return the operation envelope

Success replies of these tools return `{ok, code, tool, message, data, ...}`
(server turns it into structuredContent + JSON text; the sentence is unchanged):
- 21 reported GSD builders, plus 7 GSD builders the old guard could not see
  either (plane_angle, spline, project, heal, spine, fill, offset_surface) and
  `catia_gsd_circ_pattern` (was in BASELINE): all through `_finish`/`_completed`;
- `catia_pocket`, `catia_add_component`, `catia_freeze_assembly`,
  `catia_replace_component` (single / batch / file_path_map),
  `catia_sketch_centered_rectangle`.

`catia_freeze_assembly(mode='restore')` and `catia_replace_component` publish
`ok: false` when any entry failed (partial success is a failure state). Three
tools remain bare and stay in BASELINE: `catia_fillet`, `catia_chamfer`,
`catia_circ_pattern` (their shared `_apply_fillets` path is 450 lines of
string-joining; left for a separate change).

### P3-1 · catia_helix taper: a unit bug behind the analytic mismatch

Measured on B30 2026-12-23: `AddNewHelix` takes iTaperAngle in DEGREES, but
0.3.195 passed radians, so `taper_angle=5` built a 0.0873-degree taper
(113.0577 mm). Passing degrees builds the real cone: 5 deg with
iTaperOutward=true -> 120.6031 mm, false -> 105.7729 mm; 15 deg false ->
90.4917 mm; -5 deg false -> 120.6031 mm. The analytic length is now the conical
integral F(r) = r/2*sqrt(a+b r^2) + a/(2 sqrt(b)) * ln(sqrt(b) r + sqrt(a+b r^2))
with the radius change height*tan(taper) toward outward; all five measured
cases match to 4 decimals. Pinned in tests/test_helix_and_sweep_cut_2026_12_16.py.

### P3-2 · file_path_map scope is stated as top-level only

`catia_replace_component(file_path_map=...)` walks `product.Products` like
`catia_list_components` and does not descend into nested sub-assemblies; the
schema description and the reply (`note` + `"scope": "top_level"`) now say so.

### P3-3 · release assets carry .sha256 again

v0.3.201 uploaded only the zip; v0.3.202 publishes the zip AND its
`.zip.sha256` asset, so three-source verification works as before.

### Tests

3045 passed (was 3043): +1 guard negative-injection test, +1 cone-helix length
test; 31 existing tests updated to read the envelope's message/data.

## [0.3.201] — 2026-12-23 · four MCP defects met while building Sport_Glasses_v0161 from its TXT

The 2026-12-23 modelling run (Sport_Glasses_v0161, frame + two lenses, 3 solids
in one CATPart on B30) hit four places where the MCP surface stopped or lied
while doing what the spec needed. All four were reproduced on B30 the same day
and are pinned offline in `tests/test_glasses_modeling_2026_12_23.py`.

### catia_set_visibility(name=<body>) crashed with AttributeError

Hiding a solid body (`Lens_R` of the built part) applied the visibility and
then raised `'NoneType' object has no attribute 'Count'` from `_solid_carriers`:
a Part Design Body answers `None` for the GSD collections (`HybridShapes`,
`HybridSketches`, `HybridBodies`) instead of raising. `_solid_carriers` and
`_hide_set_contents` now skip a `None` collection; hiding `Lens_R` / `Lens_L`
reports the read-back state instead of crashing.

### catia_gsd_extrude: a sketch profile fails with a bare 'update failed'

Measured on B30 2026-12-23: `AddNewExtrude` takes a 3D GSD curve/wire. A GSD
circle/spline and an Extract of a SINGLE-curve sketch extrude fine; a raw Sketch
reference and the Extract of a MULTI-curve sketch both fail with CATIA's bare
`方法 UpdateObject 失败`, and the description said "curve/sketch". The failure
is now `EXTRUDE_PROFILE_NOT_CURVE` with the measured distinction and the recipe
(one single-curve sketch per piece -> `catia_gsd_extract` each ->
`catia_gsd_join` into one wire), and the schema says "THE PROFILE MUST BE A 3D
GSD CURVE / WIRE". The glasses leg curve (N04, 141.68 mm B-spline) extruded to
14167.90 mm2; the closed frame outline (4 joined extracts) extruded to the
curtain surface used below.

### catia_gsd_sweep: a multi-curve guide sketch fails the same way

Measured on B30 2026-12-23 in the same part: `AddNewSweepExplicit` sweeps the
R55 arc profile cleanly along a single arc (2596.26 mm2) or a straight guide,
but a guide sketch holding two tangent arcs + one line fails at update with
`方法 UpdateObject 失败`. The three curves drawn in three single-curve sketches,
extracted one by one and joined with `catia_gsd_join`, sweep to 5351.16 mm2
(the source's F01 three patches sum to 5350.96 mm2). The failure is now
`SWEEP_GUIDE_NOT_SINGLE_CURVE`, with the join recipe and the measured area, and
the schema states the single-curve requirement.

### catia_gsd_split: trimming a non-planar surface by an outline sketch

Passing the closed outline sketch S03 (2 lines + 2 splines, drawn in 4
single-curve sketches, extracted and joined into one wire) as the cutter of the
swept surface failed at update. Extruding that wire along the front-plane
normal (60 mm each side) into a curtain surface and splitting by THAT surface
worked: 3146.53 mm2 kept inside the outline (3146.53 + 2204.63 = 5351.16 total)
with `reverse=true`. The split failure message and `_SPLIT_FAILURE_ACTIONS` now
carry this route (e) with the measured numbers, and the schema documents it.

### Tests

3043 passed (was 3035): +8 in `tests/test_glasses_modeling_2026_12_23.py`.

## [0.3.200] — 2026-12-22 · repair broken links in one call, say when the tree moved, and do not skip a visibility-only save

The 2026-12-22 report (a return mechanism, 8 parts + 1 product): one P1 gap in
the rebuild-broken-links workflow, one P2 state/save ambiguity, one P3 cluster.

### issue 2 · repair broken instances across parts in ONE call (`file_path_map`)

`catia_replace_component` takes **`file_path_map`** now: `{name: path}` and no
`component_name`/`file_path`. It finds every broken instance itself
(`ReferenceProduct.Parent` unreadable), matches each to a key - exact instance
name first, then part stem, then part number - checks every mapped path exists
BEFORE the first insert, repairs the matches one after another with the same
insert -> copy pose -> read back -> remove -> rename sequence, and reports
`components` / `unmatched` / `remaining_broken` as JSON.

Measured on B30 2026-12-18: rebuilt VIS5_A.CATPart at the same path, reopened
VIS5_P.CATProduct -> `broken: 1 [VIS5_A.1]`; `file_path_map={"VIS5_A": path}`
answered `broken_before:1, repaired:1, unmatched:[], remaining_broken:[]`,
pose difference 0.0, list_components after -> broken gone.
`inputSchema.required` is dropped (was `component_name`+`file_path`), because
there are now two valid input shapes.

### issue 2 · a replace that moves the tree says so

`_replace_one` records its tree index before and after; single and batch replies
carry `tree_order_changed` and say it in words with the palette consequence.
Measured on B30 2026-12-18: swapping the FIRST of [VIS4_A.1, VIS4_B.1] leaves
the tree as [VIS4_B.1, VIS4_A.1], and the old reply never mentioned it -
`catia_colorize_assembly` assigns palette colours IN TREE ORDER.

`catia_new_part(overwrite=true)` description now warns that overwriting a part
file an assembly references breaks its instances (CATIA identifies a part by an
internal id), and names the repair call.

### issue 3 · a visibility-only change is not lost by `already_saved`

The reporter hid construction geometry, then saves answered `already_saved` /
`all_saved` and the sketches came back on reopen. B30 measurement 2026-12-18:
`VisProperties.SetShow` DOES flip `Document.Saved` to False and hide -> save ->
close -> reopen keeps the sketch hidden (`GetShow` (0,1)) - so the report's B32
build differs. Both behaviours are now covered:

* `catia_set_visibility` (single node and `kind=...`) records every changed
  document in `conn.visibility_dirty`; replies name the pending documents and
  how to save them;
* `planner._save_touched` no longer skips such a document as `already_saved`
  even when `Document.Saved` reads True (state `saved`, `visibility_changed:
  true`); the `.saved` assertion reports False with the reason;
* `catia_save_document` clears the document from that set on success.

### Not changed in this release

* issue 1 (assembly constraints): CATIA kernel limit; `catia_diagnose.capabilities`
  and the constraint tools' refusals already state it. The virtual-mate idea
  (suggestion 3) is a new feature, not done.
* issue 4.1 (`crop_tree`), 4.2 (`colorize_assembly` dict map - partly mitigated
  by the tree-order warning + `catia_set_color` by name), 4.3 (open_document
  guidance): not done.

**14 new tests (+3 updated) · 3035 passed · 164 tools.**

## [0.3.199] — 2026-12-18 · overlapping loops: no 2D boolean needed, the union route + the dead-handle notes

Issue 6 of the 2026-12-17 report (P2) asked for a sketch-level 2D union tool
("union/merge 工具，或 pocket 支持 union_loops=true") because a keyway profile
(D12 circle overlapping a rectangle) in one sketch pocketed to NO_MATERIAL.
Measured before deciding:

* **A 2D boolean is not needed.** The union of the two extrusions IS the
  merged opening: on B30 2026-12-18 a 50x30x15 block, D12 circle + 12x10
  overlapping rectangle as two sketches, one 15 mm symmetric pocket each,
  removed **1500.724 mm3** against **1500.724 mm3** analytic union (area
  200.0965 mm2 x 7.5 mm). One sketch per loop, one pocket/pad each, is exact
  set algebra - no caller-side intersection maths, no new geometry kernel.
* **What was broken was the reply.** Reproduced on B30 2026-12-18: the pocket
  NO_MATERIAL reply for that case was 980 chars and named neither the overlap
  nor the route - it said only "check the profile is closed". Worse, the three
  notes that should have been there (contour census, touching loops, material
  position) were computed on the sketch handle AFTER the rollback, where the
  dead COM handle answers `草图.2` (the pre-rename auto id) while the record is
  keyed `KeySlot` - the same dead-handle family as issue 4 (0.3.197). All
  three came out empty.

Fixes:

* New `PartDesignTools._overlapping_loops_note`: detects partially overlapping
  circle/rectangle loops (a loop inside another is a hole, no note), names the
  pair and gives the own-sketch union route with the measured numbers. Wired
  into the single-sided and two-sided pocket NO_MATERIAL replies and the pad
  NO_MATERIAL reply. The close-sketch warning (`SketcherTools._loop_warning`)
  gets the same route sentence.
* The three existing notes (`_contour_census`, `_touching_loops_note`,
  `_material_offset_hint`) now take the sketch **name** and the pocket/pad
  paths pass the pre-rollback snapshot (`sketch_name` read before
  `_remove_feature`; two-sided branch now snapshots it too). The same off-case
  reply is now 2467 chars and carries the census, the overlap note and the
  material hint.

Not built, on purpose: a line+arc 2D boolean kernel (pairwise intersections,
splitting, inside tests, re-chaining - a new geometry surface whose failure
mode is silent wrong geometry) for a workflow that has an exact two-feature
equivalent. A single merged outline stays possible for a caller who wants one
feature; the reply says its crossing points must be computed.

**8 new tests (+1 updated) · 3021 passed · 164 tools.**

## [0.3.198] — 2026-12-17 · a chamfer batch is ONE feature now (AddElementToChamfer)

Issue 3 of the 2026-12-17 report: 13 edges of a wedge key asked for a 0.25
chamfer, and `catia_chamfer(length=0.25)` with no edges built **3/13** — one
feature per edge, adjacent edges that share a corner refusing.

### The missing call was `Chamfer.AddElementToChamfer`

The fillet batch has built ONE feature for many edges since 0.3.170
(`AddObjectToFillet`). The chamfer side never called its equivalent — read out
of `PartTypeLib.tlb` on B30: `Chamfer.AddElementToChamfer(iElementToChamfer)`.
`_chamfer_many` now builds the same shape the CATIA UI does with a multi-edge
selection: seed `AddNewChamfer(edge1)`, `AddElementToChamfer` for the rest, one
update.

Measured on B30 2026-12-17, 20x20x10 box, 12 edges, 0.25 x 45 deg:

| | edges done | features left | removed |
|---|---|---|---|
| before (per-edge retry) | 4/12 | 4 | (raised PARTIAL) |
| after (one feature) | **12/12** | **倒角.1** | 6.1667 mm3 (analytic 6.25) |

- If the single feature cannot start (every seed refused), the sequential
  per-edge retry still runs, as before.
- An edge `AddElementToChamfer` refuses is neither "done" nor "failed": the
  reply names the edges and names `AddElementToChamfer` (the sentence used to
  say `AddObjectToFillet` for any feature, which is the fillet's call).
- The all-edges head sentence now says the edges are handed to ONE chamfer
  feature; the old wording claimed the whole-feature call does not build (true
  for a feature/body reference, which is what was measured).

3 new offline tests on a fake ShapeFactory: one AddNewChamfer + N-1
AddElementToChamfer + one UpdateObject; the chain-refused edge wording; the
fallback retry still runs when the one-feature build cannot start.

### Still not done, and why

- **issue 6** (sketch-level 2D union of overlapping loops) — a capability
  request, not a defect: the close/pocket replies already name the two loops
  that intersect.
- **issue 7** (per-feature mirror) — the `Mirror` interface exposes only
  `MirroringPlane`, `MirroringObject`, `AddObjectToMirror`; measured earlier on
  B30 (2026-11-22): `AddObjectToMirror` appends to a list that already holds the
  body, `Object`/`MirroringObject` cannot be set. No feature-level mirror exists
  to call.
- **issue 8** (edge-anchor prefilter) — performance, P2; the batch route was
  measured slower (2.4 s / 24 distances via `SystemService.Evaluate` against
  60 ms in Python), and no cheap per-edge geometry was found.

**3 new tests · 3013 passed · 164 tools.**

## [0.3.197] — 2026-12-17 · the close-by-name was dead, the rollback lost the name, the groove was silent

Three bugs of the 2026-12-17 report (B32 gear pump) — each reproduced live on
B30 before the fix.

### issue 5 · `catia_close_sketch(sketch_name=...)` could never work

0.3.193 added `sketch_name` and tested it only at source level. The lookup
used `part.Sketches` — a collection that does NOT exist on this build (pywin32
answers `<unknown>.Sketches`); sketches live on the BODIES
(`part.Bodies.Item(i).Sketches`), which every other reader walks. Measured
live 2026-12-17: `catia_create_sketch(name='SK_probe')` then
`catia_close_sketch(sketch_name='SK_probe')` failed with exactly the
reporter's text; after the fix it closes. Not a run_plan asymmetry — a bare
call failed the same way. The lookup is now `_sketch_lookup(part, wanted)`
(bodies), and the not-found refusal lists the names it saw.

### issue 4 · pocket rollback read `sketch.Name` after CATIA deleted the sketch

After a NO_MATERIAL rollback that takes the sketch, the dead handle answers
`.Name` with the auto-number it had before the rename (草图.2) — not the name
the drawing record is keyed by (SK_selfx) — so the reply said "this session
holds no drawing record for it" about a sketch that HAD one. Measured live:
before the call Name = SK_selfx, after = 草图.2; the record sits under
`doc::SK_selfx`. The name is now read BEFORE `_remove_feature` (as the three
other rollback paths already did): the sketch is rebuilt as 草图.3 and the
SK_selfx alias resolves to it, measured.

### issue 2 · a groove that removed nothing answered ok:true

`_groove` appended a WARNING and left the dead node in the tree. Now a
zero-volume groove rolls back and raises **`GROOVE_NO_MATERIAL`**, carrying the
axis (direction included), the sketch's plane normal and which side of the
axis the profile's own coordinates sit on (positive / negative / crosses).

- New **`axis_point` + `axis_vector`** on `catia_groove` and `catia_shaft`:
  builds a line in the part and revolves about it (measured live: 1413.7 mm3
  cut). Validated before CATIA is touched.
- The success reply also names the plane normal and the profile side.

### issue 1 · a machine-readable predicate

`catia_diagnose.capabilities` now also publishes `constraints_available`
(the same value as `assembly_constraints`), and the
`catia_set_component_transform` replies (single and batch) carry
`constraints_available: false` next to `parameterised`.

### Not in this release

- issue 3 (chamfer/fillet tangent chain / auto-group), issue 6 (sketch
  union), issue 7 (mirror feature) — feature-level, not done this round.
- issue 8 (anchor prefilter) — measured dead end: batching via
  `SystemService.Evaluate` is slower (2.4 s / 24 distances vs 60 ms in Python),
  and no cheap per-edge geometry exists to prefilter on.

**20 new tests · 3010 passed · 164 tools.**

## [0.3.196] — 2026-12-16 · touching loops named, and a joined-gap threshold you can set

Two of the "not fixed this round" items from the 2026-12-16 report, now taken:

### P0-3 · a pocket over TOUCHING loops says which corner they touch at

The report drew 54 triangles (162 lines) into one sketch, each tri sharing a
corner with its neighbours, and `catia_pocket` answered NO_MATERIAL without a
word about the cause. The drawing record has the cause: every line/arc carries
both of its ends, so the positions where 3 or more segment ends meet are now
computed and named in the NO_MATERIAL reply (both the single-sided and the
two-sided pocket paths):

    TOUCHING LOOPS: ... 162 line/arc segment(s) and 53 corner position(s) where
    3 or more segment ends meet (e.g. (2.5, 0), (3.5, 0)) ... A contour that
    TOUCHES another at a corner is not a region CATIA can resolve for a cut -
    one triangle pockets fine, fifty-four touching ones remove nothing.

Circles and un-traceable kinds are counted separately, not dropped; a sketch
with no record (reopened from disk) gets no note rather than a claim.

### P1-5 · `open_tolerance_mm` on catia_pad / catia_pocket

`JUNCTION_TOL` (1e-3 mm) is the open-curve guard's joined-gap threshold. The
report's TXT arcs (3-decimal coordinates) left 0.001 mm gaps at 4 corners of
P05 and the pad refused with SKETCH_HAS_OPEN_CURVES - while its P07 (0.0002 mm
gap) was closed by CATIA at update by itself. Both tools now take
`open_tolerance_mm` to set that threshold per call, the refusal names the
threshold in use, and when the widest gap is small enough to be coordinate
rounding the message suggests the value to pass (and says a 0.0002 mm gap was
seen closed by CATIA itself). Argument validated before CATIA is touched, and
the default call shape (one argument to `_sketch_open_ends`) is unchanged.

### Still not done, and why

* **P1-4 pocket `from_far_face`**: a real feature request, not a fix - it needs
  a new sketch plane at (far face - depth) plus the profile replayed onto it;
  not done this round.
* **P1-7 anchor prefilter**: measured - batching the distance calls into one
  CATScript via `SystemService.Evaluate` is SLOWER (2.4 s for 24 distances
  against 60 ms in Python), and there is no cheap per-edge geometry to prefilter
  on (an edge coordinate itself costs one SPA call); left as is.
* **P1-6 mixed-sign overcut**: unchanged - a per-sign budget needs per-edge
  volumes the batch path does not have.
* **P0-2 rect_pattern over a symmetric pocket**: could not be reproduced on a
  simplified shape; needs the report's own part.

**15 new tests · 2990 passed · 164 tools.**

## [0.3.195] — 2026-12-16 · a helix and a swept cut: the thread route the 162 tools lacked

P0-1 of the 2026-12-16 B32 report: the modelling task needed `F 螺旋线` (a helix)
and `F 扫掠切除 路径=上一个螺旋线` (a closed tooth profile swept along it) for
an M6×0.25 thread. Of the 162 tools, none could make a helix and none could
sweep an arbitrary closed profile along one - `catia_gsd_sweep` is a surface
sweep with no cut, `catia_solid_sweep_variable` sweeps circles/ellipses only,
`catia_surface_engrave` sweeps a circle as a groove. The screw came out as a
Ø6×192.75 rod: V +2.38 %, **area −21.21 %** against the spec.

### New tool · `catia_helix`

`HybridShapeFactory.AddNewHelix(axis, invertAxis, startPoint, pitch, height,
clockwise, startAngle, taperAngle, taperOutward)` — read from
`CATGSMIDLItfTypeLib.tlb` on B30 and measured the same day: R3, pitch 0.75,
height 4.5 (6 turns) gave a **113.1868 mm** curve = `sqrt((2πR)² + p²) × turns`.
The tool replies in the operation envelope, compares the measured length with
the analytic one (>1 % disagreement is named), and takes `pitch` OR `turns`
(never both), `axis`/`center`/`start_angle`, and handedness via
`clockwise`/`invert_axis`.

### New tool · `catia_sweep_cut`

Sweep a closed profile along a guide and subtract the solid: GSD sweep →
CloseSurface → boolean remove; the reply reports volume before → after and
warns when the cut removed nothing. Measured on B30: a 20×20×8 block (3200.0
mm³) with an R3 helix and a triangle profile → **3150.49 mm³** (−49.51).

Two measured facts shaped the interface:

* **Part Design Rib/Slot do NOT take a GSD centre curve here.** `AddNewSlot` /
  `AddNewRib` with a GSD line or helix answer `type mismatch`; the `*FromRef`
  variants answer `method failed`; a sketch centre curve works (rib +848.23,
  slot −848.23 on a 60×20×20 block). So the cut goes through the GSD sweep.
* **A multi-line sketch is not ONE curve.** A 3-line triangle sketch in
  `catia_gsd_sweep` fails `UpdateObject`; the same triangle built from 3D lines
  joined into one curve sweeps fine. `profile_points: [[x, y, z], ...]` builds
  the polygon and joins it for the caller; a single closed curve (circle /
  closed-spline sketch, GSD join) goes through `profile=`.

### Not fixed in this release, and why

* **P0-2 rect_pattern over a symmetric pocket**: a simplified reproduction
  (plate 54×20×4, symmetric pocket, rect_pattern ×5 spacing 3) cut correctly
  and reported −32 mm³; the failure needs the report's own part. The
  "added no material" warning with its two remedies already exists.
* **P0-3 several loops sharing a vertex → NO_MATERIAL**: the report's own
  workaround (54 separate pockets) is the geometrically safe route; an
  improved NO_MATERIAL diagnostic naming the disputed loops is not written.
* **P1-4 pocket `from_far_face`**, **P1-5 endpoint tolerance in
  close_sketch/pad/pocket**, **P1-7 anchor prefilter**: not done this round.
* **P1-6 mixed-sign overcut**: the reply already refuses to publish a ratio on
  a net of mixed signs and prints the per-edge readings on the retry path;
  budgeting per sign on the batch path needs per-edge volumes the batch does
  not have (one rebuild for the whole batch).
* **P2-9 fixed state**, **P2-8/10/11/12**: read-only `fixed` is the same
  missing constraint collection; the rest are documentation/UX notes.

**11 new tests · 2975 passed · 164 tools** (was 162).

## [0.3.194] — 2026-12-13 · one small profile fix no longer costs the whole sketch

0.3.193 made an arc redrawable from its record, which was one third of the
2026-12-13 report's P1-3. The other two thirds were still there, and they are
what actually cost the reporter nine calls for one small correction:

    删一条弧 → 重建失败 → 删失败 pad → CATIA 连带删掉草图 → 9 段轮廓整张重画

### A delete that takes a sketch now puts it back

`catia_delete_feature` compared the sketch list before and after the whole call,
and for every sketch that disappeared it re-creates it from the drawing record —
the same `rebuild_lost_sketch` the pad/pocket rollback path already used, now
able to replay arcs. The reply names what came back (`'P03_S4' -> 'P03_S4.1'`)
and, for a sketch with no record, names it as the one that has to be redrawn —
so the caller is never left guessing which profiles survived.

Two guards: the snapshot is taken after `document=` activation and after the
dry-run early return (a preview must not snapshot), and an unreadable list
before OR after the call produces no sentence at all — "every sketch was taken"
is a claim that must never be derived from a failed read.

### `catia_sketch_delete_element` can leave the consumers alone

New **`recompute`** (default true). With `false`, `part.UpdateObject(sketch)`
still runs — the sketch itself is rebuilt — but `part.Update()` is skipped, so
the features built on the profile stay stale instead of failing. That state is
exactly what a caller wants halfway through repairing a profile: remove the bad
arc, draw the replacement, then call `catia_update_part` once. The failed update
in between is what the report's cascade started from.

The reply says which of the two happened ("Features that consume this sketch
were NOT rebuilt"), so the volume in the same sentence is not read as the result
of an update that never ran.

The report's three suggestions for P1-3 are now all in: (i) the recompute
switch, (ii) a sketch taken by a delete or a rollback is rebuilt, (iii) the
record's supported kinds are stated and `arc` is among them.

7 new tests. **2964 passed**.

## [0.3.193] — 2026-12-13 · a half circle drawn to the other half, and six things the neighbours already knew

The 2026-12-13 B32 report built five parts and a 13-instance assembly until
every fingerprint closed (volume to 0.0011 %, area to 0.0001 %), and paid for
it with one silent geometry error and a fistful of asymmetry.

### P0-2 · a near-antipodal arc was drawn to the OTHER half, ignoring `direction`

Part 4's outline arc, given `direction="ccw"`, came out on the -80 side twice —
once as p1/p2, once as start_angle/end_angle; only `major=true` got the +100
side the report asked for. The two ends were 180.0677 deg apart — 0.07 of a
degree past half, which is what 6-decimal endpoints at R0.687 produce.

`HALF_CIRCLE_TOL` is 1e-6 rad (0.000057 deg). It existed for exactly this class
of problem (2026-11-23 report) but only covered float noise, so a 0.07-degree
overshoot fell into `sweep > pi + tol` and the short-arc rule flipped it. The
geometry was then wrong while every topology number agreed: 311.8439 mm3
against the reference 310.360153 (+0.478 %), 47 faces / 126 edges / 76
vertices identical to the reference. Only the volume could see it.

- New `DIRECTION_WINS_TOL` (0.5 deg): inside it the short-arc rule does not
  flip and `direction` decides. 0.5 deg covers 6-decimal rounding (0.006 deg at
  R0.69) and stays well under a sweep a caller would mean as "more than half"
  (the 2026-11-01 rule's own case is 4.39 deg past, and the 181-degree test).
- The reply now opens with **`HALF CIRCLE:`** for the whole band, names which
  half was drawn and the apex it bulges to, and says `major=true` is the other
  one — the condition in the first sentence, not the tail (report suggestion 2).
- 8 new tests on the report's own numbers; a 30-degree turn still flips, a
  181-degree ask still takes the short way.

### P1 items — each a tool that could not say what its neighbours could

- **P1-1** `catia_close_sketch` takes **`sketch_name`**: close a chosen sketch,
  not whatever is in edition. A name matching nothing is refused before
  anything closes. (It was asymmetric with `catia_create_sketch(name=...)`.)
- **P1-2** `catia_list_faces` takes **`document=`**, like get_inertia /
  measure_topology / get_bounding_box. It reads through
  `_target_part(document, activate=False)`, so the assembly stays active —
  previously the caller had to activate away and back to read one part's faces.
- **P1-3** an **arc is redrawn** from its record. The record has carried
  cx/cy/radius/start_rad/sweep_rad since 0.3.156 and an arc is drawn by the same
  `CreateCircle(cx, cy, r, start, end)` the drawer uses — so "it held a arc,
  which cannot be redrawn from a record" was false, and a 9-segment outline
  had to be redrawn by hand. An arc record MISSING start_rad is still refused.
- **P1-4** `list_features` reads **圆形阵列 / 环形阵列** as `circ_pattern`.
  This build words it 圆形, and the table knew only 圆周, so the two patterns in
  the report's tree came back `type="unknown"`, `catia_type=null`.
- **P1-5** `measure_topology`'s face census **infers a cone the way
  `list_faces` does**: `Face.Type` answers a bare "Face" for a chamfer's cone,
  so the census put 5 faces under `other:"Face"` while `list_faces` called them
  conical in the same document. Angle→cone, Radius→sphere, neither→torus, and
  the reply prints `inferred_kinds` so the word is attributed.
- **P2-1** `catia_circ_pattern` now **lists every instance's angle** and states
  in its schema that the default is CLOCKWISE, opposite the right-hand rule the
  axis name suggests (measured B30 2026-11-02). The default is not changed:
  models depend on it, and `reverse=true` is how a caller asks for the other.
- **P2-2** `catia_screenshot`'s `file_path` says to read the path the reply
  names — a `.png` request writes `.jpg`, and the example used `.png`.

### P0-1 · the constraint limit is now a predicate, not a paragraph

`catia_diagnose` publishes **`capabilities`**: `assembly_constraints`,
`fix_constraint`, `parametric_assembly` (all false here) with the measurement
named, plus `place_with: catia_set_component_transform`. Computed from
`_CAPABILITY_CEILINGS`, so the boolean and the evidence cannot drift.
`catia_new_product`'s schema now opens with the limit, because a caller that
never opens a product never saw the run-time paragraph.

### Not fixed, and why

- **assembly constraints**: `AddMonoEltCst` E_FAIL on every reachable route
  (fifth round now: B30 2026-10-23, twice 2026-11-19, B32 SP6 2026-12-13). The
  same call on a sketch succeeds, so the product collection is what refuses.
- **a half-thickness rim in one feature**: CATIA's whole-feature fillet does not
  build on B30; the report's own four radii all refused with 50/50 selected.
- **P2-3 chamfer Length / P2-4 a strictly-local fillet**: `Chamfer.Length` and
  `SecondLength` raise on B32 (already documented), and `minimal` propagation is
  the local setting CATIA offers — it still walks a smooth chain by design.

**29 new tests · 2957 passed · 162 tools.**

## [0.3.192] — 2026-12-12 · the batch reply was the one that stayed silent

Three things the "not fixed" list from 0.3.191 turned out to contain, found by
asking what value each of them actually had rather than accepting the label.

### The batch write never said `parameterised: false`

0.3.190 added it to the single-component reply. The 2026-12-12 B32 report wrote
all five instances through `placements=[...]` — the batch — so the reply it
actually read carried nothing about the delivery being placed rather than
constrained. Same for `transpose_risk`: the per-entry field was dropped by
`_apply_placements`, so the one call shape a spec table uses was the one that
stayed silent about a transposed table. Both are now on the batch: the flag at
the top, and a `transpose_risk` summary naming how many entries and the worst
gap, because a per-entry field in a 70-row reply is easy to read past.

### The half-thickness rim: what can and cannot be said

§3.4-2 asked for `all_edges_in_one_feature: false` and a half-thickness warning.
I first built a warning keyed on edge length (`edge <= 2R`) — then tested it
against the report's own part: its 1 mm plate has **no edge shorter than
2R = 1.0 mm** (the short ones are 2-10 mm), so the warning would never have
fired on the case that asked for it. A predicate that cannot fire on its own
example is the same defect as the 0.3.190 guard. It is removed, and the reason
is recorded in the code so it is not re-added.

What is real and now written down: `allow_overcut` is the parameter that gets
**part** of a half-thickness rim built — measured on this repo's own 1 mm / R0.5
plate, edge-by-edge retry built **12 of 50** edges (the >=10 mm ones) and
restored the volume to +0.20 %, while the 2-10 mm edges refused. It does not
close the rim in one feature, and lowering R does not help (the report measured
0.499 / 0.49 / 0.4 with 50 of 50 selected, all refused). That is now in
`allow_overcut`'s description, which previously said nothing about a rim at all.

`all_edges_in_one_feature` is still not added: the reply already says "one
feature per edge" in its first sentence and the description says CATIA's
whole-feature call does not build on B30. A third statement of the same fact
would give a boolean to check that cannot change.

6 new tests. **2933 passed**.

## [0.3.191] — 2026-12-12 · the guard that could not fail, and constraints that read as zero

Two things 0.3.190 either got wrong or left undone, both found by re-reading the
2026-12-12 reports and testing what the fix actually covered.

### The P2 guard was a guard that could not fail

0.3.190 added `test_no_tool_dispatch_returns_bare_text` and shipped it as "the
shared guard P2 asks for". It scanned each module's `execute` body for a
literal `return json.dumps(`. Almost every tool in this repo returns
`self._something()` instead, with the string built one call down, so the scan
matched exactly one line — in `planner.py`, which was exempted. **76 of the 162
tools answered success as bare text while that test passed.** A guard that
cannot fail is worse than no guard: it asserts the property holds.

It now follows the dispatch table to the method it returns and reads *that*
method's return shape. The 76 tools that predate the rule are pinned in a
baseline; a new tool has no entry, so any new one returning a bare string fails.
Stale baseline entries fail too, so the list cannot drift. Verified by
injecting a fake bare-text tool: the test named it and failed.

### `catia_list_constraints` reported zero constraints it could not read

On B30/B32 `Product.Connections('CATIAConstraints')` raises `方法 Connections
失败` — the report's §2.2 recorded exactly this — and the tool let it escape as
a bare COM_ERROR, which reads as "a bad name, check the session" about a build
where the collection does not exist. §2.4-2 asked for the read-only query; the
honest answer to one is "here they are" or "cannot read them on this build", and
those must not merge. It now returns `readable: false` and `count: null` (not
0 — "holds no constraint" is a claim it cannot make), with the reason. A real
empty collection still answers `readable: true, count: 0`.

1 new test, 1 updated. **2927 passed**.

## [0.3.190] — 2026-12-12 · the offline tool needed a session, and success had no `ok`

0.3.189 added `catia_relative_placement` with "literal poses need no CATIA" in
its schema and its release note, and twelve offline tests. All twelve passed.
On a machine with no CATIA the call still answered

    {"ok": false, "code": "COM_ERROR", "data": {"failure_stage": "connect"}}

because `CATIAMCPServer._execute_tool` runs `ensure_connected()` for every tool
that has not declared `NO_SESSION` — and every one of those twelve tests calls
`AssemblyTools.execute` directly, so none of them ever crossed that line. The
tests proved the algebra and said nothing about the server (2026-12-12 report,
P1). A capability advertised as session-free is only session-free if the gate
lets it through.

The same report's P2: the success reply was a bare json string, so
`structuredContent` was None and there was no `ok`, while every refusal arrived
as `{ok: false, code, message, data}`. `catia_face_loops` had exactly this
defect and 0.3.178 fixed it — but its guard names one tool, so the next new
tool repeated the mistake.

### Fixed

- **`AssemblyTools.NO_SESSION = {"catia_relative_placement"}`** — the literal
  path no longer crosses the gate at all. The component path (`basis`/`target`)
  has something to read from CATIA, so the tool connects **for itself** at that
  point, and a failure there is re-staged as `failure_stage: "connect"` rather
  than inheriting `execute` ("CATIA ran and the result was not what was asked"
  about a session that never opened).
- **`catia_relative_placement` answers in the operation envelope** —
  `{ok, code, tool, message, modified, data}`, the numbers under `data` exactly
  where a refusal puts them.
- A **server-level** test now calls `CATIAMCPServer._execute_tool` with a
  connection that refuses, so the literal path is proven to reach CATIA zero
  times and the success reply is proven to carry `ok` and `structuredContent`.
  A shared guard scans every module's `execute` for a bare `return json.dumps(`
  — the shape both defects shipped in — and exempts only `catia_run_plan`,
  which assembles its own envelope (a second test pins that it is one).

### Also from the same report (B32, §2.4 and §4)

- `catia_set_component_transform` now carries **`parameterised: false`** and a
  one-line reason in every single-component write. The delivered assembly is
  placed, not constrained: the instance moves and its neighbours do not.
  Discoverable before only from a separate refusal, and the reader had treated
  the assembly as parametric until then.
- A `transform_13` write now reports **`transpose_risk.differs_by_deg`** when
  the nine numbers would land differently read row-major — measured from the
  caller's own numbers. I03 comes out **9.25 deg** (it is near 180 deg about Y,
  and an exact 180 deg turn is its own transpose, so this is the weakest case
  in the table; the 0.242 deg quoted earlier is a different measurement — how
  far the local-Y image moves, not the rotation).

### Not fixed, and why

The report's two capability gaps are CATIA limits this server cannot lift:

- **assembly constraints** — `AddMonoEltCst` answers E_FAIL on every route this
  server can reach, fourth measurement round (last 2026-12-03, with `force`).
  The same call on a sketch succeeds, so the collection is what refuses; the
  tools already say UNAVAILABLE and `catia_new_product` says it on creation.
- **a half-thickness fillet in one feature** — CATIA's whole-feature fillet call
  does not build on B30 (measured on a 2-edge cylinder, a 12-edge rectangle and
  two polylines), so `catia_fillet` builds one feature per edge, and R = half
  the plate cannot be solved edge-by-edge. The report's own evidence agrees:
  `selected_count=50 / required_count=50` and FEATURE_CREATION_FAILED at four
  radii. Adding an `all_edges_in_one_feature: false` warning was considered and
  not added — the tool description already says "each edge becomes its own
  feature", and a second statement that cannot change would be noise.

11 new offline tests (1 tool-level on the literal path, 4 server-level through
the gate, 6 on the write reply). **2926 passed**.

## [0.3.189] — 2026-12-12 · where is this point in the *other* part's coordinates?

Fixing P05's assembly position took three rounds. In every round the instance
transform was faithful (read-back 2.9e-10 mm) and every shape number agreed:
volume, area, centre of gravity, even the revolution axis after 0.3.188. What
nobody could read was the one number that decided the outcome — **the disc
centre expressed in the lower jaw's local frame**. At Y = +0.1999 mm it is
buried in the board; at Y = -0.2788 mm it sits between the jaws. Both poses
report the same 13-tuple rotation and the same part geometry.

So that number was computed by hand, five times, in five throwaway scripts —
and every one was free to get it wrong in one of the three ways that were live
in those scripts: feeding CATIA's basis vectors as the maths matrix (a
transpose away), reading a metre translation as millimetres, or mixing up world
and part coordinates. The TXT author finally adopted exactly this reading as
the sole acceptance gate, which made it a permanent requirement, not a one-off.

### What is added

- New tool **`catia_relative_placement`**: the placement of one component in
  another's local frame, plus any point converted between world / basis /
  target coordinates. `basis` is the frame the answer is in, `target` the part
  being checked; the reply gives the target's origin in the basis frame, the
  relative rotation, and each point in all three frames. Both sides can also be
  literal poses (`reference_pose` / `target_pose`) with an explicit
  `translation_unit`, so a spec table can be checked without an open document.
- New module `catia_mcp/relative.py`: the pure algebra — `world_point`,
  `local_point`, `local_vector`, `relative_pose`, `point_distance_to_axis`,
  `axis_angle_deg`, and a `validate_pose` that checks orthonormality and
  determinant. It refuses an unsupported unit rather than guessing, and its
  docstring records the convention once: `P_world = rotation_rows · P_local + t`.
- The reply states the convention instead of trying to infer it. A transposed
  proper rotation is **still orthogonal with determinant +1**, so no check on
  a single matrix can tell the two readings apart; a test pins that down using
  I03, whose near-symmetry makes its own transpose differ by only 0.24 deg.

### Why this is not a duplicate of the existing tools

`catia_get_component_transform` reports each instance in **world** coordinates,
`catia_get_inertia` aggregates mass properties in world coordinates, and
`catia_measure_distance` returns one minimum distance between two elements.
None of them expresses a point in another part's frame or composes two poses —
which is what "is it seated between the jaws?" actually asks.

12 new offline tests, pinned to the B30 readings from the nail-clipper build
(Y = -0.2788 accepted / +0.1999 buried, 62.093 mm off the rivet axis, metre
translation conversion). **2915 passed**.

## [0.3.188] — 2026-12-12 · the part was revolved about the wrong axis, and the reply now says which

The nail clipper's P05 (a Ø8 x 5 ring with a Ø6.1 bore) was built on the zx
plane and revolved about the sketch's vertical - which on zx is **+X** - while
the drawing's bore is along **+Y**. Volume 60.6507, area 252.8765, centre of
gravity (0, 0, 0): every shape number matched the source to the last digit, the
assembly pose was the one the table gave, and the ring lay **crosswise** in the
clipper with its bore pointing out of the side of the boards.

Nothing that compares a pose against a direction can see that. The pose WAS the
direction asked for. Only the solid knows which way it is long, and the solid
answers through its inertia tensor.

### What the tool used to answer

- `catia_shaft`: "Shaft created: 360.0deg ... about the vertical axis of
  '草图.1'." True, and unactionable: on xy that is +Y, on yz +Z, on zx +X.
- `catia_get_inertia`: a 3x3 tensor and nothing that read it. A caller had to
  decompose it themselves to notice the axis was X.

### What is added

- `catia_get_inertia` publishes `principal_moments_kg_m2`,
  **`axis_of_revolution`** and `axis_of_revolution_note`. Two equal principal
  moments is the signature of a solid of revolution; the third eigenvector is
  the axis. Measured on B30: P05 reports **(0, 1, 0)** with a 0.000 % pair
  spread, P01's rivet reports (0, 0, 1) at 0.276 % (its crescent notch), the two
  boards report null at 3.99 %. `null` is an answer, and the note says which of
  the two nulls it was - a cube's three moments agree, a plate's do not pair up.
- `catia_shaft` and `catia_groove` now name the axis in **part coordinates**,
  read live from the sketch's own axis system: "the vertical axis of '草图.1',
  in part coordinates the line through (0.0000, 0.0000, 0.0000) along
  (+0.0000, +1.0000, +0.0000)". When that read fails the reply says less
  instead of guessing from the plane's name.
- New module `catia_mcp/tensor.py`: Jacobi eigen-decomposition of a symmetric
  3x3, the axis-of-revolution rule with its tolerance published as a number, and
  a one-sentence explanation. 17 new offline tests; **2903 passed**.

### The pose this exposed

The same build also showed the spec's I05 wrong rather than mine: it puts the
face the disc is supposed to rest on **3.778 mm below** I03's inclined face - so
it passes clean through the 1.607 mm plate, about 15 mm3 (24 %) of it inside the
board - and it is 6.016 deg off the Ø6.054 hole's axis and 3.008 deg off the
rivet's. Its own "coaxial, 0.0004 mm"
line is the minimum distance between two INFINITE lines - two axes 3 deg apart
meet 1.2 m away, so that number is ~0 for almost any pair. The disc was re-seated
by 3.7795 mm along the face normal (rotation unchanged) to the 0.001 mm the text
asks for. Assembly volume, area and envelope are unchanged; the centre of
gravity moves 0.068 mm away from the source's, which is that same displacement
carried by the source's own number.

## [0.3.187] — 2026-12-12 · eight arc rows that fit a circle only after one sign flips

The 2026-12-12 nail-clipper spec (TXT v2.6) was built end to end on B30 - five
parts, then the assembly at its five poses - and every arc row of its section
tables was checked against its own two ends and its own radius. Eight rows do not
fit any circle around the centre they print; all eight fit the printed radius
EXACTLY (to 1.2e-4 mm, the table's 0.001 mm rounding) once ONE coordinate's sign
is flipped: six in P02.S2 on v, two in P02.S3 on u. One table written against the
other sign from the points printed beside it, invisible until somebody does that
arithmetic.

### What the tool used to answer

`catia_sketch_profile` refuses such a row (`ARC_RADIUS_MISMATCH`) with two fixes:
"pass radius=<what one end says>" or "move the ends". Both change the shape. A
third reading keeps centre, radius, both ends AND the sweep - the mirrored centre
- and it was not named, so a caller working from a spec table had to find it by
hand eight times.

### What is added

- The refusal now tests the three mirrored centres and, when one fits, names it:
  `R40.000000 passes through BOTH ends around (-32.376, 41.140) - this centre
  with its v sign flipped, off by 0.000018 mm`. It is a different reading of the
  row, not a new shape.
- Segment-level `repair_centre: true` draws THAT arc, and the reply publishes the
  centre it used. It only has an effect when the given centre is already off by
  more than this build calls rounding, so a well-formed row can never be moved
  onto another circle by accident.
- The direction refusal (`ARC_DIRECTION_REVERSED`) now names, per segment, the
  direction that gives the minor arc, and says plainly that `"major": true` is
  the OTHER answer. The nail-clipper table had exactly one such row (P02.S1,
  segment 9, written `cw` where the 51 deg arc is `ccw`); the old text led with
  `"major": true`, which draws the 309 deg arc - the opposite repair.

Measured on B30: the P02 plan contour sent with its six printed centres and
`repair_centre: true` pads to 30547.81 mm3, section **763.6953 mm2**, against
763.69 from the same contour repaired outside the tool. Different route, same
number.

### The build that found it (numbers)

| | source | built on B30 | delta |
|---|---|---|---|
| P01 rivet | 380.954 / 382.054 | 381.010 / 382.143 | +0.015 % / +0.02 % |
| P02 lever | 629.411 / 1584.040 | 630.657 / 1588.020 | +0.20 % / +0.25 % |
| P03 lower board | 1170.350 / 2237.180 | 1166.796 / 2236.408 | -0.30 % / -0.03 % |
| P04 upper board | 1157.580 / 2227.030 | 1159.244 / 2227.959 | +0.14 % / +0.04 % |
| P05 nail file | 61.271 / 253.042 | 60.651 / 252.877 | -1.01 % / -0.07 % |
| P06 assembly | 3399.566, COG (-49.510,-35.613,122.841) | 3398.358, COG (-49.504,-35.616,122.912) | -0.04 %, COG 0.071 mm |

The assembly's five poses were fed as appendix D's row-major 13-tuples through
`rotation_rows` (convention 'matrix', translation in mm): read back
`max_deviation` **4.97e-10 mm**, tight box 18.7076 x 55.3232 x 74.9025 mm against
18.708 x 55.311 x 74.912. P05 is 1 % light because the source's 61.271 mm3 carries
a 1 mm2 residual r=4 cylinder - its own face census calls it a degenerate
cylinder - which an exact R1.2 full radius does not have; the round is R1.2 in
both.

Two more spec defects are pinned here rather than papered over: P02.S2 lists 12
rows for 13 points (the closing edge R13->R1 is missing, and the outline stops
3.576 mm short without it), and the P02 lever's R0.5-on-every-edge fillet is
refused by the over-cut guard on a 1 mm plate because a named edge's fillet
propagates along the whole tangent chain; `allow_overcut: true` (or
`overcut_budget_mm3`) is the parameter for it, and the fillets it left behind
brought the lever to +0.20 % of the source.

Tool count unchanged at 161. Tests: 2886 (6 new, offline).

## [0.3.186] — 2026-12-12 · the placements were fine; the unit was not readable

The 2026-12-12 report says the assembly centre of gravity and the assembly box
lose each instance's translation and rotation, with numbers from five instances. It
does not reproduce on 0.3.185, and the measurement says why.

### What was measured

A 20 x 10 x 4 block, local COG (10, 5, 2), placed at O = (-50, -40, 140) with a
30 degree rotation about Z - the report's own recipe, minus its particular part
shapes:

    instance COG    (-43.8397, -30.6699, 142.0)   = O + R*g, to 1e-4
    instance box    (-55.0000, -40.0000, 140.0)
                 .. (-32.6795, -21.3397, 144.0)
    spans           22.3205 x 18.6603 x 4.0       = 20cos30+10sin30, 20sin30+10cos30
    assembly COG    (-16.9199, -12.8349, 72.0)     = the volume-weighted mean
    assembly box    (-55, -40, 0) .. (20, 10, 144) = the union of both instances

0.3.184's verification could not have found either defect even if it were there:
it used an IDENTITY rotation, where `R*g + O`, `R*g` and `g + O` are the same
number. That is stated here because it is the same mistake as 0.3.184's wrong
sample for the fillet: a test that cannot distinguish the answers.

### What the report's numbers do say

Its P05 instance has a local COG of (0, 0, 0) and came back at
(-0.0527, -0.0378, 0.0855) - its own origin divided by 1000, exactly. Every other
number in that report follows from the same factor, including the "1 mm
resolution" of `catia_list_components.position` (three decimals of a
metre-valued number). So its `Position` was in METRES: CATIA expresses Position in
the session's length unit, a global option.

On B30 the same read gives millimetres: writing (-50, -40, 140) into a
component's Position and reading the twelve components back returns exactly
(-50, -40, 140).

### What can and cannot be done about it

The option is NOT readable: `app.SettingControllers.Count` answers 84 but
`Item(i)` raises for every index, and `Document` / `Part` / `Product` /
`Application` expose no unit attribute (probed 2026-12-12). So the unit is a
caller statement, and this release gives it one:

* `catia_get_inertia(position_unit="mm"|"cm"|"m")` and the same on
  `catia_get_bounding_box`. One table (`catia_mcp/units.py`), applied once per
  row to that row's own translation - never to the inherited one, which would
  compound it down a nested assembly.
* every instance now publishes `placement_mm`, so a caller can check the
  composition itself instead of trusting the COG: `center_of_gravity_mm - this`
  is the rotated local offset and cannot be longer than the part's own
  half-diagonal.
* `placement_scale` with `verdict: "SUSPECT_UNIT"` when every instance sits
  within 5 % of the largest part's size of the origin while their placements
  differ - the shape of a unit mix, and not of an assembly. Measured: the
  report's proportions (0.152 mm placements against 9.28 mm parts) trip it; a
  legitimate 1.5 mm spacing on the same parts does not. The number is never
  withheld on the strength of the warning.
* `catia_list_components.position` now prints NINE decimals instead of three,
  and the reply says which unit the numbers are in (report §6.2 - 4-decimal
  metre readings are 0.1 mm readings).

Measured on B30 2026-12-12 (`scripts/b30_v0565`, 9/9): the default path is
unchanged and exact; `position_unit='m'` multiplies every placement by 1000
(-50, -40, 140 becomes -50000, -40000, 140000) on both routes, with the geometry
left in millimetres as it is; the unit-shaped assembly answers `SUSPECT_UNIT`
with the remedy in the sentence; a 1.5 mm-spaced assembly gets no warning.

Report §6.1 (two transform paths disagreeing by 1000) was closed in 0.3.184 and
is re-checked here: both routes land at 147.2638 mm, and the reply publishes
`translation_mm` and `translation_unit_used` rather than the old wording.

Tests: 2880 (9 new, offline). Tool count unchanged at 161.

## [0.3.185] — 2026-12-12 · one refused edge was throwing away the whole fillet

0.3.184 closed the 2026-12-11 report's P1-1 with a measurement of the wrong
sample: it built the eight LONG rim edges of a 1 mm plate and called the case
done. The report's part has short edges and a tangent seam, and the sample had
neither. Re-measured here, and the answer is not "CATIA cannot".

### The reproducer 0.3.184 was missing

A stadium plate (two 40 mm lines, two R10 arcs) 1 mm thick, R0.5 = half the
thickness, on all twelve edges, answered **0/12**:

    AddObjectToFillet failed on CATIAConstRadEdgeFillet
    倒圆角.1 left in the tree, effects.modified true

With the guard OFF it still answered 0/12, so the over-cut check was not the
cause. Building the same twelve BY HAND, adding one reference at a time and
recording each answer:

    Edge.2 accepted  Edge.3 accepted  Edge.4 REFUSED  Edge.5 accepted
    Edge.6 accepted  Edge.7 REFUSED   Edge.8 accepted  Edge.9 accepted
    Edge.10 REFUSED  Edge.11 accepted  Edge.12 REFUSED
    -> 8 accepted, UpdateObject ok, volume 714.1593 -> 703.2006, 10 faces

The four refused are the 1 mm tangent-seam edges - the round started on an arc
runs along the chain and already covers them, so there is nothing left to add.
**One refused reference was aborting the whole feature**, and the batch then fell
back to one feature per edge - which on a thin plate is the one shape the report
already proved cannot work.

### The fix

`build_all` now accumulates tolerantly: a reference CATIA refuses is skipped and
recorded, the feature still updates with the rest, and the reply says how many
edges were covered that way and which ones. `strict` no longer refuses a
shortfall that is fully explained by those: the ring IS rounded, so re-sending the
call is the one thing a caller must not do (a second fillet on a covered edge
fails and takes the tree with it).

Measured on B30 2026-12-12 (`scripts/b30_v0562`, 18/18):

    stadium, 1 mm, R0.5, 12 edges    0/12 before  ->  8/12, 703.2006 mm3
    the removal against the estimate 10.9587 vs 11.0340 = 0.99x
    box, 1 mm, R0.5, 12 edges        787.2198, unchanged
    84-edge comb, 1 mm, R0.5         759.4578, unchanged
    30 mm block, R3, four edges      10 faces, one feature, unchanged
    R2.0 on a 1 mm plate             still REFUSED (PARTIAL_EDGES_FAILED)

The 0.99x is the point: the geometry never accepted the 3.29x/17.06x the report's
per-edge retry reported, because those compared a chain's removal against one
edge's own allowance. One feature is measured against the sum.

### P2-1 · "fixed" is unreadable, and now says so with evidence

Measured again: `Product.IsFixed`, `Move.IsFixed`, `Move.Movable`, `Move.Pose`
all raise, and so does `Product.Connections("CATIAConstraints")` (方法 Connections
失败) - the constraint collection that IS the fix cannot be reached, which is the
same missing capability as `AddMonoEltCst` E_FAIL. `fixed` therefore stays null.
What is now published is the evidence the report asked for instead:
`fixed_evidence.first_child_index/name`, with the sentence that this is the tree
position and not a reading of the fix state. That comparison - the name against
the instance you inserted first - is the verification this build allows, and it is
the one the reporter had to do by rebuilding the assembly.

### P2-2 · a sketch delete tries two handles and quotes both errors

The shipped route is `Selection.Add(<sketch object>)` then `Delete`. The
reporter's unconsumed sketch refused it with the sketch NOT in edit mode, and
every retry of that route failed the same way. A `Reference` is a different thing
to hand the selection, so that is tried before refusing, and both COM errors go
into the reply in full instead of the first 160 characters. Measured on B30: an
unconsumed sketch still deletes in one call, and the retry is invisible when the
first handle works.

Tests: 2871 (5 new, offline, on a fake feature). Tool count unchanged at 161.

## [0.3.184] — 2026-12-12 · four things that were true only when nobody checked

The 2026-12-11 report (0.3.177) sent nine items. Two of them - the assembly
centre of gravity and the assembly box losing each instance's translation - were
already fixed by the time it arrived, and this release verifies that on B30
rather than assuming it. Three were real bugs and are closed here. One is closed
to the point the shipped guard allows, and it is named at the end.

### P0-3 · the declared unit was honoured on exactly one path

`translation_unit` was read inside `_from_transform_13` and nowhere else, so the
same numbers through `rotation_rows` / `position_components` were written raw.
CATIA's `Position` is in MILLIMETRES - measured on B30 by writing 20 into the
twelfth number and watching a 20 mm cube's world box land at x 20..40, not
20 000 - so metres declared with `translation_unit='m'` on the `rotation_rows`
path were written as millimetres, 1000x too close, and the reply said
`matches_request: true` because it compares CATIA's read-back with the numbers it
had just written.

Every path now converts once, through the same table, and the reply publishes
what CATIA actually holds:

    translation: [0.1472638, 0, 0] + translation_unit='m'
      before: written 0.147 mm        after: translation_mm [147.2638, 0, 0]
    rotation_rows + translation=[147.2638, 0, 0] (mm, no unit)
      -> 147.2638 mm before and after; both paths agree on B30

A 1000x is still self-consistent, so `matches_request` cannot catch it. It is now
`scale_check`, measured against the rest of the assembly: an instance more than
100x the median of its siblings (or alone past 1000 mm while every sibling sits
at the origin) gets `verdict: "SCALE_SUSPECT"` plus the two distances. Measured:
`translation_mm` 147263.8 against a sibling at 0 -> `SCALE_SUSPECT`, where the
same call used to answer `matches_request: true`.

### P1-2 · `effects.modified` was an assertion, and it was wrong

The report's third attempt answered `done: 0`, `effects.modified: false` - and
left a `倒圆角.1` in the tree with the edge table shredded, so the caller retried
on a part it had been told was untouched. The flag is now read off the spec tree:
whatever feature this call left behind makes it true, and those features are
named in `data.features_left`. Measured on a 1 mm plate, R2.0 on twelve edges:
`PARTIAL_EDGES_FAILED`, `modified: true`, `features_left` naming four fillets -
the exact shape of the report's case.

### P1-3 · interpolation points are not the curve

`catia_sketch_spline` now takes `max_segment_mm`: it samples the natural cubic
spline through the given points at that spacing before drawing, and reports how
many points went in and how many came out. `catia_mcp/interpolate.py` is the
arithmetic (chord-length parametrisation, natural end conditions, ends preserved
so a closed outline still closes), 7 offline tests. The report measured +10.9 %
volume with every topology count correct; its own workaround - 1.2 mm sampling -
came to -0.211 %.

### P2-3 / P2-4 · two numbers that pointed at the wrong thing

- The constraint path was found by constraint name alone, and every sketch in a
  part names its radius constraint `半径.1`, so the reply published the PREVIOUS
  sketch's path (`M05_bodyring` while drawing in `M05_core`). A path that names
  the active sketch now wins; with none, the LAST match is returned instead of
  the first, because CATIA appends parameters in creation order.
- A part with no material still answered `mass_from_material_kg` (CATIA assumes
  1000 kg/m3), so a 380.95 mm3 solid read 0.000381 kg. The reply now publishes
  `density_implied_kg_m3` and, when it is 1000, says in one sentence that the
  mass and the matrix are volume x 1000 rather than a material property.

### P1-1 · a 1 mm plate at R = half thickness: what builds, and what does not

Measured on B30 2026-12-12 (`scripts/b30_v0555`): the eight rim edges of a
40 x 20 x 1 plate at R0.5 in ONE feature build on this build - 800.0000 mm3
becomes 787.2198 against an analytic 787.124, 10 faces, with the over-cut guard
on and off. So "R = half thickness cannot be built" is not the rule.

What the report hit is the other half of its own analysis: short edges (0.89..4.62
mm) plus a tangent chain CATIA takes at the seam (15.19 mm), which the per-edge
budget `(1 - pi/4) R^2 L` cannot cover, so the guard rolls back rounds that are
geometrically right. Reproducing that needs its shaped profile - eight straight
rim edges are not it - and weakening the guard blind would give up the 8.57x
runaway case it was built for. What is closed here is the reporting: a failed
edge now carries its length, the reason, and a classified hint
(`data.rejected_detail`), instead of forty of them sharing one
`UpdateObject 失败` line. `rejected_reasons` keeps its 0.3.175 dict shape.

Two items are NOT touched: `catia_list_components.fixed` (still null - the
"first inserted component is fixed" rule is CATIA's, and no read gives it), and
`catia_delete_feature` on a sketch no feature consumed. Both are refused with a
named reason rather than guessed at.

Tests: 2866 (7 new, offline). Tool count unchanged at 161.

## [0.3.183] — 2026-12-12 · the 0.195 mm the mesh was hiding

0.3.182 refused the wheel's `+x` and told the caller the part's 644.64 could not
be proved. That conclusion was wrong, and the error was in the diagnosis, not in
the refusal: the distance operator is not broken, it is broken FAR AWAY. Both
measurements that condemned it asked from metres out (a plane 8 mm clear reading
a 0.0 gap, a point at x=600 reading 200.0). One line in the same log did not fit
and was not followed up - a point at (322.4, 0, 0) answering 0.090129, a
near-field distance, and a plausible one.

Measured on B30 2026-12-12 (`scripts/b30_v0548`): within a millimetre of the
surface the operator is EXACT. Ten probes at 0.1 mm steps along +x, from a point
0.2 mm inside to 0.8 mm outside, give x - gap constant to 0.0003 mm with slope
1.000457. The far field answers a surface at 400; the near field answers the
surface that is there.

So the extreme is reachable after all - by reading near and walking ALONG the
surface instead of reading far and subtracting:

* the mesh says where to stand (its own extreme vertices are on the surface);
* a probe stands 0.4 mm outside and moves over the two cross axes, maximising
  `along - distance`, which is the surface's own coordinate on the meridian under
  it;
* a compass search climbs that score with a coarse first step and halves it, and
  its budget is capped (a probe costs ~110 ms on a 593-face solid).

`catia_get_extreme_point` runs it on every axis the far-field route refuses or
fails, so a part that used to be refused now answers:

    wheel +x, plane-gap route   400.000000  (refused: 77.875 mm outside the mesh)
    wheel +x, near-field walk   322.319999  bracket 0.000002  design 322.320000
    mesh side                   322.125000  -> the tessellation was 0.195 mm short
    wheel axis='all'            x 644.639999, y 335.920000, z 644.639988
    block at the origin         20 x 20 x 20, plane route on all six sides
    R10 cylinder                +x = 10.000000, plane route

The walk costs 214 probes and 27 s per axis on that wheel, and 983 probes /
127 s for the six-axis call (measured) - which is why the mesh, not the walk,
decides where to start, and why the reply publishes
`probes`, `resolution_mm` and the measured `bracket_mm` instead of calling the
answer exact by assertion. The bracket is the score at the four neighbouring grid
points: on the wheel that is 0.000002 mm for a 0.02 mm grid, which is what makes a
coarse walk publishable.

Three corrections to 0.3.182's own release notes, stated here rather than
quietly dropped:

* "the 644.64 cannot be proved" - false; it is 322.319999 per side, and the walk
  gets it.
* "-x answered -322.320000, which is the design value" - that reading was right
  and its reason was not: same operator, same part, one axis 78 mm out and one
  axis 0.195 mm out. The check keeps the second because it is inside the chording
  allowance, not because the route is trustworthy.
* the refusal itself was correct and stays: 400.000000 must never be published.

Tests: 2859 (9 new, offline, on an analytic peak). Tool count unchanged at 161.

## [0.3.182] — 2026-12-11 · the extreme that was 78 mm wrong

`catia_get_extreme_point` read an extreme by placing a datum plane outside the
solid and subtracting the gap SPAWorkbench's plane-to-solid distance reported.
Two plane positions were used, their agreement was printed as the proof, and the
number was published with `proved: true`.

That proof was never a proof. Agreement between two readings says the OPERATOR IS
CONSISTENT, not that it is right: a distance solver answering the wrong surface
answers it with slope 1, so every reading agrees and every reading is wrong. On
the 2026-12-11 report's own wheel (`shina.CATPart`) this is what it did:

    plane at x=330.0            0.0 mm gap      the solid ends at 322.32
    plane at x=400.0            0.0 mm gap      idem
    plane at x=401.0            1.0 mm gap      idem
    point at (600, 0, 0)        200.0 mm        idem (the real gap is 277.7)

So the operator answered as if the surface sat at x = 400. The tool reported
`+x = 400.000000`, as PROVED, for a part whose STL mesh ends at 322.125 and whose
design figure is 322.32 — 77.9 mm too large — while refusing `+y/-y/+z/-z` for
that same operator's sake. The report (Q7) had asked for a route that could prove
644.64; what it got was a number that could not be true, flagged as exact.

Every claim is now put against the STL mesh before any of it is published
(`catia_mcp/envelope.py`, pure arithmetic, 10 offline tests). The mesh tessellates
the surface, so its box differs from the real box by the chord sag and nothing
else — measured at 0.47–1.52 % of the extent across this project's parts — and a
claim further out than twice that sag is not an extreme of this solid:

    +x claimed 400.000000, mesh 322.125
      -> 77.875 mm out, 4.0x the 19.328 mm allowance (0.015 x 2 x 644.25)
      -> EXTREME_CONTRADICTED, with the mesh box and the excess as data
    -x answered -322.320000  ->  kept: 0.195 mm out, inside the allowance

The check is one-sided on purpose. The exported mesh covers every VISIBLE element
of the document, so extra geometry can only make the box larger — which makes the
outward test more permissive (it can never refuse a correct claim) and makes an
inward test meaningless, so a claim inside the box is flagged, not refused.

Measured on B30 2026-12-11 (`scripts/b30_v0547`, 8/8):

* the wheel's `+x` is refused, naming 400.000000 / 77.875000 mm / 4.0x;
* the wheel's `axis='all'` refuses `+x` and KEEPS `-x = -322.320000`, which is
  the design value — the side that answers honestly still answers;
* a 20 mm block at the origin still returns its exact 20 x 20 x 20 box, proved,
  with `cross_checked_against_mesh.verdict = all_consistent`;
* an R10 cylinder still returns `+x = 10.000000`, unchanged.

Cost: one STL export per call (814 ms on the 593-face wheel, ~200 ms on a block).
The tool's description now says what the check is, and its `how` field no longer
claims that two agreeing planes prove anything.

## [0.3.181] — 2026-12-11 · the wall around a profile, and a plan that carries a selector

The last item of the 2026-12-11 report that still had to be computed OUTSIDE this
server. Its `RevolutionThin` rim was an open 17-segment section with a 3 mm wall,
and the wall came from a Python script (`build/offset_s01.py`) that re-derived
every arc's endpoint along its radius, inserted R3 transitions at the convex
corners, and deleted the one R3 arc that degenerated at exactly R = t.

**`catia_sketch_profile(offset={"distance": t, "side": "left"|"right"})`** does
that in one call, before drawing anything, and every rule is arithmetic:

* an arc stays CONCENTRIC — R becomes R -/+ t about the SAME centre. A translated
  arc touches the original at one point and drifts everywhere else, so a wall
  built from it is thin at the ends and thick in the middle;
* a corner is MITRED where the wall turns toward the offset side and ROUNDED with
  an arc of radius t about the corner where it turns away. Erosion of a corner is
  sharp and dilation is round; the wrong one of the two moves the area by
  t^2(1 - pi/4) per 90 degree corner, which is 1.9314 mm2 at t = 3;
* an arc with R - t <= 0 COLLAPSES, and its two neighbours are intersected —
  their offsets both pass through the arc's own centre, so the intersection is
  exactly where the sharp corner belongs. That is the report's R3 in a 3 mm wall;
* the open chain becomes one closed outline: +t forward, cap, -t backward, cap.
  n in gives 2n+2 out before degeneracy; with one arc collapsed on one side, 7.

Measured on B30 2026-12-11 (`scripts/b30_v0539`, 18/18), and the first case is
the anchor because its solid has a closed form and no corners at all:

    wall around the vertical line x=20, y=0..30, 3 mm, revolved about the V axis
      1 segment in, 4 out, area 180.0000 mm2
      measured 22619.4671 mm3  =  pi * 30 * (23^2 - 17^2)  = 22619.4671  (0.0000 %)

    an L section (20,0)-(20,10)-(30,10): 2 segments in, 7 out
      area 118.0686 = 2*3*20 - 9*(1 - pi/4)     (the round corner, to the digit)
      revolved 16580.5197 mm3, Pappus 16580.5197  (0.0000 %)

    the same with an R3 arc tangent at both ends (the report's degeneracy)
      3 segments in, 7 out — the arc survives on one side as R6 and vanishes on
      the other; segment 2 is NAMED in the reply as the one that collapsed
      area 148.2743 = 2*3*24.712, revolved 21729.2006 = its Pappus (0.0000 %)

Every reply also prints the band's bounding box and the Pappus volume about BOTH
sketch axes (2*pi*first moment of the area), so a revolve is checked against
arithmetic instead of against the source file. A band that straddles an axis says
so - the number there is arithmetic on a region the axis cuts.

REFUSED, before the first element is drawn, with the sketch left empty (measured
1 -> 1 element):

* `OFFSET_OVERRUNS_PROFILE` — the wall is thicker than the space it has. Measured
  on a 2 mm slot with a 3 mm wall: the two inner offsets run out through each
  other and the rejoined outline is still a simple polygon, so the self-crossing
  check cannot see it. The check that can is offset-versus-profile, and it names
  the point: (17.7639, 0.0000);
* `OFFSET_ARC_COLLAPSES` — an R3 arc asked for a 5 mm offset would pass through
  its own centre (offset radius -2). Refuses with both radii;
* `OFFSET_CLOSED_PROFILE` — a closed profile would give two loops with no caps,
  and where the inner one runs out of room the offset has to be trimmed against
  itself, which is a planar boolean this build has not got.

**A geometric selector really does survive `catia_run_plan`** (the claim 0.3.180
put in its notes without a plan to back it). The plan validator only checks
TOP-LEVEL argument names, so a selector inside an array is never inspected -
"should pass" was not "passes". Measured (`scripts/b30_v0540`, 8/8) on a 40x20x10
plate with a D10 through hole (7214.6018 mm3):

    plan: shell, faces_to_remove = [{"type": "cylindrical", "radius": 5.0}]
      PLAN_OK, 7214.6018 -> 4229.8407, "Selected by geometry" in the reply
    same plan with radius 99   -> step STEP_FAILED / SELECTOR_NO_MATCH, volume
                                 7214.6018 unchanged
    same plan with {"type": "planar"} -> STEP_FAILED / SELECTOR_AMBIGUOUS,
                                 volume unchanged

NOT done: a `thin` keyword on `catia_shaft`. A shaft CONSUMES the sketch it is
given, so building the wall inside it would have to create a second sketch, draw
into it and leave the section nobody wants in the tree. The schema says so and
names the two-call route, which keeps one sketch and one volume check.

## [0.3.180] — 2026-12-11 · the refusal that had no control group

0.3.179 said a pad has no up-to-last on this build, and refused `through_all`
with a measured distance instead. That conclusion was WRONG, and the probe that
produced it is the reason: it padded toward AIR (a sketch on a plate's bottom
face, sweeping away from the material), where every limit mode builds nothing.
The 2026-12-11 report supplied the missing cell — a pad in air pointing at a
CURVED face — and that cell answers:

    R20 cylinder 40 mm long; 10x10 profile 40 mm away on PlaneYZ; pad reverse
      LimitMode 0 (blind)        +100.0000   (the 1 mm dimension)
      LimitMode 1 (up_to_next)   +2021.0331  analytic 2021.0337 - the prism
                                             TRIMMED by the cylinder's surface
      LimitMode 2 (up_to_last)   +2021.0331  the same; through would be 5978.9669
      LimitMode 5 (up_thru_next) +2021.0331  the same
      the same sketch the other way round (material behind it): +2021.0331 -
        the mode goes to the FACE, not to the direction sign.

So `catia_pad(through_all=true)` is now an alias of
`limit_mode="up_to_next"`: one node, an end face that follows a curved wall,
no second body and no boolean. Measured through the product path
(`scripts/b30_v0535`, 9/9): +2021.0331 on the cylinder, +100.0000 for the blind
control, and the 2026-12-06 rod case (pad pointed at air) still refused with
`THROUGH_ALL_NO_MATERIAL` and both distances printed, volume unchanged.

**`limit_mode="up_to_plane"`** stops on a main datum plane through
`Limit.LimitingElement` — the member is NOT `Support` (PartTypeLib.tlb's Limit
holds LimitMode / Dimension / LimitingElement, and `.Support` raises). Measured:
a pad from z=40 to PlaneXY added exactly +3000.0000, crossing a plate that ends
at z=10. `up_to_surface` is refused by name: the same property accepts a face
reference and then fails the update. `up_to_last` / `up_thru_next` are refused
with the three numbers above, because they answer the first face too.

**The face census no longer has an "other" bucket** (report Q4). `Face.Type`
says plain "Face" for a cone, a torus and a sphere, and the Measurable splits
them: a cone answers `Angle 360.0` with Radius raising, a sphere answers
`Radius 20.0` with Angle raising, a fillet's torus raises on both. `catia_list_
faces(group_by="radius")` now buckets planar / cylindrical r=… / conical /
spherical / toroidal, each with `evidence` and `inferred` — the last three are
INFERRED, and the note says so. Measured on a filleted rim: `{planar: 2,
cylindrical r=20: 1, toroidal: 1}` with the torus carrying
"Face.Type=Face, neither Radius nor Angle reads".

**`catia_shell(faces_to_remove=…)` takes geometric selectors** (report Q3):
`{"type": "cylinder", "radius": 113.85}`, `{"type": "plane", "axis": "y",
"offset": 5.35}`, `{"type": "cone"}`, `"match": "all"`, tolerances that scale
with the radius. An index is what the report's own part answered differently on
two build paths (Face.3 then Face.8), and a wrong index opens a different face
with no error. Measured: `{"type":"cylinder","radius":5.0}` resolved to Face.8
and the shell removed it (23137.35 -> 11520.31 mm3); `{"type":"planar"}` refused
as SELECTOR_AMBIGUOUS naming 12 matches; r=99 refused as SELECTOR_NO_MATCH.

**An arc's direction is refused only when the caller stated one** (report Q5).
0.3.179 refused any arc whose short-arc rule reversed it, including the ones
where `direction` was omitted and the default (ccw) was the only thing being
contradicted — 5 of 18 segments in the report's S06, and not one element drawn.
`direction_given` now gates the refusal; the short arc is drawn silently when no
direction was given, and a STATED direction that cannot be drawn still fails
with `ARC_DIRECTION_REVERSED`.

**`catia_circ_pattern(feature_names=[…])`** patterns several seeds in one call
(report Q6). One node per seed, said out loud: CATIA's single-node form
(`AddNewCircPatternofList`) takes a Knowledgeware `List`, and this build exposes
no way to create one — the List interface is in KweTypeLib with Add/Item/Count
and no co-class, `Dispatch("List")` fails, and a Python tuple is rejected with
"The Python instance can not be converted to a COM object". Measured: two seeds
-> 2 nodes, volume 16848.23 -> 19392.92.

**Two dead ends got answers** (report Q7): `catia_get_bounding_box(
method="vertices")` on a fully curved solid now falls back to the mesh with
`bounds_code="vertices_unavailable_mesh_used"` and says it in the first
sentence, instead of UNSUPPORTED_CAPABILITY; `catia_get_extreme_point(
axis="all")` keeps the axes that answered and names the ones that did not
(measured on a body 500 mm off the datum: +z/-z answered, +x/-x/+y/-y did not,
and no box is claimed).

**`catia_delete_feature(close_first=true)`** closes the sketch this session is
editing and deletes it in one call (report Q8), and the reply says the editing
session ended.

NOT done, and why: the curve offset / thin-walled revolve (report Q2). An
offset of a closed profile with arcs needs arc-arc intersection, mitered joins
and the degenerate case (r <= t) handled, and a wrong offset builds a wrong
solid without any error — it needs its own version with volume checks against
the report's own 563 238.2 / 563 200 mm3 (+0.007 %) arithmetic, not a paragraph
at the end of this one.

## [0.3.179] — 2026-12-06 · the arc that was reported too late, and the height that was left to be guessed

Two routes from the 2026-12-06 report that ended in wrong geometry without an
error: a profile drawn half a turn the wrong way, and a boss whose length the
source table did not give.

**P0 — a reversed arc is refused before anything is drawn, not reported after.**
From p1 (10,0) to p2 (0,10), `direction: "cw"` is the 270 degree way round, and
the rule this tool shares with `catia_sketch_arc` takes the short way (<= 180
deg) unless the segment says `major: true`. 0.3.178 printed that for every arc
("1 of 7 arc(s) were drawn on the OTHER side") at the end of a long reply; the
report's part came out with 7 such arcs, a 654.6 mm2 profile measured 458, and
the 1512.6 mm3 part measured 1024 (-34 %) — the reversal was in the reply the
whole time. The call now fails with `ARC_DIRECTION_REVERSED` BEFORE the first
element is drawn, names each segment, and gives the `"major": true` that keeps
it; `allow_reversed_arcs=true` is the way to ask for the short arc deliberately,
and that path still reports every sweep. Measured on B30: the refusal leaves the
sketch at 1 element (the absolute axis alone), `major: true` draws it, and a
1 mm pad on that profile is **285.6194 mm3 — the major-arc area (285.6194
analytic), not the 28.5398 short one**. A cw arc that is already the short way
(10 -> 250 deg) is not refused.

**P1 — `catia_pad(through_all)` is still refused, and now measures the number it
was leaving to the caller.** A pad has no up-to-last on this build
(`LimitMode=2` builds no material at any dimension and reads back 2). 0.3.179
first shipped "pad the measured distance" with a post-build extent check, and
that check cannot fire: the height IS the distance to the extreme, so the pad
ends ON it and the extent never grows. The case it was meant to catch is the
body whose far side steps — a 5 mm face under the profile while another region
reaches 15 mm — where a 15 mm pad ends in air and the extent still reads 15.
Local-face measurement does not exist on this build, so the keyword refuses and
reports the distance it can measure, ready to pass as `height=`. Measured on B30
(30x30x10 plate, 9000 mm3): sketch at z=0 -> **10.000000 mm** in
`data.measured_mm`; at z=5 -> 5.000000; at z=20 -> `THROUGH_ALL_NO_MATERIAL`
naming both sides (-10 / 30). Nothing is created: volume 10000.0000 before and
after. Control that the unit is right: `direction: "reverse", height: 10` on the
z=0 sketch adds **+1000.0000**.

**P3 — a failed placement gets the first sentence.** A batch answered
`failed: 1` and listed the entry, but the reporter read a 16-instance table whose
centroid was 10.7 mm off and had to suspect on their own which occurrence never
moved. The note now starts with "N of M placement(s) DID NOT MOVE: <names>",
plus `data.failed_components`.

## [0.3.178] — 2026-12-06 · the read that was outside the try, and the direction nothing reported

Two reports, both about the last release's own deliverable.

**P0 — `catia_face_loops` raised COM_ERROR on any face with an inner loop.** The
boundary in the 2026-12-05 report was exact: 1 loop succeeded, every face with a
hole failed, and the smallest failing part had 7 faces. The cause is one
expression. The factory does NOT accept the HSO cell — measured on B30
2026-12-06, `AddNewPointOnCurveFromPercent(cell, ...)` answers "type mismatch" on
all 14 edges of a 60x40 plate with one hole, while `cell.Value` works on the 12
open ones. So `getattr(cell, "Value", None)` is necessary — but it sat OUTSIDE
the per-edge `try`, and reading `.Value` on a closed rim is what raises
"The Python instance can not be converted to a COM object" on B32. It escaped the
loop and took the whole tool down, which is why the failure tracked "has an inner
loop" and not the model's size. The read is now inside the try, the densify loop
has its own guard, and an edge that cannot be sampled is one edge (it is listed
in `unreadable_edges`) instead of the call. Measured on B30: 60x40x10 with one
D10 hole -> **1 outer + 1 inner, net 2321.460 against the analytic 2321.4602**;
with two holes and a slot -> 4 loops, net **2114.920 against 2114.9204**.

**P2 — one reply shape.** A string reply arrives at the client as bare text with
no `ok` and no `structuredContent`, while every refusal arrives as
`{ok:false, code, message, data}` — the reporter's first driver read its first
success as None. `catia_face_loops` now returns the operation envelope, so the
numbers sit under `data` exactly where a refusal puts them.

**P0 — `catia_sketch_profile` drew `cw` and `ccw` as the same arc.** Not because
the sweep rule is wrong, but because nothing said what the rule had done. From
p1 (10,0) to p2 (0,10) at R10, `cw` is 270 degrees the long way; without
`major=true` the rule takes the short way, and the short way in that direction is
the 90-degree COUNTER-clockwise arc — so the same geometry comes back for both.
`major=true` works (measured: 285.6194 mm3 the long way against 28.5398 short,
from both `catia_sketch_arc` and `catia_sketch_profile`), and the schema already
promised "the reply says so" — but `_draw_profile` threw the builder's reply
away. The profile now reports, per arc, the swept angle, the bulge apex, and
whether the direction given was reversed, with `major=true` named as the fix.
Measured on B30: the cw-no-major call answers "you asked cw ... the arc DRAWN is
the 90.0000 deg ... counter-clockwise one ... Pass major=true"; with major=true it
answers "270.0000 deg MAJOR arc, clockwise from p1, bulging to (-7.0711,
-7.0711)" and the pad is 285.6194, not 28.5398. The reporter's P12 went from
1024 to 1547.81 mm3 (analytic) by switching to `catia_sketch_arc` per segment;
this is the same information without leaving the profile.

**P0 — a cut with no material ended the plan.** `catia_run_plan` gains
`skip_on_no_material` (default false). With it, a NO_MATERIAL step is recorded as
skipped, `data.skipped_steps` names it, and the plan continues; a 243-step build
no longer returns nine. Measured on B30: the control stops at step 9 of 10
(STEP_FAILED), the same plan with the flag runs 10/10, `skipped_steps: [9]`,
PLAN_OK, and the part is saved (66138 bytes). The flag does not put the cut back
— the feature and its sketch are gone — so a later step naming that sketch fails
on its own.

**P1 — `catia_fillet` / `catia_chamfer` gain `partial_ok`.** 8 of 12 edges
building was a failure, which inside a stop_on_error plan aborts the rest. With
`partial_ok=true` the 8 stay, `data.not_built` names the 4, and the reply is
`ok:true` with `code=PARTIAL` — still machine-distinguishable from a complete
batch. Default false: a caller who named 12 edges and got 8 has a model that does
not match its drawing.

**P1 — `catia_pad(through_all=true)` is REFUSED, and that is a measurement.**
The keyword is advertised in the schema for exactly one reason: to say why it
cannot work. On B30 2026-12-06 a 10x10 profile on a 30x30 plate's bottom face
added the full +1000.0000 mm3 with `height=10`, and added NOTHING with
`FirstLimit.LimitMode = 2` — the `catUpToLastLimit` value `catia_pocket` uses for
its own through_all, which does work — at dimension 0 and at dimension 1 alike.
The property reads back 2, so CATIA accepted it and built no material; from a
sketch inside the material it also builds nothing. So the refusal names the
measurement, points at `catia_get_extreme_point` / `catia_get_bounding_box`, and
says the height should be a measured distance rather than a guess — which is what
the report needed after 200 mm grew a 200 mm rod and 6 mm came out 2.4 % short.

**P2 — `catia_new_part(overwrite=true)` reuses an UNMODIFIED open document.**
A failed plan leaves its part in memory and unsaved on purpose, and then the same
path could not be built again: `DOCUMENT_ALREADY_OPEN`, and
`catia_close_document(all_unmodified=true)` deliberately leaves the ACTIVE
document alone. With `overwrite=true` and `Document.Saved == True` the old
document is now closed and the call carries on; with unsaved changes the refusal
stays, and now says which of the two it is. Measured on B30: the clean case
answers "closed first, so this is one document, not two"; the control (a pad in
the document) is still refused.

**P3 — the radius-split floor is 0.01 mm, not 0.002.** Scaling only by 0.5 % of
the radius gave an R1.917 tip a limit of 0.0096 mm, so the floor never applied
where reverse-engineered data is coarsest. 0.01 mm is still 20x tighter than the
0.05 mm junction gap the same call checks.

**Measured, and NOT in this release.** A pocket with `through_all` whose sketch
sits inside the material is still NO_MATERIAL, and it is still not retried
automatically: the feature CONSUMES the sketch, so deleting it to retry takes the
profile with it — an automatic fallback needs sketch reuse first, not a smarter
argument. The one-shot recipe is in the refusal (`direction='both'` with a depth
from the body's own range), and `skip_on_no_material` now keeps the plan alive
past it. The frame sketch's four hidden datum elements and feature-level mirror
are unchanged: both change the tree a caller may be reading.

Tests: 2786 (7 new: the reversal report, the reversal's absence, the short-cw
control, partial_ok's three gates, the radius floor, the envelope).
Tool count unchanged at 161. B30 acceptance: 14/14 on
`scripts/b30_v0520_report_2026_12_05_06_probe.py`, 5/5 on
`scripts/b30_v0526_plan_skip_probe.py`, 4/4 on
`scripts/b30_v0521_pad_through_all_and_plan_skip_probe.py`.

## [0.3.177] — 2026-12-05 · the loops a face could not be asked for

The 2026-12-04 report (P2-2) could only infer its "top face 29 loops = 1 outer +
16 openings + 12 holes" from a face count, because nothing here answered a loop
count. `catia_face_loops` answers it, and this build gives no member to answer it
with, so it is reconstructed and the reconstruction was measured first.

**Why not just read it.** Measured on B30 2026-12-04: `GetIDsOfNames` on a Face
and on an Edge answers Name / Type / Value / Reference / GetCoordinates only -
`Edges`, `Loops`, `Wires`, `Boundary` and `Faces` all raise, and there is no face
adjacency. So the tool samples every edge, keeps the ones within `tolerance_mm` of
the plane, joins their endpoints within a printed join tolerance, and walks each
closed component into a cycle. Nesting is decided by ray casting, so an island
inside a hole is reported at depth 2 instead of being flattened into "hole".

**A closed rim cannot be sampled at all, and it was measured, not assumed.** Every
percentage from 0 to 1 answers "type mismatch" on a padded circle's rim (B30
2026-12-05) - which is also why such rims never had coordinates in
`catia_list_edges`. Its measurable does answer: `Radius` 5.0, `GetCenter`
(5, 0, 10), `GetDirection` (0, 0, 1) for a D10 rim. So a full circle (Length
agreeing with 2*pi*R) is taken analytically: area = pi*R^2 exactly, and it is its
own loop. Open curves are densified to about one point per 0.5 mm (cap 96), so an
arc's area is short by roughly 0.2 % at R5 and less as R grows; straight edges use
two points, which is exact.

Measured on B30 2026-12-05, plate 60x40x10 with two D10 through holes and one
16x8 through slot: **4 loops = 1 outer + 3 inner**, outer 2400.000, slot 128.000,
two holes 78.54 each, **net 2114.920 against the analytic 2114.9204**. A plain
plate answers 1 outer, 2400.000, `complete: true`. A plane through the material
(z=5) is refused with `NO_PLANAR_FACE`, naming the nearest coordinate - it does
not answer 0 loops. Cost: 2.4 s on the plain plate, 4.2 s on the cut one.

**One defect found by the measurement and fixed before release:** a closed edge's
start and end are the same point, so the "is the middle on the chord" test called
it STRAIGHT, gave it two points, and the loop vanished - the plate with two holes
answered "1 outer + 1 inner" instead of 3 inner. A closed edge is now curved by
definition.

Tests: 2779 (7 new, all pure arithmetic - assemble / nesting / area). Tool count
160 -> 161. B30 acceptance: 10/10 on `scripts/b30_v0517_face_loops_probe.py`.

## [0.3.176] — 2026-12-04 · the seam that only knew its own call, and a limit tighter than the seam

The second 2026-12-04 report (B32) replayed the same 11-part model and measured
no geometric regression, then named two things that made the new arc capability
unusable on real data. Both are fixed here, and both were measured on B30 before
and after the change.

**P1-2 a radius-less arc is no longer judged at one part per million.** Centre +
p1 + p2 fix the radius, and the two ends were required to agree to `1e-6` relative
- 1.6e-5 mm on R16.36 - while this same tool calls 0.001 mm a seam and 0.05 mm a
junction gap. The reporter's reversed-engineered table lost **6 of 30 arcs** to
it, the widest split being 0.001612 mm on R70 (0.0023 % of the radius). The limit
is now `ARC_RADIUS_SPLIT_REL` (0.5 % of the radius, never under 0.002 mm) or the
segment's own `radius_tolerance_mm`, and below it the arc is **drawn**: the radius
is the mean of the two ends and the centre moves by the split through
`_circle_at_radius`, so both endpoints stay exactly where they were given. Above
it the refusal keeps both fixes and their numbers. Measured on B30: a half disc
whose arc ends are 0.0006 mm apart on R10 (6e-5 relative - the old guard refused
it) closed and padded to **1570.8906 mm3 against the analytic 1570.8906, 0.0000 %**;
the reporter's own first arc (16.362212 / 16.362105 about (9.8930, 39.6460)) drew
and reported the **0.000107 mm** split; a 5 % split is still refused, naming
`radius_tolerance_mm`.

**P1-1 the seam check now knows the rest of the sketch.** It paired only the
segments of the call it was given, so a profile drawn as "lines and arcs here,
eight splines next" called every end that meets a spline loose - the report's
"8 of 168 / 8 of 88 / 8 of 24 segment end(s)", on three parts that then closed and
padded at their analytic volume. Two changes: the pairing now includes the lines,
arcs and splines the sketch ALREADY holds (read from the drawing record, before
this call adds to it), and `catia_sketch_profile` takes `pending_curves=n` for the
other order - n curves can supply 2n ends, so when the loose ones fit inside that
budget the reply says what is still missing instead of calling the profile open.
Measured on B30: a three-line U alone answers "WARNING: NOT CLOSED - 2 of 6
segment end(s) ... widest 30.0000 mm"; the same call with `pending_curves=1`
answers "NOT a closure verdict", the spline drawn next closes it, and the 10 mm pad
comes out at **12000.0000 mm3 (40x30x10)**; with the spline drawn FIRST and no
`pending_curves` at all the profile reports a closed loop and pads to **12000.0000**
as well.

**P3-4 a failed assertion no longer copies the open-document list.** Twelve
assertions naming a document that was never built printed all 19 open paths twelve
times - about 8000 tokens of the same sentence. A document that is not open is now
answered without touching CATIA (`"'X' is not open"), and the reply appends the
open list ONCE, capped at 8 names. Measured on B30: four such assertions, the list
appears **once**, and the whole plan reply is 4068 characters.

**P2-1 a batch insert names each instance with its index.** `count=3` answered
"3 instance(s) ... the assembly now holds 3" and then listed the names; it now
prints `Instances (index: name): 1: P21.1, 2: P21.2, 3: P21.3`, because the
`{part_number, occurrence}` a caller places by is decided by insertion order.

**P3-1 the sketch record says which FILE it came from.** The record is keyed by
document Name + sketch name, and two open documents can share both - the reporter
had `build\P03.CATPart` and `build\v174\P03.CATPart` open, both with a sketch
called Profile. `catia_sketch_get_geometry` now reports `drawn_from_path`, and
`drawn_from_another_document: true` when that path is not the sketch's own
document. The record is still session-only; it is not written into the document.

**P3-2 the assembly box says how it was aggregated.** Its `method` said "each
component's local box is transformed by its placement, then aggregated", which is
box-of-boxes; the code computes the true world AABB of the transformed points. The
text now says so and names the two routes (`point_cloud` vs `corner_transform`),
with the 0.117/0.130/0.033 mm the report measured between them on P11.1.

**Measured, and NOT in this release.** P2-2 (a planar face's loop count) needs
geometry this build does not expose: `GetIDsOfNames` on a Face and on an Edge
answers Name / Type / Value / Reference / GetCoordinates only - there is no
`Edges`, `Loops`, `Wires` or `Boundary` member, and no face-adjacency either
(scripts/b30_v0515_face_loops_probe.py). Counting loops therefore means
reconstructing them from edge samples, which is a new tool, not a fix. The
assembly-level exact envelope (P3-2's other half) is refused for a reason that
still holds: a world extreme of a ROTATED instance needs the support point in a
rotated direction, and six axis-aligned part extremes cannot supply it. P3-3
(volume reproducible to the 7th digit) is the arc centre move that 0.3.174
introduced on purpose and already reports when it happens.

Tests: 2772 (6 new). B30 acceptance: 20/20 on
`scripts/b30_v0514_report_2026_12_04b_probe.py`.

## [0.3.175] — 2026-12-04 · the plan that proved the model and left an empty file

The 2026-12-04 report built 16 parts, passed every volume assertion, and found 11
of them empty on disk - one assembly then held six instances of an empty part. Every
item below is from that report, and each was measured on B30 before it was changed.

**A1 a plan now saves what it touched, and can assert it did.** `catia_new_part`
saves the EMPTY part on purpose (since 0.3.88) so the document has a path from its
first feature on; that never meant the file followed the model. Measured: right after
`catia_new_part` `Document.Saved` is True, one pad later it is **False**, close
without saving and the part reopens as "holds no solid". So `catia_run_plan` gained
`auto_save` (default **true**): after a plan that SUCCEEDED, every document its steps
touched is saved, `data.saved` lists each with `saved` / `already_saved` / `no_path`
/ `left_unsaved` / `failed`, and the first sentence says how many are not on disk. A
plan that FAILED is never saved - that would commit a half-built model - and says
so. `expect: {"saved": true}` asserts the document has no unsaved changes, and
`catia_save_document` gained `document=` so a plan can save a document that is not
active without activating it.

**A2 the guard now covers assemblies that are CLOSED.** Rebuilding a part with
`overwrite=true` while its assembly is closed was silent: measured on B30
2026-12-04, the reopened product's instances answered **"part not loaded: 方法
ReferenceProduct 失败"**, volume None, `complete: false` - the file has a new internal
document id and this build resolves an instance by that id, not by the path. The
reply now scans the part's folder (one level down) for `.CATProduct` files that name
it - measured: an 18 KB product carries the part stem **once as ASCII** - and names
them, with the repair: `catia_replace_component(component_name=[...],
file_path=..., keep_name=true)`, measured at 2 instances, `max_pose_difference_mm
0.0`, volume back to the new part's 4021.2386.

**A3 is not a limitation - it was our wording.** A3 said `sketch_profile` refuses
several closed loops. Measured: one sketch with TWO closed circles cut **785.3982
mm3 in ONE pocket** (two D10 x 5 holes, two `cylindrical r=5` faces, one `凹槽.1`), so
multi-region cuts always worked; what refuses is an OPEN curve, and the
`next_actions` sentence that said "give each closed region its own sketch" read like
policy. `catia_pocket` and that refusal now say which is which, with the number.

**A4 `catia_new_product(overwrite=...)`** - rebuilding an assembly no longer needs a
new name (the reporter shipped `Gripper_v2.CATProduct` for that reason), and the
overwrite prints the same saved-assembly warning.

**A5 the batch failure hands over the retry.** The labels already carried each edge's
fingerprint (`Edge.30 (L17.6112|Pad.6;2|…)`); the "NOT FINAL" sentence now includes
the paste-ready `edge_fingerprints=[...]` list, which is the route the reporter used
to build all six hexagon corners.

**A6 the bounding box reply names the exact route.** The reporter only found
`catia_get_extreme_point` by reading this file. Both the part and the assembly reply
now carry `exact_route` with the call and the reason.

**A7 `catia_run_plan(plan_file=...)`** reads the plan from JSON, so a 5-6 KB plan no
longer depends on a client's tool-call payload; `data.plan_source` says which was
read.

**A8 NO_MATERIAL now says where the material is.** On a datum-plane sketch the reply
adds the solid's exact extent along that normal (plane-gap route) and the offset that
reaches the near face.

**A9 a hole sketch with more than one point or circle is refused** (`HOLE_ONE_PER_SKETCH`)
instead of silently drilling one bore - measured: two points removed 567.4502 mm3,
exactly one D8.5 x 10. `catia_rect_pattern` / `catia_user_pattern` replies now name
`Seed '<feature>' x N = N instance(s)` and the signed volume delta.

**A10 the three namings stop being three traps**: `catia_open_document` accepts
`path`, `catia_close_document` and `catia_save_document` accept `name`.

Tests: 2766 (20 new). B30 acceptance: 19/19 on `scripts/b30_v0513_acceptance.py`.

## [0.3.174] — 2026-12-03 · the exact extreme, and the layout that was never a grid

Two items from the 2026-12-02 report that looked like missing capabilities and were
not: one is a **new** capability that the API does support but not where the notes
said to look, the other has been available since `catia_user_pattern` was written.

**F-11 the exact envelope exists, just not as a bounding box.** The report's Z was
0.0675 mm short because the mesh chords a curved face; measured here on a rotated
ellipse (semi-axes 30 and 10, turned 30 deg, analytic half-width 26.457513) the mesh
says **26.4111**, short by 0.0464 mm (0.176 %). A lower bound cannot prove a fit, so
the report asked for `catia_get_extreme_point`. GSD's
`HybridShapeFactory.AddNewExtremum` is a dead end and this was measured, not
assumed: it builds, it updates, it leaves the tree and the volume alone, but its own
name table answers only `Direction` and `ExtremumType` (`GetIDsOfNames`, no
typeinfo), so the coordinate it computes cannot be read - and a `Measurable` over it
refuses `GetPoint`, `GetCOG`, `GetPlane` and `GetAxis`.

What does work is the gap. Outside the solid, a plane's minimum distance to it is
exactly `plane - extreme`, slope 1, for any body: measured on a box **and on a
cylinder**, `t - gap` stayed 20.0000000 from t=25 down to t=20.001. So the new tool
places one datum plane, subtracts, and proves itself with a second plane position -
`tolerance_mm` (default 0.001) is the agreement required. Bisecting `gap == 0`
instead answers **0.001465 mm large on every side** of a box, because the distance
solver floors at 0 under a gap of about 0.001 mm; that version was measured, caught,
and replaced before release. Measured on B30: box 40x30x20 exact to 0.000000 on all
six faces, cylinder D40x20 exact, rotated ellipse **26.457513 / 17.320508** exact
where the mesh is 0.0464 short, 40-49 plane probes in 0.5 s warm (a curved solid's
first touch costs 7.3 s, once, and a single axis warm is 120-205 ms).

**And it refuses where it cannot answer.** That operator stops telling the truth
once the material no longer reaches the datum planes: on a pad built from a sketch
500 mm off PlaneXY, an x-plane 1 mm clear of the body answered **0.0**, and the
closest point it offered was **x=41 on a body that ends at x=40**, while the same
plane against a body at the origin answered 1.0. The tool raises
`DISTANCE_UNAVAILABLE` / `EXTREME_NOT_FOUND` with those numbers and points at
`catia_get_bounding_box`, rather than returning the zero.

**F-8 an irregular layout is `catia_user_pattern`, and it keeps the seed.** One
D8.5 threaded bore + three NON-GRID points (30,10), (10,30), (40,25) on a 60x40x10
plate gave **four bores** - 1702.3505 mm3 added, 2269.8007 removed in all, four
`cylindrical r=4.25` faces, three tree elements. The first reading of this evidence
was wrong: the delta was compared against the already-drilled volume and called
"1.0000 bores", which looks exactly like "the pattern replaced the seed". The
control that settled it put the single point **300 mm off the plate** - nothing was
cut and the seed bore was still there, so N points give **N+1** bores. `catia_hole`,
`catia_rect_pattern` and `catia_user_pattern` all say this now, with these numbers.

Tests: 2746 (22 new). B30 acceptance: 16/16 on `scripts/b30_v0512_acceptance.py`.
Tools: 160.

## [0.3.173] — 2026-12-03 · F-6 by pattern, F-12 by pose table, and a translation that was being zeroed

F-6 needed no new capability, and F-12 has none to give - so this release closes
one with a measurement and answers the other with the one thing this API still
allows. It also fixes a trap its own acceptance walked into.

**F-6 a translational repeat is a pattern.** The mirror is genuinely not
expressible (four measurements), but the report's P01 wanted four identical ribs,
not four chirally-mirrored ones: one 10x15x20 rib pad + `catia_rect_pattern` 2x2
at 20/20 mm gave **4.00 ribs** (6000.0000 mm3 against 1500.0000 for one) in three
tree elements `(凸台.1, 凸台.2, 矩形阵列.1)`. Both `catia_mirror` and
`catia_rect_pattern` now say so, and say what a pattern cannot do: it only
translates, so an L-shaped or drafted rib still has to be built twice.

**F-12 a Fix constraint is still refused - so the freeze is a pose table.**
Re-measured with `force: true` on 2026-12-03: `AddMonoEltCst` answers E_FAIL, the
fourth round (2026-10-23, twice 2026-11-19, 2026-11-20). `catia_fix_root` /
`catia_freeze_all` as constraints are therefore not buildable on this machine, and
the refusal now points at `catia_freeze_assembly`: one call writes every
instance's twelve pose numbers to one JSON (`catia_mcp_poses/1`, with the
`placements` list `catia_set_component_transform` already takes), and one call
puts them back through the verified batch path. Measured: two instances captured,
one moved 59 mm, restore returned it to x=40.0 with `placed 2 / failed 0 /
worst_max_deviation 0.0`. It does NOT stop a human from dragging an instance -
nothing on this surface does - but the delivered pose is on disk and recoverable.

**And the trap: `position_components` was having its translation zeroed.** The
restore's first run put the instance at x=0 instead of x=40 and reported
`worst_max_deviation 0.0`, because `translation` defaulted to `[0,0,0]` and was
always written over `values[9:12]` - so the request and the read-back were both
zeroed and the reply was green. `translation` now only overrides when it was
actually passed. That is the second false-green this report has produced from a
verification comparing two copies of the same wrong number.

2724 tests, B30 acceptance 14/14 on `scripts/b30_v0511_acceptance.py`.

## [0.3.172] — 2026-12-03 · the contours that missed, and the array that was always there

Two of the 2026-12-02 report's P1s, and neither needed a new capability - one
needed the reply to say what it already knew, the other needed the description to
name a route that has existed all along.

**F-5 a cut that removes nothing now names every contour.** Three circles on one
datum plane answered only "the pocket removed no material", so the reporter could
not tell "0 of 3 landed" from "all three did and the extent missed" and re-measured
volumes by hand. The drawing record holds each contour's own coordinates, so the
refusal now lists them: "3 closed contour(s), 983.319 mm2 in total: circle D24 at
(100.000, 100.000), 452.389 mm2; ...". Measured on B30: three circles off the
material answer all three with their centres, and the note states both readings
instead of guessing - the coordinates are what to compare with the body's box.
Elements the record cannot place (arcs, splines) are COUNTED, never dropped; a
single contour keeps the reply quiet, because it has nothing to compare with.

**F-8 twenty M10s never needed twenty features.** `catia_hole` takes one point per
sketch - measured: two points remove 567.4502 mm3, exactly ONE D8.5 x 10 bore, the
second point ignored - but the array is a PATTERN of one bore, not many bores: one
D8.5 threaded hole + `catia_rect_pattern` 4x2 at 10/20 mm gave **eight bores,
4539.6014 mm3 = 8.00 bores, eight cylindrical r=4.25 faces, three tree elements**
(`凸台.1`, `孔.1`, `矩形阵列.1`), and the seed is still in threading mode 0
afterwards - so the eight bores carry the decorative thread. Both tool descriptions
now say so, with the numbers.

2708 tests, B30 acceptance 11/11 on `scripts/b30_v0510_acceptance.py`.
Still open from that report: F-6 (measured as not expressible: `AddNewMirror`
mirrors the whole body, `AddObjectToMirror` only appends to a list that already
holds it), F-11, F-12 and F-13.

## [0.3.171] — 2026-12-03 · what 0.3.170 left: the middle, the prism, the radius, the call

The 2026-12-02 report had thirteen items. 0.3.170 took the three P0s on
`catia_fillet`; this takes the four that were about what a reply SAYS - and one
defect 0.3.170 itself shipped.

**F-4 the middle of an edge does exist.** 0.3.170's own note said "no API in this
build returns an edge's middle" and promised a `point_at_mid` field the code never
wrote - while `samples` had been using that API on the same edges since 0.3.43.
`AddNewPointOnCurveFromPercent(edge, 0.5)` answers the true middle of every OPEN
edge: **12/12 straight edges of a 30x30x20 block**, and the 16 mm boss edge whose
`point_on_edge` was x=80.000 (its own end - the report's exact case) comes back at
**x=88.000**. `catia_list_edges(coords=true)` now carries `point_at_mid` beside
`point_on_edge`; a closed rim has no middle and carries `point_at_mid_unknown`
with CATIA's own words (the padded circle's two rims refuse `UpdateObject`). An
anchor taken from the new field fillets without the ambiguity refusal: measured
1/1, R2 on the 16 mm edge, 13.7345 mm3, the same section to 4 decimals.

**F-7 a pad now says what its own prism could hold.** 800 mm2 profile, 40 mm
sweep, the prism 30 mm clear of the body: **+32000.0000 mm3, 100 %, "the WHOLE
prism is new material"**; the same prism straddling the body: +16000.0000, 50 %,
"the rest overlapped". A pad cannot add more than profile x sweep - the prism IS
the material it can reach - so the report's +40613.6 mm3 was a 1015.34 mm2
profile, not 8613.6 mm3 of material hanging outside the part, and the sentence now
makes that one glance instead of one re-measure. A reply that DOES exceed the
prism says UNVERIFIED, because the only thing that can cause it is a profile the
drawing record does not hold.

**F-9 centre + p1 + p2 fix the radius.** The tool demanded `radius` anyway, then
refused before drawing anything and left the empty sketch behind. The radius is
now taken from the two ends when they agree (the reply says so), and the ends are
refused with BOTH distances (`ARC_RADIUS_UNDERDETERMINED`) when they do not, rather
than averaged into a circle neither one sits on. Measured: the D-shape draws,
pads to 785.3982 mm3.

**F-10 the cleanup call is a call.** "delete them with
`catia_delete_feature(names=[...])`" was prose shaped like code. A failed plan now
answers `data.orphans` (the names) and `data.orphans_call` (one exact call, newest
first), and the message repeats it when it is short enough to read. Measured on a
4-step plan failing at `catia_fillet`: `['P1']`, `catia_delete_feature(names=
['P1'])`, and running it leaves the tree empty.

**And a delete that answered for a typo.** While writing F-10's acceptance:
`catia_delete_feature(names=['NoSuchFeature'])` on a part holding one pad answered
"Deleted 1 element(s) for 1 name(s) given" while the tree still held 凸台.1. The
rule "a name that is gone is not a failure" (0.3.119) could not tell a sketch this
call cascaded from a name that never existed. The batch now walks the tree BEFORE
the deletes and counts only names that were there: measured "Deleted 0 element(s)",
the refusal kept, and a sentence naming the typo. `data.orphans_call` is meant to
be run blind, so it had to be true.

2699 tests, B30 acceptance 20/20 on `scripts/b30_v0509_acceptance.py`.

## [0.3.170] — 2026-12-02 · three P0s on one tool: the loop, the angle, the chain

The grabber report rebuilt 16 parts and 49 instances from a text spec and lost
three of them to `catia_fillet`. All three are the same tool, and all three are
measured on B30 in scratch documents.

**F-1 a closed loop only half built.** Four bottom edges of a 30x30 block, one
call: `2/4 done`, the pair on x built and the pair on y refused with
`UpdateObject`. The cause is in `_fillet_many`, which made N features for N
edges; the second fillet has to close on the first one's surface, and CATIA
refuses. One feature holding all four - `AddObjectToFillet`, one update - builds
**4/4, 10 faces (6 + 4 fillets, no corner patches), one `倒圆角.1`, removal
221.4160 against the four edges' 231.7700 = 0.96x**. The per-edge route stays as
the fallback when the single feature refuses. The report's P01 had to be built as
"2 fillets + 8 corner-remainder sketches and pockets"; that workaround is no
longer needed.

**F-2 the budget assumed 90 degrees.** A 37 degree tip, R4 on a 40 mm apex edge:
the 90 degree section (1 - pi/4) R^2 L says 137.3452 mm3, the real section
`R^2 (cot(t/2) - (pi-t)/2)` says **1114.0957**, and CATIA removed 1114.0957 - so
the "8.22x over-cut" was the correct answer being refused. The angle is read from
the two faces the edge sits on, but only AFTER the 90 degree check has flagged a
call, so an ordinary part pays nothing; the reply says which angle it used
(`its two faces meet at 37.0°, where the fillet can account for 1113.9271`). Where
a face is curved there is no plane to measure and the 90 degree budget stands -
`overcut_budget_mm3=` lets the caller supply the number instead of switching the
guard off with `allow_overcut`.

**F-3 tangency switched the guard off.** `enforce = propagation != tangency`
meant a 7.44x removal answered `ok: true` and the caller broke a part without
being told. It now refuses with `CHAIN_PROPAGATED` (its own code, so a script can
tell "the chain ran" from "the fillet went wrong"), rolls back, and says the chain
is what that mode is for and `allow_overcut=true` is how to accept it. An ordinary
edge under `tangency` still builds (measured: 1/1, 1.00x).

Also F-4: `point_on_edge` was documented as "the midpoint for a straight edge",
which is false on a short edge whose body mass sits to one side - it lands on an
END, a vertex shared with its neighbours, and the anchor is then refused as
ambiguous (a 16 mm rib edge answered -11.5, its own end). No API in this build
returns an edge's middle (GetCOG, GetPoint, GetPointsOnCurve all refuse on an edge
reference, and there is no StartVertex/Curve), so the field keeps its meaning and
the promise is corrected in the tool description, the note and the ambiguity
refusal, which now points at `edge_name='Edge.N'`.

Tests: 2679 (10 new). B30 acceptance: 12/12 on `scripts/b30_v0508_acceptance.py`.

## [0.3.169] — 2026-12-02 · the reading, not the geometry

0.3.168 shipped the four things the second-round report asked for. Re-reading it
against real cells turned up a wrong NUMBER in the fix itself, on the same
paragraph the report had complained about.

**The budget was the requested edges', not the built ones'.** A plate 58x34x39
with a 38x26 pocket 14 deep, one call at R5 over two convex rim edges and one
concave floor edge: the rim pair refuses on UpdateObject after the floor edge
builds, so 1 of 3 builds. The reply compared that edge's 203.8717 mm3 with the
SUM of all three edges' allowance, 611.6152, and answered

```
[volume: added 203.8717 mm3 where these edges can account for 611.6152 - 0.33x]
[a net this small across 3 edge(s) is what MIXED SIGNS look like ...]
```

Two sentences, both wrong: 0.33x is not "this fillet was small", and there were
no mixed signs at all - two of the three edges never built. Both paths now
measure against the edges that BUILT (`1.00x` in that cell), and the MIXED SIGNS
sentence only fires when every requested edge built.

**Per-edge detail where the readings exist.** The retry path measures each edge
separately and threw the numbers away. A group of mixed signs now names them:

```
net removed 7.7257 mm3 (2 edge(s) removed 73.3938, 1 edge(s) added 65.6682);
per edge: Edge.13 removed 73.3938 (1.00x), Edge.18 added 65.6682 (0.89x); no ratio
```

A batch that succeeds in one rebuild has no per-edge readings, and the reply says
so instead of pretending.

**Where the numbers sit.** The volume note moved ahead of the failure prose - the
report's §4 is the case study for a sentence that was already there and was never
read because of where it sat - and `_rejection_reason` ends with a period while
the retry advice started with one, so the reply said "to look for.. NOT FINAL".

**§3.3, on the reporter's own rebuilt P01.** Read from a copy, read-only: volume
**74383.8845**, area **17846.1164**, **50** faces - their numbers exactly. The
bucket table they could not explain: planar 11 against 11 and cylindrical 30
against 30 match their source exactly, and the missing 12 faces sit in the
"other" bucket (9 faces / 1244.8 against 21 / 2391, i.e. -1146.2) while the r=3
bucket gained +1284.2 - the same faces, merged into their neighbours by CATIA.
Their inference that "the R3 faces should be 10 mm" came from 0.3.167's
58x34x39 cell; their own source's numbers (892 mm2 over 14 faces) average
**13.5 mm** of R3 arc, so 10 was never its target. The remaining +235 mm2 of
total area is real and unexplained without the source model, and is written down
as such rather than attributed to the tool.

**§4, measured.** On B30 the overwrite-with-instances state is unreachable
through this server: with an open assembly using the part, CATIA refuses to close
the part's document (`Document '...' is STILL OPEN`), so `catia_new_part` stops
at its name precondition - and that refusal already names the instances
("pointed at by 2 instance(s) in 1 open assembly document(s)") and the repair
call. The first-line WARNING from 0.3.168 covers the case where the document is
not listed.

Tests: 2669 (5 new). B30 acceptance: 16/16 on `scripts/b30_v0507_acceptance.py`.

## [0.3.168] — 2026-12-02 · the four things the reply did not say

The second-round report confirmed the first round's P0s on the reporter's own
failing conditions - the over-cut guard rolled a 4.12x fillet back with the volume
unchanged (75208.0 before and after), and rebuilding P01 with the R3s before the
R15s moved its volume from **+1.02% to +0.0136%**, the assembly to **+0.0071%**
and its centroid to **0.0039 mm**. What was left were four things the reply did
not say, plus one warning nobody saw.

**§3.1 a refused edge is not the end.** Four top-face edges in one call: the +x
pair built, the -x pair then failed with UpdateObject - including through the
one-at-a-time retry, because it is the same topology. After the R15 feature had
trimmed those edges from 31.0000 mm to 19.0000 mm, the same two built **2/2 at
0.99x**. The reply said none of that, so the only reading was "these edges cannot
be filleted", and that is where the report's last 10 mm3 went. A batch failure
now appends `NOT FINAL: ...` for the edges whose reason mentions UpdateObject,
with their fingerprints (Edge.N is renumbered by the next feature; the
fingerprint is not).

**§3.2 a mixed group has no ratio.** Four R15s - two convex, two concave -
answered `net 0.0000 mm3 - 0.00x`: accurate, and it reads like a failure. When
the per-edge readings exist (the one-at-a-time path) the reply now splits them
(`net removed 7.7257 mm3 (2 edge(s) removed 73.3938, 1 edge(s) added 65.6682)`)
and prints no ratio at all; when the batch succeeded in one rebuild there are no
per-edge numbers, so a net under 0.5x is labelled `MIXED SIGNS` with the reason
and the way to get per-edge readings. The over-cut check was already per edge.

**§3.3 the census, in one call.** `catia_list_faces(group_by='radius')` answers
planar / cylindrical by radius / toroidal / spherical / conical / other with
count AND area per bucket. The report had to write that aggregation around the
per-face listing. Its own numbers are the argument for comparing buckets rather
than totals: planar 11 against 11 and cylindrical 30 against 30 matched exactly,
and the whole 12-face difference sat in the toroidal bucket where CATIA merged
tangent faces.

**§3.4 resolve_only is a parse, not a batch.** It builds nothing, so a missed
anchor refusing the call only threw away the rows that did match, and the caller
had to ask again with `on_anchor_miss='skip'` - whose meaning ("skip when
building") is backwards for a parse. `resolve_only=true` now implies `skip`
unless the caller says otherwise.

**§4 the warning leads.** Rebuilding a part that an open assembly uses breaks its
instances (part number and reference answer None, and reopening does not repair
them). The reply already explained this at the end of a long sentence; the report
rebuilt a part with 2 instances and never saw it. It is now the first line:
`WARNING: this REBUILT a file that 2 instance(s) in an open assembly point at...`.

Also: `catia_fillet`'s group ratios, the census and the retry advice are all in
the schema, so a caller reads them before the call rather than after it.

Tests: 2664 (11 new). B30 acceptance: 10/10 on `scripts/b30_v0506_acceptance.py`.

## [0.3.167] — 2026-12-02 · a concave fillet is measured too, and the order is measured

Two things came out of continuing the 2026-12-02 report past what 0.3.166 fixed.

**P0 - the guard only looked at one sign.** A convex fillet takes material off; a
concave one puts it back, and `_is_overcut` compared the SIGNED difference with
`removed > 3 x budget`. Every concave over-cut was therefore invisible. Measured
on B30 while testing the order question: R15 on a ceiling corner answers
**-1668.4975 mm3** - material ADDED - and the reply printed `removed -1641.7041`
with a ratio of `-1.00x`, which no caller should have to decode. The check is on
`abs()` now, the reply says `added` or `removed`, and the ratio is published
unsigned. The case that matters is the one nobody hit yet: a concave fillet that
adds ten times what its edges can explain used to be reported as done.

**P1 - the order does fix the short edge, if it is the other order.** 0.3.166
said "draw the radius in the sketch, or select the chain"; a first attempt at
"build the small fillet first" was tried in the wrong orientation (the gap cut
down from the top, where R15 cannot be tangent at all) and looked like a
refutation. Done properly - 58x34x39 plate, 38-wide 25-deep gap cut UP from the
bottom, ceiling at 25, R15 tangent to the wall at 10, so the wall's corner edges
are exactly 10.0000 mm:

| order | result |
|---|---|
| R15 first, then R3 on the 10 mm edge | **149.1615 mm3** against 19.3142 = **7.72x**, rolled back |
| R3 first (edge is 25.0000 mm, 48.2854 = 1.00x), then R15 | both R15s build; R3 face trimmed to **47.124 mm2** = 4.712 x 10, the R15 face **659.734 mm2** = 23.562 x 28 |

47.124 is exactly 10 mm of R3 arc and 659.734 is exactly the 28 mm between the
two R3s, so the big fillet terminates on the small one - the shape the report
wanted. What that means for P01: those four edges are not un-filletable, they are
filleted too late; the R3s have to be built before `倒圆角.6-9`, and an existing
part has no reorder (0.3.163), so it is a rebuild-in-that-order answer. The
part's own tree says the same thing: nine R3s sit before the three pockets and
the two that over-cut were appended last.

Tests: 2653 (3 new). B30: the reply on a real concave R15 changed from
`removed -1641.7041 mm3 ... -1.00x` to `added 1641.7041 mm3 ... 1.00x`.

## [0.3.166] — 2026-12-02 · a fillet that says how much it cut

The 2026-12-02 report rebuilt a six-part universal joint from a Chinese text
spec and hit one wall: **`catia_fillet` removed 8.57x the material its edge
supports and answered `Fillet created`**. Everything else it asked for was
verified on B30 before anything was changed, on the reporter's own parts (their
six parts and the 19-instance assembly were open, and were only ever measured).

**P0 - the over-cut.** Their P01_fork has a 38-wide, 14-deep slot whose R15
bottom fillets put the tangency point at z = -29, so the 10 mm wall edges above
them END on a seam with no dihedral. Fillet one of those at R3 and the edge's own
analytic removal is 19.3142 mm3. Measured, on a copy, one cell per fresh document:
**165.5690 mm3**, ratio **8.572**, i.e. **85.7 mm of R3 edge** - the fillet ran
on along the seam and ate the R15 face and the slot floor. Deleting the feature
gave the 331.1379 mm3 back exactly, so the feature was the whole difference.

Two separate defects, both now fixed:

* **the propagation enum was documented backwards.** `propagation='none'` sent
  0, and the docstring called that "only the given edges". Read from
  `PartTypeLib.tlb` (`pythoncom.LoadTypeLib`, 2026-12-02) the enum is
  `catMinimalFilletEdgePropagation = 0` / `catTangencyFilletEdgePropagation = 1`
  - **there is no "this edge only" value at all**, and 2 is refused by the
  factory call with E_INVALIDARG. Measured on that same edge: 0 gave 165.5690,
  1 gave **496.4937** (25.71x). So the tool was promising a mode CATIA does not
  have; the schema, the docstrings and the reply now say what the two values do,
  and `'none'` survives as an alias of `'minimal'` so no script breaks;
* **a fillet is now MEASURED, and an over-cut is rolled back.** Every fillet path
  (one edge, a named batch, anchors, all-edges) reads the body's volume before
  and after and compares it with `(1 - pi/4) R^2 L` for the edges it was given.
  Above 3x (with a 0.5 mm3 floor) the feature is deleted, the batch is retried one
  edge at a time to NAME the offender, and the call fails with
  `FILLET_OVERCUT` carrying `removed_mm3` / `predicted_mm3` / `ratio` /
  `chain_mm` / `edge_length_mm`. Measured after the fix: the same cell answers
  "removed 165.5690 mm3 where the edge can account for 19.3142 (8.57x) - that is
  85.7 mm of edge, and the edge is 10.0000 mm long" and the body is back at
  75132.7352, unchanged. A legitimate fillet still passes: R5 on a 100 mm edge
  removes 536.5046 against 536.5046 - **1.00x**. The threshold is set from the
  same report's other measurement, a legitimate 1.34x where the fillet ran into
  its own end face. `allow_overcut=true` builds it anyway; `tangency` is measured
  and published but never refused, because following the chain is what that mode
  is FOR.

**P1 - the anchor gap of exactly 3.0 mm, explained.** §3 watched the same
coordinate resolve "@ 0.0000 mm" and then "3.0 mm from the nearest edge", and the
reply never said why. It is the fillet's own radius: a round REPLACES the sharp
edge with two tangent seams one radius either side. Reproduced end to end on their
part - resolve, `allow_overcut` the 165.57 mm3 feature, resolve again - and the
refusal now reads "1 of these anchors is 3.0000 mm from every edge, and this body
has '倒圆角.5' at R3 ... it is in the middle of the round". Every matched anchor
line also quotes the fingerprint, so the next call needs no re-listing.

**P2 - `resolve_only`.** Matching costs one measurement per anchor per edge (43 ms
on their 91-edge part, 3.9 s for one anchor) and every call that takes anchors
pays it again. `catia_fillet(resolve_only=true)` returns
`[{anchor, edge, fingerprint, length_mm, bounded_by, distance_mm, status}]` and
builds nothing, so a coordinate table is resolved once and addressed by
fingerprint afterwards.

**P2 - a bounding box that cannot contain the solid is not a box.** Their P06
answered `20 x 3 x 6` for a part of `130 x 25 x 25`: 9 vertices for a solid of
40 748.7 mm3, because a revolve contributes none and all nine came from the flat
slot. The assembly route published that as `local_dimensions` with no caveat. The
test is one comparison and it cannot be fooled - every mm3 is inside the true box,
so `box_volume >= solid_volume` is necessary - and both routes now fall back to
the mesh with `bounds_code: mesh_vertex_box_short` and the rejected box in
`vertex_box_short`. Measured: 130.0 x 24.7158 x 24.993, against 20 x 3 x 6.

**P2 - the fingerprint the report asked for.** `catia_measure_topology` now
publishes `faces_by_type`, grouped by `Face.Type` with each curved face's own
`Measurable.Radius`. On their P01: `{"planar": 11, "cylindrical": {"r=3": 12,
"r=17": 5, "r=15": 4, "r=9.5": 1, "r=6": 2}, "other": {"Face": 1}}` - and the 12
faces at r=3 are the 12 of 14 R3 fillets that actually built, which is the L3
answer a raw face count (36 vs the source model's 62) could never give.
`catia_list_faces` carries `radius_mm` per face, so the old "guess the radius from
the area" is gone. Radius is a length and comes back in mm; Area is the one SPA
property in metres (the first draft multiplied by 1000 and published r=17000).

**P3 - messages that name what is wrong.** An enum failure now leads with the
argument (`view: 'iso' is not one of [...]`), and the unknown-argument hint
quotes the keys that were actually passed instead of always naming `component` - a
parameter of a different tool, which is where §7.1's two wasted minutes went. Note
for the record: `catia_set_view({'view': 'iso'})` answered correctly before this
release too (its own `INVALID_ARGUMENT`, naming `view` and listing the seven
values); the paragraph the report quotes is the UNKNOWN_ARGUMENT hint, which fires
only when an undeclared key IS passed.

**P3 - the server says which interpreter it is.** §1's blocker was deployment, but
its symptom was the worst kind: 158 tools absent, a log with no line from that
start, and nothing anywhere pointing at a `pyvenv.cfg` whose `home` had been
moved by a WorkBuddy upgrade. The entry point is now `catia_mcp.cli`, which writes
one line - version, python, executable, prefix, base_prefix, venv state - to
stderr AND to `catia_mcp.log` before importing anything heavy, and
`catia-mcp --doctor` answers "can this interpreter start the server" and compares
`pyvenv.cfg`'s `home` with `sys.base_prefix`. The interpreter failure itself
cannot be caught from inside Python (the redirector exits first), so the README
gains the troubleshooting entry that starts with the command that shows it.

2649 tests (22 new), README section "如果服务器起不来" and a fifth known limit
about propagation; B30 acceptance 15/15 on `scripts/b30_v0504_*`.

## [0.3.165] — 2026-11-23 · a true reading of the wrong solid

The 2026-11-23 report re-opened its four parts and fifteen instances on 0.3.164
and re-measured them: **identical, to the digit** (Step 2227.5 / Box 89495.6695 /
Belt 237427.178 / Part 1 621566.7907, assembly 975219.6382 at (568.668, 384.854,
139.5017)), and the three P0s from the previous round closed. It found one new P1
and two P2s. All three reproduced on B30 before anything was changed
(`scripts/b30_v0502_report_probe.py`).

**P1-N1 - `catia_move_body` moved the solid and left the session behind.**
`catia_get_inertia` reads `conn.get_active_part_body()`, and the move left that on
the SOURCE body while the moved solid sat in a new one. Reproduced: a 20x30x10
block (centroid x = 10) moved +50 mm, then measured - **x = 10**, no warning
anywhere, `scope: "active_body"` and `body: "零件几何体"` saying only which body,
never that it was the old one. `catia_list_bodies` totalled both solids
(6000 + 6000 = 12000), because hiding a body does not suppress it. Three changes:

* the move now **switches the active body** to the moved one and reads it back
  (`active='零件几何体_MOVED', in_work_object='零件几何体_MOVED'`), and the reply
  says so AND says what the old behaviour cost - measured after the fix: x = 60;
* `catia_list_bodies` publishes `visible` per body plus `visible_volume_mm3` and
  `hidden_volume_mm3`, and a `volume_note` when anything is hidden. `total_volume
  _mm3` keeps its meaning ("every body", which is what a multi-body part is) so a
  caller's arithmetic does not change under it - measured: 12000 total, 6000
  visible, 6000 hidden;
* `catia_get_inertia` carries `body_visible` and, when the body it measured is
  hidden, a note naming the case. The `document=` route no longer insists on
  `MainBody`: when that document is the active one it measures the same body the
  no-argument route would, and says which (`body_source`).

**P2-N2 - `data.rollback.left` listed four elements that `data.rollback.reply`
said did not exist.** Both were true, which is why it was not cosmetic: the frame
scaffolding (`T5_Empty_FRAME` and .O/.U/.V) lives in **`body.HybridShapes`**, the
rollback's `left` walked the tree and saw them, and `catia_delete_feature` looked
in `part.HybridBodies`, which was empty. Reproduced word for word: "Deleted 0
element(s) for 4 name(s) given. Failed (4): 'T5_Empty_FRAME.O' (No feature,
sketch, GSD element or body named ...)" with all four sitting in the tree. The
delete now searches both containers. Two follow-ons came out of the measurement:

* deleting a frame plane and its three points **in one selection breaks the
  rebuild** ("THE FINAL UPDATE FAILED" on a part that had just been emptied).
  The batch now orders the plane before its own points AND forces one update after
  it, which is what `_delete_frame_scaffold` has done since 0.3.146. Measured
  after the fix: plane, update, points, update - "the part updates";
* a plane whose sketch still stands on it is **refused** (`FRAME_DATUM_IN_USE`,
  naming the sketch to delete instead), because CATIA cannot rebuild a sketch
  whose support just went. Measured both ways.

`frame_scaffolding` also stops implying the owner is alive: each entry carries
`sketch_present` (only when the sketch list could be read - an unreadable list is
not evidence of absence) and the payload adds `orphans` + a note saying how to
delete them.

**P2-N3 - the reorder advice sent a 15-feature part into a dead solid.**
`catia_reorder_feature` said "use catia_edit_pad / catia_move_body when the real
problem is a depth or a position", and `catia_move_body` itself documents that its
result has no history. The advice is now a three-way branch: a wrong depth ->
`catia_edit_pad` (in place); a wrong position with features after it -> delete and
redraw, then `insert_after`; a wrong position with nothing downstream ->
`catia_move_body`, with its cost in the same sentence.

**Two claims in the report did not reproduce**, and the measurement is here so the
next reader does not have to take either on trust:

* "`catia_delete_feature(names=['倒圆角.*'])` is not supported" - it is, since
  0.3.161. Measured on B30: `Expanded '倒圆角.*' matched 4 element(s): 倒圆角.13,
  .14, .18, .20. Deleted 4 element(s)`;
* "`catia_list_components` does not return `fixed`" - it does, as `null`, because
  it cannot be read. It was missing from the `names_only: true` shape only, which
  is exactly the shape that omits everything but identity; both shapes carry it
  now, from one class constant (`FIXED_STATE_NOTE`) so the two cannot drift.

**README gained the section the report asked for** - 「本机做不到的四件事」:
assembly constraints/fixing, feature direction, feature reordering, and an exact
bounding box, each with the tool that answers it in detail.

Tests 2627 (14 new in `test_reported_issues_2026_11_23_v0503.py`). B30 acceptance
`b30_v0503_acceptance.py` 23/23.

## [0.3.164] — 2026-11-23 · `insert_after`: the half of "reorder" this build can do

0.3.163 measured that no interface on this build can move an existing feature,
and the 2026-11-23 report (P1-4) had to rebuild a 15-feature part twice. But an
INSERTION point does exist, and this server was the thing standing in front of
it: `_prepare_body` puts `Part.InWorkObject` back on the body before every
factory call — deliberately, because a GSD call leaves it on the geometrical set
and the next Part Design factory then fails with a bare "method failed" — so
every feature this server ever built went to the end of the history. 0.3.163's
own probe (`b30_v0499_reorder_probe4.py`) showed CATIA inserting a raw pocket at
index 2 of 3 when the in-work object was left alone.

`catia_pad`, `catia_pocket` and `catia_hole` now take `insert_after` naming a
solid feature of the active body, and the new feature is built directly after it.

**An insertion is not one feature being built.** Two facts were measured before
the tool was written, and each one is a way to lie:

* `UpdateObject(new)` does NOT rebuild the features that follow. Measured on
  B30 2026-11-23: the volume stayed 87738.0533 after `UpdateObject` and became
  85476.1066 only after a full `part.Update()`. A tool that judged the insertion
  by its own `UpdateObject` would report "this feature added nothing" about a
  feature that is fine. So the insertion path rebuilds the whole part, and the
  reply says so — with the tail named.
* The rebuild can fail on something you did not touch — a fillet whose edge got
  shorter, a pocket whose support face moved. The new feature is then taken out,
  the part is rebuilt again, and the answer is about **the document**, not about
  the feature: `INSERTION_REJECTED` with `rolled_back`, `modified` and
  `still_failing` all measured, and "THE PART IS STILL IN ERROR" when taking the
  feature out was not enough. This is the one raise site that can truthfully say
  `rolled_back: true` AND `modified: true`, which is why `FeatureRejected` grew
  `modified` and `data` — the envelope used to infer `modified` from
  `rolled_back` alone.

Measured on B30, one new document per cell (`scripts/b30_v0501_insert_probe.py`,
17/17):

| cell | result |
|---|---|
| `catia_pocket(insert_after='凸台.1')` | history `[凸台.1, 凹槽.2, 凹槽.1]`, V 87738.0533 -> 85476.1066; reply reads **"Placed at position 2 of 3"** back from the tree |
| `catia_pad(insert_after='凹槽.1')` | history `[凸台.1, 凹槽.1, 凸台.3, 凸台.2]`, "Placed at position 3 of 4" |
| `insert_after='凸台.9'` | `FEATURE_NOT_FOUND` before the factory runs, listing `凸台.1 (1), 凹槽.1 (2)` and nothing created |
| `insert_after` = the last feature | success that says "already the LAST feature … this was an ordinary append" |

**And the order changes the solid**, which is the whole point of having it. The
same three calls — a 25x45x30 pad, a Φ8 through bore, a 20x20x10 plate on top —
give **36242.0355 mm3** when the plate is appended (it covers the bore's mouth,
and the bore stays cut through the pad underneath) and **35739.3807 mm3** when
the plate is inserted between the pad and the bore (the bore is cut last and
passes through the plate too). The 502.65 mm3 between them is exactly
π·4²·10, which is the plate's own disc.

Two of that cell's first three attempts are recorded here because they are
findings, not noise: a CLOSED RING (20x20 outline with a 12x12 hole) contributed
its full 20x20x10 and the bore was left untouched **in both orders** — the ring's
opening is a separate region and the pocket does not take it into account; a
U-shaped outline behaved the same way. A plate has no second region to get wrong.

`catia_reorder_feature` still refuses, and its refusal now points here: an
insertion point is how a feature gets to a chosen place, and the feature that is
already there still has to be deleted and rebuilt.

Tests 2613 (11 new in `test_reported_issues_2026_11_23_v0501.py`: the tree is the
arbiter for "placed", `UpdateObject` vs `part.Update` for an insertion, a
position that came out wrong is a failure even though it built, and the two ways
a rollback can leave the part broken or whole).

## [0.3.163] — 2026-11-23 · `catia_reorder_feature`: the plan, then the measured no

The 2026-11-23 report's P1-4, third suggestion. Its 15-feature part had one
feature in the wrong place and the only route was a rebuild, so it asked for a
reorder tool. **This build cannot reorder a feature**, and the tool's job became
to prove that, understand the call anyway, and refuse before touching CATIA.

What was measured on B30 2026-11-23 (four probes, `scripts/b30_v0499_reorder_probe*.py`):

| interface | members | ordering member |
|---|---|---|
| `Body.Shapes` (the collection) | 25 | none - `Item`, `Count`, `_NewEnum`, `GetBoundary`, `Parent` |
| `Shape` (a Pad) | 41 | none |
| `Body` | 29 | `InsertHybridShape` only, and it refuses a solid |
| `Part` | 54 | none |
| `Selection` | 46 | `Copy`/`Paste` - and a pasted feature is **APPENDED** |
| `Application` | 82 | none |

Paste is the obvious workaround and it does not work: with the in-work object set
to the FIRST feature, the copied pocket still landed at the END of the tree
(`[凸台.1, 凹槽.1, 凹槽.2]`), volume and area unchanged. `Part.InWorkObject` is
the only ordering control that works, and it places a **new** feature -
`[凸台.1, 凹槽.2, 凹槽.1]`, measured by calling the factory raw with the in-work
object left on the pad - and even that feature stays inert until a **full
`part.Update()`**: volume was still 87738.0533 after `UpdateObject` and became
85476.1066 after `Update`. So insertion is a create-time property; moving an
existing feature has no route at all.

The tool therefore validates the names (a wrong name is a `FEATURE_NOT_FOUND`
that lists the body's features, not an "unsupported"), computes the current
position, the position asked for and the order that would have resulted, and then
raises `UNSUPPORTED_CAPABILITY` with `modified: false`, the member table, and the
three routes that do work: rebuild the tail, `catia_edit_pad` for a depth,
`catia_move_body` for a position. Asking for the order the body already has is a
**success** ("already at position 1 of 3"), not a refusal. `force: true` re-reads
the interfaces and reports whether an ordering member has appeared since.

**Two of this tool's own verdicts were wrong first, and both were fixed by a
measurement rather than by rewording:**

* the hint list matched substrings, so `Selection.Remove` (contains "move") and
  `Body.OrderedGeometricalSets` (contains "order") were reported as ordering
  members and the force report announced "an ordering member now exists" about a
  build that has none. Matching is now on **whole CamelCase words**
  (`Remove` -> {remove}, `OrderedGeometricalSets` -> {ordered, geometrical,
  sets}, `MoveFeature` -> {move, feature});
* `InsertHybridShape` really does contain "insert", and it is still not an
  ordering control - it inserts a GSD element into a body and refuses a solid
  feature (measured 0.3.162). It is now named and EXCLUDED with that reason in
  the same sentence, instead of being counted or silently dropped.

Tests 2602 (14 new in `test_reported_issues_2026_11_23_v0500.py`, including the
one that pins the false-positive fix). B30 acceptance
`b30_v0500_reorder_accept.py` 20/20: the refusal leaves the tree order and the
volume untouched, and every argument check has its own code.

## [0.3.162] — 2026-11-23 · `catia_move_body`, and what a moved solid costs

The 2026-11-23 report's P1-4: its `Part 1` had 15 features before it noticed the
first pad was 5 mm out, `catia_delete_feature` on that pad breaks the fourteen
after it, so the part was rebuilt twice. It asked for one call:
`catia_move_body(dx, dy, dz)` — "with only this, the 5 mm error costs one call".

**V5 has no transform for a solid, and that had to be measured before promising
one.** Three routes, all tried on B30 2026-11-23:

* `Part`, `Body` and `Shape` declare **no** move/translate/position member
  (TypeInfo read by `GetNames`; the same read through `GetDocumentation` returns
  0 members on this build for every one of them, including the 110-member
  `ShapeFactory`, which is why an enumeration can lie about an interface).
* `ShapeFactory.AddNewTranslate2(iDistance)` and `AddNewAxisToAxis2(ref, target)`
  DO return a feature — `平移.1` / `定位变换.1` appear in `body.Shapes` — but it
  rebuilds nowhere: `UpdateObject` and `part.Update` both fail with the body, the
  pad and the body-as-selection as the in-work object, and the object exposes no
  `Distance`, `Vector`, `ElemToTranslate` or `Value` to set, so the argument the
  1-argument signature does not take cannot be supplied afterwards either.
* GSD's `AddNewTranslate(bodyRef, direction, distance)` is accepted and produces
  the body's **boundary**: its `Area` equals the solid's own (13450.0000 mm2),
  its `Volume` raises, and the part's volume does not change.

**So the tool moves the boundary and closes it back into a solid** —
`HybridShapeFactory.AddNewTranslate` + `ShapeFactory.AddNewCloseSurface` — and
then *refuses the result unless it is a rigid motion*: volume unchanged, area
unchanged (both to 1e-6 relative), and the centre of gravity moved by exactly the
vector asked for (5e-3 mm). Anything else raises `MOVE_NOT_RIGID` with both sets
of numbers, because "the volume grew" and "the body moved" are different claims.

Measured on B30, and each one is a case where a careless version loses material
silently:

| body | before | after | envelope |
|---|---|---|---|
| 25 × 45 × 80 block, +5 x | V 90000.0000 / A 13450.0000 | V 90000.0000 / A 13450.0000 | x 5..30 |
| block with a through hole, +10 z | 83716.8147 | 83716.8147 | z 10..90 |
| two disjoint pads in one body, +10 x | 102000.0000 | 102000.0000 | x 10..120 |
| block with four edge fillets, +5 z | 44690.9734 | 44690.9734 | z 5..45 |

Centre of gravity: (12.5, 22.5000, 40) → (17.5, 22.5, 40) for the first, which is
the requested (5, 0, 0) and nothing else.

**What the reply says the result costs**, because it is not what the report
imagined: the moved solid is a DEAD SOLID (one `封闭曲面.1`, no sketch, pad or
fillet history), it lands in a **new body** (`CloseSurface` inside the body whose
boundary it closes is circular and fails to update — tried), the source body keeps
every feature and is **hidden** by default so the view and the mesh envelope show
one solid, and a feature that referenced the source body's faces does not move
with it. A translated surface stays in geometrical set `<body>_MOVE`, hidden,
because the closed solid depends on it.

Refusals that happen before anything is touched: a zero vector (`BAD_ARGUMENT`),
a body with no solid (`BODY_HAS_NO_SOLID`, with the list of bodies), an assembly
as the active document (the same refusal the other feature tools give, naming the
remedy) and `document=<assembly>` (`NOT_A_PART_DOCUMENT`).

Tests 2588 (10 new in `test_reported_issues_2026_11_23_v0499.py`, including the
one that pins the COG check: same volume and area with an unmoved centre of
gravity is still `MOVE_NOT_RIGID`). B30 acceptance `b30_v0499_move_accept.py`
17/17; capability probes `b30_v0499_body_move_probe{,2,3,4,5,6,7,8,9,10,11}.py`
record every route that was tried and refused.

## [0.3.161] — 2026-11-23 · three ok:true calls that built the wrong solid

The 2026-11-23 report modelled a conveyor from a written spec - four parts, 15
instances, ~160 tool calls, no import - and finished with every part inside a
tolerance of the source. Three P0s shared one shape: **the call succeeded, the
geometry was not what was asked for, and only a volume comparison found out.**

**P0-1 - a 180-degree arc with `direction="ccw"` came out inside out.** The
report's cap: centre (211.171943, 18.704630) R6.142572, ends 180.0000023 degrees
apart. At exactly half a circle BOTH ways round sweep pi, so "past half a circle"
was decided by whether the coordinates came out a hair above or below antipodal -
4.0e-08 rad here, against a 1e-9 threshold. Three of the report's eight caps
flipped and five did not, which is why it looked random; nothing in the reply
said which half had been drawn. A sweep within `HALF_CIRCLE_TOL` (1e-6 rad, =
0.006 mm of arc at R100 and 20x the coordinate noise that produced the report's
4e-08) is now SET to pi and `direction` is kept, and the point form and the angle
form share one rule instead of two copies 1e-9 apart. The reply prints the arc's
**bulge apex** - the point halfway round - so which half it is can be read back
rather than inferred. Measured on B30: the report's cap bulges to (206.1402,
15.1814) instead of (216.2036, 22.2279), and the 125 mm capsule built from it
pads to **16541.7904 mm3 against the analytic 16541.7903**.

**P0-2 - `catia_fillet(radius=2)` with no edge named built 4 of 12 and said
`ok: true`.** The enumerated path handed every edge to the batch with
`strict=False`, justified by "the caller did not choose these edges". That was
right about the cause and wrong about the caller: the reply's first sentence read
"Every edge ... enumerated", the count 4/12 was buried in prose, and the 8 that
refused (the two end rims, whose ends land on the fillets the first four just
made) were invisible to anything that branches on status. It now raises
`PARTIAL_EDGES_FAILED` with `done`, `applied`, `rejected_reasons` and
`self_enumerated: true`, keeps `modified: true` because four DID build, and offers
the recipe the report validated: the 4 edges parallel to the extrusion in one
call, then ONE rim edge per end with `propagation='tangency'`. Measured on B30 on
the report's own 25x45x80 block: the one-call attempt gives 4/12 and V 89725.3096
(the report's 89725.31), the recipe gives **26 faces / 48 edges / 24 vertices,
V 89495.6695** - the corpus value to the digit. The arithmetic paragraph ("166 of
381 edges are shorter than 2R") now travels with the refusal instead of being
appended after the call that lost it.

**P0-3 - `run_plan(rollback=true)` froze the session behind a modal dialog.**
Deleting a sketch that is open in the editor makes CATIA put up
「无法删除正在编辑的草图」, and the COM call does not return until a human clicks
OK - the plan answered `partly_rolled_back` while the session sat behind the box,
and the reason was never named. The rollback now closes the sketch FIRST (the
plan built it, so the plan may close it) and says which one; `catia_delete_feature`
refuses the same name up front instead of discovering it in `except`. Two
follow-on corrections: a sketch's own axes are read for every name in a batch
BEFORE anything goes, so a cascaded sketch's `_FRAME` + 3 points are no longer
orphaned by `cleanup_frame_datum='auto'`; and a name that is gone by the end of
the batch is no longer reported as "could not be deleted" - the tree is the
arbiter. Measured on B30: the plan fails with `SK_FR` open, the reply names it,
**all 6 elements including the frame scaffolding are gone**, `verified: true`,
and the batch reply reads "Deleted 6 element(s) for 6 name(s) given. 4 of them
went with a feature this call deleted" instead of "Failed (4)".

**P1-1 - a semicircle refused as "chord longer than the diameter".** R30 with
6-decimal ends came out 60.00000075 mm apart, 3.75e-07 past the diameter, against
a 1e-9 tolerance - and the same sketch built fine in the report's other part.
`CHORD_TOL` is 1e-5 mm (100x below CATIA's own 1e-3 modelling precision, and above
the 0.7e-6 a rounded coordinate can produce), the refusal now prints the threshold
it used, and the numbers in the "centre moved" note go through `_fmt_gap` so a
7.07e-07 mm move is no longer printed as `0.0000`.

**P1-2 - the open-profile pre-check was finer than the record it checked.**
`SKETCH_HAS_OPEN_CURVES` used 1e-6 mm, which is smaller than the gap
`catia_sketch_arc` leaves when it records the ends CATIA actually drew, so every
profile mixing an arc with a line had to pass `allow_open_curves=true` - i.e.
switch the guard off - to build a sketch that was fine. `JUNCTION_TOL` is 1e-3 mm
(the same threshold `crossings` uses), and every free end is reported WITH the
distance to its nearest neighbour, so a 9e-7 rounding and a 0.0009 mistake no
longer print the same four-decimal coordinate.

**P1-3 - feature names do not survive a rebuild.** The same four fillets came
back as 倒圆角.13/.14/.18/.19, then .37/.38/.42, then .61/.62/.66/.67, so a list
written from a previous call could not be used - the report had to spend a round
trip on `catia_list_features` before every cleanup. `names` now accepts `*` and
`?`, expanded against the live tree, with the expansion printed
(`catia_delete_feature(names=['倒圆角.*'])` → "'倒圆角.*' matched 4 element(s)"),
and a pattern that matches nothing is REFUSED, because deleting nothing
successfully reads as a cleanup that happened. The fingerprint collision was
already refused with its candidates; that is the documented route, and it still
is.

**P2-1 - a component instance can be hidden by name.** `set_visibility(name=
"Part1.1")` answered "No tree node named ... in any of the 4 part(s)" because the
name was only looked for in a PART's tree, and an instance is not a tree node of
a part. Instances are now found (nested sub-assemblies included), hidden through
the product's own Selection, and **read back** with `VisProperties.GetShow` -
measured on B30, `(0, 1)` hidden and `(0, 0)` shown - so the reply states a
reading. `catia_list_components` carries `fixed: null` per component and one
`fixed_state` paragraph saying why: `Product.IsFixed`, `Product.Move.IsFixed`,
`Product.IsInactive`, `Product.IsRoot` and `Product.IsReference` all raise on this
build, and fixing a component is a constraint this environment cannot create - so
the only working route is still "insert the one that must be fixed first".

**P1-4 - `catia_edit_pad`, because a 5 mm error cost two rebuilds.** A feature's
depth can now be changed after it exists: `FirstLimit.Dimension.Value` reads and
writes, `SecondLimit.Dimension.Value` reads (and setting it on a one-sided pad
makes it two-sided), `IsSymmetric` reads. Measured on B30: a 25x45x80 pad set to
20 gives **22500.0000 mm3** (exactly 25x45x20) and reports "1125.0000 mm2 of area
per millimetre" - the sketch's own area - so a change that landed on the wrong
side is visible in the same sentence; adding a 5 mm second limit gives 28125
(exactly 25x45x25). The FAILED path restores the old values and rebuilds before
refusing, so `modified` is false only when that restore worked. The DIRECTION of
an existing feature still cannot be read or changed (`Pad.Direction`,
`Pad.Reversed`, `Pad.Symmetric`, `FirstLimit.Type` all raise `Item.X`), and the
reply says so rather than implying otherwise.

**P2-2 - no `method="exact"` exists, and now that is an experiment rather than a
shrug.** Re-probed on B30 for the report: a `Measurable` answers Volume and Area
and RAISES for `GetBox`, `GetBoundingBox`, `CenterOfGravity`, `MomentsOfInertia`,
`GetPlane`, `GetAxisSystem`, `Length` and `Perimeter` - on a whole body and on a
single face alike. The tool description carries the list, so the 0.5-0.7 % a
curved face's crown costs is a stated limit instead of an unexplained number.

**P2-3 - a seam is not a crossing.** `catia_close_sketch` said "THE OUTLINE
CROSSES ITSELF in 3 place(s): 'arc #1' crosses 'line #10' at (207.6510, 23.7380)"
- which is exactly where arc #1 starts and line #10 ends. The 0.0032 mm between
them is the drawing record's own error: an arc's ends are the ones CATIA drew, and
when they are not on the circle the centre moves to keep the radius. A third
category `seam` (both ends within `SEAM_TOL` = 1e-2 mm) now reports them as
"SEAMS, not crossings ... Nothing needs fixing", with the measured distance in
the sentence; every entry also carries `gap_a_mm` / `gap_b_mm`, so the
classification can be checked against numbers instead of trusted. A real crossing
still says CROSSES ITSELF.

## [0.3.160] — 2026-11-22 · a coordinate you can address, a document you can name, and a mirror that stays shut

The four items the 2026-11-22 reports left open. Two are new capability, one is a
correction of a claim this project had been repeating, and one is a refusal that
now carries the measurements which close it.

**P2-9 - a sketch element carries the coordinates it was drawn with.**
`catia_sketch_get_geometry` has published a `drawn_this_session` block for
several releases, and its own note said the opposite - "a line is known by its
index and its neighbours, not by its coordinates" - so "which line is index 3"
had no answer even when the coordinates were in the same reply (reported
2026-11-22, P2-9). Every element now carries `drawn` = the values the drawing
tool was given, matched to the LIVE index through the span that draw created: the
four lines of a rectangle answer with that rectangle's corners, a circle with
`cx`, `cy` and `radius`, and the sketch's own frame with nothing. Measured on
B30: 7 elements, indices 2-5 = `rectangle`, 6 = `line`, 7 = `circle`, 1 = none.
The note now states what the record IS - keyed by document name + sketch name, so
it survives a close/reopen inside one process (measured) and is absent in a fresh
process or for a sketch another client drew - and that it holds what was PASSED
IN, not what CATIA solved to.

**P1-17 - name the document instead of activating it first.** `catia_list_features`
and `catia_delete_feature` take `document=`. The reader does **not** activate
anything (measured: active `P17B` before and after, listing `P17A`); the writer
does, because every delete step resolves names in the active part - and the
switch is **verified**, with the holder named when a part held by an open
assembly refuses to come forward. A delete that silently resolved names in the
wrong tree would remove something nobody named; the reply says when the active
document moved. Naming a Product is refused with the way out
(`NOT_A_PART_DOCUMENT`), an unknown name with `DOCUMENT_NOT_FOUND` and "nothing
was measured or changed".

**P0-2 - the feature mirror is not expressible, and now that is three
measurements instead of one.** The shipped description said
`ShapeFactory.AddNewMirror` "takes only a plane". The 2026-11-22 report asked
whether another route existed, so the whole surface was read on B30:

| reading | result |
|---|---|
| `AddNewMirror(plane)` | 121 000 -> **242 000 mm3** |
| `AddNewMirror(feature_ref)` | 121 000 -> **242 000 mm3** (identical) |
| `AddObjectToMirror(seed)` | accepted, body still mirrored: 112 000 -> 224 000 |
| symmetric body + off-centre pocket | 232 000 -> **240 000**: the pocket is FILLED |
| `Object`, `MirroringObject` | both "can not be set" (only `MirroringPlane` is) |

So the single argument's kind does not matter and no seed route exists. The
refusal, the `feature` parameter and the description now say that, and the
two-call recipe points at the new per-element coordinates so the mirrored profile
can be typed from numbers.

B30 2026-11-22: `scripts/b30_v0497_acceptance.py` **22/22**, **2 552 tests**.

## [0.3.159] — 2026-11-22 · one message per refusal, and a tensor without a takeover

The 2026-11-22 pair of reports. The most important item is not a capability: it is
a **contradiction inside one reply** that a reader had already been misled by once.

**P8 - the refusal no longer argues with itself.** `catia_fix_constraint` refused at
`validate` with a message that names three measurement rounds and ends "WHICH LAYER
REFUSES IS NOT ESTABLISHED" - and the server envelope then **rewrote** it with
"the required CATIA automation API did not resolve (…). The API may be absent …
a stale pywin32 gen_py cache may be blocking resolution … delete the %TEMP%\gen_py
folder … A missing workbench licence can also lock methods." The schema had been
corrected in 0.3.154; the runtime constant was not. Root cause: the envelope
treated every `UNSUPPORTED_CAPABILITY` as its own to explain. It now only explains
a failure **nobody explained** (a bare `AttributeError`), and that paragraph no
longer names a cause it never measured. All four mate tools checked on B30.

**P2-22 - the 3x3 matrix without touching the front window.** `catia_get_inertia
(document=…)` answered `tensor: null` with `not_on_this_route`, and the documented
way to get a matrix was to call again with no `document` so that the part happened
to be active - which a batch check cannot arrange, and a part loaded in context
cannot do at all. The fix is not `borrow_focus`: the VBScript takes the **document**
and asks *that* document for its SPA workbench. Measured on B30 2026-11-22 on a
40x40x40 block: identical matrix to the active-document reading
(`1.70667e-05` on the diagonal), `ActiveDocument` unchanged before and after.
`tensor` now carries the matrix instead of staying null while the answer sat under
`inertia_matrix_kg_m2`.

**P1-21 - a bevel you can check.** A 25/20 two-distance bevel replied with its
arguments and nothing else. It now reads the feature back: `Mode=0`
(catLengthLength) is a real reading, and **`Chamfer.Length` /
`Chamfer.SecondLength` are not** - both raise `Item.Length` through the typed and
the dynamic dispatcher (measured 2026-11-22) - so the reply says the two numbers
are what was SENT rather than printing them as confirmed. It reports the volume
removed against the ideal `L*a*b/2`: **25 000.0 mm3 removed, 25 000.0 ideal** on a
100 mm edge, which is the check the 2026-11-21 report did by hand. New
`swap_distances=true` exchanges the two, and is refused (before CATIA is touched)
when there is no `length2` to exchange.

**P9 - one warning per statement.** An assembly of seven in-context parts repeated
one 300-character sentence seven times. Warnings are grouped by their statement:
**1 line naming all seven parts** on `hexapod_assembly`. The note also says what
the flag means, measured: **loading a part through its assembly does NOT set
`Saved=false`** (verified by reopening one), so a false flag is a real difference -
but a colour sets it too, and a colour cannot move a box. Two documents sharing one
part number are counted (`P05_legrod x2`) rather than repeated.

**P2-23 - a close that is not confirmed says what it checked.** The refusal used to
assert "NO open assembly references it - usual cause: a modal dialog" on a
top-level-only walk. The walk is now deep (into open sub-assemblies), and the
message states what was covered: *"every one of the N open Product document(s), to
every level of sub-assembly"*, or, when the walk itself failed, that an assembly
two levels down was **not** ruled out. Reported honestly here: the direct and the
nested cases both named the holder on B30 while fixing this, so the reporter's
exact state did not reproduce - which is precisely why the sentence had to stop
being a claim.

**P7 - the probe counts what it left open.** `documents_used` no longer says "closed
WITHOUT saving" (the description had already dropped it, the runtime had not).
`documents_left_open` is read from `Application.Documents` before and after:
**0** on B30, with the document list identical (41 entries before and after).

**P2-20 - a rule for 30 against 33.** `include_vertex_points=true` now also
publishes `distinct_vertex_positions`: on the reporter's P01 it is **30 of 30**, so
the difference from the source's 33 is three fewer PLACES, not one place counted
twice. `vertices_sharing_a_position` lists any coordinate carrying more than one
cell.

B30 2026-11-22: `scripts/b30_v0496_acceptance.py` **31/31**, **2 539 tests**.

## [0.3.158] — 2026-11-21 · the four that were left, and one that cannot be built

The rest of the 2026-11-21 report's list. Three are answers, one is a refusal with
the measurement behind it, and one is a note that now carries a control.

**P2-8 - a diagnosis you can read.** The full `catia_diagnose` was **80 222
characters** on B30 (capability_ceilings 63 752 of them, 79 %), so a client
truncated it and the answer had to be grepped out of a saved tool-result file.
`brief=true` keeps every section and every ceiling MEMBER WITH ITS STATUS, and
replaces each paragraph of evidence with `detail_chars` - **23 011 characters**
measured. `sections=["mcp","session"]` returned **3 584**. Dropping the entries in
brief mode was rejected on purpose: a missing member reads as "no such member",
which is the misreading this tool exists to prevent. An unknown section name is
refused with the list.

**P2-20 - which vertices, and what was dropped.** The reporter's P01 reproduces
exactly here: **33 faces / 65 edges / 30 vertices**. Their hypothesis was that a
consumed sketch wire coincides with a solid edge and the rule throws the real
vertex away with the sketch's; the new `include_vertex_points=true` answers the
question with coordinates instead of a total, and on their own part the answer is
**no**: all **26** dropped sketch-wire corners are at least **5.0 mm** from every
counted vertex, so nothing was merged. A scene built for it - a 20x30 pocket whose
profile corners land exactly ON the block's bottom edge - counts the new corners
(10 faces / 24 edges / **16** vertices), which is the same check from the other
side. So the count is not losing coincident corners, and the missing three are a
difference between the two kernels that a total cannot settle: the tool now
publishes both point lists (and says how many datum-plane "corners" at 1e6 mm were
left out) so the comparison is point by point.

**P1-13 - the mid-plane cut's face count, measured both ways.** The note the
report asked for is now in the reply, but not as the mechanism it proposed: on
their P01 the split produced 37 faces against the source's 33 with duplicate
pairs (28.901 and 1191.621 mm2), and a controlled through-cut from the mid-plane
of a 100x60x20 block here produced **10 faces - exactly what the one-sided cut
from the top produced**. So "each face the profile crosses is split in two" is
false as a law; the reply carries both measurements and the advice (cut one side
from an offset plane if faces are the yardstick).

**P2-15 - the scaffolding a batch delete leaves, said out loud.** Two defects, one
cause: the cleanup loop only walked the sketches this call deleted *itself*, and
`quiet=True` swallowed every refusal. Deleting a consumed sketch the way the tool
recommends - `names=["凸台.1","FR_A"]` - cascades the sketch, so no cleanup ran and
the reply said nothing at all; the `_FRAME` plane and its three points stayed
behind silently (measured on B30 2026-11-21). Cascaded sketches are now in the
same loop, and the reply states what remained per sketch, why `auto` refused, and
the by-name route that still works once the sketch's own name has stopped
resolving (`catia_delete_feature(names=['FR_A_FRAME','FR_A_FRAME.O',...])`).

**P2-19 - `hide_spec_tree` cannot be built, and neither can an automatic crop.**
Measured on B30 2026-11-21, a 300x400 capture: **no member reports the viewport
rectangle or the tree's width** - 18 plausible names on Application / Window /
Viewer3D (SpecTreeWidth, SpecTreeVisible, DisplaySpecifications, ViewportWidth,
Layout, ...) all answer "not found"; `Viewer3D.Width/Height` answer the CAPTURE
size; `Window.Width/Height` answer **116/0** for that same window; `Viewpoint3D`
exposes no `Eye`/`SightDirection`/`UpDirection` (only Zoom, ProjectionMode,
FieldOfView), so the model's box cannot be projected into pixels either. Hiding
the solid to diff it out was tried and does not work: with the body hidden the
whole viewport is redrawn (the ground grid goes with it) and the two frames differ
from y=143 to the bottom edge. `crop=[x,y,w,h]` stays the route, and the
description now carries these measurements so the next caller does not ask again -
the tree band is a caller decision, and it does change with language pack and font
size, as the reporter observed.

### Verification

B30 2026-11-21, `scripts/b30_v0495_acceptance.py` **25/25**, one run: A the full
report 80 219 / brief 23 011 / two sections 3 584 characters, all 49 ceiling
entries and their statuses kept, a bad section refused; B P01 33/65/30 with 30
points and the nearest dropped corner 5.000 mm away, and the purpose-built notch
counting 10/24/16; C the mid-plane reply carrying both measurements while its own
control reads 10 faces against the one-sided cut's 10; D the batch delete naming
`'FR_A' (4 element(s))` and the by-name route, with the four elements still in the
tree afterwards. **2 524 tests.**

## [0.3.157] — 2026-11-21 · one call for the four instances a rebuild breaks

The 2026-11-21 report's P1-11 / P1-12. Rebuilding two part files left eight
instances unreadable: each kept its pose, none could read `PartNumber`, reopening
the assembly did not mend them, and the repair cost one `catia_replace_component`
call per instance plus one `catia_rename_component` per instance to get the `.1`
names back - sixteen calls for two parts.

**Reproduced from nothing, on B30 2026-11-21.** A 100x60x20 block; an assembly
holding four instances of it at four poses; save; close (the assembly takes its
part with it); rebuild the file as 120x80x30; reopen. Result: **4 of 4 broken**,
`part_number: null` for every one, and all four poses intact (0, 150, 200 and
150/200/40) - and a second close/reopen cycle left them broken. Then ONE call -
`catia_replace_component(component_name=[...4 names...], file_path=..., keep_name=true)`
- put all four back: `replaced: 4`, `max_pose_difference_mm: 0.0`, every entry
`name_kept: true`, `PartNumber` reading `A1_Piston_v3` again, the assembly at 4
components with nothing broken.

**The warning had to move.** The report asked `catia_new_part(overwrite=true)` to
warn when the file is referenced by an open assembly. It cannot be reached there:
measured first, with an assembly open the parts it references ARE in
`Application.Documents` (`component_of=<assembly>`), and closing one answers
"STILL OPEN ... the close request was accepted and deferred" - so the overwrite is
REFUSED with `DOCUMENT_ALREADY_OPEN` before any file is written. That refusal is
where the sentence now lives, because it is both the moment a caller is about to
do it and the last moment the instance names can still be read:

> ... Nothing was created. It is also pointed at by 4 instance(s) in 1 open
> assembly document(s): A1_Asm.CATProduct ('A1_Piston.1', 'A1_Piston.2',
> 'A1_Piston.3', 'A1_Piston.4'). Overwriting the file gives it a NEW internal
> document id, and this build resolves an instance by that id, so those instances
> would keep their poses and would throw on PartNumber/ReferenceProduct - closing
> and reopening the assembly does NOT repair them ... The repair is ONE call per
> part: catia_replace_component(component_name=[the names above], file_path=...,
> keep_name=true) ...

The same sentence appears in the present tense on a successful overwrite, for the
state where the file is not loaded (an assembly whose instances are ALREADY broken
does not keep its part open): `total: 0, unreadable: 4` in the measured run.

**What changed in the tools.**

- `catia_replace_component` takes a LIST of instances. Every name is resolved
  BEFORE the first insert - measured: a list of `[P05.1, NoSuchInstance.9]`
  leaves the assembly at 2 components - duplicates are refused, and a failure
  mid-batch STOPS the run and answers `REPLACE_BATCH_INCOMPLETE` with `replaced`,
  `failed_at` and `not_attempted`. It stops rather than skips because a replace
  that fails its pose check leaves BOTH instances in the tree, so continuing would
  pile up unknown state.
- `keep_name: true` renames the new instance back after the old one is removed.
  Measured to be necessary rather than cosmetic: with the name free again, CATIA
  gives the next insert `.1` again, so all four repairs landed as
  `A1_Piston_v3.1` and only the rename kept the tree matching the call table. The
  rename is READ BACK; a name CATIA does not take is reported, not assumed.
- `catia_list_components` publishes `broken_instances` and `broken_by_part` beside
  the `broken` count, and its note names the one-call repair with the actual
  instance names. It used to say "replace them with catia_add_component", which
  cannot keep a pose and cannot take a name - the wrong tool for this repair. A
  broken instance whose NAME cannot be read is counted, not listed: no call can
  address it, and saying otherwise would send the caller to a dead end.

**Not done.** Warning on the overwrite itself (measured unreachable - the file
cannot be freed while its assembly is open), and P1-13 / P2-15 / P2-8 / P2-19 /
P2-20, queued as before. `keep_name` does not save the constraints that
referenced the old instance; nothing on this surface can.

### Verification

B30 2026-11-21, `scripts/b30_v0494_acceptance.py` **29/29**, one run: A the
refusal names all four instances, the assembly and the repair; B close - rebuild -
reopen gives 4 broken with poses intact, and a second reopen does not mend them;
C one call restores all four at 0.0 mm with their names; D the second rebuild goes
through and warns with `unreadable: 4`; E without `keep_name` the repairs land as
`E1_Piston_v2.1` / `.2`; F a bad name in the list changes nothing.
`scripts/b30_v0494_state_probe.py` is the state machine the placement rests on
(when a referenced part can be closed, and what CATIA answers at each step).
**2 508 tests.**

## [0.3.156] — 2026-11-21 · a bevel that was always possible, and a residual you can read

The 2026-11-21 report carries twenty items from three rounds of rebuilding an
inline-four engine assembly. Four are answered here, each measured before and
after; the rest are listed at the end with the reason they are not.

**P0-1 - two-distance chamfer, which was never missing.** `catia_chamfer` offered
length+angle only, so the report cut two triangle sketches to get a 25/20 bevel
on its P04 cover. `AddNewChamfer`'s third argument has always selected
catLengthLength (mode 0), where the sixth argument IS a second length. Measured
on a 100 mm cube edge: 25/20 removes exactly **25 000 mm3** (25*20/2*100), against
**11 374 mm3** for 25 mm at 20 deg - a factor of 2.2, which is why the volume is
the judge and the face count is not. `length2` is now a parameter; the default
call and its refusals are unchanged, and the keyword is passed only when it is
set, so every existing test double keeps its shape.

**P1-14 / P1-16 - a residual written so it can be read.** A 1.4e-9 mm gap was
printed as `0.000000` while the message said the arc was "off its own circle": a
reply that asserts a disagreement and then shows zero. And the tolerance was a
FLAT 1e-9 mm, which on R40 demands 2.5e-11 of RELATIVE accuracy - past what a
double holds - so a p1/p2 computed outside CATIA failed on arithmetic rather
than on geometry, and the caller's only recourse was to add digits until it
passed. The tolerance now scales with the radius (`1e-9 x max(1 mm, R)`: 6e-9 mm
at R6, 4e-8 mm at R40, still six orders below CATIA's own 1e-3 mm modelling
precision), gaps below 1e-4 mm are printed in scientific notation, and the
refusal states the tolerance it was compared against.

**P1-17 - an assembly is not a Part, and the refusal says what to do.** "Active
document 'X.CATProduct' exposes no 'Part'" now continues with the remedy
(`catia_activate_document`) and with the fact that the measurement tools taking
`document=` do not need it.

**P1-18 - `catia_get_inertia` accepts the words its own reply uses.** It rejected
`scope` with "must NOT have additional properties" while answering with
`scope: "active_body"` (the no-argument route) or `"main_body"` (`document=`
naming a part). Both are now legal and mean the same thing; anything else is
refused with the reason rather than silently dropped.

### Not in this release, and why

- **P0-2 feature-level mirror** - `ShapeFactory.AddNewMirror` takes a plane and
  nothing else; its `Object` property (the seed) was measured **read-only** on
  B30 2026-11-18 ("Property 'AddNewMirror.Object' can not be set", for the
  feature, for a reference to it, before and after an update). The tool refuses
  with `MIRROR_SEED_UNSUPPORTED` and names two working recipes. A
  `mirror_features()` wrapper cannot exist on this API.
- **P0-3 assembly constraints** - environment, unchanged since 0.3.154: the four
  mate tools refuse at the validate stage, `catia_probe_assembly_constraints`
  answers the machine, and nothing here can name a licence or a configuration as
  the cause.
- **P1-4 mid-plane `through_all` cutting one side** - the report found the
  correct call (`direction='both'`); making it the default would change geometry
  for every caller who relied on the one-sided result, so the fix belongs in the
  description, which already says the sketch is split into two one-sided cuts.
- **P1-6 isolated sketches that would not delete** - the report itself reports
  it did not reproduce in round three, and suspects address-by-auto-name
  (`草图.5`) rather than isolation. Not changed without a reproduction.
- **P1-7 edge-anchor cost** - caching the edge table was measured and rejected in
  0.3.151: a stale reference does not fail loudly, it puts the fillet on whatever
  edge now holds that index.
- **P1-11 / P1-12 broken instances after `new_part(overwrite=true)`** - real, and
  the next thing to do: a `keep_name` for `replace_component` plus a batch form,
  which turns the report's 8 calls into 1, and a warning when `overwrite` hits a
  file an open assembly references.
- **P2-8 `catia_diagnose` output size**, **P1-13 face-split note**, **P2-15
  FRAME leftovers**, **P2-19 `auto_crop_to_part`**, **P2-20 vertex exclusion** -
  queued; P2-20 needs the report's part to reproduce before its rule is touched.
- **P2-9 sketch coordinates** - CATIA's `Point2D` has no readable X/Y on this
  build; the reply already says which coordinates come from the session's draw
  log and which from the model.

### Verification

B30 2026-11-21, `scripts/b30_v0493_acceptance.py` **13/13**: 25/20 removes
25 000.0 mm3 and the 20-degree control removes 11 374.07; R6 at 1.4e-9 mm is
accepted while R40 at 4e-4 mm is refused with `0.000400` and `4.000e-08` both in
the message; `scope='main_body'` answers the same 24 000.0 as no scope and the
reply echoes `active_body`; `delete_feature` on an active assembly names
`catia_activate_document`. **2 484 tests**.

## [0.3.155] — 2026-11-20 · a budget in the description, because the cost does not shrink

The 2026-11-20 report's P2 - a 17-instance assembly measuring its box in 200 s -
went to 87 s in 0.3.153, and 0.3.154 measured that scene to say so. Neither
version told a caller what to expect BEFORE the call: the description quoted
"minutes" for a 70-instance assembly and nothing about the parts that make it up.

This adds the budget, taken from that measurement: 7 parts, 17 instances, the
first touch of a part costing 1.8 s (small frame), 3.9-13.6 s (crank arms, leg
rod) and 19.0 s (link, which also paid an STL export) - so 87 s cold and 13 s
warm on `method='vertices'`, and 128 s cold on the default mesh route, where
every part pays an export instead of a topology build.

It also states why there is nothing cheaper to switch to, so the next round does
not re-probe the same dead ends: `Measurable`, `Part`, `Body` and `SPAWorkbench`
expose no bounding-box member on this build (probed through the real dispatch),
and the STL precision `ExportData` uses is a global CATIA setting that cannot be
passed per call - changing it would mean changing the user's configuration.

The model a caller can act on is in the same sentence: instances are free once
their part is bounded, so the number to plan with is distinct parts, not
instances; and `component=` measures only what is needed.

No behaviour changed - same routes, same numbers, same refusals. Four tests pin
the budget, the route each number belongs to (87 s is `vertices`, 128 s is the
DEFAULT, which is the slower one), and the two reasons it cannot be optimised.
2 473 tests.

## [0.3.154] — 2026-11-20 · the evidence that could not carry the conclusion

0.3.153 closed P0 with a sentence it had no right to: *"the Fix UI command is not
registered either: 'Fix' and 'CreateFix' both answer 'unknown command' while
'Update' is known"*, read as proof that the Assembly Design constraint package
was missing. The round that produced it never ran a control. This one did, and
the sentence is gone.

**The control.** `Application.StartCommand` does not validate its argument on this
build. Measured on B30 2026-11-20, one session, nine names:

| name | what it is | StartCommand | message boxes |
|---|---|---|---|
| `Update` | a known global command | returned None | 0 |
| `Fit All In` | the doc's own example | returned None | 1 |
| `Hide/Show` | another readable name | returned None | 1 |
| `Fix` | 0.3.152's string | returned None | 1 |
| `CATAssembly.CreateFix` | the exact key in `CATAssembly.CATRsc` | returned None | 1 |
| `CATAssembly.CreateFixT` | Fix Together | returned None | 1 |
| `ZzzNoSuchCommand` | **negative control** | returned None | 1 |

An unknown name is accepted and opens the same `未知命令` box as `Fix`, so the box
carries no information about the command set - only about the string. The
resource file also names `CATAssembly.CreateFix` and `CATAssembly.CreateFixT`,
which is what `Fix` and `CreateFix` were probably meant to be; neither changes the
answer, because the validation that would make it meaningful does not happen.

**This was a consistency defect, not a new discovery.** `export.py` has said
since 0.3.151 that "`Application.StartCommand` does NOT validate the command name
(an unknown one is accepted and then opens a modal 未知命令 dialog on the
automation thread; re-measured 2026-11-19, it hangs the caller)". The same fact
was written correctly in one file and inverted in four others.

**What is withdrawn.** The claim, and the inference it supported, from
`catia_fix_constraint`'s description, `_CONSTRAINT_EXPLAIN`, `_CONSTRAINT_CEILING`
in `document.py`, the `capability_ceilings` entry, and the probe's verdict text.
Every one of them now says `WHICH LAYER REFUSES IS NOT ESTABLISHED` and stops
there: the assembly collection refuses and the sketch collection accepts, and
that is everything this surface can see.

**What the licence probe found, and why it settles nothing.** With B30 being the
machine under test, the licence was checked directly rather than described:
`SystemConfiguration` exposes no `Licenses`/`License`/`Licence` member on this
build (probed through the real dispatch - `Licenses` raises `AttributeError`, not
an empty collection); `C://ProgramData//Dassault Systemes` holds only `DraftSight`
and no `Licenses` directory or nodelock file to read; and the binaries are all
present (`CATConstraintModeler.dll`, `CATConstraintModelerItf.dll`,
`CATConstraintModelerUI.dll`, `CATAssemblyCommands.dll`), so "incomplete install"
is out. A licence and a configuration remain equally possible, and nothing here
separates them.

**The probe now reports the control instead of resting on it.**
`catia_probe_assembly_constraints` runs `'Fix'` and `'ZzzNoSuchCommand'` together,
publishes `ui_command.StartCommand_validates_names`, `negative_control` and
`informative: false`, and marks the step `ok: null` - neither pass nor fail,
because a `false` there would be read as "the command is missing", which is
exactly the mistake being corrected. Measured: both names return, both open one
box, constraints 0 → 0, `INDISTINGUISHABLE`.

Seven tests pin the withdrawal: the asserting sentences may not return, each file
must say what is left instead, the probe must ship the control and publish
whether names are validated, the step may not pass or fail, and the two files that
describe `StartCommand` must agree. The last one is the test that would have
caught 0.3.152.

Nothing about the tool surface changed for callers: the four mate tools still
refuse at the validate stage with `modified: false`, and `force: true` still
reaches CATIA. What changed is the reason they give.

## [0.3.153] — 2026-11-20 · a capability that refuses instead of failing, and a box that stops paying for a sample

The 2026-11-20 re-test of 0.3.152 confirms P1/P3/P4/P5 and leaves P0 and P2
open, plus one new documentation defect (P6). Its sharpest sentence is about the
declaration that was already there: *"现在描述里虽有文字声明，但工具仍可被调到并返回
COM_ERROR"*. A tool that says it is unavailable and then goes to CATIA anyway
teaches the caller nothing at the moment they need it.

**P0.1 - the four mate tools refuse BEFORE CATIA is called.** `catia_fix_constraint`,
`catia_coincidence_constraint`, `catia_offset_constraint` and
`catia_angle_constraint` now answer `UNSUPPORTED_CAPABILITY` at the **validate**
stage with `modified: false`, naming the three rounds of measurement, the sketch
control that makes them mean something, and the way back in: `force: true` runs
the old path and reports what CATIA says, which is what to use after a licence or
configuration change. Measured on B30 2026-11-20: the refusal happens in **0 ms**
(the first COM call is never made), `force: true` still reaches CATIA and gets
CATIA's own `方法 AddMonoEltCst 失败`.

**P0.2 - `catia_probe_assembly_constraints`: one call, one verdict.** It builds a
THROWAWAY product with two part components plus a THROWAWAY part, tries Fix
(AddMonoEltCst with the Reference from `Selection.Item(1).Reference`), tries a
coincidence between the two, tries the UI command `Fix` - a message box is
answered from a watcher thread while the call is in flight, so an unknown command
cannot freeze the worker - and then runs the CONTROL: the same
AddMonoEltCst(0, Reference) on a sketch. Both documents are closed without
saving, so the caller's model and the disk are untouched. Measured on B30
2026-11-20: **ENVIRONMENT_LIMITED** in ~15 s, with the workbench id read as
`Assembly`, the sketch control creating `固定的.1`, and `'Fix'` answering
"unknown command" where `'Update'` is accepted.

Two things this round establishes that the earlier rounds did not: the workbench
was **never** the problem (`GetWorkbenchId()` = 'Assembly' with the product
active, and `StartWorkbench` is a no-op on this build), and the refusal is
**not ours** - the same call on a sketch succeeds in the same session. The
ceiling entry now says both, with the third independent report as the source.

**P0.3 - the pseudo-constraint API is still declined, and now for a stated
reason.** The report asks for a third time for `coincident(a,b)` / `offset(...)`
that silently becomes absolute transforms. It is not built: a tool that writes a
placement and calls the result a constraint would erase the one distinction this
project's replies spend their words on. What the report actually needs - a
caller who knows, before committing to an assembly, that this machine cannot
constrain one - is now one tool call away.

**P2 - a part with more vertices than the cap is bounded from its MESH, not from
a sample.** Measured on B30:

| | before (0.3.152) | now |
|---|---|---|
| 582-vertex part, `method='vertices'` | 41 054 ms, max y **3.1941** | **1.0-1.6 s**, max y **46.1033** |
| assembly, 2 instances of it + 1 small part | ~140 s of sweeps | **19.5 s** cold, **1.5 s** warm |

The route is decided before the expensive part: the topology search that answers
"how many vertices" has already run, so a part over the 200-vertex cap goes
straight to its mesh (`source: mesh_fallback`,
`mesh_reason: more_vertices_than_the_cap`, and the part entry carries
`refused_vertices`). `allow_truncated: true` restores the old sample, still
labelled `vertex_sweep_truncated` with `vertices_missed`.

The remaining 19.5 s is the STL export of the heavy part, not the sweep; the
second call over the same assembly answers in 1.5 s. And the route that would
have made all of this moot does not exist: `Measurable` exposes **no**
bounding-box member on this build (`GetBoundingBox`, `GetBox`, `GetExtents`,
`GetEnvelope`, `GetDimensions`, `BoundingBox` - all absent through the real
dispatch, measured 2026-11-20), and neither does `Part`, `Body` or
`SPAWorkbench`. So the choice is between the vertex sweep and the mesh, and on a
heavy part the mesh is both cheaper and tighter.

**P6 - the `auto` description said the opposite of the code.** One paragraph said
"on an assembly 'auto' is the mesh route" and the `method` parameter said "auto
reads each component's VERTICES". The code has said `force_mesh = method in
('mesh', 'auto')` since 0.3.114, so the parameter text was simply stale - and it
is the text a caller reads while choosing. Fixed, and a test now pins both the
sentence and the source line it describes, because the next edit that moves the
code must move the sentence with it.

## [0.3.152] — 2026-11-19 · an unavailable capability that now says why, a 13-tuple that no longer needs hand-transposing, and a box that was the box of a sample

The 2026-11-19 report (against 0.3.151) is a hexapod built from a spec table: 7
parts, 17 instances, placed to 4.45e-10 mm, and five things it could not do.
P0 is answered by one more round of measurement - which found the reason the
earlier rounds were looking in the wrong place - and by saying it in the tool
catalog instead of in the ninth call.

**P0 - assembly constraints: the workbench was never the problem, and that is
now measurable.** The previous wording said StartWorkbench "answers OK ... so
that OK is not evidence of anything". True, and not the point:
`Application.GetWorkbenchId()` answers **'Assembly'** with the product document
active, so the assembly workbench is up; `StartWorkbench` is a **no-op** on this
build (it returns None for a name that does not exist and does not change the
id even when asked for 'Part Design'). With the workbench up, AddMonoEltCst
still answers E_FAIL for **all 14 constraint type codes** - on the root
product's collection and on a child's, in an assembly whose part was created in
place and in one built from saved .CATPart files, with the element given as the
component, its ReferenceProduct, the root product, and (a route no earlier round
tried) **`Selection.Item(1).Reference`**, which does return a Reference here.
`Product.CreateReferenceFromObject` does not exist. AddBiEltCst fails the same
way.

What makes those failures mean something is a control in the same session:
`AddMonoEltCst(0, Reference)` **on a sketch** creates `固定的.1`. Same method,
same code, same argument type, same CATIA. And the UI command is missing too:
`'Fix'` and `'CreateFix'` both answer "unknown command" while `'Update'` is
accepted, i.e. the constraint commands are not registered in this session's
command set. That is the first evidence in three rounds that points at the
Assembly Design constraint package rather than at our arguments - a licence or
configuration change could alter it; nothing this server does can.

So the four tools now say `UNAVAILABLE IN THIS BUILD` in their descriptions,
`catia_diagnose` publishes a `capability_ceilings` entry (status
`UNSUPPORTED_ON_B30`) carrying the same evidence, and the refusal itself was
rewritten. No pseudo-constraint layer was added: a tool that silently writes
transforms and calls the result a constraint is the ambiguity this project keeps
removing.

**P1 - `transform_13`, and the transpose trap made visible.** The report feeds
SolidWorks-style 13-tuples (nine rotation entries in COLUMN order, translation,
scale) and had to transpose by hand; done wrong once, 17 instances came out with
correct positions and orientations 20.3-180.0 deg off. `catia_set_component_transform`
now takes `transform_13` + `translation_unit` ('mm'/'cm'/'m', scale must be 1).
CATIA's own nine numbers ARE "where local x, y, z point", i.e. the columns, so
the conversion is a unit change and a scale check - **not** a transpose. That
matters: the first version of this conversion transposed, and the acceptance
call caught it (a 90 deg turn placed 180 deg out, cell A of
`scripts/b30_v0486_acceptance.py`). Every read-back now also reports
`if_read_transposed.differs_by_deg`, the angle a transposed feed would have
cost, and says so when the instance is symmetric and cannot prove the
convention at all (0 deg).

**P2/P3 - a capped vertex sweep is not a lower bound, it is the box of a
sample.** The report measured 178 s over 7 parts and 2.7 mm of error it believed
was chording. Measured on a 194-point outline with 582 vertices, B30
2026-11-19: `method='vertices'` reads 200 of 582 and answers max y **3.1941**
where the part reaches **46.1033** - 42.9 mm short, on a side it never visited -
in **41 054 ms**. `method='mesh'` on the same part: **46.1033** in **181 ms**.
Cold measurables cost ~128 ms each (first 677, then 260, 263...) while warm ones
cost 4 ms, and the cost is per part DOCUMENT, not per session: a second 582-vertex
part in a new document paid 71 087 ms again; a 24-cell part paid 767 ms. So
`bounds_code` is now `vertex_sweep_truncated`, with `vertices_missed`,
`exact_envelope: false`, and a first-sentence `summary` key - the reply's text is
the JSON, so "message 第一句" had to become the first KEY. The `auto` route
already took the mesh (0.3.114) and stays.

**P4 - `save_as_copy(part_number=...)`.** A copy made by the operating system
carries the original's 零件编号 inside it, so inserting it produced
`P05_legrod.6` for a file called `P06_mir_legrod.CATPart`. The copy is now
opened once, rewritten, saved and closed, with the original re-activated whether
that succeeded or not; a failed rewrite says the file exists and still carries
the OLD number, rather than leaving the caller to discover it in the tree.
Measured: instances inserted from the copy are named `P06_mir_legrod.1`.

**P5 - `strict_arc`.** The centre move is 0.0028 mm on the report's web arc and
was 0.0008 mm on each of its four ear arcs - which came back as 0.22 mm³ of
volume difference. `catia_sketch_profile(strict_arc=true)` refuses it instead:
`ARC_ENDPOINT_OFF_CIRCLE`, the deviation to 1e-6 mm, both real fixes named, and
nothing drawn. The default is unchanged.

## [0.3.151] — 2026-11-19 · the arc that was rebuilt for no reason, and a 27-second pass that only read a length

The 2026-11-19 acceptance of 0.3.150 reports 8 closed / 3 partial / 1 untouched /
2 declined, and no regression: the same geometry rebuilt to 3791.12 mm³ against
0.3.149's 3789.32, closer to the source record. It also withdraws its own §2 of
the previous round, and that withdrawal is accepted here - see the last section.

**§3.1 - an arc whose ends are 0.0027 mm off its circle is no longer rebuilt at
0.09 mm.** 0.3.120 rebuilt the circle through the two endpoints and the arc's
MIDPOINT, to close profiles whose ends were fitted a few hundredths off. That
midpoint is not data: it is computed from the radius the caller gave. Feeding it
back as a third constraint added no information and froze the wrong degree of
freedom, so the entire residual came out as a radius change - amplified by
1/(1−cos(sweep/2)), which is 34× for a 28° arc and 3.4× for a 90° one. The
report's web arc (R72.367, ends 0.0027 mm off - its own arithmetic says 0.0035,
same conclusion) came back as R72.4594 with the centre 0.0924 mm away, and two
faces the drawing calls coaxial came out 0.09 mm apart. The same amplification
turned a 0.0005 mm error on the star's R10 into R9.7386.

Two endpoints plus a radius leave exactly one degree of freedom - which side the
centre is on - so the radius is now KEPT to the last bit and the centre moves by
the size of the error itself. Measured on B30 2026-11-19: the report's arc keeps
R72.3670 with the centre 0.0028 mm away, the sketch reads back
`radius_mm: 72.367` (`catia_sketch_get_geometry`), the profile closes, and the
pad builds. The reply says both numbers and names the amplification it avoided,
because the old behaviour was invisible: the sentence used to report only the
result. Above 5 % of the radius in centre drift the call is still refused - that
part of P1-5 from the previous round stands.

**§3.2 - `ARC_RADIUS_MISMATCH` no longer recommends the half circle.** It used to
say "pass radius=0.1768 (what the endpoints say)", and 0.1768 was the
circumradius of the three points - half the chord - i.e. the HALF CIRCLE through
the two ends. Following that advice turns a 90° corner into a 180° one: from
"the profile will not close" to "it closes and is the wrong shape", which is
harder to find. The refusal now names the two real fixes and their consequences:
keep the centre and pass R0.2500 (the distance of the ends from it), or keep
R0.3500 and move each end 0.1000 mm onto that circle. The half circle is named
explicitly as NOT one of them. `data` carries all of it:
`radius_keeping_centre_mm`, `radius_from_each_end_mm`, `endpoint_moves_mm`,
`semicircle_radius_mm`, `centre_move_to_keep_radius_mm`.

**§3.3 - naming an edge is now 7.7× cheaper, because the expensive call was
`GetMeasurable` and only a fingerprint needed it.** Measured on B30 2026-11-19
(probe v0468, a 288-edge star): `topology_cells` 4 477 ms, the NLS pass 1 185 ms,
and `SPAWorkbench.GetMeasurable` **26 219 ms for 288 edges** - 91 ms each, against
3.6 ms each on the second pass, because SPA caches measurables itself. `Length`
was 312 ms of that. So the pass existed to create the measurables, not to read
lengths, and the anchor path was paying for it twice (once to fill the edge
table, once to measure distances).

`_edge_table(lengths=False)` builds rows with faces and no length, and
`_length_filler` reads a length only for the rows that need one - the matched
edge, the tie candidates, or the whole table on a "nothing matches" path where
the reply quotes what it looked at. `catia_list_edges` and the anchor path are
unchanged in what they report. Measured: one chamfer by name **34 079 →
4 452 ms**; the reply's label still carries the length (`Edge.12
(L10.4194|Sketch.1;94|Pad.1;2)`) because exactly one row is measured.

The anchored path cannot skip the pass - an anchor has to be measured against
every edge to find the nearest one - so it now says so. The reply reports
`edges resolved 30 186 ms over 288 edge(s), 105 ms each` and, above 8 ms per
edge, that `Edge.N` from `catia_list_edges` skips the pass. The report's second
suggestion - caching the edge table between calls - is declined with the reason:
it would save the enumeration (`topology_cells` + NLS, 5.6 s here) at the price
of handing back references from before a rebuild, and a stale reference does not
fail loudly, it fillets the edge that now has that index. The measurements that
made the trade visible are in the reply instead.

**§3.4 - the pad schema said the extents "swap"; the code flips them.** The
description now says what the code does, with the worked example: `limit1=1,
limit2=4` with `direction='reverse'` gives z −4..+1, not −1..+4.

**§3.5 - `catia_screenshot` can set the resolution after all, and the note that
said it could not was wrong.** 0.3.103 measured "Window.Width/Height do not
change it" on a MAXIMIZED window, where the setter is a no-op, and generalised
one window state into "cannot be done". Measured on B30 2026-11-19: 600×877,
1100×900 and 1600×900 requested gave files of exactly those sizes. `width`/
`height` now resize the window before the capture and put it back afterwards
(default 0 = leave the window alone, which is what the old advisory-only
parameters effectively did).

One trap, measured twice: a resized window is not a resized VIEW yet. On a
document created in the same automation call, a capture 0.25 s after setting
1200×800 wrote 808×744 - CATIA lays the view out in its own message loop, which
is busy running the call. A one-second pause is enough; `Reframe()` and
`Activate()` do not help. So the written size is verified and the capture
retried (up to three attempts), which costs nothing when the first one is right.

`crop=[x, y, width, height]` now cuts the written file with Pillow - the second
"sorry, no" from 0.3.103 that turned out to be only true without a decoder.
Pillow is NOT a runtime dependency, so the crop is guarded: without it the reply
says the image was not cropped instead of writing a quietly uncropped one. The
picture still contains the specification tree and the axis triad and neither can
be suppressed: no viewer member controls them, and `Application.StartCommand`
does not validate its argument - re-measured this round, a guessed command name
hangs the caller instead of raising. That part of P1-8 is final: crop it out.

**§2 - the face count was never the split's fault, and the 0.3.150 entry was
wrong to repeat it.** The report built the same shaft with one pad and with two
and got 72/191/120 both ways - CATIA merges the coplanar walls, so the split
face does not exist. `limit1`/`limit2` stay (one feature, shorter tree, 3791.12
against 3789.32) and the schema no longer claims a face count; what it claims is
the tree and the volume. Nothing else in this release chases the 72 vs 47: the
report's own face census shows 46 of the 72 are slivers ≤ 0.016 mm² at coplanar
overlaps between the web, the ribs and the revolved shell, which is a kernel
difference and not something a feature count can fix.

### Verification

B30 2026-11-19: `scripts/b30_v0472_acceptance_arc_and_cost.py` **18/18** -
the arc drawn at R72.367 with the radius read back from the sketch, the refusal
naming both fixes and leaving the sketch empty, 288 edges named at 5.5 s against
37.5 s anchored, a 1200×800 capture with the window restored, a 300×200 crop.
Regressions: 0.3.150's **28/28**, 0.3.149's **26/26**. **2423 tests**.

## [0.3.150] — 2026-11-19 · two extents on one feature, and where the seconds went

The 2026-11-19 report built four parts and an eight-instance assembly from a text
description with no imported geometry, and it is the most demanding field test
this server has had. One P0, eight P1s, five P2s. This release answers all but
two of them, and the two it does not answer are named at the end rather than
quietly dropped.

**P0-1 - assembly constraints are not available here, and now the assembly says
so before you build it.** Twelve routes have now been measured on V5-6R2020 B30,
five of them added this round at the report's suggestion: `AddMonoEltCst` with
the component, its `ReferenceProduct` and the root product;
`CreateReferenceFromName` with three path shapes (all E_FAIL);
`ApplyWorkMode(0/1/2)`; `StartWorkbench` under four assembly workbench names -
which answers OK even for names that do not exist, so that OK is not evidence of
anything - and the constraint still refuses afterwards. `GenerateConstraints`
does not exist on the type. `catia_new_product` now states the ceiling in its
reply, with the measurement and the way out (`catia_set_component_transform`:
the report's own eight instances landed at 3.88e-10 mm that way). The constraint
tools keep their own explanation.

**P1-1 - `catia_pad` and `catia_pocket` take `limit1`/`limit2`.** The report's
lever was one SolidWorks feature: −X 57.5, +X 4.5. It had to build two pads, and
measured what that costs - a face where the sketch plane is, 72 faces against 47,
area +12.48 %. [That cost was retracted by the same reporter a round later: one
pad and two pads both give 72/191/120, because CATIA merges the coplanar walls.
The feature stayed for the shorter tree and the volume - see 0.3.151 §2.]
Both tools now build it as ONE feature. Measured on B30
2026-11-19: `limit1=5, limit2=3` on a 20×10 profile gave z −3.000..+5.000 and
1600 mm³ (200 × 8), one shape in the tree; the pocket equivalent removed
552.9 mm³ through a 30 mm wall.

Two things were learned by measuring rather than by assuming, and both are now
pinned by tests. `SecondLimit` is inert until the feature is UPDATED - the first
probe set the dimension, measured without updating and "proved" nothing.
And `direction='reverse'` does not swap the two magnitudes: it flips the pair
about the sketch plane, so `limit1` keeps its magnitude and changes side
(`z −4..+1`). The first version of the code swapped first and then flipped,
which cancels out and hands back the request nobody made (`z −1..+4`) - caught
by the acceptance cell, not by review.

**P1-2 - `catia_shaft` and `catia_groove` take `angle1`/`angle2`.** CATIA's
Angle 1 / Angle 2 are both sweeps from the profile plane, one each way.
Measured on B30 2026-11-19: 60/0 and 30/30 gave the same 1570.7963 mm³ while the
axial extent moved from 5.000..20.000 to 8.660..17.320, which is what "symmetric
about the mid-plane" has to look like. The report's 67° centred segment is now
`angle1=33.5, angle2=33.5` instead of a 360° revolution plus a boolean.

**P1-4 - a single-edge chamfer took 25-56 s; the cause was the tool's own
bookkeeping, twice over.** The reply now carries its phase timings, which is how
this was found: `edges resolved 17 501 ms, features built 16 ms, rebuild 16 ms`.
Three changes:

* the edge table was enumerated a SECOND time after the probe points were
  deleted, on the belief that references die with the selection. Measured: they
  do not - a fillet built from a reference taken before the probe closed went in
  for 38 ms with the volume moving 16000 → 15982.8. That second walk was the
  expensive one (7 955 ms for twelve edges, against 483 ms cold) because it
  re-measures every edge's length;
* the probe points were updated once PER ANCHOR, and the update was
  `part.Update()` - the whole document's tree. It is now one update for all the
  anchors, and it is `part.UpdateObject(the probe set)`: measured, the distance
  from a probe point to the edge it sits on is exactly 0.0000 mm after it, the
  same as after a full rebuild;
* the rebuild after creating features is `UpdateObject(the new feature)` when
  there is exactly one - a full `part.Update()` is only needed when several
  features were created together, because that is when their references go stale
  at once.

Same call, same block: **17.7 s → 0.86 s**. A residue remains and is stated
rather than hidden: the same call measured 0.72 s and 9.0 s on two runs minutes
apart, always inside `edges resolved` (`topology_cells` plus one length per
edge - CATIA's own enumeration), so a slow call now says which phase was slow
instead of leaving the caller to guess.

**P1-5 - a sketch profile that contradicts itself is refused, once.** The
report's dog-bone had four arcs labelled R0.35 whose endpoints were R0.25 from
the centre. The tool drew R0.35, projected each end 0.1 mm, and the profile had
16 loose ends - which only `catia_pad` noticed, two calls later. Now
`catia_sketch_profile` refuses with `ARC_RADIUS_MISMATCH` and both numbers
("they describe R0.1768, while 'radius' says R0.3500"), names the arc and the
offset it would have caused, and says nothing was drawn. Collinear points are
NOT refused - three nearly-collinear points can define no circle, and refusing
them would break legitimate 180° arcs - they keep the old "not rebuilt" note.

**P1-3 - the pre-check the report asked for, downgraded by measurement.** Its
hypothesis was arithmetic: two rounds of size R on edges less than 2R apart
cannot both exist (16 of 20 edges took R3; the four refusals were the two pairs
0.921 mm apart). Measured on B30 the same day: two edges 0.900 mm apart took R3
and BOTH were built. So the tool publishes the measured distance between the
chosen edges and says plainly that it is a flag, not a prediction - both
measurements are in the sentence. A warning that cries wolf on a legal selection
is worse than the number.

**P1-7 - a part with no path is refused before it exists.** The report made one
by accident and had to close and rebuild it. `catia_new_part` now answers
`MISSING_FILE_PATH` unless `defer_save=true` says a scratch document was meant.

**P2-3, P2-4, P2-5, P2-1.** `catia_delete_feature(dry_run=true)` names what the
delete would take (the sketch a feature's profile consumes - measured, CATIA
cascades it - and whether a sketch delete would be refused), and lists the
features LATER in the tree as candidates, not casualties, because this server
has no dependency graph. `catia_boolean(target_body=...)` accepts
`active`/`current`/`first`/`main`/`mainbody`/`partbody`, so a Chinese B30's
`零件几何体` no longer has to be looked up first. `catia_list_features` counts the
frame-datum elements and groups them by owning sketch (16 elements from four
frame sketches were visible in CATIA's tree and absent from every reply).
`catia_run_plan(summary=true)` keeps the step trace when an assertion fails, but
COMPACT: index, tool, code, metrics and the first 160 characters - the report got
19 full records (about 9 KB) on the plan that most needed a short answer.

**Not in this release, on purpose.** P1-6 (a disk cache for STL exports): the
18.9 s figure is the FIRST export per part, the session cache already keeps the
second one, and a path+size+mtime cache would need invalidation rules this
server cannot verify - a stale bounding box is worse than a slow one.
P2-2 (`quiet=true` to shorten the repeated sketch explanations): worth doing, but
it touches thirty replies at once and this release already changes the shape of
several, so it gets its own version.

B30 2026-11-19: `scripts/b30_v0466_acceptance_limits_and_hints.py` **28/28** -
asymmetric pad (volume AND bbox), reverse flips the pair, two-sided pocket,
shaft 30/30 against 60/0, pathless part refused, constraint ceiling in the
new_product reply, contradicting arc refused with both radii, single-edge chamfer
under a second with its phases, the close-pair flag, dry_run, the body alias,
frame counting. Regressions: 0.3.149's 26/26, 0.3.148's 18/18, 0.3.147's 19/19,
0.3.146's 15/15. **2408 tests.**

## [0.3.149] — 2026-11-18 · a plane is not a datum, and a sketch that is spoken for

The 2026-11-18 (0.3.148) report closed four of the previous five items - one of
them by retracting its own P1 - and raised two new ones. Both of them are the
same kind of mistake: a criterion whose INPUT was not the thing it claimed to
judge.

**P2 - "on the same plane" was answering for "on the same datum".** 0.3.148
replaced "are there other sketches" with "is another sketch on MY PLANE", and a
plane is infinite: the report's own part has frame sketches spread over z = 0 at
different origins, so `auto` refused on them all - the same non-cleanup it was
meant to fix, with a new sentence. It now compares the whole absolute axis
system, origin and directions both, which is what a datum is. Measured on B30
2026-11-18 (probe v0463): two frame sketches on z = 0 with datum points 50 mm
apart report origins (0,0,0) and (50,0,0) with the SAME H and V, and forcing the
cleanup of the first answered "Part updated successfully" - the reporter's
measurement, reproduced. The direction that must not be got wrong reports the
identical triple: a sketch built ON `<owner>_FRAME` by name comes back with gap
0.000000 mm (probe v0462), so it is still refused. The reply now says which
sketches share the plane but sit on a different datum, with the distance between
the two origins, so the decision is visible instead of implied.

The route the report suggested first - compare `Sketch.Reference` - does not
exist on this build, and that took a probe to establish: `getattr` RETURNS
something for `Reference`, `Support` and `Plane`, and using it fails with
`'NoneType' object has no attribute 'Name'` (probe v0462). A member is not a
member because `getattr` answered.

**P1 - deleting a sketch a feature consumes was diagnosed as a corrupt file.**
The reply said "dead reference" and sent the caller to `catia_update_part`, which
succeeded and changed nothing. The cause is one sentence long and this tool
already knew it elsewhere: CATIA does not let a consumed sketch go on its own.
Measured both ways on B30 2026-11-18 - probe v0462 deleted a sketch under a pad
and CATIA ACCEPTED it, leaving 凸台.1 failing every later update, which is worse
than the refusal the reporter saw. So the check now happens before the attempt,
as a read: every Part Design feature answers `.Sketch` (`凸台.1.Sketch.Name` ->
'SK_A', `凹槽.1.Sketch.Name` -> 'SK_Q'), and no feature answers a placeholder.
The reply is `SKETCH_CONSUMED_BY` with the feature named, `consumed_by` in
`data`, nothing attempted, and `modified: false`.

Two things follow from that read, and both were found by the acceptance run
rather than by reasoning:

* the batch form puts every consumer BEFORE the sketch it consumes, so
  `names=["SK_Q", "凸台.2"]` - the order a caller naturally writes - cannot
  delete a profile out from under a live pad;
* and it counts a sketch that a feature took as removed-with, not as a failure.
  The first acceptance run got "Deleted 1 element(s) for 2 name(s) given. Failed
  (1): 'SK_Q' (No feature ... named 'SK_Q')" for a call that did exactly what it
  was asked - a complete success reported as a partial one, in the same reply
  that recommends that call.

What the check cannot see is stated where it matters: a GSD element consuming the
sketch lives in no body's feature list (measured: a sketch fed to
`catia_gsd_extrude` deletes without a refusal, and 拉伸.1 then fails every
update), so the delete-failure reply now lists "consumed somewhere it cannot
read" - with the count of features it managed to ask - before it mentions a dead
reference.

**P3 (was P4) - why a sample count stopped.** `sampling_tolerance_met: false` read
as "this curve cannot be drawn to 0.03 mm" when it meant "not with 32 points per
span". The structured data now carries `sampling_limited_by`: `"cap"` when the
per-span budget ended the fit, `"samples"` when the count the caller passed ended
it, and `null` when the tolerance was met - the same "no claim" reading as
`drawn_error_mm: null`. The sentence says which of the two happened instead of
always blaming the cap.

B30 2026-11-18: `scripts/b30_v0464_acceptance_datum_consumer.py` **26/26** - the
report's two-datum case is cleaned up and updates; a sketch standing on the datum
is refused with its name and the triple quoted; deleting the dependant first lets
the same cleanup through; deleting a consumed sketch answers `SKETCH_CONSUMED_BY`
with nothing attempted and the part still healthy; deleting the pad takes the
sketch with it; the batch does it in one call in either order without a false
failure; and a capped fit says `"cap"` while a met one says `null`. Regressions
still green: 0.3.148's 18/18, 0.3.147's 19/19, 0.3.146's 15/15, 10/10 and 11/11.
**2388 tests.**

## [0.3.148] — 2026-11-18 · the error that was arithmetic, and the doubling that was not a bug

The 2026-11-18 (0.3.147) report raised two P0/P1 findings that "produce wrong
numbers" and two smaller ones. One of them was real and mine; one was refuted by
measurement; two were real and are answered here.

**P0 - the "drawn error" of `catia_sketch_spline` was arithmetic, not CATIA.**
The report saw 99 900 mm for a quarter circle of R=100, scaling exactly with R
and unchanged by sample density - which is a proof that the number was not a
distance to the curve. It was `frame_of`: it handed `point_world` the caller's
raw direction vector, so a frame given as `u=[1000, 0, 0]` (a perfectly ordinary
way to say "along +X", and what `catia_create_sketch` accepts) multiplied every
sketch coordinate by 1000. The probe points were then placed 1000x too far away
and the reading was the distance to THEM: 100 * 999 = 99 900, 10 * 999 = 9 990,
and 163 941 for the report's cubic. The sketch was never wrong - the same curve
padded to 78 539.8 mm3 against an analytic 78 539.816, which is what the report
itself measured as -0.00002 %.

Two changes, because one of them is the bug and the other is the class of bug:
`frame_of` returns UNIT u/v whatever length was passed (measured on B30
2026-11-18: the same curve now reports 0.0000 mm on a 1000 mm u, exactly what it
reported on a unit u), and `_measure_drawn_curve` refuses to publish a reading
that is larger than the span of its own probe points - a deviation cannot exceed
the curve, so a number that does is reported as `unverified` with the reading
and the reason instead of as a bound.

**P1 - "the mirror counts an overlapping solid twice" is REFUTED.** The report's
own body sits at z 990..1010 (its frame origin was (0, 0, 1000)) plus a pad at
z 0..10: nothing crosses the plane, so the mirror image is disjoint and 2x IS the
union. Measured on B30 2026-11-18, on the report's exact shape: 132 000 ->
264 000 mm3, reproduced; and the contrast, a body the plane really cuts through:
36 000 -> 40 000 (+4 000, only the material that moved), not 72 000. A doubling
and a union are the same number for disjoint copies - that is arithmetic, not a
double count.

What was wrong was the reply: it said "UNIONED" and left `delta == volume` as an
unexplained number. It now measures the body's vertex envelope along the plane's
normal BEFORE the mirror (read afterwards it always straddles, because the copy
is the part below the plane) and says which case it found: "all on one side, so
the copy cannot overlap it" / "sits on one side and only touches it" / and when
the vertices really do sit on both sides, "TREAT THE VOLUME AS SUSPECT" with the
measurement that says why.

**P2 - `cleanup_frame_datum="auto"` asked the wrong question.** "Are there other
sketches" is true in every real part, so - as the report says - it never fired in
P02/P05/P06. It now asks "is another sketch on MY PLANE", which is the condition
that actually breaks the model (probe v0457: a second sketch built on the datum
by name, then the update fails with 需要修改绝对轴定义). `Sketch.GetAbsoluteAxisData`
through the CATScript route is what answers where a sketch sits - the plain call
answers 「方法 GetAbsoluteAxisData 失败」, and the array-argument form of the script
fails too (both measured 2026-11-18), so it is one sketch per call. Unknown
reads as "might be", never as "no".

**P3 - the numbers as numbers.** `catia_sketch_spline(..., structured=true)`
returns the same sentence plus `data`: `sampling_error_mm`,
`sampling_tolerance_mm`, `sampling_tolerance_met`, `drawn_error_mm`,
`drawn_error_state` ('measured' / 'unverified'), `drawn_error_checked_points`,
`drawn_error_rejected_mm`, `sample_points_written`, `control_points`, `degree`,
`spans`, `knots`. A plan step now carries that object as `metrics` - `run_plan`
used to drop `data` entirely, so a gate could only be built by parsing prose.

B30 2026-11-18: `scripts/b30_v0461_acceptance_drawn_mirror_frame.py` **18/18** -
the same curve on a 1000 mm u and on a unit u both report 0.0000 mm drawn error,
the quarter circle still pads to its analytic volume, the report's own mirror case
answers 132 000 -> 264 000 with the envelope named, a body the plane cuts through
answers +4 000 with no duplication sentence, `auto` cleans a frame sketch in a
three-frame part and refuses in a part where a sketch stands on the datum, and a
plan step shows the metrics. Residues from 0.3.147 still 19/19, 0.3.146's 15/15,
10/10 and 11/11. **2372 tests.**

## [0.3.147] — 2026-11-18 · the sampling budget, and the numbers a plan can see

The 2026-11-18 acceptance report (0.3.146, run against the M113 build) confirmed
five of the six 2026-11-17 items fixed and raised five residuals. Four are
changed here; the fifth is answered with the measurement that says why it should
not be changed.

**R1 (P0) - one curve wrote 65 to 129 point elements into a sketch.** The 0.01 mm
default bought accuracy the model did not need: 129 points for a 5-control-point
cubic with two spans, 65 for a quadratic, ~260 for P06's four Beziers, and a file
that grew from ~400 KB to 491 KB. Those points ARE the curve (`CreateSpline`
takes point objects) and `GeometricElements` has no Remove, so no caller could
trim them afterwards. The default now targets **0.03 mm with at most 32 samples
per span**. Measured on B30: SP15 costs 17 points at 0.0252 mm and SP16 33 at
0.0267 mm, against 65 and 129 before; `samples=64` still buys the old 65 points
at 0.0067 mm. Every reply states the deviation actually reached and what a
tighter target would cost in point elements - the one currency the caller pays in
and cannot get back.

**R2 (P1) - a plan cut off the two numbers this tool exists to report.** A step's
`result` is truncated at 600 chars and the new errors were at the end, so
`run_plan` showed "they are the spline's definiti... (975 chars)" while a single
call showed 0.0063 mm. Two changes: the truncation keeps BOTH ends (600 head +
320 tail, with the dropped count stated), and the spline writes its numbers in
its first sentence. Verified inside a plan: the step carries "Sampling error".

**R3 (P2) - `cleanup_frame_datum` now defaults to `"auto"`.** Not to `true`,
because a measurement says `true` is dangerous: probe v0457 built a second sketch
ON the first frame's datum by name, deleted the datum, and CATIA let it go -
the surviving sketch then reads 需要修改绝对轴定义以解决这些问题 in the update
diagnosis and the part update fails. `"auto"` cleans up only when that was the
LAST sketch in the body (the case the report has: frame sketches built and
dropped in one go), names the sketch it is protecting otherwise, and `true` still
forces it - with the update failure reported, not hidden.

**R4 (P3) - `catia_get_color` accepts the historical `structured` argument.**
Not a 0.3.146 regression: the schema never had it. `appearance.py` was last
touched in 0.3.138, and v0.3.138..v0.3.146 all declare only `target`, so a client
that validates strictly rejected the argument on a READ call. Accepting and
ignoring it costs nothing and spares the caller that error.

**R5 (P4) - a mirror that adds nothing removes the node it just created.** Volume
unchanged across the call means the operation was a no-op; the feature used to
stay in the tree for the caller to delete by hand. It is deleted again and the
reply answers `no_change: true` with the volume on both sides.

B30 2026-11-18: `scripts/b30_v0458_acceptance_residuals.py` **19/19** - the new
budget (17 / 33 points, 0.0252 / 0.0267 mm), `samples=64` still 65 points at
0.0067, the plan step keeping its numbers, `auto` cleaning the last sketch and
refusing while another one stands on the datum, `true` forcing it and reporting
the failed update, `get_color(structured=true)` answering, and a symmetric-body
mirror answering `no_change` with the tree unchanged. **2351 tests.**

## [0.3.146] — 2026-11-18 · the control points you were given, and the tree a frame leaves

0.3.145 took four of the six 2026-11-17 items and named these two as not done.
Both are done here, and each needed a measurement before it could be written.

**P1 - `catia_sketch_spline` did not take a control-point B-spline.** The report's
numbers are why this is not simply a new parameter. The same three control points
read as THROUGH points gave 10 269 199.4647 mm3 against a 9 855 329.47 source
(+4.20 %); sampling the real quadratic curve gave 9 855 303.1870 (-0.00027 %). And
the curve cannot be handed to CATIA: measured on B30 2026-11-18, `Factory2D.
CreateSpline` is the only sketch-spline constructor, it interpolates through point
objects, and `Spline2D` (46 members) answers nothing about degree, knots or control
points. So `control_points` + `degree` (+ optional `knots`, `weights`) are now
evaluated in `catia_mcp/nurbs.py` - de Boor in homogeneous coordinates, so rational
curves work - and the sketch spline is drawn through the samples.

The reply carries TWO errors, because they are not the same number: the sampling
error (exact curve to the sample polyline, arithmetic) and the error of the curve
CATIA actually drew (measured against the `Spline2D` itself at points BETWEEN the
samples, with each probe point deleted again and `InWorkObject` put back). On the
report's rows: SP15 -> 33 points, 0.0063 mm sampling, 0.000000 mm measured; SP16 ->
65 points, 0.0067 / 0.000000. `tolerance` (default 0.01 mm) picks the sample count
by doubling from 8 and says when the limit was hit without meeting it; `samples`
overrides it and the reply states the cost, because every sample is a point element
and `GeometricElements` has no Remove. The report's 17-point curve is 0.1057 mm on
SP16 - above the 0.02 mm local tolerance its own spec allows, and why 16 is not the
default. `points` and `control_points` together are refused (`CONTROL_POINTS_AND_POINTS`): the two readings of the same numbers are 5.856 mm and 0.941 mm apart on
one witness point of each curve.

**P2 - a frame sketch left its datum and three points in the tree.** The report
created 20+ of them and they accumulated. Before writing a cleanup, the ownership
was measured (probe v0454): `Sketch.Plane` and `Sketch.Support` do not exist
('Add.Plane'), `AbsoluteAxis` answers no GetAxisData / Origin, the plane built by
`AddNewPlane3Points` has no FirstPoint / SecondPoint / ThirdPoint, and the three
points are anonymous 点.N. Nothing can be asked, so nothing can be found - which is
why the old reply could only say "delete them by name".

`catia_create_sketch` now names them `<sketch>_FRAME` and `<sketch>_FRAME.O/.U/.V`
once the sketch exists (the name is read back after writing it, and the reply quotes
the one CATIA kept), and `catia_delete_feature(cleanup_frame_datum=true)` removes all
four with the sketch - plane first, then the points, which is the order that updates.
A name that merely starts with the base is left alone and reported; a sketch made
before 0.3.146 has no such names, and the reply lists the `Datum_frame*` candidates
instead of deleting one, because the nearest-looking plane may be another sketch's
support.

B30: `scripts/b30_v0456_acceptance_spline_frame.py` 15/15 - including the same
witness point measured on the sampled curve (0.000000 mm) and on the interpolated
one (5.856 mm / 0.941 mm), and a plain sketch deleted with `cleanup_frame_datum=true`
leaving the neighbouring frame's four elements untouched. Round 18's acceptance
still 10/10 and 11/11. 2339 tests.

## [0.3.145] — 2026-11-18 · a mirror that says no, and three answers that were off by one rule

The 2026-11-17 report is a 100-instance M113 build. Six items; this release takes
four, and the two that need design work (spline control points, frame-datum
cleanup) are named at the end rather than half-done.

**P0 - `catia_mirror` undid a cut and said it worked.** The report's groove went
26228730.962 -> 42188262.4593 mm3 - the pre-groove volume - and deleting the
mirror put it back. The mechanism is one line: the tool is
`ShapeFactory.AddNewMirror(planeRef)`, which has no seed, and what it produces is
"the whole current shape, mirrored, UNIONED with the body". Reproduced on B30
2026-11-18 with a 60x40x50 box and a 20x40 pocket: 80000 -> 160000 mm3. On the
report's part the mirror image had solid exactly where the groove removed it, so
the union filled the cavity back in. And the one property that could have made it
a feature mirror is read-only: `Property 'AddNewMirror.Object' can not be set`,
for the feature and for a reference to it, before and after the first update.

So it is now refused when the body's last feature is a cut (`MIRROR_WOULD_FILL_CUT`
with the volume in `data`), refused when `feature=` names one
(`MIRROR_SEED_UNSUPPORTED`), and the whole-body operation is behind
`allow_body_mirror=true` with the volume before and after in every reply. The
description says which operation it is instead of "mirror a feature or body". To
mirror one feature, build it twice - the report's own route reached -0.00027% of
its source volume that way.

**Fillet batches: the anchor retry was re-using dead references.** The retry that
saves a failed batch (`sequential_retry`) resolved its edges with
`lambda: (labels, refs)` on the anchor path - and those references were taken
before the batch was deleted, which invalidates every one of them. So a batch that
could only do 2/4 stayed at 2/4, which is what "the edge_anchors path has no retry"
looks like from outside. It now re-matches the ANCHORS (coordinates survive a
rebuild) and falls back to the old pair if that matching refuses. A miss also
carries its candidates as data now (`ANCHORS_NOT_MATCHED`, `data.missed[]` with
`nearest_edge` and `distance_mm`), instead of only a sentence - the report had to
re-list every edge to find the one its anchor was 3.22 mm from.

**`catia_close_document` takes the stem.** It required `Part1.CATPart` while
`catia_activate_document` had accepted `Part1` since 0.3.32: same four tiers now
(name, stem, case-folded name, case-folded stem), still refusing ambiguity rather
than picking the first match.

**`catia_run_plan` keeps its trace when the ASSERTION fails.** `summary=true` trims
`steps` to the ones that failed - and a failed `expect` has no failed step, so the
list came back empty and a 20-50 step plan had to be run twice to find which step
moved the number. It now keeps all records when the verdict is not `PLAN_OK` and no
step failed; a plan that PASSED still trims, and a plan with a failed step still
trims to the failures.

B30: `scripts/b30_v0451_acceptance_mirror.py` 10/10 and
`scripts/b30_v0452_acceptance_small.py` 11/11 (four anchors still 4/4, a miss
reports `Edge.4 @ 3.3526 mm`, close-by-stem, and both plan cases), round 17's
acceptance still 13/13, round 16 17/17. 2313 tests.

**NOT in this release**, both from the same report and both real: `control_points`
+ `degree` + `knots` on `catia_sketch_spline` (the tool only interpolates, and the
report measured +4.20% on P05's ring cavity when control points were treated as
through-points, -0.00027% once sampled), and the frame sketch's private
`Datum_frame.N` + 3 construction points that deleting the sketch leaves behind.

## [0.3.144] — 2026-11-16 · a stalled walk is not a missed line

Round 17's report is all-green - five fixes verified on a real 18-section loft, no
new defects. The next defect was in its own data: four inside stations answering
`gap_mm == start_distance_mm`, i.e. the walk never took a step, while the tip said
the line "does not come within 0.001 mm of the surface". A gap equal to the start
distance means the nearest point sat at right angles to the axis, so there was no
axial component to walk on - and the line can still cross the surface elsewhere.

**It does, and the answer was analytic.** B30 2026-11-16, a r=15 cylinder probed
along -Y from inside:

```
start (0, 0, 25)   before: not converged, gap 15.0   now: 15.000, gap 0.0000
start (5, 0, 25)   before: not converged, gap 10.0   now: 14.142016 (exact 14.142136)
```

Both hits sit on the skin (re-measured: 0.000000 mm). So the walk now RESTARTS at
the distance it has already measured - that number IS how far away the surface was
found to be, which makes it the right size of jump - and keeps walking. Once per
station, and `stalled` / `restart_mm` on the row say it happened.

**The direction decides, not the size.** Both ends of a line through a closed
shell can be crossings, and on that cylinder they are symmetric to within a
millionth - so a "smallest gap wins" rule picked a side by floating-point noise
and answered **-14.142** for a station whose requested crossing was +14.142. The
forward candidate is used whenever it improves at all; the opposite end only when
it is not a crossing.

**And the reply stops making a claim it cannot support.** The old tip said the
line "does not come within X mm of the surface" whenever a row missed; that is a
statement about geometry, and it was false in exactly the case above. It now says
what was measured: this walk could not step, N of them stalled at right angles,
R were restarted - and a restart that does not converge is still reported as a
miss, with `offset_mm` null and `usable: false`.

**Calibration on a two-crossing station is declined, not condemned.** Moving the
origin 0.5 mm back on the (0,0,25) station put the walk on the opposite wall: base
hit y=-15.000, moved hit y=+15.000, the offset "grew" by -29.5. That is not a bad
reading, and `calibration.ok: false` would have been a false diagnosis; it now
answers `ok: null` with the drift and the reason ("the line crosses this surface
more than once and the two calls are on different walls"). Stations with one
crossing are unaffected - the plane still calibrates at read 0.5000, drift 0.0000.

B30: `scripts/b30_v0449_acceptance.py` 13/13; round-16 acceptance still 17/17,
round-15 13/13, round-14 15/15; 2299 tests.

## [0.3.143] — 2026-11-16 · the same words whether the clock could resolve it or not

The CI run for 0.3.142 (commit 732a0c6) came back **3.12 green, 3.10 red** on
`test_reported_issues_2026_10_28_v0336.py::test_a_repeat_warm_call_quotes_this_sessions_difference`,
a test that predates this work by three weeks. Nothing in 0.3.142 caused it; the
runner's speed did, which is why this repository has met the shape before.

`SessionBooks.describe` writes two warm sentences. When the previous warm reading
was resolvable it says "… against N ms **for the previous warm call on this
document** with the same scope (…)"; when that reading was 0 ms - below the
timer's resolution, which a fast machine produces and a slow one does not - it
said "**The previous warm call** on this document … came back as 0 ms". The
refusal to quote a percentage there is right (a ratio against a zero reading is a
division by zero dressed as a measurement), but the sentence dropped the phrase
both a caller and that test look for, so which sentence appeared was decided by
the machine:

```
3.10 runner, second warm call below the clock   phrase absent   -> test red
3.12 runner, second warm call above it          phrase present  -> test green
```

The zero branch now names the previous call in the same words and keeps its
refusal ("no delta or percentage is quoted: the two readings are equal to the
clock, not to each other"), and `if previous:` became
`previous is not None and previous > 0` so the intent is on the page rather than
in Python's truthiness. Three tests pin all three shapes: a resolved difference
(+2.0 ms, +25.0 %), a zero reading (phrase, no percentage), and no previous call
at all ("no earlier warm call on this document" - a different fact from a zero).

Nothing else differs from 0.3.142: its zip carries this wording defect and no
other.

2291 tests.

## [0.3.142] — 2026-11-16 · a miss is not a coordinate, and the flag stops meaning two things

Round 16 reported three defects in `catia_surface_probe`, all in the along path -
the path the report uses to get a surface height. All three were real. Chasing
the second turned up two more that no report could see from outside.

**P1-1: `inside_solid` was answered from the RAY's convergence.** The hedge that
turns "the query point is ON the target" into `null` was fed
`1.0 if converged else 0.0`, so every along row whose line missed the face came
back `null` while nearest mode said `true` for the same point - the field meant
two different things depending on the mode, which is worse than being absent. It
is now fed the query point's own distance to the target, measured for free on the
first iteration (`start_distance_mm`). Measured on B30 2026-11-16, a 40x30x20 box,
station (20,15,10) inside it, probing the z=20 face along -Y:

```
0.3.141   converged false, gap 10.0, inside_solid null
0.3.142   converged false, gap 10.0, inside_solid true
```

**P1-2: a miss still handed out six decimals of coordinate.** The row carried
`offset_mm` and `surface_point` whether or not the point was on the surface, so a
caller reading those (not `converged`) built a section 0.19-0.79 mm off the skin.
A miss now answers `offset_mm: null`, no `surface_point`/`along_point`, and
`usable: false`, and keeps what it did reach under `last_iterate_mm` /
`last_surface_point` with `gap_mm` saying how far off that is. Converged rows say
`usable: true`. The reply also counts them: `stations` and `usable_stations`.

**P1-3: calibration was pinned to station 1**, and on a real skin station 1 is the
one most likely to sit in the tightest curvature and miss - so the field fixed in
0.3.141 went silent again exactly where it was needed. It now runs on the first
station that can carry it and reports which: `calibration.station` of
`calibration.stations`.

**Found while reproducing #2, invisible from outside: the gap belonged to the
wrong iterate.** `_solve_axis` stepped first and tested afterwards, so `gap_mm`
was measured at t_n while the row's `along_point`/`surface_point` were built from
t_(n+1). On a r=15 cylinder probed along +X that reported `gap_mm 0.000719` for an
iterate 0.9 mm short - neither the distance to the surface nor the step taken.
Test first, step after; the published gap now belongs to the published point, and
the acceptance re-measures it with an independent nearest call (10.000000 vs
10.000000).

That fix also exposed the premature stop: a step below the tolerance with the
remainder just above it is "nearly there", not "the axis cannot reach it". The
tangential break now needs `gap > 100 x tolerance`, and the station that 0.3.141
cut off at gap 0.00108 mm (step 0.0008) converges at gap 0.00048:

```
cylinder r15, along +X, station y=10    0.3.141   not converged, gap 0.00108
                                        0.3.142   converged, 18.819016
analytic  30 - sqrt(15^2 - 10^2) = 18.819660
```

**And the three `false` rows in the report had their own cause: `inside_solid`
asked `part.MainBody` only.** Measured the same day, with a 40x30x20 box in the
main body and a second box 100 mm higher in a body called 'Upper':

```
station inside 'Upper'    inside_solid false   (checked against 零件几何体)
station inside the main   inside_solid true
```

A false from the wrong body is indistinguishable from a false from the right one.
The check now asks every body and the reply names them in
`inside_checked_against: ["零件几何体", "Upper"]`.

The three cell notes the report is owed: `null` means "not determined" and it
happens in exactly three cases - the target IS the body (inside and on both read
0.0000), the check itself failed, or the query point lies exactly ON the target;
all three are now in the tool description. And the convergence criterion change
in 0.3.141 was announced without its cost: the whole-gap rule is stricter than the
axial-component rule, so a surface that used to report 16/16 converged will report
fewer, and the offsets of the ones that stop short are no longer quoted at all.
That is the intended trade - a station 0.2 mm off the skin is not a height - but
it changes the numbers a pipeline sees, which is why this entry says it.

B30: `scripts/b30_v0447_acceptance.py` 17/17; the round-15 acceptance still 13/13
and the round-14 one still 15/15; 2288 tests.

## [0.3.141] — 2026-11-16 · the calibration answers in both modes, and a face is a face

Round 15 reported two credibility defects in the tool 0.3.140 had just added. Both
were real, and chasing the second one turned up a third that neither report could
see from outside.

**P1-A: `calibration.ok` was null on every `direction` call.** `along_rows` rows
carry no `normal`; `calibration_row` needs one; and the handler called it anyway,
so the promise "EVERY CALL CALIBRATES ITSELF" was never kept in the mode the
report was using - and the reason it printed ("no surface point") named the wrong
missing thing. Along mode now has its own calibration, and it is exact rather than
approximate: start the SAME ray 0.5 mm earlier, where the hit point cannot move
and the offset must grow by exactly the stencil (measured B30 2026-11-16:
10.999958 -> 11.499958, drift 0.000006 mm).

**P1-B: a start point inside the solid produced a fake hit.** Reproduced, and the
mechanism is narrower than the report's arithmetic: convergence was tested on the
AXIAL COMPONENT of the gap, so a foot displaced tangentially stopped the iteration
and was reported as `converged: true` beside a 2.4 mm gap. Convergence is now the
WHOLE gap, and rows whose query point is inside the part's solid carry
`inside_solid` (on a face target too - the report was right that the flag only
existed for bodies).

**The third one: a named face was not that face.** `Face.N` went through the
generic resolver, which builds an Extract with `PropagationType = 1`. Measured on
a 40x30x20 box:

```
Face.1 measurable through the resolver    Area 5200.000 mm2   (the whole shell)
Face.1 measurable directly from the search Area 1200.000 mm2  (the face)
Face.3, a 30x20 side face                  Area  600.000 mm2
```

So "the distance to Face.1" was the distance to whichever face of the shell was
nearest - which is why a station inside the solid came back 9.5 mm from a face
10.5 mm away. `catia_surface_probe` now takes `Face.N` straight from the topology
search: Face.1 and Face.2 answer 10.5 and 9.5 mm from the same inside point, the
measurable's area is the face's, and no element is created in the tree. The
`catia_measure_deviation` property text now says that ITS face argument still goes
through the Extract, with the same numbers, instead of implying per-face precision.

Verified on B30: `scripts/b30_v0445_acceptance.py` 13/13 (cone feet 0.000000 mm,
heights 10.999958/15.499941, both calibrations, face-vs-face 10.5 vs 9.5, the
1200 mm2 area, the inside flag on a face and the on-or-inside hedge on a body, no
helper element left), and the round-14 acceptance still 15/15.

## [0.3.140] — 2026-11-16 · the surface answers where it is, and two descriptions stop disagreeing

Round 14 reported one P0 and two P1. The P0 was a shallow dome on a bottle handle
that could not be built: "know the exact y of the bottle's front at every (z, x)
of the spine, and the server cannot be asked". It could be asked, one call away -
but nothing in the tool list said so, and that is a defect of the same size.

**`catia_surface_probe` (new, tool 154).** Given a surface and a list of points,
it returns for each one the **closest point on the surface**, the distance, the
unit normal there - and, with `direction`, the **height of the surface along your
own axis**. Verified against a cone whose answer is analytic (r30 at z=0, r12 at
z=60, so r(z) = 30 - 0.3z), B30 2026-11-16:

```
nearest, 5 stations at y=-32   worst radius error at the foot   0.000000 mm
along +Y from y=-32 at z=30    offset 10.999958 mm (exact 11.0)
along +Y from y=-32 at z=45    offset 15.499941 mm (exact 15.5)
first foot stepped 0.5 mm off  read 0.5000 mm, foot drift 0.0000
face target (Face.1 of a box)  foot (20, 15, 20), distance 5.0000
left in the tree afterwards    0 elements, 0 helper points
```

The primitive is `Measurable.GetMinimumDistancePoints`, which was already in the
package for edge picking. The normal costs nothing and is exact: the vector from
a foot point to the query point **is** the surface normal there. And every call
calibrates itself before quoting anything - it steps the first foot 0.5 mm along
its normal and re-reads, because a number whose own calibration failed is not a
smaller number.

Measured in the same session, so nobody rebuilds them (probe scripts `v0443` and
`v0443b`):

```
AddNewProject(point, surface)     0.4128 mm off the true foot - a projection
AddNewIntersection(line, surface) builds, but its coordinates cannot be read
PointCoord.X/Y/Z                  not writable - one point per probe, deleted after
a point INSIDE a solid body       reads 0.0000 and hands back itself as the foot,
                                  so a body target cannot tell inside from ON (flagged)
a nearest point                   is NOT the height on your axis: on that cone a
                                  query along -Y had its foot 1.10 mm away in z
```

**P1-1: `catia_delete_feature` on a body's name now points at the tool that can.**
An empty body left by a failed loft answered "No feature, sketch or GSD element
named 'HandleCrown'" - and the body-delete tool had existed since 0.3.x, so the
capability was there and undiscoverable. It now answers `BODY_NOT_FEATURE` with
the body's feature count and `next_actions: ["catia_delete_body(name='...')"]`,
and the fallback message says the body list was searched too.

**P1-2: the two descriptions that disagreed about coordinate points now name the
condition.** One said "Coordinates did not become tree elements"; the other said
"a six-point spline left six Point features behind". Both are true, of different
settings, and neither said which - measured B30 2026-11-16:

```
create_points=false (default)   6 coordinates -> 1 element -> 0 after the delete
create_points=true              6 coordinates -> 7 elements -> 6 left, cascade removes
```

So `cascade=true` is unnecessary in the default case and necessary in the other,
and both descriptions now say so with the numbers.

## [0.3.139] — 2026-11-16 · a half-done bevel finally says so

Reported on 2026-11-14 and again on 2026-11-16, so this one is a fix that took two
reports: `catia_chamfer` asked for two edges answered **`1/2 edge(s) done`** as
ordinary prose. No `ok:false`, no `code`, no `isError` - every caller that
branches on status was told the call succeeded, `catia_run_plan` counted the step
as passed, and the only thing that caught it was the report's volume reading
(98007.6155 -> 94081.0753 mm3, one bevel's worth).

**`done < requested` is now a failure a machine can see.** The sentence was never
the problem - it is accurate and detailed, and it now travels as the message of a
`CodedError`:

```
PARTIAL_EDGES_FAILED  modified=true
  data.applied  = ["Edge.6 (by anchor)"]
  data.rejected = ["Edge.3 (by anchor)"]
  data.rejected_reasons = {"Edge.3 (by anchor)": "rebuild failed: ... UpdateObject 失败"}
  data.done = 1, data.requested = 2, data.kind = "chamfer", data.value = 8.0
```

`EDGES_REJECTED` when nothing built, with `modified=false` - "this failed" and
"nothing happened" are different facts and the caller of a half-applied bevel
needs both. `catia_fillet` shares the same code path, so it is fixed too.

**The geometry that reproduces it is a plain box, and the trigger is the shared
vertex.** This is a correction to both reports and to this project's own ceiling:

```
box, two OPPOSITE top edges, chamfer 8 x 70  ->  2/2   (no error)
box, two ADJACENT top edges                 ->  1/2   UpdateObject failed
box, all FOUR top edges                     ->  2/4
cylinder with one slot, two facing edges    ->  2/2   (no error)
```

The 2026-11-13 experiment that produced the old `SEEN_ONCE_NOT_REPRODUCED` entry
(`scripts/b30_v0417_paired_chamfer.py`) varied the order and the angle but always
used a pair of OPPOSITE edges, which do not share a vertex - which is why six
cells passed and the report kept coming back. The ceiling now names the trigger,
records the three cells above, and says the mechanism is *still unexplained*
rather than inventing one.

**The all-edges path keeps answering in prose.** With no edge named the tool
enumerates every edge itself, and a bevel of 8 mm on an edge shorter than 16 mm
cannot meet its neighbour - that is arithmetic, not a failed request. `strict`
is false on exactly those two paths, and a test pins that it is.

Measured on B30 (`scripts/b30_v0440_chamfer_acceptance.py`, 14/14): the coded
failure with both lists, the volume moving one bevel's worth (4835.6 mm3 against
9671.1 for two), 2 of 4, `run_plan` answering `ok:false` / `STEP_FAILED` and
naming the feature it left behind, and the all-edges path still replying in prose.

Nothing else in the 2026-11-16 report needed a change. Its section 4 (colour
refresh, face-colour refusal, `clean="solid_only"`, `get_bounding_box(body=)`)
re-tested as passing, and its section 3 asks for the sheet-metal wording to stay
"parameters only" - it does, and `catia_diagnose` still says there is no wall /
flange / bend / unfold / flat-pattern tool.

## [0.3.138] — 2026-11-16 · three items that were written off, and one of them twice

0.3.137 closed C5, C8 and N7 in one sentence each: "needs a colour path that does
not go through the tree", "hiding the GSD set takes the solid with it", "needs an
independent fit + constraint design". Each sentence was a claim, and measuring
them changed two of the three verdicts - one in the tool's favour, one against
it, and one against the sentence the previous version printed.

**C5 - a face colour is refused, and the refusal is a measurement.**
A first implementation here honoured `Face.N`: it resolved the face, called
`VisProperties.SetRealColor`, read the value back and reported "this face keeps
its own colour". A B30 session on 2026-11-16 took that apart on one 20x20x10 box:

```
set Face.1 red    -> the capture turns red   122516 px - THE WHOLE SOLID
set Face.2 green  -> the capture turns green, red back to 0
set Face.3 blue   -> the capture does not change at all
set the BODY white-> Face.1 reads (32,32,200), the body still reads #D2D2FF
```

The colour lives on the solid's display properties, not on the face, so every
face answers with whatever was written last. `catia_set_color(target='Face.N')`
and `catia_get_color(target='Face.N')` now refuse with `FACE_COLOUR_UNAVAILABLE`,
quote those numbers, and point at the route that does work - give the region its
own BODY and colour the body (measured: red 48121 / green 49088 in one capture),
or its own part in an assembly.

**Colours never appeared until the part updated - a real bug, not a limit.**
Counting red pixels after each step of a body colour:

```
set the body red, capture straight away ....... red = 0
then refresh_display() and capture ............ red = 0
then part.Update() and capture ................ red = 122516
```

Every `catia_set_color` reply before this version read the value back and called
it done while the picture stayed grey - and the 2026-11-15 report's "整件上色可
用，实测生效" came from a session that had built features after colouring. Both
the part and the assembly path now flush the display, and say so when the flush
fails.

**C8 - the leftover was a BODY datum, and `clean` never touched it.** The report
photographed datum-plane frames after 28 sketches had been reported hidden.
`body.HybridShapes` on a Part Design loft reads
`['Datum_xy_30', '多截面实体.1']`: the solid is a MEMBER, which is why 0.3.126
emptied that collection, lost the model and thereafter skipped it wholesale.
`_hide_body_datums` walks it by NAME instead - every entry `body.Shapes` also
lists is the solid and is left alone - and the rest is hidden. Measured: the
capture changes, and the solid's centre-light share is 0.591 before and after.

The three absolute planes are a different answer, and this version's own first
probe got it wrong: it read centre-light 0.303 -> 0.926 and would have shipped
"hiding them works". It was comparing a 400x300 capture with a 768x744 one. With
a calibration first (same state twice, byte-identical) hiding `PlaneXY/YZ/ZX`
leaves the capture IDENTICAL on a pad part and on a loft part - 0.3.126 was
right, and the code now says so with the evidence.

The screenshot also repaints AFTER the hiding, for the same reason 0.3.131's zoom
does: `CaptureToFile` does not force a redraw.

**N7 - a spline has no dimension, but its control points take one.** Measured in
one sketch, so the control case sits beside the failing one: `AddMonoEltCst(
LENGTH)` returned `长度.1` for a LINE and failed for the closed spline, for LENGTH
and RADIUS, with the argument as the raw element, as a reference and as geom item
2. What does work is a distance between two CONTROL points, which are separate
elements (`点.1` ... `点.5`):

```
catia_sketch_constraint(type='distance', geometry_index_1=2, geometry_index_2=4)
  -> '偏移.1' added: 107.703 mm
catia_set_constraint_value(constraint='偏移.1', value=140)
  -> the pad goes 165856.3115 -> 199723.1725 mm3
```

Two traps are written into `catia_diagnose`: the same constraint between a control
point and an UNFIXED construction line reads back every value and moves nothing
(the solver slides the line, which the pad never sees), and the geometry follows
only after a real update, not on the `Dimension.Value` write.

## [0.3.137] — 2026-11-15 · what 0.3.136 got wrong, and the shape nobody could check

Two reports on 0.3.136. The first found that the multi-view check this project
had just added could say **"view 1 and view 2 agree on Z (0.000..0.000) … is one
part"** about two views **70 mm apart**, and that the world boxes it printed had
`min > max`. The second found a swept solid that had folded back on itself
reporting `ok: true`, and two measuring tools disagreeing about whether a part
had a solid at all. Both are answered here, and the first one is this project's
own fault twice over: a wrong comparison, and a wrong `format()` call.

**N2 — the world box was printed in the wrong order.** `_view_box` builds
`[minx, miny, minz, maxx, maxy, maxz]` and the reply passed it to
`format(*box)`, so min-x landed against min-y: a 15 x 24 mm sketch printed as
`X 0.000..-0.000 Y 0.000..15.367 Z 23.876..0.000`. The alignment check read the
same list correctly, so the numbers were right and the sentence was wrong -
which is the worse of the two, because the sentence is what gets quoted back.

**N1 — "co-planar" is not "aligned".** The check compared all three axes, so two
sketches on `xy` "agreed on Z" at 0.000..0.000 simply because both were on that
plane. It now:

* compares only the axes a frame's **u/v** point along - the plane's normal is not
  a direction the drawing has;
* ignores a **zero-width** range, which is an edge, not a direction;
* requires every shared axis to **overlap** (ratio >= 0.9), and reports the ones
  that do not with both ranges. Two views 70 mm apart now read: "view 1 and view
  2 share a sheet direction but do not line up: X 0.000..60.000 vs 70.000..130.000
  mm", and the reply says NOT aligned instead of "is one part".

**N3 — a shared anchor cannot close a gap the sheet put there.** A real drawing
lays its views out side by side; one anchor moves the whole sheet and leaves the
70 mm between them intact. Each view now takes `placement={'origin_2d': [x, y]}`
("this sheet point is the sketch origin") or `align={'view': 1, 'axis': 'x',
'anchor': 'center'}` ("line its centre line up with view 1"), both validated
before the file is read. Measured on B30: two views 70 mm apart on the sheet,
`align` moves view 2 by -70.0000 mm and two pads then share X 0.000..60.000.

**N4 / N5 — what a failed call leaves behind.** `SKETCH_NAME_TAKEN` said
"Nothing was kept" while the empty sketch stayed in the tree as
`TopSection_new`; it is now DELETED again through the selection (measured: the
sketch goes, 1 -> 1 in `list_features`), and the refusal reports `modified`
truthfully. The deviation probes left an empty `MCP_Probes` set behind because
`HybridBodies.Remove` does not exist on this build (`<unknown>.Remove`);
`selection.Add(set) + Delete()` does remove it (1 -> 0), and that is what the
cleanup uses now.

**N6 — `stats` is an alias, and says so.** `read_drawing` returns
`deprecated_fields: {"stats": …}` instead of letting a reader assume the two
dicts describe different scopes.

**C3 / C4 — which body a measurement means.** `catia_get_bounding_box` only ever
looked at `Part.MainBody`, so a part whose solid sat in a second body answered
"That part has no solid shape yet" while `catia_get_inertia` read 2 577 mm3 off
it. The box tool now takes `body=`, falls back to the one body that holds a
solid when the main body is empty (and says so in `scope`), and REFUSES with the
list when two do. `catia_activate_document` now says when the body this session
had in work belonged to another document and it fell back to an empty main body
- the state report C4 could only discover three steps later.

**C6 — a boolean has a type.** A boolean the caller named came out
`"type": "unknown", "catia_type": null`, because the NLS prefix table cannot read
a name the caller chose and a feature fetched from `body.Shapes` is a bare Item.
The call that builds it now records what it built, per document.

**C7 — a plan that only ACTIVATED a document builds nothing there.** A plan whose
first step was `catia_activate_document` listed 36 pre-existing elements as "36
element(s) this plan had already built" and offered `rollback: true`, which would
have deleted somebody else's model. Nothing in a switched-to document is
attributed to the plan any more (`created_features_status:
"not_attributable"`), and rollback never touches it. A document the plan CREATED
still counts whole - that is a different case and stays as it was.

**C1 — the shape signal a sweep actually owns.** The 2026-11-15 report's
collapsing sweep came out **1.4 %** from the ruled sum, so the volume agreement
it printed was true and useless. Two changes:

* the 2 % branch no longer says "the loft IS the chain of truncated cones" - it
  says agreement means **every station was taken**, and that a surface can still
  fold back (with that 1.4 % as the evidence);
* the stations are checked for **growth rate** (mm of section radius per mm of
  spine). The report's own case grows 2.53 mm/mm into the tip and 0.71 mm/mm
  through the bulge; from 0.5 the reply carries a WARNING naming the segment and
  pointing at `catia_shape_audit`'s `narrowest_bins`.

A NEGATIVE gap against the ruled sum is still called a verdict rather than
"curved spine, do not read this": oblique sections can only ADD material.

**C2 — the loft's closing point.** `AddSectionToLoft(section, orientation,
closing_point)` has had that third argument since 0.3.77, always `None`.
`catia_solid_loft(closing_points=[...])` now passes it, and it is honoured:
measured on B30 2026-11-15 on two eccentric ellipses, 4 523.6938 mm3 automatic
against 4 523.8263 mm3 with the point at their +Y extreme. This is the control
that stops one side of a moving-section surface twisting against the other.
What is NOT available, measured and recorded in the ceilings:
`HybridShapeLoft.SetSectionCoupling` exists on the object and every call to it
answers `<unknown>.SetSectionCoupling` - direct and dynamic dispatch, all four
values - so `SectionCoupling` only reads back (always 1).

**Not in this release, and why:** per-FACE colour (C5) needs a colour route that
does not go through the tree; `clean="solid_only"` still leaves datum planes
visible (C8) because hiding GSD sets also hides the solids built on them; the
imported outline still has no driving dimensions (N7), which needs a fitting and
constraint design of its own rather than a parameter.

Verified on B30: `scripts/b30_v0438_acceptance.py` 26/26.
Probes: `scripts/b30_v0437_probe_deviation_views.py`,
`b30_v0438_probe_targets.py`, `b30_v0439_probe_loft_coupling.py`,
`b30_v0440_probe_coupling2.py`, `b30_v0441_probe_coupling3.py`,
`b30_v0442_probe_coupling4.py`.

2 211 tests. 153 tools.

## [0.3.136] — 2026-11-15 · the two gaps that were real

The 2026-11-15 reports closed their correction with a list: the first two items
were "already-exists-but-undiscoverable" and got 0.3.135. The two that were left
are the two that were genuinely missing, and they are what this release does -
**C2, multi-view has no datum**, and **R2, the conversion's cost cannot be read
back**. Everything below was measured on B30 2026-11-15 by
`scripts/b30_v0437_probe_deviation_views.py`, `scripts/b30_v0438_probe_targets.py`
and `scripts/b30_v0437_acceptance.py` (17/17).

**C2 — several views, one sheet frame**

* `catia_import_drawing(views=[...])` imports several regions in ONE call, one
  sketch each. Each entry takes the same filters as the top level plus its own
  `plane`, `offset` and `name`.
* Every view is shifted so ONE `anchor` (default: the lower-left corner of the
  union of the views) sits at the sketch origin. This is the whole fix: a
  per-view `origin='bbox'` - the only thing that existed before - put each view's
  own corner at (0,0) and destroyed exactly the alignment the sheet had.
* The shared axis is the views' `u` direction, and the reply says which axes the
  views actually agree on: "view 1 and view 2 agree on X (0.000..60.000 mm)".
  Measured: a 60 x 40 view on the front frame
  `{'u':[1,0,0],'v':[0,0,1]}` and a 60 x 25 view on the top frame
  `{'u':[1,0,0],'v':[0,1,0]}` padded to an **X range of 0.000..60.000 in both
  solids**, and the front view alone is already 0.000..60.000 - so the agreement
  is not two boxes covering for each other.
* The negative case is reported, not hidden: `xy` and `zx` have u vectors of +X
  and +Z, so the same sheet answers **NO axis agrees** rather than a green tick.
* Top-level `page`/`region`/`layers`/`min_size`/`max_aspect`/`closed_only`/
  `plane`/`offset`/`name` beside `views` are REFUSED (ambiguous), and so is
  `origin='bbox'` (it would un-align what the call exists to align). Every entry
  is checked before any file is read.

**R2 — the conversion now says what it cost**

* `import_drawing(profile_mode='spline')` and `catia_gsd_spline(element=...,
  closed=true)` probe the outline's SIDE MIDPOINTS - where an interpolating curve
  bulges - and three corners it must pass through. The corners are the
  calibration: they read 0.0000 mm when the probe measures what it claims, and
  when they do not the reply says the reading is NOT calibrated instead of
  quoting a maximum.
* Measured on a 60 x 40 rectangle: corners **0.0000 mm**, side midpoints
  **18.3594 mm** for the sketch spline and **13.8286 mm** for the 3D spline.
* **The two are different curves, and the tool now says so.** On a 100 x 40
  rectangle the same midpoint reads 33.1387 mm (2D sketch spline) and 25.6325 mm
  (3D gsd spline); at the centre, 41.1690 vs 45.6325. Neither side ever quotes
  the other's number, and `catia_gsd_spline`'s description carries both.
* `deviation=false` on either tool turns the measurement off (it costs one point
  element per probe, deleted again after).

**What was measured to make this possible, and what stayed impossible**

* A point-on-curve cannot be placed on a `Line2D` inside a sketch, nor on a
  CLOSED spline - both answer 「方法 UpdateObject 失败」 - so the probes are
  COORDINATE points (`AddNewPointCoord`) and the target is the curve itself.
* A SKETCH exposes nothing at all to SPAWorkbench: `Length`, `Area`, `Volume`,
  `GetPoint`, `GetCOG`, `GetPlane` and `GetBoundingBox` all fail on a sketch
  reference. That is why a view's world box is computed from its frame and why
  the alignment is PROVEN by padding both views and reading the solids - there is
  no way to ask a sketch where it is. Recorded in `catia_diagnose`'s ceilings
  together with the 2D-vs-3D interpolant difference.
* A `Spline2D` inside a sketch IS a valid target for `GetMinimumDistance`, and it
  agrees with the whole-sketch reference to the last digit on the four probes
  measured - the tool still targets the spline, because the sketch also holds one
  point element per control point and a minimum over the sketch could be answered
  by one of those instead of by the curve.
* A cell-count correction: a four-LINE rectangle reports FIVE sketch elements,
  because the sketch's own absolute axis (绝对轴) is one of them. The 0.3.135
  reply credited the extra element to the spline's control points, which was
  wrong for a segments import; both replies now say both reasons and the mode
  they apply to.

2 183 tests. 153 tools.

## [0.3.135] — 2026-11-15 · one curve, and saying so

Two reports on 0.3.134, the second correcting the first. The first said "MCP has
no way to turn an imported 110-line outline into one curve, so a PDF can only
become a plate". The second found that `catia_gsd_spline(element=<imported
sketch>, closed=true)` had always done it and lofted to 4 838.70 mm³. Both were
right about the defect: **the capability existed and nothing said so** - not the
`LOFT_REJECTED` hint, not the import reply, not `read_drawing`, whose
`closed: true, free_ends: 0` promised a pad and said nothing about a loft.

**R1 / R5 — the question is asked at every step that answers it**

* `read_drawing` gives each contour `curves` and `loft_ready`. 110 lines is
  `curves: 110, loft_ready: false`; a circle is `1 / true`. The page-wide curve
  statistics moved to `page_level_stats`, because "775 arcs fitted" beside "the
  profile is 110 lines" read like a bug in two separate reports.
* `import_drawing(profile_mode="segments"|"spline")`: `spline` draws each
  multi-element contour as ONE closed spline through its points, at import time,
  so no round trip through the session record is needed. Measured on B30
  2026-11-15 on the report's own sheet: one spline through 111 control points,
  two sections loft to **4 838.39 mm³** (`catia_solid_loft` accepted the sketch
  directly). A circle or an ellipse is left EXACT - it is already one curve - and
  the reply says how many of each. The reply also names the sharpest turn and how
  many corners are sharper than 20°, because a spline is interpolating: 20x12
  rectangle → 24.04 x 21.46 mm (measured 2026-11-03).
* `import_drawing` now reports what the sketch holds: "1 curve(s)" or "N
  curve(s) ... this outline cannot be [a loft section] as it is", plus the two
  ways to make it one.
* `LOFT_REJECTED` quotes the paste-able call, with the offending sketch's real
  name in it: `catia_gsd_spline(element='草图.5', closed=true)`.

**C2 — `import_drawing.plane` accepts the frame object `create_sketch` takes.**
The description had promised "the same values catia_create_sketch takes" since
0.3.128 while the schema answered "received object; expected string". A frame is
how two orthographic views are placed on a shared datum, so this was the one
value the multi-view workflow needed. Measured: `{"type": "frame", "origin":
[0,0,33], "u": [0,1,0], "v": [0,0,1]}` creates the sketch on that datum.

**R3 — a name a plan can rely on.** `catia_create_sketch(name=...)` pins the
sketch name, and a name already in use is REFUSED (`SKETCH_NAME_TAKEN`, with the
names in use) rather than silently suffixed to `草图.1#2` - which is invisible
while writing a `catia_run_plan`, whose args are static strings. And a loft
section that does not exist now lists what the part actually holds instead of
pointing at a tool to query.

**C4 — `catia_set_parameter` on a name that is not there** answers
`PARAMETER_NOT_FOUND` with the closest matches, like the formula-driven branch
has since 0.3.128.

**C6 — `catia_get_inertia` says which body it measured.** Measured on B30: the
same part gives 2 000 mm³ with `SideView` in work and 24 000 mm³ with
零件几何体 in work, and the reply said only `volume_mm3`. It now carries
`scope: active_body|main_body` and `body`, and `run_plan` passes both through
with a note when the number is one body and not the part.

**C3 / C7 — measured, not faked.** Dimension VALUES cannot be read off the
report's drawing: `text_runs: 0`, because every callout was converted to curves
before export - the numbers are geometry, not text. Recorded as
`UNAVAILABLE_ON_B30` (a new status word: the data is missing, so no wrapper could
help). And `clean` hides the sketches inside bodies but not geometrical sets, so
a visible GSD element overlays the solid - the report's "black curve" is on a
part whose own reply listed `GSD_Set` with one SHOWN element.

**A measurement that corrected the report:** the spline import leaves its control
points in the sketch (111 point elements beside the one spline). That is CATIA's
2D spline, not a leak - a 4-point closed spline leaves 5 - and
`GeometricElements` has no `Remove` (`<unknown>.Remove`, measured). So the import
reply states both counts, and `catia_sketch_spline` now says it too, instead of
letting a caller find 113 elements and conclude the import ran three times.

Verified on B30: `scripts/b30_v0436_audit.py` 12/12.

2 153 tests. 153 tools.

## [0.3.134] — 2026-11-15 · a test that could only pass on a slow machine

CI on 0.3.133 went red on **3.12 and green on 3.10** at the same commit:

    FAILED test_route_matrix.py::test_two_calls_of_one_scope_do_quote_a_delta
    AssertionError: assert '%' in '... readings are equal to the clock, not to
    each other. warm_up=true pays this cost ...'

The test runs three real warm calls and demanded a percentage in the reply. The
3.12 runner finished the second one faster than the clock could resolve, so the
previous reading was `0 ms` - and 0.3.132 stopped quoting a ratio against zero on
purpose, because it is a division by zero dressed as a measurement. The branch is
right; the assertion was written when every machine was slow enough to measure.

It now accepts either honest outcome - a delta, or the sentence naming the 0 ms
reading - and forbids the one reply that would be wrong: claiming there was no
earlier warm call. The 0 ms branch itself is still covered deterministically by
`test_reported_issues_2026_11_13_v0433.py::test_a_zero_ms_warm_reading_is_still_a_previous_call`,
which drives `describe(elapsed_ms=0.0)` directly and does not depend on speed.

Nothing in the shipped tool behaviour changed: the difference between 0.3.133 and
this release is one test, the version strings, and this entry. 0.3.133's zip is
correct for a user of the tools and red for a user running the suite on a fast
machine, which is reason enough to publish rather than sit on it.

2 136 tests. 153 tools.

## [0.3.133] — 2026-11-15 · sheet metal: the parameters were reachable all along

The 2026-11-03 report asked for eight sheet-metal tools after modelling a real
bracket without any of them. What this project recorded in reply was a ceiling
saying the parameters "can be read and nothing can be built from them". That was
half wrong, and the half that was wrong is the useful half.

**What was re-measured** (`scripts/b30_v0434_probe_sheetmetal.py`):

* `Part.SheetMetalFactory` — 23 members, 22 of them the COM base, one real method:
  `CreateSheetMetalParameters()`. Its result — 23 members, one method,
  `GetThickness()`. **No `AddNew*` anywhere**, so no wall, flange, bend, unfold or
  flat pattern can be wrapped. Loading a workbench cannot change that: an
  interface does not grow methods.
* `part.SheetMetalParameters` answers "方法 SheetMetalParameters 失败" until that
  call has run — the object is **created**, not found.
* **The values are also in `part.Parameters`**, as ordinary parameters, and
  `Parameter.Value` there is writable:

      钣金参数.1\线宽                2.0        -> 1.5    GetThickness() reads 1.5
      钣金参数.1\弯曲半径            4.0        -> 1.905
      钣金参数.1\K 因子              0.400515   refuses Value while DIN 一般公式
                                                 \Activity is True; 0.5 after it is off
      钣金参数.1\拐角止裂槽半径长度  1.0        -> 0.8
      钣金参数.1\拐角止裂槽轴长度    2.0        -> 1.5
      钣金参数.1\Minimum Bend Radius  0.0        -> 1.0

So the report's items 1 and 2 are deliverables, not limits:

* **`catia_sheetmetal_parameters`** reads thickness / bend radius / K factor /
  corner relief, and SETS any of them. `create=true` adds the set to a part that
  has none (once per document — a second call fails, measured). The reply quotes
  every value read back, cross-checks the thickness against
  `SheetMetalParameters.GetThickness()`, and when a value was locked by a rule it
  names the rule it switched off instead of leaving the part with a silently
  disabled formula it did not mention.
* **`catia_new_sheetmetal`** is `catia_new_part` plus the set — the report's
  `new_sheetmetal`. It hands back a document that carries the design intent; the
  geometry still has to be extrude + cut, and that substitute's price stays on the
  record (76 faces against the source's 57, +0.49 % volume, measured 2026-11-03).

The leaves are localised ('线宽' on this build, 'Minimum Bend Radius' English on
the same document), so the lookup is a NAME match over known spellings, and a
property it cannot find is reported missing with its siblings listed — never
silently skipped, because the next thing that happens to a wrong parameter is
somebody cutting metal to it.

**A defect this release found in itself:** the first version computed the
`GetThickness()` cross-check BEFORE the write loop, so a call that set the
thickness to 1.5 reported `"get_thickness_mm": 2.0` immediately beside
`"after": 1.5`. The acceptance case caught it on its fifth cell; the reply now
reads both sides at the same moment, and a test holds it.

Verified on B30: `scripts/b30_v0435_audit.py` 10/10.

2 136 tests. 153 tools.

## [0.3.132] — 2026-11-15 · 0 ms is a reading, not an absence

CI on 0.3.131 went red on **Python 3.10 only**. The failing test was not one of
the new ones, and the code it failed on was not touched by that release:

    FAILED test_a_repeat_warm_call_quotes_this_sessions_difference
    AssertionError: assert 'for the previous warm call on this document' in
    "... There is no earlier warm call on this document in this session yet ..."

The bookkeeping in `regime.py` decided "was there a previous warm call?" with
`if previous:`, and `previous` is a measured MILLISECOND COUNT. A warm call that
finishes faster than the clock can resolve stores `0.0`, which is falsy - so the
reply said "no earlier warm call on this document" about a call that had just
happened, and quoted neither a delta nor a percentage.

The 3.12 runner's second call happened to take longer than the timer's
resolution, which is the whole reason this survived: the branch is right whenever
the machine is slow enough.

`None` now means "no previous call" and `0 ms` gets its own sentence - it names
the previous call with the same scope (because it happened) and quotes no
percentage, because a ratio against zero is a division by zero dressed as a
measurement. Two tests hold both branches, one of them driving `describe` with
`elapsed_ms=0.0` so it cannot depend on the machine again.

The 0.3.131 zip on the releases page carries this defect; nothing else in this
release is different from it.

2 120 tests. 151 tools.

## [0.3.131] — 2026-11-15 · the edges can be read, and the picture can be closer

The 2026-11-13 report (13th round) was already answered by 0.3.123 - its two P0s,
its P1-1 and its P2-1/P2-2 are in that entry. Two items were left, and both were
answered this time with a measurement rather than a note.

### P1-5: a topological edge CAN be sampled - the note said it could not

The ask was `list_edges(coords=true, samples=N)`, because one point per edge
cannot rebuild a curve: the reporter had to recompute every contour from side
files. What stood in the way was a note in this project saying a topological edge
cannot carry a point-on-curve parameter, and **the note was wrong** - it had
measured the wrapper, not the edge:

* `Edge.GetCurve()`, `GetVertices()` and `GetFaces()` do not exist on the object
  the selection hands back (`<unknown>.GetCurve`, measured 2026-11-15). That is
  where the note came from, and it is a real dead end - but not the only route.
* `AddNewPointOnCurveFromPercent(edge, ratio, 0)` + `UpdateObject` **works**:
  12/12 edges of a padded plate, 18/18 once four corners were filleted (so arcs
  count), and five points at 0/25/50/75/100 % of a 40 mm edge landed at
  (0,40,10) (0,30,10) (0,20,10) (0,10,10) (0,0,10) - exactly 10.000 mm apart.
* The real limit is a CLOSED rim: the two rims of a padded circle refuse 0/2
  ("方法 UpdateObject 失败"), because a point-on-curve parameter needs a curve
  with two ends - the same matrix the engrave code measured.

So `catia_list_edges(samples=N)` places the points in a scratch set, reads them
all in one batch, and deletes the set. An edge that refuses carries
`samples_unavailable` with CATIA's own words: an invented point would be a
profile the part never had. Capped at 50 per edge and 400 per call, both refused
with the numbers in the message.

### P2-3: there is no crop, and there is now a zoom

`crop=` was asked for so a report figure would not need an external image tool.
It is not implementable here without lying about it: CATIA exposes no capture
region, and cutting the written JPEG needs an image decoder, which this server
does not ship (its dependencies are mcp, pywin32 and jsonschema).

What exists instead is `catia_screenshot(zoom=)`, which multiplies the camera's
own zoom - measured writable and exact on B30: the object covered 24 668 /
35 989 / 41 588 pixels at x0.6 / x1 / x1.6 of the same window. The zoom is
restored after the capture, so the next screenshot is of the window the caller
was looking at.

**A bug this found in itself:** the first version captured byte-identical images
at x1 and x1.6. `viewer.Update()` was being called while the camera was still
where it was, and `CaptureToFile` does not always force a redraw - the repaint
now happens after the zoom is set. Without the acceptance case's byte comparison
this would have shipped as "the zoom parameter exists and does nothing".

Verified on B30: `scripts/b30_v0433_audit.py` 7/7, plus the probe that settled
the sampling rule (`scripts/b30_v0431_probe_edge_samples.py`).

2 118 tests. 151 tools.

## [0.3.130] — 2026-11-14 · the drawing path, end to end

The 2026-11-14 (v0.3.128) report's eleven findings. Its headline was the one that
mattered: the import said "closed", `catia_pad` then refused the same sketch with
six free endpoints, and the model stopped there.

**N1 — closure was measured at the one seam that could not fail.** `closed` was
"does the first piece's start meet the last piece's end" - true by construction
after stitching, while a joint in the middle was 3.97, 5.36 and 5.68 µm apart.
Every joint is now checked, the stitcher snaps the endpoints it joins, and the
reply carries `free_ends` per contour and in the counts - the same number `pad`
acts on. Measured on B30: the report's own region pads to 1 395.06 mm³, exactly
the contour's area x 4.8 mm, and `catia_pad` accepts it.

**N2 — a plan's rollback did not see a document it had created.** The "what is
new" snapshot was a set of NAMES, so `new_part`'s first sketch (also called
草图.1) was invisible in a part that already had one, and the reply said
"nothing was created" while 草图.1 stood in the tree. The snapshot now carries the
document identity, and a plan that switched document reports everything as
created. Measured: `created_features = ['凸台.1', '草图.1']`, rollback ⇒ tree empty.

**N3 — pages were numbered by object id.** `source` said "page 3" and "page 12" on
a two-page file, and both pages landed in one coordinate system: the imported
sheet measured 372 x 271 mm against an A4 page of 297 x 210. There is now a
`page` argument (1..N in write order), `pages` in the reply with each page's size,
and `page_bounds_mm` beside `bounds_mm`. Measured on the report's file: pages
297.011 x 210.016 mm each (a PDF reader says 841.92 x 595.32 pt), page 1 = 1 417
contours, page 2 = 878.

**N4 — clipping paths were counted, not applied.** 86 of 86 rectangular clips on
page 1 are now applied, 989 painted paths that fall outside the visible area are
dropped, and the reply says how many. While building this the acceptance case
found a bug in the new code itself: Liang–Barsky's `p` and `q` were swapped, so a
segment STARTING exactly on the clip boundary was read as "parallel and outside"
and thrown away - a square with an edge on the page box lost both boundary edges.
Fixed, with the boundary case as a test.

**N5 — the ASCII fallback mapped every Chinese name onto one file.** Keeping only
what was already ASCII turned '苹果AirPods参数化版' and '苹果AirPods一二代' into
the same `AirPods.CATPart`, so the second part could not be created at all. There
is now an explicit `ascii_name`, and a collision is resolved only when the file is
held by an OPEN document whose part number proves it is a different part - the
suffix is derived from the original name, not a counter, so a retry lands on the
same file. Measured on B30: both parts created, `AirPods.CATPart` and
`AirPods_d74a53.CATPart`, and a retry of the same call still reports
"already open" instead of inventing a third.

**N6 — "arcs stay arcs" was true of DXF and SVG only.** A PDF stores Beziers, and
the 15 x 24 mm profile arrived as 110 chords. Cubics that ARE a circle (the four
every drawing program uses) are now fitted back to a real arc; the rest are
sampled to `curve_tolerance`, and the reply says how many of each. Measured on
page 1: 632 arcs fitted, 69 genuine free-form curves sampled. Proved by a volume:
a 40 x 20 plate with a D10 hole made of four Beziers pads to 7 214.61 mm³ against
the analytic 7 214.60 - a 16-sided hole would have been 7 234.63.

**N7 — `min_size` had to be found by bisection.** 4 196 contours, and the report's
only way through was "试到 min_size=10 才降到 14". `catia_read_drawing` now returns
a size histogram, so the cliff is read instead of guessed (page 1: 191 contours
under 10 mm across, 195 between 10 and 20).

**N8 — `region` and `bbox_mm` were two frames.** `region` compares against the
DRAWING's coordinates while `bbox_mm` reports the shifted result, so "read the
bbox, set region from it" - the workflow the tool recommends - selected the wrong
part of the sheet. Both frames are in the reply now (`drawing_bounds_mm` is the
one `region` uses), and a test holds it.

**N9 — a drawing frame's edge line is closed, 346 mm long and 0.17 mm thick.**
`closed_only` and `min_size` both pass it. `max_aspect` drops it: measured on the
report's page 1, 8 closed contours → 7, with 37 thin ones removed and nothing
wider than 16.8:1 kept. Each contour now also reports its own `aspect`.

**N10 — the two semi-axes were both called 半径.** A formula bound to the wrong
one moves the short axis where the long one was meant. The constraints are renamed
at creation to `MajorRadius.N` / `MinorRadius.N` - measured: V5 does accept a
written `Constraint.Name`, and one ellipse came back as `MajorRadius.1` and
`MinorRadius.2`. The rename is read back and only the read-back name is quoted,
and `catia_sketch_get_geometry` carries `drives` on every constraint so the answer
survives a build that refuses the rename.

**N11 — `catia_list_features` read a different document from every other tool.**
It now resolves the body from the active document's `Bodies` collection, checks
identity before name, and puts the document it actually read into the reply.

Verified on B30: 13/13 in `scripts/b30_v0432_audit.py`, plus the closure probe
(6/6) and the rollback probe (6/6).

2 105 tests. 151 tools.

## [0.3.129] — 2026-11-14 · two promises about not connecting

Found from CI, not from a report: of 141 workflow runs, every single one had
failed. The last two failures were a validate-stage assertion and an
internal-error assertion, both reading `connect`/`COM_ERROR` instead of what they
assert - because they ran on a machine with **no CATIA**.

The tests were only the symptom. The cause:

**The server opened a session before dispatching EVERY tool** except
connect/disconnect. So `catia_server_info` - added in 0.3.127 and documented as
"never connects, it answers connected=false" - started CATIA to read a version,
and `catia_read_drawing` (0.3.128, "parses a file, nothing else") could not read
a file without a session either. Both tools now declare `NO_SESSION` and the
server honours it; the declaration is opt-in, so a tool that needs a session
still gets one (asserted both ways).

**`catia_drawing_add_frame` connected before checking its own arguments.** Its
comment has said "everything that can be refused BEFORE the sheet is touched"
since 0.3.68, but the four lines above that comment connected and grabbed the
active drawing - so `margin=-5` and `title_block.width=0` needed a live session
to be told they were typos, and on CI came back as a connect-stage COM error.
The connect now sits below the argument checks, at the sheet.

**Two tests depended on the author's machine.** They are about the SHAPE of a
failure envelope, not about CATIA, but both built a real server, so they passed
only where CATIA happened to be running. One now uses a refusal that depends on
nothing but its arguments (a zero-width title block instead of an oversized one,
which needs the sheet size to judge); the other stubs the connect. Three new
tests hold the line: a session-free tool must not open a session, a tool that
needs one must still get it, and `add_frame` must refuse before it connects.

Verified by running those files with `ensure_connected` replaced by a COM error -
the CI condition - where all 57 pass.

2 076 tests. 151 tools.

## [0.3.128] — 2026-11-14 · a drawing goes in

The 2026-11-14 report's P0-1: 147 tools, none of which could read a 2D drawing.
The chain it forced was "pip install a PDF renderer outside the MCP, render to
PNG, crop, read the numbers with a vision model, type them into 21 plan steps" -
unreproducible, uncheckable, and with no machine-readable link to the drawing.
The fix is not OCR: it is reading the geometry the drawing already contains.

**New: `catia_read_drawing` and `catia_import_drawing`.** DXF (ASCII), SVG and
vector PDF, parsed with the standard library only. `read_drawing` answers the
questions that decide whether an import is worth doing - units and mm-per-unit,
contour and element counts, the layer table, the smallest contour, the bounds in
mm, and how many text runs were skipped - and never connects to CATIA.
`import_drawing` parses the same way and draws into a sketch at 1:1, one call.

Pieces keep their own kind: lines stay lines, arcs stay arcs (DXF **bulges**
included, which are arc segments inside a polyline), circles stay circles, and
only Beziers and elliptical arcs are sampled - and the contour records that it
was. Sketch elements that are the primitive they should be are the difference
between a round hole and a 24-sided one.

Measured on B30 2026-11-14, each case one fresh document:

| file | expected | got |
|---|---|---|
| SVG 40 x 20 plate, D6 hole, pad 10 | 7 717.26 mm³ | **7 717.26** |
| DXF square as four separate LINE entities, pad 4 | 3 600.00 | **3 600.00** |
| DXF stadium, `bulge=1` caps, pad 5 | 5 570.80 (chords: 4 000) | **5 570.80** |
| DXF 1 x 0.5 **inch**, `$INSUNITS=1`, pad 2 | 645.16 | **645.16** |
| DXF 1 x 0.5 mm at 1:100, `scale=100`, pad 2 | 10 000 | **10 000.00** |

**Stitching, because a CAD export has one entity per EDGE.** The workspace's A3
sample parses to 672 contours of which 83 are closed - and every one of those 83
is a 3.4-4.6 mm arrowhead, so `closed_only` used to remove the entire model and a
pad was impossible. Edges that share an endpoint are now joined into loops. Where
more than one unused edge meets a joint the chain stops and the count is
reported: a guess there is a profile the drawing never had, and it pads to a
solid that looks right.

**Refuses rather than truncates.** An import that would create more than 2 000
sketch elements is refused with the count, the contour count and the smallest
contour - enough to choose `min_size`/`layers`/`region` from data. `max_elements`
overrides it; on the vectorised sample (6 489 elements) the refusal is the
correct answer, and the audit checks the document still holds no sketch.

Ceilings recorded, all measured: DWG is refused (binary container, CATIA needs a
translator - re-save as DXF); raster images cannot be read at all; text drawn as
text is not converted, because a glyph's outline lives in the font program, and
the reply counts what it skipped.

2 073 tests. 151 tools. B30: 12/12.

## [0.3.127] — 2026-11-14 · a name that could be worked around, and an identity that costs nothing

The 2026-11-14 report's last two items. Both were small, and both had a detail
that only shows up when the fix is measured.

### P1-5: the non-ASCII file name, in one step

The refusal was right - this build cannot `SaveAs` or `Open` a non-ASCII file
NAME, measured on B30 in nine attempts, and renaming an ASCII save afterwards
produces a file it cannot reopen either - but it left the caller to assemble the
workaround it recommended. Three things are fixed:

  * **`ascii_fallback`** on `catia_new_part` and `catia_save_document`. It
    converts the name, does the work, and reports the real path. On a part that
    is being CREATED it also puts the original wording in the part number; on a
    SAVE it does not, because that document already has one and overwriting text
    the caller may have set on purpose is not a repair. Measured on B30:
    `苹果AirPods一二代.CATPart` -> `AirPods.CATPart` with
    `part_number = 苹果AirPods一二代`, in one call.
  * **The conversion is deterministic** - it keeps the ASCII letters and digits
    already in the name and drops the rest. A date stamp or a sequence number was
    the obvious alternative and it fails the one test that matters: the second
    attempt would write a second file beside the first. Which also means two
    Chinese names can land on one ASCII name, so a conversion that collides with
    the document's OWN path is refused with `ASCII_NAME_COLLIDES` instead of
    quietly re-saving the file the caller meant to copy (found while writing the
    audit - the first version answered "Document 'AirPods.CATPart' saved" and no
    second file existed).
  * **The message is 358 characters, down from ~1000.** The probe dates, the
    Save As screenshot evidence and the staging explanation are still in
    `PathNotSupported`'s docstring and in the code comments; a reply read on every
    failure needs the action. `_annotate_save_error` also stopped appending the
    staging-route sentence to a NAME error - a staging file cannot carry a
    non-ASCII name either, so it described a route that could not have helped.

**The "inconsistency" with `catia_export` is not one.** Export goes through
`ExportData`, which writes a translation through the file system; `SaveAs` goes
through the document layer, which is ANSI on this build. The report's own export
(160 847 bytes, Chinese name intact) reproduces here at 2 035 bytes for an empty
part. Refusing it would break a call that works; allowing it in `SaveAs` would
produce files CATIA cannot reopen. `catia_export` now says so in its reply.

Also fixed while measuring: `catia_open_document` connected to CATIA *before*
refusing a non-ASCII name, so an argument error started the application and then
answered. The name is now checked first.

### P2-1: `catia_server_info`

Name, version, registered tool count, and - when a session exists - the CATIA
release and open-document count. No factory probes, no type libraries: that is
`catia_diagnose`'s job and it costs seconds for an answer that changes once per
session. Measured: `MCP_CATIA_MechDog 0.3.127 · 149 tool(s) · CATIA CATIA V5 · 4
document(s)`.

**It never connects.** With no session it answers `connected=false` rather than
starting a CAD application to look up a version, and a connection object that
throws is reported rather than raised.

2035 tests. 149 tools. `scripts/b30_v0429_audit.py` 14/14.

## [0.3.126] — 2026-11-14 · three things the report had measured and the code had not

The 2026-11-14 report's P0-4, P1-1 and P1-3 were each described as
"a real problem with measurements, needing a design". This is that design, and
each of the three turned out to have a cause different from the one in the report.

### P0-4: an elliptic section, because GSD has no ellipse

`sections` now takes `[[t, rx, ry], ...]` beside `[[t, radius], ...]` and
`[r0, r1, ...]`, and the three mix wherever they agree on `t`
(`[[0, 8], [0.5, 5, 3]]` is a round stem that flattens). `rx` and `ry` are
SEMI-axes - the report's earbud stem is 5.4 x 4.8 mm across, so `rx=2.7 ry=2.4`.

The report said the gap was "only circles". It was worse than that: measured on
B30 2026-11-14, `HybridShapeFactory` answers **no** to `AddNewEllipse` while it
answers yes to `AddNewConic` and `AddNewSpline` - and a conic is an OPEN curve, so
a loft through one does not close into a solid. So an elliptic station is a
CLOSED SPLINE through 64 points that lie on the ellipse, which is the one shape
where an interpolating spline is the right primitive (the standing warning about
splines is about POLYGONS, where the corners are the specification and the curve
bulges across them):

```
10 x 6 ellipse, spline length ......  51.0540 mm against the exact 51.0543  (-0.001 %)
10x6 -> 5x3 loft, volume ...........  1099.56 mm3 against the analytic 1099.56 (-0.000 %)
circular baseline r8 -> r16, 40 mm .  18765.82 mm3 against 18767.78, CATIA 18765.8 (-0.002 %)
```

Stations are oriented from the plane CATIA already builds. `GetPlane` answers for
a datum plane **only** through `SystemService.Evaluate` (a direct call raises
方法 GetPlane 失败): it returns the station's origin and two ORTHONORMAL axes,
dot products with the tangent 0.0000. On a bent spine those axes are carried from
station to station, so the loft does not twist; `major_axis` picks the first
direction when CATIA's own choice is not the one you meant.

The volume check is now ONE formula, `pi*h/6*(f0 + 4*fmid + f1)` per segment with
`f = rx*ry`, because Simpson is exact for it (`rx` and `ry` are linear, so their
product is quadratic). With `rx == ry` it collapses algebraically to the
truncated-cone sum 0.3.124 compared against - measured identity on the documented
8 -> 16 over 40 mm case - so the circle path is not a branch, it is the same
formula with one fewer term.

### P1-1: a dry run that runs the tools' own checks, and a failed plan that can undo itself

`dry_run` used to check argument schemas only, so a 21-step plan passed it and
then died at step 10 of 21 on `major (5.2) is shorter than minor (5.8)` - with
three sketches and three datum planes already in the model.

  * **Semantic pre-checks.** Tools declare `PRE_CHECKS` next to themselves
    (`catia_sketch_ellipse`, `catia_solid_sweep_variable`, `catia_solid_loft`),
    and the planner runs them before the first step and during `dry_run`. The
    rule is the tool's OWN classmethod, so a dry run cannot disagree with the
    run: measured, the planner answers `BAD_ARGS` naming step 3 with the tool's
    code `BAD_ARGUMENT`. `data.semantic_checks` says how many steps were checked
    that way, so "0" is not read as "all of them".
  * **`created_features` on every failure**, from a tree snapshot taken before
    step 1: the failure sentence now says *"1 element(s) this plan had already
    built are STILL IN THE MODEL (草图.1)"* instead of only "1 of 4 steps failed".
  * **`rollback: true`** deletes them newest first - the only order that works
    without asking the model what depends on what - and the verdict is read BACK
    FROM THE TREE, never from the delete's own reply, because a name can resolve
    to a different element. Measured: `verified: true, left: []`, and
    `catia_list_features` afterwards holds nothing.

### P1-3: `clean="solid_only"`, and the reason hiding construction took the solid

`clean=true` only ever hid geometrical sets, so the report's sketch-section part
answered *"this part has no geometrical sets, so nothing was hidden"* while seven
profile curves sat on the solid. `clean="solid_only"` hides the sets AND the
sketches inside the bodies; `clean=true` keeps its 0.3.53 meaning so an older
plan does not silently start hiding sketches.

**AND THE OLD EXPLANATION WAS WRONG.** 0.3.115 measured that hiding
`kind="construction"` takes a solid loft off the screen and wrote that the section
curves are construction, so CATIA stops displaying a feature whose input is
hidden. Four captures of one document compared by SHA-256 on B30 2026-11-14:

```
hide only the sketches .......... solid VISIBLE, profiles gone   (47 066 bytes)
hide only the 3 origin planes ... IDENTICAL to "all shown"       (55 726 bytes)
hide body.HybridShapes .......... SOLID GONE, grid only          (46 957 bytes)
SetShow(1) on the loft then ..... IDENTICAL to "solid gone"
UpdateObject(loft) then ......... IDENTICAL to "sketches hidden"
```

`body.HybridShapes` reads `['Datum_xy_20', 'Body']` - **the loft itself is a
member of the collection being emptied**, so the solid was switched off directly,
not withdrawn by a display dependency. That also explains why setting its own flag
back did nothing. `catia_set_visibility` now skips any entry whose name is also a
`body.Shape`, and the 0.3.115 warning was rewritten rather than deleted: it was a
true observation with the wrong cause. Re-measured: 83.5 % of the centre box still
light against 14 % for the old failure.

### Also

  * `catia_solid_loft` with one section answers `NOT_ENOUGH_SECTIONS` instead of
    a bare argument error.
  * The acceptance scripts are `scripts/b30_v0428_audit.py` (12/12),
    `b30_v0428_audit_clean.py` (10/10) and `b30_v0428_audit_plan.py` (11/11).

2022 tests. 148 tools. P0-1 (a drawing entrance) is still a new subsystem, and
P1-5's ASCII policy / P2-1's `catia_server_info` remain queued.

## [0.3.125] — 2026-11-14 · a sketch that can be read and driven

The 2026-11-14 report's two P0s were the same hole seen from two sides: a sketch
could not be READ (so a dimension could not be checked) and could not be DRIVEN
(so a parameter moved nothing). Both are fixed, and the measurements that decide
them were taken on B30 the same day.

### P0-3: a parameter now drives the geometry, because the geometry has a dimension

The report's evidence was exact: 7 elliptical sections, a parameter `StemLength`,
`catia_set_parameter` answering "changed: 23.8 -> 30", and `catia_get_inertia`
still at **2621.886 mm3**. Nothing in the sketch was a dimension - the
knowledgeware layer was wired to plane offsets and fillet radii, which do carry
dimensions, and to nothing else.

`catia_sketch_ellipse` and `catia_sketch_circle` now add **dimensional
constraints** as they draw (`driven=true` by default). Measured on B30
2026-11-14:

| step | measured |
|---|---|
| one radius constraint on a circle | `…\草图.1\半径.1\半径` appears in `catia_get_parameters` |
| `Dimension.Value` 6 → 11, `part.Update()` | `circle.Radius` reads 11.0; pad 1131.0 → **3801.3 mm3** = π·121·10 |
| formula `DriveTip = TipMajor`, then `TipMajor` 9 → 14 | **1979.2 mm3** = π·14·4.5·10 |

The constraint types are measured, not guessed: **7** is the radius on a circle
and the semi-major on an ellipse, **19** is the semi-minor (the only number that
answered 4.5 where the major radius is 9.0). A constraint that cannot be added is
reported rather than raised - the curve is already drawn, so the loss is a
parameter, not the geometry.

### P0-2: a curve answers its own dimension - the limit was about Point2D

The tool said "coordinates are NOT returned", and that was read as "a sketch
cannot be checked". It was about `Point2D`. Measured on B30 2026-11-14:
`圆.1.Radius = 6.0`, `椭圆.1.MajorRadius = 9.0`, `MinorRadius = 4.5`. So
`catia_sketch_get_geometry` now reports `radius_mm` / `major_radius_mm` /
`minor_radius_mm` per element, plus the sketch's constraints with their values
(the non-dimensional ones marked as such).

A line's ENDPOINTS are still unreadable - that part of the old sentence is true
and is now stated as a limit of `Point2D` instead of of sketches.

New tool **`catia_set_constraint_value`** is the "the dimension is wrong" repair
the report asked for: it changes one value and reports **what moved**
(`9 -> 12 mm`, `椭圆.1 major_radius 9 -> 12`), because a constraint can drive
something other than the dimension you had in mind. A Fix or Parallel is refused
with `NOT_A_DIMENSION`.

### P1-2: a formula-driven parameter says so, instead of a bare COM error

`set_parameter` on a parameter that a relation writes died with
`(-2147352567, '发生意外。', … '方法 Value 失败' …)`, no code, and a recovery block
that talked about `in_work_object` and the selection - none of it related.

`Relation` exposes `NbOutParameters` / `GetOutParameter(i)`, so the relation that
WRITES a parameter is readable rather than guessed from its expression text (the
report's `DriveStem` is `23.8mm`, which never names `StemLength`). Now:

> Parameter 'StemLength' is DRIVEN BY A FORMULA (DriveStem), so its value is
> computed and cannot be assigned … Three ways out: (1) change what the formula
> reads, (2) rewrite the relation, (3) remove it with catia_delete_relation.

and the report's own sequence - delete the relation, call again - still works
(`changed: 23.8 -> 30`).

### P2-4: a renamed feature still knows what it is

`catia_list_features` typed features by their NLS name prefix, so the report's
solid loft named `AirPods_Body` came back `"type": "unknown"`. The prefix cannot
help with a name the caller chose, but the OBJECT can: `body.Shapes.Item(i)`
hands back a bare Item (21 members, no `Type`), while `part.FindObjectByName`
returns the full interface - 78 members for a loft, including `AddSectionToLoft`.
Renamed features are now resolved from their members; `AirPods_Body` reads
`"type": "loft"`.

### A name that was already taken

The first version defined `_CST_RADIUS = 7`, and the class already had
`_CST_RADIUS = 14` (a two-element distance constraint) 460 lines below - the
second definition silently won, and every radius would have been a distance. The
new test that asserts the measured numbers caught it; the constants are now
`_CST_DIM_*`.

### Not done in this version, and why

`P0-1` (a DXF/SVG/PDF drawing entrance) is a new subsystem, not a fix - it gets
its own version rather than a corner of this one. `P0-4` (elliptic sweep
sections), `P1-1` (a semantic `dry_run` and a rollback for `catia_run_plan`) and
`P1-3` (`clean="solid_only"` for screenshots) are all real and all measured by
the report; each needs its own design pass. `P1-5`'s ASCII policy and the
`catia_server_info` of `P2-1` are small and are queued behind those.

148 tools (Sketcher 19), 1 992 tests, `scripts/b30_v0427_audit.py` 13/13.

## [0.3.124] — 2026-11-14 · a section chain from a file, and a radius that changes

The last open item of the 2026-11-13 report (P1-4), plus the tool it asked for
instead. Both are the same story: 17 sections and 380 coordinates pasted into one
call, then 15 sections and 1 440 more for a flare body.

### `catia_solid_sweep_variable` — the radius table, not one radius

At each station it places a point on the spine, a datum plane normal to it, and a
circle of that station's radius; then ONE `catia_solid_loft` runs through them. No
new CATIA capability - the chain the report did by hand, with the stations
generated instead of typed.

Sections are `[[t, radius], ...]` (t a fraction of the spine's length, strictly
increasing) or a bare `[r0, r1, ...]` spread evenly. Measured on B30 2026-11-14,
one fresh document per case:

| case | measured | ruled sum |
|---|---|---|
| 50 mm line, r 10 → 7 → 4 at t=0/0.5/1 | **8 168.2 mm³** | 8 168.1 |
| 50 mm line, `[8, 8, 8]` (a cylinder) | **10 052.7 mm³** | π·64·50 = 10 053.1 |
| 40×40×10 pad, then `body=`, r 8 → 4 | **+3 518.4 mm³** | 3 518.6 |
| bent 55.642 mm spline, r 6 → 9 → 3 | **10 119.1 mm³** | 8 390.6 (**+20.60 %**) |

That last row is why the reply does not simply compare with the ruled sum. The sum
of truncated cones is the answer only when consecutive section planes are PARALLEL,
which is a straight spine; on a bent one the sections are oblique and the solid is
legitimately bigger. An earlier draft of this call said "THAT IS NOT A RULED LOFT"
there - a false accusation about a correct solid, caught in the acceptance run
before it shipped. The sentence now carries both cases.

The increment is judged, not the body's total: the same draft compared 19 518.4
against 3 518.6 and answered **+454 %** for a perfect union.

A closed spine (a `gsd_circle`) is refused with `POINT_ON_CURVE_FAILED` and the
point it had already added is removed again - measured, tree unchanged, 3 → 3
entries. Every helper element stays (the loft references them; deleting one breaks
the update for good) and is hidden by default.

### `catia_gsd_splines(source_file=...)`

Reads the same entries from a JSON or CSV file, then puts them through **exactly**
the inline validation - so the file form cannot accept what the inline form
rejects. JSON is `{"entries": [...]}` or the list itself. CSV is one point per row,
`x,y,z` or `name,x,y,z`, blank line or `#` comment ending a section.

Two things the format has to say out loud, both found by running it:

* `[[0,0,0],[5,0,0]]` is ambiguous - one section of two points, or two of one
  point each. The SHAPE decides (a list whose elements are all points is one
  section), so the unambiguous way to write two sections is one more level of
  nesting. The other reading would turn a 12-point ring into 12 splines and still
  answer ok.
* CSV has no boolean column, so a ring built as an **open** spline and
  `catia_solid_loft` refused the chain (measured: three 18-point rings read as
  "18 point(s), open", `方法 Update 失败`). A section is now CLOSED when its last
  point repeats its first, or when the file carries a `# closed` line.

Measured end to end on B30 2026-11-14: three 18-point rings from a CSV, r 10/14/6
at z 0/30/60, loft to **27 945.3 mm³** - the same number the inline entries gave
in 0.3.122, which is what makes this an entry point and not a fork.

### One wrong sentence corrected

`capability_ceilings` said there was no ellipse primitive in this server, and two
tool descriptions repeated it. `catia_sketch_ellipse` has existed since **0.3.106**
(`Factory2D.CreateClosedEllipse`). What does not exist is a 3D GSD ellipse CURVE.
All three texts now say that, the ceiling for a variable-section solid moved from
`UNSUPPORTED_ON_B30` to `AVAILABLE_WITH_LIMIT`, and its two real limits are stated:
the spine must carry a point-on-curve parameter, and every station is a circle.

147 tools (GSD 40), 1 978 tests, `scripts/b30_v0426_audit.py` 13/13.

## [0.3.123] — 2026-11-14 · two sentences that would have cost the model

The 2026-11-13 acceptance report (13th round) opened with two P0s, and both were
the reply asserting more than it had measured.

### A batch delete updated the part after every name

`catia_delete_feature(names=[...])` deleted one name, called `Part.Update()`, then
the next. When two features depend on each other - the reporter's two one-sided
pockets from a mid-plane cut - that update CANNOT succeed, and the reply read the
in-between state as a verdict on the model:

> Feature '凹槽.1' deleted, but the part update failed afterwards ... 8 elements fail
> on their own: '凹槽.2', '凹槽.3', '移除.1', ... - delete those too

The model was healthy the whole time. A caller who followed that instruction would
have deleted six downstream features; the reporter only survived it because they
had copied the file first. Measured on B30 2026-11-14
(`scripts/b30_v0424_audit.py`), the same pair deleted in one batch: "ONE update at
the end: the part updates, 2 element(s) removed ('凹槽.1', '凹槽.2')", volume back to
16 000.0 mm³, `catia_update_part` clean.

So the batch now deletes the whole list and updates **once**, and the failure text
is a TERMINAL state with the destructive route last and its cost spelled out:

> Two ways out, and only one of them is reversible: (1) put back what was removed ...
> (2) delete the named elements with catia_delete_feature, which is DESTRUCTIVE ...
> and is what erased six healthy features for the 2026-11-13 reporter who followed
> an earlier version of this sentence.

The words "delete those too" no longer exist anywhere in the codebase.

### The view read-back compared numbers, not directions

0.3.121's read-back was a good idea with a wrong test: it compared CATIA's
answer with the REQUESTED vector component by component at 1e-6, and CATIA stores
unit vectors. So `isometric` (-1,-1,-1) read back (-0.5774,-0.5774,-0.5774) and the
reply announced "the Put was ignored" - for a camera that had taken it, on a
picture that was correct. The report proved it by sending the normalised values
back in: same camera, same view, "the camera took them".

Every diagonal named view and every non-unit `direction=` was misreported. Now the
test is an ANGLE - sight within 0.5°, up within 1° after the same Gram-Schmidt
CATIA applies - and the reply says what each number is:

> Read back from CATIA: sight [-0.5774, -0.5774, -0.5774], up [-0.4082, -0.4082,
> 0.8165] - the camera took them (sight is 0.00 deg and up 0.00 deg from what was
> asked; CATIA stores both as unit vectors and squares the up vector to the sight,
> so those numbers differ from the request by exactly that ...)

A camera that really looks elsewhere still says so, with the angle and "so this is
not a normalisation difference".

### A fillet refusal now names the profile, not just the edges

The report's P1-1 was the real lesson of the round: a hole cut from a 12-segment
outline refused 12/12 ("bounded by three or more faces"), and the advice on offer
was "draw the radius in the sketch, or cut the transition with `catia_gsd_*`". The
reporter then built a 15-section, 1 440-coordinate flare body to fake a roundover -
until the same hole redrawn as ONE closed `catia_sketch_spline` filleted **1/1 at
R1.8**. When every rejected edge shares one profile, the reply now says so, quotes
that before/after, and gives the two calls that do it. Gated on ALL of the rejected
edges sharing that profile: a mixed batch (6 accepted, 6 refused, measured here)
must not get advice about a profile that half worked.

### Also

- `catia_pocket(direction='both')`: the description claimed "TWO FEATURES"
  unconditionally and left `depth` ambiguous. Measured both ways on B30 2026-11-14:
  a sketch on a FACE gives one feature ("5.000 mm total, 2.500 each side"), a sketch
  INSIDE the material gives two. `depth` is the TOTAL on 'both' too - the reporter
  cut 14 mm expecting 14 per side and got 7.
- `catia_list_edges` marks `bounded_by_incomplete: true` when an edge's fingerprint
  names fewer than two bounding faces (a real edge has two) - the missing one is
  exactly what a fillet refusal turns on.
- Ceilings: two new entries, both attributed to the reporter's measurements - a
  periodic 2D sketch spline (the seam line), and fillet radii that differ between a
  hole's two rims (CATIA can fuse them into one edge).

1 954 tests, 146 tools. `scripts/b30_v0424_audit.py` 6/6.

## [0.3.122] — 2026-11-13 · a whole section chain in one call

The last open item of the 0.3.120 reports (P2-3): a 17-section handle dome cost 17
`catia_gsd_spline` calls and 380 hand-fed coordinates, a 13-section bend the same,
with the 429 rate limit waiting in between.

`catia_gsd_splines(entries=[{name?, points?|element?, closed?, create_points?}, …])`
loops over the existing call - every entry goes through `_spline` itself, so a
section it accepts is a section that call accepts. Its arguments are the single
call's arguments, and an entry with an unknown key is refused rather than ignored,
so a typo in `closed` cannot silently produce an open section.

What it refuses to average away, measured on B30 2026-11-13
(`scripts/b30_v0423_probe_splines.py`, `b30_v0423_audit.py` 18/18):

| case | result |
|---|---|
| three 18-point rings, one call | built, all three found by name; a solid loft through them **27 945.3 mm³** |
| entry 2 has one point | `BAD_ENTRY` at validation - **nothing** built, not even entry 1 |
| two entries named `X1` | `NAME_REPEATED` at validation - nothing built |
| entry 2 repeats a point | CATIA refuses **that** curve at update; entry 1 stays, is named in the reply |
| closed ring, 19 points with the last repeating the first | 18 on the curve, and the reply says one was dropped |

The last two are the ones worth having. A mid-chain refusal is reported as an error
carrying the curves that DO exist (checked by name in the tree after the update) and
the entry that failed - **nothing is rolled back**, because deleting a coordinate
spline leaves its points behind (measured on B30 2026-11-03: six points stayed after
the spline went), so a rollback would trade a named partial chain for unnamed
clutter. And the dropped closing point is counted out loud, because a 21-point ring
silently built from 20 only shows up later, in a volume.

The bulge warning of the single call applies to every entry: these curves
interpolate, so a chain built this way is an approximation of the polygon it came
from (+20 % / +79 % measured on a 20 × 12 rectangle's corners).

146 tools (GSD 39), 1 940 tests, `scripts/b30_v0423_audit.py` 18/18.

## [0.3.121] — 2026-11-13 · the view was perspective, and a face knows where it is

Two acceptance reports (11th and 12th round on the same bottle) named the same
three things, and the biggest one was not what either of them thought.

### `set_view` was never tilted - it was perspective

Both reports said `set_view('front')` comes back "15-20° off, the bottom of the
bottle visible", and both blamed the sight vector. Measured on B30 2026-11-13:
right after `PutSightDirection(0,1,0)` and `PutUpDirection(0,0,1)`,
`GetSightDirection` reads back **(0,1,0)** and `GetUpDirection` **(0,0,1)** - the
camera *is* on −Y. `Viewpoint3D.ProjectionMode` reads **0** on this install, and
0 is PERSPECTIVE: a perspective eye point above a 60×40×4 plate shows that plate's
top face in a front view, with the edges converging. That is the whole "tilt".

Two captures that differed in nothing else (`scripts/b30_v0423_probe_view2.py`):
mode 0 the plate's top face is visible, mode 1 the plate is a clean elevation.
`ProjectionMode = 2` is not a third mode - it is silently kept at 1.

So `catia_set_view` now forces **parallel**, offers `projection='perspective'` for
a presentation shot, accepts `direction=[x,y,z]` + `up=[x,y,z]` for a view none of
the seven names describe, and **reads the camera back** through
`GetSightDirection`/`GetUpDirection` (by-ref arrays, so `SystemService.Evaluate`)
and prints what CATIA holds - a Put that gets ignored now says so instead of
leaving a plausible picture.

### A face answers its own centre - the 2026-11-10 note was about hybrid references

`list_faces` published area only, for two rounds, because of a rule measured on a
*hybrid* reference: `GetMeasurable` reads the solid that carries it. A
**topological face** is different. Measured on a 60×40×40 block: `GetCOG` answers
the face's own centre - top (30,20,40), bottom (30,20,0) - while the solid's is
(30,20,20). `GetPlane` answers a plane's origin and two directions on a planar
face.

Every face now carries `centroid`, and a planar face also `plane_origin` and
`normal`. The normal keeps **CATIA's own sense**: an earlier version flipped it
away from the body's centre of gravity, and that was measured wrong the same day -
on a 40×40×4 plate with a tube standing 20 mm above it the body's centre is above
the plate's top face, so the flip turned that face's normal inward. The plane is
exact, the sense is not, and the reply says "read it as a line, not as an arrow".

No bounding box, and this time the absence has three measurements behind it:
`Measurable` exposes 44 members and none is a box, `Inertias.Add(face)` has none,
and searching `Vertex`/`Edge` under a face cell returns **0** on every face. Cost:
~0.3 s per face; `geometry=false` skips it.

### `catia_solid_tube` - the six-step bend, once

Both reports asked for it by name (one built a constant-radius bend in six calls,
the other assembled a handle dome from 17 lofts and 380 hand-fed coordinates). It
is the chain `catia_surface_engrave` has used since 0.3.95 with the groove depth
turned into a radius: normal plane → circle → explicit sweep → CloseSurface. No
new CATIA capability, one call.

Measured on B30 2026-11-13, one fresh document per case:

| spine | radius | measured | π·r²·L |
|---|---|---|---|
| `gsd_line`, 50 mm | 5 | **3 926.9908 mm³** | 3 926.9908 |
| open spline, 50.851 mm, into a body holding 6 400 mm³ | 3 | +1 437.7749 (body 7 837.7749) | 1 437.7769 |
| `gsd_circle` | 2 | refused (`ENGRAVE_CURVE_UNPARAMETRISABLE`), nothing created | - |

Volume is *judged* against π·r²·L, into a new body by default so nothing merges
silently, and `body=` puts it into an existing one where Part Design unions it.
**Constant section only** - a varying radius needs one section per station, which
is `catia_solid_loft`; an ellipse section needs an ellipse primitive this server
does not have. Both gaps are in the ceilings with the route that does work.

### Also

- `catia_solid_loft` now says the two things three reports had to discover:
  a solid built into a body that already holds material is **UNIONED** with it (the
  reply's volume is the body's total, not the loft's share), and a section chain
  that does not close back on itself ends at the **first and last section's
  plane** - those are the end faces.
- `catia_curve_on_surface` prints the box the outline was *drawn* in plus the
  furthest any point travelled, and calls it a **bound**: the snapped coordinates
  cannot be read back, and the 2026-11-13 report had to prove its landing by
  matching an area.
- `catia_screenshot(clean=true)` says the axis triad belongs to the viewer and
  cannot be switched off (Viewer3D's 58 members hold no such switch).
- 145 tools (GSD 38). `scripts/b30_v0423_audit.py` 13/13, 1 924 tests.

## [0.3.120] — 2026-11-14 · Chinese lettering that pads, and a shaft about any line

The last two items on the list. One shipped whole; of the other, one of its three
parts shipped and two were measured shut.

### CJK text: a real font's outlines, read with no new dependency

Hershey simplex is ASCII 32-126 and there is no public-domain **single-line** CJK
face with useful coverage, so a Chinese word meant handing over point sets by hand
- which is exactly what the 2026-11-11 report did. What every machine already has is
an *outline* font, so `catia_mcp/font_outline.py` now reads one directly: table
directory, `.ttc` collections, `cmap` formats 4 and 12, simple and composite glyphs,
quadratic curves flattened to a chord error. No `fontTools`, because this package
has three dependencies on purpose and a customer's B30 has to be able to install it.

`catia_text_strokes` sends **any** string with one character outside ASCII to that
face, in one piece (mixing faces inside one line would give two cap heights), and
says which face it used. `outline=true` forces it for ASCII - worth it when the
letters are to be padded, since Hershey's single lines enclose no area at all.

Measured on B30 2026-11-14 (`scripts/b30_v0422_audit.py`): `中文` at height 8 is 5
closed contours over 321 segments, `catia_close_sketch` reports the sketch as a
profile, and a 2 mm pad over it measures **107.47 mm³**. ASCII is untouched and
still comes from Hershey.

The honesty this needs: an outline gives each stem **two walls**, so a 0.4 mm
groove down the middle of one cuts both - engrave the contour, or pad the letters.
And `height` stays the cap height, so an ideograph comes out about 1.25× taller;
the reply prints the box it really occupies. `close_sketch` now tells the two faces
apart, because "lettering, therefore Part Design will refuse it" is right for
Hershey's open strokes and backwards for closed contours.

### Shaft / groove about an arbitrary axis

`axis` used to be `horizontal`/`vertical` only, backed by a note saying a reference
to a line is refused at update. That note was about a construction line **inside the
sketch**; an element in the tree was never tried. Measured on B30 2026-11-14, one
fresh document per cell, profile = rectangle u 5..15 / v 0..30 on `zx` (area 300):

| axis | volume | = 2π·R·A |
|---|---|---|
| sketch H | 28 274.33 mm³ | R = 15 |
| sketch V | 18 849.56 mm³ | R = 10 |
| `gsd_line` along Z through origin | 28 274.33 mm³ | H *is* Z on this plane |
| `gsd_line` along X through origin | 18 849.56 mm³ | V *is* X here |
| `gsd_line` along Z at x = 60 | **84 823.00 mm³** | R = 45 |

The last row is the one that proves the reference is honoured rather than ignored:
no sketch axis can produce 45 mm of centroid radius. `axis` now takes any element
name (`catia_gsd_line`, `Edge.3`, the axis of an earlier feature), the reply names
what it used, and the enum - which would have rejected the name before CATIA saw it
- is gone.

### The two that are shut, with the evidence

Written into `catia_diagnose`'s ceilings rather than left as "not done":

- **Control-point B-spline.** `HybridShapeFactory` has one spline constructor out of
  160 members (`AddNewSpline`) and no control-point variant. `SetSplineType(0/1)`
  looked like the switch - the same four points give 79.1304 mm and 80.2511 mm - but
  both curves sit **0.0000 mm** from the second point, i.e. both interpolate. Type 1
  changes the parametrisation, not the interpolation. The 2D sketch spline has no
  such member at all (`Item.SetSplineType`).
- **Sheet metal.** `Part` *does* expose `SheetMetalFactory`, which corrects "no
  sheet metal in the API" - but of its 23 members, 22 are the COM base and the one
  real method is `CreateSheetMetalParameters()`, whose result adds only
  `GetThickness`. No wall, flange, bend or unfold. Parameters can be read; nothing
  can be built with them.

### Also

- `catia_mcp/font_outline.py` (new, ~430 lines, no dependency) with the reader's
  own tests against simhei.ttf (cmap 4), msyh.ttc (cmap 12, collection) and
  Deng.ttf.
- `TextStrokes` carries `outline` and `source`, so `close_sketch` and the replies
  can say which face wrote a sketch.

## [0.3.119] — 2026-11-14 · sampling a curve, and the sentence that said it was impossible

`catia_measure_deviation` exists now. It was believed impossible here, and the
reason was a wrong measurement recorded as a fact.

### The false claim

A comment inside `catia_gsd_split` said: *"there is no way to sample a curve on
this build (`AddNewPointOnCurveFromPercent` does not update — measured
2026-11-09)"*, and the failure message repeated it to callers: *"this build offers
no way to sample along a curve to find out."* That sentence is printed whenever a
split is refused, i.e. exactly when a caller most needs to know that the maximum
deviation **can** be measured.

It was wrong, and the code contradicted it: `_plane_normal_to_curve` has been
calling `AddNewPointOnCurveFromPercent` + `Part.UpdateObject` since 0.3.x, and the
whole engrave depends on the resulting plane origin.

Measured on B30 2026-11-14 (`scripts/b30_v0421_probe_deviation.py`), a 50 mm line
rising from a face to 3 mm above it, one fresh point per sample:

| t | 0 | 0.25 | 0.5 | 0.75 | 1 |
|---|---|---|---|---|---|
| measured | 0.000000 | 0.750000 | 1.500000 | 2.250000 | 3.000000 |
| expected (3t) | 0.000000 | 0.750000 | 1.500000 | 2.250000 | 3.000000 |

Six decimals, five samples, and a second cell on a spline through z = 10, 10.8,
10.2, 11.4 returned 0.0000 / 0.5985 / 0.8290 / 0.7422 / 0.4747 / 0.2354 / 0.2339 /
0.6064 / 1.4000 mm — maximum 1.4000 at t=1, on the control point that is 1.4 mm up.

### What the tool does

`catia_measure_deviation(curve, surface?, samples=9, tolerance?, keep_points?)`:
one point per sample, updated, `GetMinimumDistance` from that point to the target,
and a table plus the maximum. Against the body by default, or against a face when
you name one (a curve 2 mm inside the body reads 0.0000 against the body and
2.0000 against the face it was meant to lie on).

Four things it says because the number looks more certain than it is:

- **A minimum cannot answer this.** The reply prints the curve's own
  `GetMinimumDistance` beside the profile: `0.0000 mm`, because its first point
  touches. That is the number `catia_measure_distance` gives.
- **The grid is not a proof** — a curve can leave the target and come back between
  two samples.
- **`0.0000 mm` means ON or INSIDE** when the target is a solid body.
- **A tolerance is not assumed**: omit it and the reply explicitly says it is
  reporting, not judging.

### What it cost, measured

One point per sample — a re-used point is impossible (`HybridShapePointOnCurve.Ratio`
exists but answers *"Property … can not be set"*), so N samples are N points. They
are deleted again afterwards, which was measured before shipping: referenced by
nothing, 4/4 removed, `part.Update()` still fine, volume unchanged. The audit ends
with the same 3 elements it started with.

`scripts/b30_v0421_audit.py` 6/6.

### Also

- `catia_gsd_split`'s refusal now points at the new tool instead of denying it.
- Ceilings: new `AVAILABLE` entry for sampling, with the ratio→2-point rule and the
  measured numbers.

## [0.3.118] — 2026-11-14 · a word in one boolean, and the sentence that called a working cut grazing

The last item of the 2026-11-12 report (P1-4): ten strokes of one word cost ten
booleans, ten cutter bodies and ~19 elements each. `catia_surface_engrave` now takes
`curves=[...]`.

### Which route works was measured, not guessed

Three cells on B30 2026-11-13, one fresh document each
(`scripts/b30_v0420_probe_batch_engrave.py`), three 50 mm traces 0.4 mm deep on a
60×40×10 block:

| route | result |
|---|---|
| `catia_gsd_join` on the three tubes | **REFUSED** — `方法 UpdateObject 失败`, feature removed from the tree |
| three CloseSurfaces in **one** tool body | 75.3982 mm³ body → one boolean removed **37.699 mm³** |
| three separate engraves (control) | removed **37.698 mm³** |

Joining disjoint tubes is not a route at all; a shared tool body is. It is the same
cut to a hundredth, from one boolean instead of three — measured 24000.0 → 23962.3
mm³ either way, and `scripts/b30_v0420_audit.py` 5/5.

What it actually saves, stated because the report's own numbers suggest more: a
cutter **body** and a boolean **feature** per curve, plus the update each of those
costs. It does **not** save the helpers — every curve still needs its own
point-on-curve, normal plane, circle and tube, because the sweep needs them.

Two design consequences worth knowing:

- Every name is resolved **before** anything is built, so a typo in the tenth name
  costs nothing instead of nine tubes and a cleanup.
- One boolean can only be judged on its **total**, so the reply says "THE NUMBER
  ABOVE IS A TOTAL" instead of dividing by the count and calling that per-curve.
  `curve=` remains the way to have one curve judged by itself. A side effect of
  measuring the body instead of the length: overlapping strokes count once, so the
  prediction stays exact where ten separate calls would each claim their own half.

### The defect this release caught in its own reply

The first end-to-end run said: *"The body touches the material and still removes
nothing: the curves GRAZE it instead of running through it"* — on a call that had
just removed 37.699 mm³. The gap measures 0.0000 mm **by definition** when a curve
lies on the surface, so the gap alone is not a verdict. The grazing sentence now
belongs to the failure path only, and both branches are pinned by tests and by
check 3 of the audit. This is the same class of error as 0.3.113's two seam
standards: one measurement, two conclusions.

### Also

- `_engrave_common` / `_engrave_cutter` / `_close_tube` now hold the parts both
  engrave paths share, so the POINT_ON_CURVE matrix and the "OPEN guides are
  normally FINE" correction exist once. A second copy of a correction is a second
  chance to keep the wrong one.
- A missing `depth` was escaping as `KeyError` (`float(args["depth"])` on a missing
  key is not caught by `except TypeError, ValueError`); it is now a coded refusal.
- Ceilings: new entry for joining tubes, with the `UpdateObject 失败` and the
  75.3982/37.699/37.698 numbers.

## [0.3.117] — 2026-11-13 · one open curve is enough, and an engrave's helpers are load-bearing

Two more items from the same reports. Both were settled by changing ONE thing per
document, and both overturned the explanation given in the report.

### An open curve anywhere in the sketch kills pad and pocket (P0)

The 2026-11-13 report's Arm7 sketch held one closed region plus the two open B-splines
that divide it into three, and the pocket answered `NO_MATERIAL`. Its explanation was
the region topology — "CATIA cannot find a usable closed contour when there are open
curves dividing the area".

Measured on B30 2026-11-13, four fresh documents, one variable each
(`scripts/b30_v0419_probe_multiregion.py`), a 60×40×10 block cut from a sketch on its
top face:

| sketch | pocket result |
|---|---|
| circle alone | **cut 603.2 mm³** |
| circle + open spline **through** it | 0 mm³, `NO_MATERIAL` |
| circle + open spline entirely **inside** it | 0 mm³, `NO_MATERIAL` |
| circle + open **line** through it | 0 mm³, `NO_MATERIAL` |

So it is neither the division nor the spline: **one free endpoint anywhere makes the
whole profile unusable**. A dividing curve is not a special case, it is just an open
curve that happens to cross something.

`catia_pad` and `catia_pocket` now read the drawing record **before CATIA is asked**
and refuse with `SKETCH_HAS_OPEN_CURVES`, naming the free endpoints and carrying the
four numbers above. The failure therefore costs no rollback and no feature node — which
is the report's second complaint ("试一次 → 改参数 → 再试" could not be done), and the
escape hatch `allow_open_curves=true` exists so a refusal is never final.

There is deliberately **no "cut only this region" argument**: with the open curves
removed the sketch is one closed contour, so a sub-region has to be its own sketch —
which is what the report did by hand (three pockets, 1164.92 mm³ against a 1142.849
source, +1.93 %).

The other half of that report — *"CATIA removed the sketch with the rollback"* — did
**not** reproduce: in both cells here `草图.2` was still in the tree afterwards, and the
reply (since 0.3.114) only claims a removal when it measured one.

### An engrave's helpers can be hidden, never deleted (P1-4)

The 2026-11-12 report counted ~194 intermediate elements after 10 strokes and asked for
`cleanup=true`, on the reasoning that they "are only referenced by that boolean, so
deleting them cannot break anything else".

That reasoning is exactly backwards, and it was measured: four separate documents,
deleting the swept tube, the normal plane, the point-on-curve or the profile circle —
**each one** answered `Feature 'X' deleted, but the part update failed afterwards`, and
the part never updated again. The volume only *looks* right because a failed update
keeps the last good state. They are the boolean's history; being referenced by that one
feature is precisely what makes them load-bearing.

Hiding is a different thing and was measured before it shipped: with all four hidden,
the same part answered `Part updated successfully` and its volume was unchanged to the
last digit (23987.4336290779 mm³ either side), with the solid still in the picture.

So `catia_surface_engrave` gained **`helpers='hide'|'show'|'keep'`** (default `hide`).
The reply names the elements it hid and says why they cannot go, and `catia_diagnose`'s
ceiling now carries the 4/4 measurement instead of a proposal. No purge tool was built:
a prefix purge would delete exactly the elements that cannot be deleted.

## [0.3.116] — 2026-11-13 · a letter is not a broken contour, and a batch close that checks the disk

The three items from the same reports that could be settled without guessing. Each
one is a case where the reply knew less than the record did.

### `catia_close_sketch`: lettering is now reported as lettering (P2-5)

The 2026-11-12 report's 26-line text sketch closed with `closed: false, 16 loose
endpoints, 8 breaks, 1 self_intersection(touch)` and eight gap widths. Every number
was right and every one of them read as a defect, because nothing in the reply knew
the lines were glyphs.

The drawing record now carries `source='text'` on every stroke `catia_text_strokes`
draws, so the close-time check can tell a letter from a broken contour:

- **`purpose='engrave'`** says it explicitly. **With no instruction**, a sketch that
  is *nothing but* text strokes is treated as an engraving on its own, because the
  record says so. A mixed sketch (glyphs plus a closed loop) stays a profile — that
  one really might be a pad profile with something else wrong, and the reply says
  which of its elements came from text.
- The breaks are still reported, in full, as data — they are the evidence. What
  changes is the verdict: `data.purpose = 'engrave'`, `data.expected_open = true`,
  `breaks.expected = 'open'`, and a **NOTE** instead of the warning, naming the free
  ends as the free ends of strokes and the gaps as the space *between* strokes.
- A stroke that crosses itself is a NOTE in engraving mode ("two grooves meet where
  the strokes do") and stays a WARNING for a pad profile ("fix the crossing before
  the feature"). Same arithmetic, different question — an engraved **X** is two
  crossing grooves and is exactly what was asked for.

Measured on B30 2026-11-13 (`scripts/b30_v0418_audit.py`, checks 1–3): "CATIA" at
height 6 → `purpose=engrave, expected_open=true, text_strokes=10, breaks.closed=false,
breaks.expected=open`, no `WARNING: the profile is not closed`; glyphs plus a circle →
`purpose=profile, text_elements=3`.

### `catia_solid_loft`: the reply names the sections CATIA kept (P2-7)

The report put 45 sections in, got "through 45 section(s)" and a volume, and had no
way to tell whether one had been dropped — it compared its own numeric integral
(69976 mm³) against 70047.2 (+0.1 %) and called that agreement.

B30 2026-11-13 measured the readback: `HybridShapeLoft.GetSectionFromLoft(i)` is
**1-based**, returns `(reference, orientation, closing point)`, **raises past the
last section**, and `reference.DisplayName` is the section's own name. A 3-section
loft answered at 1, 2, 3 and raised at 0, 4, 5.

The reply now walks that list after its own update: *"CATIA's own section list holds
3: '草图.1', '草图.2', '草图.3' — read back with GetSectionFromLoft, so none was
silently dropped."* If it ever holds fewer than were sent, that is a **WARNING**
naming the missing sections. If the readback refuses outright, the reply says the
count is the number **sent**, not one measured.

The limit is stated in `catia_diagnose`'s ceilings: this works only while the loft
this call created is in hand. Afterwards it is gone — `Part.FindObject` does not
exist on this build and a shape from `body.Shapes.Item(i)` is a bare base `Item`
with no `HybridShape` (both measured in the same probe).

### `catia_close_document`: `all_unmodified=true` (P2-10)

`catia_diagnose` reported 98 open documents and there was no batch way to clear them.
The parameter exists now, and it needs **three** conditions — each one measured, and
each one there because the obvious single test was wrong:

1. `Document.Saved` is `True`. CATIA's own answer, and honest about edits: `False`
   after a feature, `True` right after a save.
2. The document has an **absolute `FullName` that exists on disk**. `Saved` is not
   honest about existence: a brand-new part *and* a brand-new product both answer
   `Saved=True` while their `FullName` is a bare `'Fresh.CATPart'` with no directory.
   Closing on `Saved` alone would have destroyed work that exists nowhere.
3. It is **not the active document** — every other tool acts on that one.

Measured on a 47-document session: **1 closed, 26 kept as modified, 4 kept with no
file, 1 kept as active, 15 catalogues STILL OPEN after `Close()`**. That last group
is its own finding: CATIA's sample `.CATfct` files accept `Close()`, return without
raising, and stay open — the same deferral an assembly-held part gets, with no holder
to name. The reply lists them instead of claiming they closed. Every refusal is named
with its reason; nothing is skipped silently.

## [0.3.115] — 2026-11-13 · the picture went empty, and the body was never the thing that was hidden

Two more items from the same three reports, both settled by pictures rather than by
prose.

### Hiding construction elements takes the solid with them — reproduced, and now recoverable

The 2026-11-12 report (P0-2) listed four sequences and two of them ended in an empty
viewport. Measured on B30 2026-11-13, one frame at a time, on a 2-section solid loft
whose circles live in `GSD_Set` (`scripts/b30_v0417_visibility_fix.py`):

| frame | call | viewport |
|---|---|---|
| 1 | built | solid on screen, **53 978 B** |
| 2 | `set_visibility(name='GSD_Set', show=false)` | **still on screen**, unchanged |
| 3 | `set_visibility(name='GSD_Set', show=true)` | same picture |
| 4 | `set_visibility(kind='construction', show=false)` | **EMPTY — 61 008 B** |
| 5 | `set_visibility(kind='construction', show=true)` | back, **53 978 B** |

So the report's first suspicion was wrong and its second was right: hiding a
geometrical SET leaves a body solid alone, while `kind='construction'` takes it off
screen — a loft's section curves *are* construction elements, and CATIA stops
displaying a feature whose input is hidden. `clean=true` is innocent: measured on
the same solid, 58 522 B clean against 58 896 B plain, both with the solid.

The reply now says this, with those numbers, when a kind is hidden. And the second
half of the report — *"set_visibility(零件几何体, show=true) 这次没能救回来"* — was
true, for a reason worth fixing: the body node had never been hidden, its FEATURE
had. **Showing a body now shows the features inside it**, so the recovery the report
tried first works: measured on the same document, empty frame → `show=true` on
`零件几何体` → the solid back on screen (`and 1 element(s) inside it`).

### Two mirrored chamfers: six cells, all of them succeeded

The 2026-11-13 report (P0) measured 3 of 3: two symmetric top edges 8 mm apart,
chamfer at 70°, the first builds and the second always answers `UpdateObject failed`
— in either order, and as one call with both anchors. Not reproduced on B30
2026-11-13 (`scripts/b30_v0417_paired_chamfer.py`): a 40×10×30 block, two mirrored
10 mm top edges, chamfer 2 mm, A-then-B and B-then-A, at 45° **and** at the
report's 70°, plus both anchors in one call — six cells, 12 000 → 11 980 → 11 960 mm³
at 45° (each chamfer removing the analytic 20 mm³). So "a pair of chamfers" is not
the trigger; which part of that geometry is remains UNKNOWN and is written that way
in the ceilings, with the numbers a re-run has to hit.

### Also in this release

* `crossings()` and the ceilings now carry the visibility facts above, both with the
  frames they came from, so the next caller who blanks a viewport does not start by
  deleting their model.
* the ceiling for "a trim-by-plane tool" keeps its measurement (20 352.95 mm³
  against a hand calculation of 20 353.0) next to the sentence that says
  `catia_split_solid` was always able to do it.

NOT DONE, unchanged from 0.3.114: control-point B-splines, sheet metal, per-stroke
engrave cleanup, `catia_fillet(edge_chain=[...])`, a `close_sketch` "these are
engraving strokes" downgrade, `solid_loft` section counts, and a bulk close for
unmodified documents.

1800 tests, 143 tools.

## [0.3.114] — 2026-11-13 · a wrong warning is a defect, and "no tool" was a tool

Three reports arrived together (2026-11-12 and 2026-11-13). Two of their P0s were
not defects in the sense the reporter meant, and one of ours was worse than the
report said.

### The seam check no longer depends on the order the segments were passed in

`catia_sketch_profile` compared segment *i*'s end with segment *i+1*'s start. The
2026-11-13 reporter passed the 8 elements of `Arm1-S3` in the order his source data
listed them — the normal case for a spec table, a STEP dump or a SolidWorks feature
row — and got *"NOT CLOSED — 8 of 8 junction(s) are wider than 0.05 mm, widest
33.4548 mm"* for a profile that was never broken: `catia_close_sketch` answered
`closed`, and the pad came out at 284.8 mm³, the number he had computed by hand.

Every end is now matched against every **other** end. Measured on B30 2026-11-13,
a 40×20 rectangle given as four segments in the order `right, left, bottom, top`:
no warning, `close_sketch` closes, pad 8000.0 mm³ — identical to the same four
segments in order. When a connected loop is passed out of order the reply says so
(`"they do not follow each other in the order given … CATIA builds the loop from
the elements, not from the order they were drawn in"`), because the old sentence
would otherwise still be believed. A real gap is still reported, now as *"segment
2 ends at (60.0000, -20.0000) has nothing within 0.05 mm — its nearest end is
segment 3's starts at (60.0600, -20.0000), 0.0600 mm away"*.

### `ok: true` with "UpdateObject failed" in the same reply is gone

The report's problem 4: a pad whose profile crossed itself answered `ok: true`,
*"UNVERIFIED: … CATIA also raised during the update: (…, '方法 UpdateObject 失败',
…)"*, 3 such steps went into `run_plan`'s warnings, and the root cause surfaced ten
steps later as `catia_fillet` — *"the active body has no edges to fillet yet"* —
a sentence about the wrong feature. Pad, pocket and hole now refuse with
`UPDATE_FAILED` when CATIA raised **and** the volume could not be read; the node
stays in the tree (it is the only record of what was asked for), the part is marked
in error for `catia_list_bodies`, and the next action is `catia_update_part`, which
names the element that fails. When CATIA did not raise and only the volume is
unreadable, the reply stays `UNVERIFIED` — "no measurement" is not "failed".

### On an assembly, `method='auto'` is now the mesh route

`auto` meant "vertices first", and a vertex sweep cannot see an extremum that sits
on a curved face — so the **default** answer was a systematically small box on any
assembly holding a turned or lofted part. The 2026-11-13 report put numbers on it
(same assembly, same moment: X max 62.0003 by vertices, 67.954 by mesh) and asked
for the default to change. It did. Every component entry now also carries
`lower_bound: true` when its box came from a vertex sweep, so a box that is not an
envelope says so where the numbers are.

**The report's diagnosis of the 7–11 mm shortfall is not reproduced, and it was
specific enough to test.** It said a rotated instance's local axis is paired with
the wrong row/column of the rotation matrix. Measured on B30 2026-11-13 with a box
whose world box is known by hand (100×20×10, second instance 90° about Z at
x = 180…200): all nine boxes — unrotated, rotated and whole product × `mesh`,
`vertices` and `auto` — matched to **0.0000 mm**. Chording, the route's other
limit, costs 0.19 mm on an R35 disc (0.54 %), not 7 mm. So the mechanism is
neither, and the report's expected numbers are probably the source's conservative
`GetBox(0)` rather than a bug in the aggregation; what shipped is the diagnosis
that would have made a real shortfall visible.

### `catia_split_solid` does cut a tip off along an inclined plane

The other P1 asked for a new "trim by plane" tool because "split is NOT a local
cut". For cutting a bottle's mouth off, the plane **does** divide the body
completely and keeping one side **is** the operation. Measured on B30 2026-11-13:
a 40×40×40 pad, cut by a plane through three points tilted 20° (`z = 20 + x·tan20`),
`keep='front'` → **20 352.95 mm³** against a hand calculation of 20 353.0. The
datum plane needed no extension, because it is already infinite. The capability
was never missing — it was one tool away, and the tool's own warning about
"NOT a local cut" is about a patch that covers only part of the cross-section.

### `curve_on_surface`: the support is still not what picks the wall — and the reply now says when the landing is suspect

The 2026-11-12 report watched 36 points move 0.6000 mm (exactly its recess depth)
with `Face.1`, and 0.0000 mm with `support="Face.24"`, and concluded that the
support decides the landing face — which our docstring denied. Re-measured on B30
2026-11-13, in the two configurations where it would matter: an outline 0.6 mm in
front of one wall of a 40×20×10 block moved **0.6000 mm with no support and
0.6000 mm with an end face named**; on a block with a 0.6 mm recess, an outline
drawn **on** the recess floor moved **0.0000 mm** with no support, with the floor
named and with a side wall named. The support still selects the body, so the
report's effect is *not reproduced* — and the ceilings now say both facts, with
which cells they came from.

What the reply gained is the observable that was already in hand: when every point
moved the same non-zero distance (the signature of an outline that landed on a wall
offset from the drawing plane), it says so and points at `catia_list_faces` /
`catia_measure_distance` instead of letting the following `surface_engrave` report
`NO_MATERIAL` with the 10 strokes lost.

### Smaller, and the ones deliberately not done

* `catia_text_strokes(structured=true)` returns `strokes`, `bbox` (`h_min`,
  `h_max`, `v_min`, `v_max`, `width`, `height`), `center`, `baseline` and the
  glyph counts as JSON — the reporter had to parse `bbox 20.100 x 4.500` out of
  prose to place his text.
* `catia_new_product` now says which name later calls take: `document=` wants the
  **document** name, and the root product's PartNumber is not one.
* The 80 probe scripts that hard-coded `F:\WorkBuddy Space\MCP catia-v5-lite` now
  derive the repo root from their own location, and the 14 `b30_v04NN_audit.py`
  scratch directories go to `%TEMP%` (`CATIA_PROBE_ROOT` overrides). "12/12" is
  now reproducible by anyone (2026-11-12 acceptance, P3-A).
* `crossings()`'s docstring states the price of `tol = 1e-3`: a real crossing
  within that distance of a segment end is reported as `touch`, or dropped when it
  is that close to an end of both (P3-B).
* **NOT DONE**: the control-point + knot B-spline entry, sheet metal, per-stroke
  engrave cleanup, `catia_fillet(edge_chain=[...])`, and a centroid/normal column
  on `catia_list_faces`. The last one is not skipped for lack of interest: the
  obvious call, `GetMeasurable(face).GetCOG`, is measured to answer for the body
  that encloses the surface rather than the surface itself, so a `centroid` column
  built on it would be a wrong number in a new place. The B-spline and sheet-metal
  gaps are now ceilings with the measured cost of not having them (+29.3 % volume
  for interpolation against control points; +3.76 % and 15 faces instead of 21 for
  an extrude+cut standing in for a bend).

## [0.3.113] — 2026-11-12 · the seam had two standards, and a T junction is not a crossing

The 2026-11-12 report drew a 73-segment profile (55 lines + 18 arcs, built from a
least-squares fit) and got two answers three seconds apart: `catia_sketch_profile`
said *"every one of the 73 junction(s) meets within 0.0000 mm, so it should
close"*, and `catia_close_sketch` said *"not closed — 60 loose endpoint(s) in 30
break(s), smallest gap 0.0043, widest 0.0960"*.

### The junction check now measures the endpoints that get drawn

CATIA creates an arc from **centre + radius + angles**, so the point it draws is
the *radial projection* of your `p1` onto that circle. `catia_sketch_profile`
compared the `p1` it was given; `close_sketch` compared what was drawn. A fitted
arc whose ends sit a few hundredths off its circle therefore read as closed in one
tool and as 30 seams in the other — in exactly the case the check exists for.

`_plan_segment` now rebuilds each arc's circle through its two endpoints and its
own midpoint, so the drawn end **is** the given end. Measured on B30 2026-11-12,
a 4-element stadium with ends 0.05 mm off the circle:

| | before | after |
|---|---|---|
| profile junction | "within 0.0000 mm" | "within 0.0000 mm" (now true) |
| close_sketch | 8 loose endpoints / 4 breaks / 0.0500 mm | `closed: true`, no breaks |
| pad | — | 5736.1 mm³ vs nominal 5716.8 (+0.34 %) |

The radius grew R20.0000 → R20.1720 to take up the 0.05 mm — 3.4× amplification,
stated in the reply along with the centre shift. A rebuild that would move the
radius more than 5 % is **not** made (that is bad data, not rounding) and the
reply says where the ends will land instead. Ends already on the circle are left
alone and nothing is said.

### A T junction is a `touch`, not a `crossing`

All four "crossings" in the report sat on one legal shoulder corner, and the `I`
in `CATIA` reported `line #21 crosses line #22` where its serif bar *ends on* the
stem. `crossings()` now classifies: interior of both → `crossing` (the hard
warning, unchanged); endpoint of one → `touch` (nothing is crossed, but the
outline is branched, so it is not one closed region for a pad); endpoint of both →
a corner, not reported. Tried on B30: `CATIA` now reports one touch at
(52.7619, 20.0000) and no self-crossing; a figure-eight still reports one
`crossing`.

### The rest of that report

- **A sketch still in edit mode cannot be deleted** — and the reply said "this is
  what a feature that failed its update leaves behind", i.e. it guessed a dead
  reference. Measured: `DELETE_FAILED` while editing `草图.1`, and *"Deleted sketch
  '草图.1'"* the moment it was closed. The sketcher now records the open sketch on
  the connection (`Part.InWorkObject` stays on the body, so COM does not answer
  it) and the delete answers `SKETCH_IS_OPEN` with the one thing that works —
  and with "do NOT close or re-open the document", because the old advice cost a
  caller their work.
- **`catia_text_strokes` reports the box it occupies on every call**, not only
  with `include_points`, and takes `center_at: [h, v]` to place it in one pass.
  The report measured 32.6 mm of text against a 32 mm pocket, found it out by
  printing 36 points, and re-drew a whole sketch at a smaller height.
- **`catia_text_strokes` documents the baseline rule**: it runs along the
  sketch's own **+H**, so on `zx` (H = +Z) text climbs the vertical and comes out
  standing up — 12.5…43.8 mm of Z for a label area of 5…25. A `frame` plane with
  `u` horizontal is the fix; a `rotate` would tip the glyphs too, which is why
  there is none.
- **`catia_surface_engrave` stops asserting one cause for a shortfall.** On a
  *plane* the curve cannot leave the surface at all, so the report's 0.81 was its
  own letter `A` crossbar cutting into the slot its two diagonals had already
  made. The note now names both causes and says the call cannot separate them.
- **A message box now marks the result** `DEGRADED(result unverified)` and says
  what to re-check (`catia_gsd_list_elements` for count and names). The marker is
  also attached when the call FAILS after answering a box — it used to be
  appended only on the success path, which is the case where a caller most needs
  to know the operation was interfered with. What the box said genuinely cannot
  be read — it is another process's Win32 dialog — and that is now a ceiling
  entry rather than a missing feature.
- **`catia_pocket` warns that `direction: "both"` makes TWO features**, which
  shifts any bookkeeping done by feature count.
- A `frame` sketch's reply now says the datum plane and its three points **outlive
  the sketch**; deleting the sketch does not take them.

### Not done, by name

`cleanup`/purge for the ~7 elements one engrave stroke leaves, a batch engrave
entry, and `catia_fillet(edge_chain=[...])` — the last is now a ceiling entry
with its measurements (the whole-feature call never builds; one edge at a time
leaves vertex gaps; whether CATIA has a G0 chain selection is **unknown**, and the
entry says so instead of claiming an API is absent).

Two entries were removed rather than kept: a duplicated `_stroke_data` that had
been shadowing itself (dead code since 0.3.106), and the stranded imports below
it.

Also fixed: `_mm` writes `-0.000` as `0.000`, because the first run of this
release's own audit compared `centred on (0.000, 0.000)` against
`centred on (-0.000, 0.000)` and disagreed over a minus sign on zero.

1784 tests, 143 tools, `scripts/b30_v0413_audit.py` 12/12.

## [0.3.112] — 2026-11-12 · the profile's endpoint form never reached the arc tool

The 2026-11-12 ninth report rebuilt the siphon bottle with 21 elements (3 lines,
18 arcs): 381 edges became **147**, the shortest went 0.5770 → 2.2048 mm, and
R1.0 that had rounded 0 of 381 rounded **46 of 147**. The rebuild worked. Four
things around it did not, and one of them was found while checking the report's
own suggestion.

**The endpoint form of an arc in `catia_sketch_profile` was documented and
refused.** The schema said "an arc may give p1/p2 instead of the two angles";
`_plan_segment` converts p1/p2 into angles and then sets them to `None`, and its
result carries no `p1` key — so `_draw_profile` handed `_draw_arc` three `None`s
and it answered "needs either start_angle and end_angle, or p1 and p2". Measured
on B30 2026-11-12 on a 4-element stadium: the documented form threw before
drawing anything. The plan's own `start`/`end` are those endpoints, and the angle
form still goes the angle way. The reporter never hit it because it used angles —
which is exactly the form §2.1 asks to replace.

**The self-intersection check called a legal seam a crossing** (§2.2). Its
tolerance was `1e-6`; the report's largest junction gap is `0.0004 mm` and a
computed arc/arc intersection lands ~`1e-4` from the endpoint the record holds.
So four "crossings" were reported, all on ONE legal shoulder-to-hook corner at
`(84.0001, 25.9999)`, while shapely found none. `crossings()` now defaults to
`1e-3`: two and a half times the widest seam measured, and far below any real T
junction. Reproduced and fixed in three cells — a 0.0004 mm corner reports 0
crossings where the old tolerance reported 1, an arc running into a line the
same, and a real figure-eight still reports 1.

**The angle convention is now stated where it is read** (§2.1). The report opened
15 of 21 junctions by swapping start/end on its clockwise arcs. `catia_sketch_arc`
always said the rule; `catia_sketch_profile`'s `segments` entry did not, and that
is the tool the caller reads. It now says: the arc STARTS at start_angle and
SWEEPS toward end_angle along `direction`, takes the SHORT way round (≤ 180°)
unless `major=true`, accepts negative angles, and — the reporter's own
suggestion — PREFER `p1/p2`, because the endpoints are what you know and the
angles are derived from them.

**A dead handle answered a bare COM error** (§2.3). After a pad reported
UNVERIFIED, `catia_delete_feature('草图.11')` found the sketch in the tree and
then threw `方法 Add 失败` with no code and no next step. The selection calls are
now wrapped: `DELETE_FAILED`, the element named, whether it is still listed
afterwards, and the two things that answer it (`catia_update_part` names the
element that fails on its own; `catia_list_features` shows what is left).

**The all-edges fillet now says how long it took** (§3). 147 edges came back from
a long call with 46 built and 101 refused, and not one clock reading.

NOT DONE, AND WHY: §3 also asks for the refusal REASON per edge ("was it a shared
vertex, or a neighbour that already has a fillet"). `_edge_table` holds an edge's
length and its two bounding faces — not its endpoints — so "shares a vertex with
an edge that took" cannot be decided from what the tool can read. Guessing it
would be the same class of claim these reports keep catching.

§0 needed nothing: the sketch-coordinate ceiling is already recorded as
`NOT_IN_TYPELIB` and the report's advice is to leave it.

New acceptance script `scripts/b30_v0412_audit.py`, 6/6 — the 0.0004 mm seam
(0 crossings, then pads to 28566.4 mm³ against 28566.37 analytic), the
figure-eight (1), the short/major arc pair measured by arc length (15.7080 /
47.1239 mm for r=10), and the clock.

1762 tests, 143 tools.

## [0.3.111] — 2026-11-12 · the real part: 381 edges, and the count arrived after the cost

The 2026-11-11 eighth report's own model, `SiphonBottle.CATPart`, was run end to
end on B30 — as a COPY (CATIA refuses a second document with the same identifier,
so the copy is renamed), with the original's sha256 checked before and after.

**What the model actually is.** The report says "129 faces"; it has **381 edges**,
three times as many. 2 features, 129 faces, 67 278.8 mm³ all reproduce exactly.

| request | result | time | left behind |
|---|---|---|---|
| R1.5, default `max_edges=200` | **0 / 381** | 186 s (batch attempt only) | 2 shapes, volume unchanged |
| R0.25, `max_edges=400` | **101 / 381** | 458 s | 103 shapes, −3.73 mm³ |

Shortest edge 0.5770 mm, longest 22.0000 mm, and 166 of the 381 are shorter than
`2·R` at R1.5. At R0.25 every edge is longer than `2·R` and it still only rounded
101 of 381 — so on a real outline the short edges and the shared corners both
bite, and **a 381-edge part cannot be rounded by choosing a radius**. The outline
has to lose corners first, which 0.3.108's `catia_sketch_profile` now allows.

**Two things were wrong with the reply, not with the geometry:**

- `"166 of 381 are shorter than 2·R"` sat AFTER the attempt. It is pure
  arithmetic over lengths the call already holds, so callers paid 186 s before
  reading a sentence that could have told them not to start. It now comes first,
  and it is emitted whether or not the edges get retried one at a time (below
  `max_edges` the old reply never mentioned short edges at all).
- the cost estimate said "about 0.59 s per edge", which is the cost of an edge
  that TAKES. On a part where most refuse, 381 edges came to 458 s — 1.2 s each.
  The three places that quoted 0.59 s now say 0.6 s for an edge that takes and
  more for one that refuses, with the 458 s measurement attached. The same for
  `_chamfer_all_edges`, which now warns about `2·L` corners while saying
  "expect those to be refused" rather than claiming a bevel cannot fit — a
  bevel of length `L` does fit on an edge of length `L`; it is the neighbour that
  needs `2·L`.

**New acceptance script** `scripts/b30_v0411_audit.py`, 9/9: the copy is
byte-identical, the model numbers reproduce, the short-edge count precedes the
`max_edges` paragraph (character offsets 297 vs 689), the batch cost is stated,
the refused batch leaves the body untouched and updatable, the ceilings carry
R0.25's numbers, and the ORIGINAL file's hash is unchanged at the end.

1751 tests, 143 tools.

## [0.3.110] — 2026-11-12 · what refuses a projection is the support's KIND

The 2026-11-11 seventh report (§3) recorded a disagreement and asked for the case
that would settle it: it had hit `PROJECT_FAILED` three times, concluded the tool
refuses a planar element on a solid or surface support, and suspected its own
configuration — "reopened from disk, with `InWorkObject` pointing at a
`GSD_Set`". The acceptance case existed since 0.3.101, but it covered one
configuration, so it could not separate the variables.

**Four cells, one document each, all on B30.** Same 40×40 sketch, saved, closed
and reopened, `InWorkObject` on the geometrical set:

| source → support | landed |
|---|---|
| sketch → lofted `Wall` (fresh document) | 84.0 % |
| the same, after the reopen, `InWorkObject` = body | **84.0 %** |
| the same, after the reopen, `InWorkObject` = the GSD set | **84.0 %** |
| sketch → the face it LIES ON (0.0000 mm away) | **100 %** |
| sketch → that face EXTRACTED as a **surface** | **100 %** |
| sketch → a plane **PARALLEL** to the sketch | **100 %** |
| sketch → one of that face's edges EXTRACTED as a **curve** | **refused**, `PROJECT_FAILED` |

So reopening is not a variable and neither is `InWorkObject`. What refuses is the
support's KIND: a curve has no single normal to project along. Why a curve was
refused is a likely reason, not a measurement, and the reply says so.

**Two sentences this project had been shipping were wrong, and are now gone.**
Both came from a single 2026-11-10 run that none of these cells reproduced:

- the `PROJECT_FAILED` text said "parallel makes every point land on the same
  spot, perpendicular flattens the curve onto a line … both are degenerate", and
  its first `next_action` said **"PARALLEL is what fails"**. A parallel plane is a
  plain translation of the element: measured 100 %, twice.
- it also told callers that reaching a parallel plane needs `catia_gsd_extrude`.
  It does not.
- the README's projection matrix had a row "planar sketch → `xy`/`yz`/`zx` or a
  solid's flat face: refused — parallel or perpendicular is degenerate", and a row
  saying a curve extracted from a face lands. The first is false, the second
  depends on the curve: an extracted EDGE was refused. Both rows now carry the
  measurement and, where two runs disagree, say so instead of picking one.

What survives unchanged, because it was measured over eight repeats: the first
projection in a document is a fragment and the second is the real curve; a
translated copy stays a fragment; a curved support accepts but keeps 13–48 %.

**New acceptance script** `scripts/b30_v0410_audit.py`, 8/8, each cell in its own
document: the fresh control, the reopen with body IO, the reopen with set IO, the
co-planar face, the extracted curve (refused, but with a measured distance and a
structured code — never a bare COM error), and the cross-session source
measurement (100.0000 mm from the sketch's own four curves).

1745 tests, 143 tools.

## [0.3.109] — 2026-11-12 · the outline says where it crosses itself

The 2026-11-11 eighth report (§3) wrote its own O(n²) segment-intersection test in
Python before daring to feed a 100-point outline to `catia_pad`, because a hook
that curled into a loop showed up as "the shape looks wrong" and then as a
feature that would not build - never as a warning. `_loop_warning` caught several
OVERLAPPING CLOSED LOOPS by bounding box; nothing caught a chain crossing itself.

**`catia_close_sketch` now reports it**, from the same drawing record it already
uses for the outline echo and the break list. Measured on B30, one document per
cell:

| drawn | close_sketch answered |
|---|---|
| four-segment figure-eight | `WARNING: THE OUTLINE CROSSES ITSELF in 1 place(s): 'line #1' crosses 'line #3' at (5.0000, 5.0000)` |
| the 0.3.108 stadium | `does not cross itself (4 segment(s) checked, from the elements this session drew)` |

The pad that followed the figure-eight reported **UNVERIFIED** rather than a
volume, which is the honest answer: CATIA either refuses a self-crossing profile
or builds one lobe of it.

The check is a pure function in `catia_mcp/geometry2d.py` - a line and a circular
arc are the only primitives, everything else is decomposed into them (a rectangle
into four lines, a spline into its point chain, an ellipse into a 48-gon). Two
segments that SHARE AN ENDPOINT are not a crossing, that is what a closed outline
is; a T junction - one segment ending on another's middle - is kept, because that
is a real defect. Concentric and collinear overlaps are NOT reported: telling them
apart needs interval arithmetic on both curves, and a wrong line is worse than a
missing one.

**What it cannot see, said in the reply itself:** a sketch not drawn in this
session has no record, and the coordinates CATIA holds cannot be read back. So the
structured reply carries `self_intersection_checked`, and the sentence says
"from the elements this session drew" - an empty crossing list never means "clean"
unless that flag is true.

### The two remaining items from that report are not done, and why

- **Polyline-to-spline fitting (§3, P2).** 0.3.108's `catia_sketch_profile` draws
  the curved stretches as arcs already, which preserves the straight ones by
  construction. A spline fitted through the same points interpolates everywhere -
  measured 2026-10-25: a six-point outline padded **+29.3 % in volume** against
  +0.48 % for the same points joined with lines. Trading a heavy tree for a wrong
  shape is not a fix.
- **Selecting edges by geometry (§3, P3).** `catia_list_edges` has had
  `min_length`, `max_length` and `faces` plus paging since before that report -
  `min_length` is one of the three the report asked for. And since 0.3.107 the
  all-edges path names every edge it took, so picking 129 edges one at a time is
  no longer the only route. What is genuinely missing is `convex_only`, which
  needs a dihedral angle per edge: 129 edges x 2 face measurements, for a filter
  the all-edges path has made unnecessary.

143 tools, 1738 tests, `scripts/b30_v0409_audit.py` 7/7.

## [0.3.108] — 2026-11-12 · the mixed profile was never missing, it was unwrapped

The 2026-11-11 eighth report put this first (§2.1): "a profile that is straight
on one side and curved on the other has no workable combination". Both halves of
its evidence are right — `catia_sketch_spline` interpolates everywhere, so a
straight run through intermediate points comes out bowed, and
`catia_sketch_strokes` draws every segment as a chord, so a curve comes out
faceted. The conclusion is not: drawing each element with the primitive for its
own kind was never tried, and it is the oldest route there is.

**Measured before any code was written.** A 60×40 stadium as four elements —
two 60 mm lines and two r=20 half circles, endpoints typed to the same numbers:

| what | answer |
|---|---|
| `catia_close_sketch` | "2 arc(s), 2 line(s); bbox (-20, -20)..(80, 20); outline 245.664 mm" |
| `catia_pad(height=10)` | **36566.37 mm³ = 60·40·10 + π·20²·10**, which is the analytic area exactly |
| same profile, 0.05 mm gap at one corner | reported not closed, with both coordinates |

**`catia_sketch_profile` does it in one call.** `segments` is a list of `line`
(`p1`/`p2`) and `arc` (`center`, `radius`, angles or `p1`/`p2`, `direction`
cw|ccw, `major`), each drawn with the primitive for its kind, then every
junction measured and reported:

| part | drawn | what follows |
|---|---|---|
| stadium, 4 elements | 2 lines, 2 arcs, all 4 junctions within 0.0000 mm | close → pad → 36566.37 mm³ |
| stadium, 0.06 mm gap | 1 of 4 junctions, both coordinates named | pad reports UNVERIFIED rather than a volume |
| bad third segment | refused before the first primitive | nothing added: the sketch still held only its absolute axis, and stayed usable |

The last row is the point of planning first: every segment's endpoints are
arithmetic, so a zero-length line, a radius ≤ 0, equal start and end angles (a
full circle, not an arc), an unknown type or a direction that is not `cw`/`ccw`
is refused before COM is touched — a bad third segment cannot leave the first
two behind.

Both tools the report tried now point at the third route in their own
descriptions, and a ceiling records the measurement.

Still open by name: the self-intersection pre-check, CJK glyphs, and the
polyline-to-spline fitting from the same report.

143 tools, 1725 tests, `scripts/b30_v0408_audit.py` 8/8.

## [0.3.107] — 2026-11-12 · the all-edges fillet says which edges, because none of them worked

The 2026-11-11 eighth report (§2.2) sent `catia_fillet(radius=1.5)` and `(0.5)`
to a 129-face polyline part and got the same bare `COM_ERROR` twice - no edge, no
length, no next step - while the one-at-a-time machinery that would have named
them sat unused on the other branch.

**The entry never worked, and it is gone.** Leaving `edge_name` out passed a
Reference to the last feature into
`AddNewSolidEdgeFilletWithConstantRadius` and called that "all edges of the last
feature". Measured on B30 2026-11-12, that call fails AT CONSTRUCTION on every
shape tried:

| part | edges | whole-feature call |
|---|---|---|
| 20 mm cylinder | 2 | 方法 AddNewSolidEdgeFilletWithConstantRadius 失败 |
| 80×40×20 rectangle | 12 | same |
| polyline pad | 54 | same |
| polyline pad | 246 | same |

Four controlled cells rule out the arguments: feature reference versus whole
body, propagation 0 versus 1 - four failures, so neither the reference kind nor
the propagation was ever the reason. `catia_chamfer` has the same dead end,
measured separately because `AddNewChamfer` is a different method (six
arguments, mode 1 = length+angle): feature ref and body ref both fail on the
cylinder and on the rectangle, and the volume does not move at all.

**Both tools now enumerate the body's edges** and hand them to the batch path,
which already rebuilds once, falls back to one at a time, and names every edge
that took and every edge that did not. Measured end to end, one document per
cell:

| part | result | volume |
|---|---|---|
| cylinder, 2 edges | 2/2 | removed 210.9223 mm³ against 215.77 predicted |
| rectangle, 12 edges | **4/12** | removed 77.2567 mm³ = exactly four 40 mm edges |
| chamfer, 2 edges | 2/2 | removed 485.8997 mm³ against 502.65 predicted |
| polyline, 54 edges | 12/54 in 15 s | 42 refusals named with length and faces |
| polyline, 246 edges | over budget: one batch, then an honest stop | — |

**4/12 is not a radius problem, which is worth knowing before trying smaller
radii.** Five documents, same box, all 12 edges: R0.25 / 0.5 / 1.0 / 1.5 / 3.0
each took the same four 40 mm edges and removed 2.1460 / 8.5841 / 34.3363 /
77.2567 / 309.0266 mm³ - every one exactly `4*40*(R² - πR²/4)`. The eight that
refused are not short: the shortest edge on the box is 20 mm and `2*R` is 3 mm.
Edges that share a vertex fight over the same material, so a box cannot be
rounded all round in one pass at any radius.

**Reply size and time are bounded.** The retry costs about 0.59 s per edge -
measured 54 edges in 15 s and 246 edges in 145 s, leaving 44 features - so
`max_edges` (default 200, and on `catia_chamfer` too) decides whether that is
paid; above it the batch runs once and the reply says which number it stopped
at. Long lists are truncated: the first twelve edges that took and the first
eight that refused are named, the rest counted. A 246-edge part used to produce
twenty thousand characters of near-identical lines. (An earlier draft of the
limit was 40, set from 6.4 s per edge - that figure came from re-running
`catia_list_edges` before every edge, which is not what this path does.)

Also from this round: the all-edges reply prints the shortest edge and how many
are shorter than `2*R`, and two ceilings record the measurements - the
whole-feature call as `UNSUPPORTED_ON_B30`, and "rounding every edge at one
radius" as `AVAILABLE_WITH_LIMIT` with the five radii and their volumes.

Not done, still open by name: the mixed straight/curved profile from §2.1 of the
same report, the self-intersection pre-check, CJK glyphs, and the polyline
improvement tools. The envelope test that pinned every `UNSUPPORTED_ON_B30`
ceiling to one date (2026-11-10) now checks that a date is present, because
pinning one date made the next measured entry fail for having a later one.

## [0.3.106] — 2026-11-12 · the outline goes on the face, because the primitive was there

The 2026-11-11 report (seventh in the series) put it exactly: "0.3.105's README
wrote the conclusion correctly - text that has to be legible on a curved face is
COMPUTED on the surface - but the COMPUTED step has no tool". It quantified the
cost: six strokes of one word at one fixed offset came back 0.93 / 1.45 / 1.40 /
1.20 / 1.42 / 1.24, moving another 0.5 mm took the whole thing from buried to
floating, and the fix was three deletions, three rebuilt splines and four re-cuts.

**`catia_curve_on_surface` closes it.** Each point is snapped with
`AddNewPointOnSurfaceWithReference`, the stroke is threaded into one open spline,
and the reply says how far every point travelled. Measured end to end on B30: an
18-point `C` placed on a plane 60 mm in front of a closed lofted bottle moved
**26.053-26.137 mm** and `catia_surface_engrave` at 0.4 mm then removed **3.026 mm³
against a 3.042 mm³ prediction - ratio 0.995, with no tuning at all**. What the
report spent four calls calibrating is now one call per stroke.

Three things about the primitive had to be measured before the tool could be
described honestly, and all three contradict what the signature suggests:

| what the signature suggests | what was measured |
|---|---|
| `direction` aims the ray | ignored: +Y, -Y, +Z, +X all moved the same point **26.0052 mm** |
| naming a face picks the wall | ignored: Face.1, Face.2, Face.3 gave the same **26.0052 mm** |
| a body reference is a support | refused: every point failed `UpdateObject 失败` |

So a point lands on the NEAREST point of the body's surface (one already on it
moved 0.0022 mm), the support only selects the body, and a point inside a thin
body can come back on the far wall. The reply says all of that. Coordinates cannot
be read back either - `GetCoordinates` fails on a plain point and returns zeros on
a point-on-surface - so the tool reports measured displacement rather than a
position it would have to invent.

**Two claims in the report were wrong, both in the tool's favour.**
`catia_sketch_ellipse` did not exist because nobody had wrapped it, not because
Factory2D lacks it: `CreateClosedEllipse(cx, cy, majorX, majorY, majorR, minorR)`
is right there among its 37 members. A 30×10 ellipse at 30° pads to
**4712.3890 mm³ = π·30·10·5** with a 52.82 × 34.64 bounding box, i.e. one smooth
wall instead of the report's 28 flats. And `catia_text_strokes` now hands its
points back (`include_points`), so a caller no longer has to import
`catia_mcp.fonts` to get the numbers over MCP.

**One real defect found while writing the probes.** `catia_new_part`'s refusal
said "Pass overwrite=true if you mean to replace it" and the tool had no such
parameter - the flag never reached `_save_document`, and my own probe stopped on
its own leftovers exactly as the 0.3.104 audit had to work around. It does now,
and 0.3.104's audit can drop its workaround.

**Also from the report:** `catia_surface_engrave` prints `dialogs answered: 0`
instead of staying silent when nothing was raised - "the watcher ran and found
nothing" and "the watcher was never armed" used to look identical, and that task
lost two runs to modal boxes.

Not done, and still open by name: the fillet all-edges fallback and the
self-intersection pre-check from the eighth report, CJK glyphs, and the fact that
`catia_sketch_spline` cannot mix straight and curved stretches in one profile.
The eighth report's account of the drawing being misunderstood for seven rounds is
noted; none of its tool-level measurements are affected.

142 tools, 1700 tests, `scripts/b30_v0406_audit.py` 7/7 (twice).

## [0.3.105] — 2026-11-11 · answer the box, and withdraw what five cells deny

Two of the three open items from the 2026-11-11 report, and the third one turned
out to be the opposite of what it looked like.

**The modal dialog is answered, not chased.** `Application` has 82 members and not
one of them suppresses an operation warning - only `DisplayFileAlerts`, which
covers load/save prompts. So "watch it happen on the reporter's file" was never a
fix: an unanswered box blocks the STA worker that runs every tool call, which is
why 2026-10-24 lost 2 h 14 min to one. `dialogs.watch()` already exists and can
answer `#32770` boxes from a side thread; it was used for assembly insertion only.
`catia_surface_engrave` now runs inside it - the call that creates a body, sweeps,
closes a surface, runs a boolean that CONSUMES the tool body and then deletes four
elements by name - and the reply reports how many boxes were answered.

Verified against a real box, not by reading the code: a `SaveAs` onto an existing
path raises `#32770` titled 另存为, the blocked call stays blocked, `watch()`
answers it, `clicks` is 1 and the call returns. The note prints only the COUNT and
says so: this side sends the button message and never reads the dialog's text, so
it cannot claim which warning appeared, and it tells the caller to check the tree
with `catia_list_features` before trusting the result.

**"Keep the projection and the engrave in one session" is WITHDRAWN.** 0.3.101
published that from a single observation and promoted it to a ceiling. Re-measured
in five controlled cells, two geometries, a fresh document each time:

| geometry | before the reopen | after save/close/reopen |
|---|---|---|
| 100x100x20 pad, line on its top face, depth 2 | 376.9911 mm3 | **376.9911 mm3** |
| lofted bottle, projected 32.111 mm glyph, depth 0.4 | 7.9958 mm3 | **7.9958 mm3** |

`part.Update()` before the engrave changed nothing either, so "the reopened tree
has not been recomputed" is not the explanation. Reopening is not the variable. The
row is downgraded from `MEASURED_UNEXPLAINED` to `SEEN_ONCE_NOT_REPRODUCED`, the
advice is gone, and `NO_MATERIAL` on a reopened file now means what it says. This
is the same error as 0.3.100's `catia_gsd_translate` suggestion: an instruction
that survived because nobody had measured it.

**The projection grid, in one place, because advice written from memory has now
been wrong twice.** README carries every element/support pair that has actually
been tried, with the number: 80 mm rectangle onto a 45-degree plane 20.000 ->
68.284 mm; 63.947 mm glyph onto a lofted bottle 4.000 mm (6.3 %) before 0.3.102 and
32.111 mm (48.2 %) after; 26.164 mm glyph onto a padded cylinder's solid face
13.6 %, onto a curve extracted from that same face 13.6 % (extracting changes
nothing), onto a `zx` offset sketch 16.0 % and a `frame` sketch 15.1 %. The reading
is stated plainly: a curved support always accepts the projection and always keeps
little of it, so text that has to be legible on a curved face is COMPUTED on the
surface and swept as an open spline, not projected onto it.

140 tools, 1682 tests, `scripts/b30_v0405_audit.py` 7/7.

## [0.3.104] — 2026-11-11 · a cut that went somewhere else is not a groove

The 2026-11-11 report engraved three strokes into a bottle and read, three
times, "Engraved ... a 0.4 mm deep groove over 11.203 mm of it. Removed 5.624 mm3
(a 0.4 mm tube ... holds half of itself in the material: 2.816 mm3). The tube is
centred on the curve, which lies on the surface, so HALF of it is inside". The
measurement was right; the sentence about what it meant was wrong. 5.624 against
2.816 is a ratio of 2.00, which means the WHOLE tube was inside the material:
what was cut is a cavity under the surface, and the surface looks untouched.

**The judgement now exists.** `_engrave_outcome` reads removed against
predicted and returns one of three bands, and the half-inside sentence is
printed only in the middle one:

| ratio | verdict |
|---|---|
| under 0.5 | **FLOATING** - above the material or grazing it, so the groove is shallow or short |
| 0.5 .. 1.3 | the ordinary reply; a note when it is off 1 by more than 15 % |
| over 1.3 | **BURIED** - an invisible cavity; the model changed and the face did not |

BURIED also says how far to move the curve out (at least one radius, and expect
to need more, because a curve computed from a formula is only as good as the
surface that formula describes) and names the boolean feature, so the cavity can
be taken back out. That last part is the report's §2.5: it asked to delete
`GlyphA_Engrave0` - the name it had passed as `name` - got "Deleted 0 element(s)",
and found the real nodes were 移除.2 .. 移除.7. The reply now says
"'移除.5': catia_delete_feature('移除.5') takes it back out".

The prediction itself had to change too. It was `length * pi * r^2 / 2`, and
`length` is not always readable: a 60 mm SKETCH line left it None, so the ratio
check was skipped and the old sentence came out anyway (measured while fixing
this). It now comes from the cutter's own volume, which was already measured
before the boolean ate it - so the check works even when the curve is a sketch.

**The projection ceiling was wrong in one direction and the report in the
other.** The report hit PROJECT_FAILED on three configurations and concluded the
tool refuses a solid face; re-run here, a curved support accepted every one of
them - zx offset -40, a frame sketch, a padded cylinder's side face, and a curve
extracted from that face - at 13.6 to 16.0 %. What fails is a PLANAR element on
a PARALLEL PLANAR support. But the report's underlying complaint stands and is
now written down: a curved support accepts the projection and KEEPS LITTLE, and
13-16 % of a glyph engraves as nothing. So the failure advice no longer says
"extract the face, then project onto that element" as if it were a fix, and no
longer ends with "move the element to it with catia_gsd_translate" - 0.3.102
measured that a translated copy keeps 3.5 % where the sketch keeps 48.2 %. It
now says what to do instead: compute the curve ON the surface and sweep an OPEN
spline, which is the route the report made work by hand.

**Not reproduced.** The report's `catia_measure_distance` number (25.6670 mm
between a spline sitting on the face and that face) and the modal
「选定的元素不可用于此操作」 did not happen here: on a spline 5 mm above a pad, the
tool answered 5.0000 mm to the top face, 25.0000 to the bottom and 30.4138 /
45.2239 to the sides - all correct - and `GetMeasurable` resolved the spline
itself (Length 45.90 mm, Area and Volume both refusing, where the solid is the
other way round). No guard was added, because nothing here can tell a correct
reading from the reported one.

140 tools, 1654 tests, `scripts/b30_v0404_audit.py` 6/6.

## [0.3.103] — 2026-11-11 · text from a font in the box, and the Rib that adds nothing

`catia_text_strokes` draws a string into the open sketch. The 2026-11-11 report
put the gap as "the title's text still needs its point sets handed over by
hand": `catia_sketch_strokes` had taken a whole outline since 0.3.95, and what
was missing was the outlines. `Factory2D` has no `CreateText` (37 members,
measured 2026-11-10), so they can only be geometry - and they are now computed
from the **Hershey simplex** set, which ships in `catia_mcp/fonts.py`.

**Why a single-line face.** Simplex draws one stroke per stem. An outline face
gives every stem two walls a fraction of a millimetre apart, and a groove 0.4 mm
deep cannot resolve two walls that close: it comes out as one ragged slot. It is
also the ancestor of the SHX lettering CATIA's own drafting uses.

Measured on B30: a 10 mm capital is exactly 10.000 mm tall, `'g'` descends
7 units below the baseline, `'A'` is 18/21 of its height wide, and the
coordinates read back out of the sketch are the ones the font computed. ASCII
32-126 only: a character with no glyph is **skipped and named**, never replaced
by a box that would engrave as something nobody asked for.

**What the caller meets next, and now gets told.** Projecting a glyph and then
engraving the projection refuses a parameter point for some letters. 9 of 12
tried took it (H, E, T, L, A, V, C, S, G); O, 0 and D did not. It is not the
point count - a regular n-gon passed at 7, 9, 11, 13, 15, 17, 19 and 21 vertices,
`'S'` at 20 passed while `'D'` at 14 failed, and a Douglas-Peucker-simplified `'O'`
failed at 8 segments. **Coverage is what moves it**: the same `'O'` on the same
face failed at 81.4 % landed and passed at 57.2 %. The likely reason - a
projection that covers almost everything comes back closed, and a closed curve
takes no parameter, exactly as `catia_gsd_circle`'s own circle refuses - is
**not confirmed** and is recorded as a possibility in the ceilings, not as a
cause. `catia_text_strokes` repeats the numbers in its reply, because the caller
walks into this on the next call.

**`AddNewRib` was measured, and no tool was written.** It exists on
`ShapeFactory` - `AddNewRib(iSketch, iCenterCurve)`, `AddNewStiffener(iSketch)`,
plus `*FromRef` variants and `AddNewSlot` - and it does update into a solid:
1175.0633 mm³ on a quarter arc with a r=3 profile plane crossing it. But
`catia_gsd_sweep` + `catia_gsd_close_surface` on the same frame measured **the
same 1175.0633 mm³**, so a Rib wrapper would save one call and add a
prerequisite check to a feature that already has two ways to fail quietly: a
profile plane TANGENT to the centre curve updates "successfully" into a
0.0000 mm³ body, and one on the xz plane is refused outright.

So the 2026-11-11 report's "the ring handle is still a 9 mm plate" is a
modelling detour rather than a missing capability - sweep + close makes that
tube today - and the ceilings now say so with the numbers instead of
`DECLARED_NOT_MEASURED`.

140 tools, 1638 tests, `scripts/b30_v0403_audit.py` 9/9.

## [0.3.102] — 2026-11-11 · the first projection in a document is a fragment

Asked what was left of the 2026-11-11 report, one item was still open: its P2
"try `catia_gsd_translate` to move the element closer, that is the direction
0.3.100 suggests". It was measured, and **the suggestion is wrong**.

A glyph outline on a plane parallel to a lofted bottle face, produced from five
distances, looked like a success story — 3.3 % at the original distance, then
44.9 % 5 mm closer, 43.1 % at 8, 43.3 % at 10, 43.7 % at 12. Not monotone, which
is what made it worth checking: the copy really was 3.4580 mm from the face in
the 5 mm case and the share did not track the distance at all.

What it tracks is the ORDER of projections in the document. Eight in a row, same
source, same target, one document each:

| source | pass 1 | passes 2–8 |
|---|---|---|
| a sketch | 2.200 mm (3.3 %) | **32.111 mm (48.2 %)** |
| a translated copy | 2.316 mm (3.5 %) | 2.316 mm (3.5 %) — never improves |
| a copy, after the sketch was projected once | 29.951 mm (44.9 %) | 44.9 % |

So a translated copy is the WORST thing to project: 3.5 % against the sketch's
48.2 %, and it stays there for eight tries. 0.3.100's advice sent callers
straight into that. The low-share warning now says the opposite, with these
numbers.

And the first projection made in a document answers with a fragment; every later
one repeats the real value. `catia_gsd_project` therefore **projects twice and
keeps the second**, deleting the first again. The rectangle-on-a-45°-plane case
is what makes this unambiguous rather than a bottle oddity: the first pass
measured **20.000 mm** and the second **68.284 mm**, and 68.284 is exactly the
perimeter a 20×20 square has on a 45° plane (2·(20 + 20·cos45)). The 0.3.97 note
that "a plane tilted 45 degrees worked" was true about the call succeeding —
nothing measured the length until 0.3.100.

Both passes are kept in the reply: `the first pass measured 2.200 mm, the second
32.111 mm`, or `Both passes of this projection measured the same, 17.783 mm` on a
straight cylinder — the one shape where they agree, so the second pass has never
measured *less* than the first in any case tried. The thrown-away element is
deleted and its absence checked, and if it cannot be removed the reply says so.

**It took three attempts to measure this**, which is worth recording: two-call
experiments disagreed with each other three separate times (3.3 %, then 48.2 %,
then 3.3 % for the same sketch), and a two-pass implementation measured 2.200 mm
twice until the probe went through the same `_completed` path a standalone call
uses. Only the eight-in-a-row shape shows the plateau. The mechanism is unknown
and is not claimed anywhere in the code.

Acceptance: `scripts/b30_v0402_audit.py` 9/9 on B30 — 48.2 % on the loft with
both passes printed, one element added (not two), both-passes-agree on the
cylinder, 68.284 mm on the 45° plane, 3.5 % for a copy plus the warning, and the
resulting curve engraved **7.9958 mm³**.

## [0.3.101] — 2026-11-11 · the guard worked in the session that made the curve, and nowhere else

0.3.100 put the completeness guard on `catia_gsd_project` and it worked — in the
one situation the acceptance script tested, where the sketch had been drawn
minutes earlier by the same session. The report did the ordinary thing instead:
reopen yesterday's part and project the sketch that is already there. The reply
came back `Projection ... created. MEASURED: the projected curve is 4.000 mm
long; the element's own length could not be read ... so compare that number with
what you drew` — no share, no warning, no mention that the engrave downstream
would find nothing. The guard was reading a Python-side record of sketches *this
session* drew, and a sketch from disk has none.

**A sketch's own curves measure one by one, so the guard does not need the
record.** `Measurable.Length` on a sketch raises on B30, but the curves inside
`sketch.GeometricElements` answer. Measured 2026-11-11 against hand values: a
40×10 rectangle (100.000) read **100.0000** from four lines, a circle r=10 read
62.8319 (2πr=62.8319), a 90° arc r=10 read 15.7080, an open 4-point spline read
73.7960, a closed spline through a 30×20 rectangle read 113.760. The absolute
axis and the spline's control points refuse and are skipped — they are recognised
by not answering `StartPoint`/`EndPoint`, which a CLOSED spline does answer, so
this is not a test for "open". Construction geometry measures but is excluded:
counting it would grow the denominator and warn about a complete projection.
After a real Save/Close/Open with the session record emptied by hand, the same
rectangle still read **100.0000 from 4 curves, 0 unread**, and the projection
reported `97.5 % of the 100.000 mm`.

The reply now has three states, and the partial one is the important one: an
unread curve makes the total a LOWER bound, which makes the share an UPPER
bound — the direction that HIDES a fragment — so it says `COMPLETENESS UNKNOWN -
at most 20.0 % of the element landed` rather than presenting a ceiling as a
measurement.

**The point a refused engrave had already added is taken back out.**
`ENGRAVE_CURVE_UNPARAMETRISABLE` replied `Nothing this call created was left
behind ... Bodies now: 零件几何体` while `X_at0.5` was still in the tree, and
`catia_update_part` then named exactly that element as what stops every later
update — 2/2 reproducible. The cause is one line of ordering:
`catia_gsd_plane_normal_to_curve` adds the point-on-curve, updates it, and the
outer tool recorded the point's name only AFTER the call returned, so a failure
inside it left an element nothing knew about. The point is now removed by the
function that made it, the reply says which of the two happened ("was removed
again" / "COULD NOT BE REMOVED"), and `modified` reflects it instead of a
hardcoded `False`.

**And "nothing was left behind" is now backed by two checks instead of none.**
Every name is looked up AGAIN after its delete, the cutter body too, and the part
is asked to `Update()`. A tree that will not update cannot be called clean even
when every name is gone, so the sentence now ends `, and the part still updates.`
— and when it does not, the culprit is named with the same walk
`catia_update_part` uses. Only `Bodies` had been checked before; that is why the
2026-11-11 reply could describe a clean part it had just broken.

**Two statements this package was shipping turned out to be wrong**, both
measured on B30 2026-11-11 with one fresh document per case (a failed update is
document-wide, so several cases in one part measure the first failure over and
over):

- *"the guide has to be CLOSED — an open guide sweeps a pipe with two open ends
  and CloseSurface refuses it"* — **false**. An open 50 mm segment lying on a
  generator, 0.5 mm deep, removed **19.5829 mm3** of a predicted 19.635; an open
  65.682 mm spline removed **25.6436** of a predicted 25.793. `CloseSurface`
  closes the ends itself. The message that used to blame open guides now says so.
- *"a curve that came from `catia_gsd_project` works"* — **false**, and the
  0.3.100 `next_actions` sent the reporter down it. What decides is whether the
  curve is OPEN or a SKETCH outline projected onto the face: `gsd_line` YES, its
  extract YES, an OPEN `gsd_spline` YES, a projected SKETCH outline YES;
  `gsd_circle` NO, its extract NO, a CLOSED `gsd_spline` NO, and the projection
  of any of those NO — a closed spline's projection refused too. Both the error
  and `capability_ceilings` now carry the matrix.

**One thing found while measuring cannot be explained yet, so it is only
published.** An engrave that removed 9.991 mm3 in the session that built its
projection removed **nothing** after that document was saved, closed and
reopened: the same projection object still measured 17.7831 mm and still sat
0.0000 mm from the body, a projection made after the reopen failed as well, and
`part.Update()` then failed too. Which of the two changes across a reopen is
unknown, so no cause is claimed anywhere in the code — it is a
`MEASURED_UNEXPLAINED` entry in `capability_ceilings` and a sentence in the tool
description: do the projection and the engrave in one session.

## [0.3.100] — 2026-11-10 · the projection kept 6 % of the letter, and every reply said "created"

The bottle report ran `catia_surface_engrave` four times on a real lofted body
face and got `NO_MATERIAL` four times, while `catia_measure_distance` said the
curve was `0.0000 mm` from the face. Reproduced on a copy of that part: **the
engrave was right and the projection was the problem.** A 63.947 mm glyph
outline projected onto the lofted face produced a **4.000 mm** curve — 6.3 %, one
segment of seven — and every layer below said "fine": the reply said "created",
the distance said 0.0000 (a MINIMUM, so it only says the fragment touches), and
the engrave then built a 4 mm tube that removed nothing.

**`catia_gsd_project` measures what landed.** The reply now carries the projected
length against the source's, and starts with `WARNING: ONLY PART OF THE ELEMENT
LANDED` when the share falls below 25 %. On the report's part that reads
`WARNING: ONLY PART OF THE ELEMENT LANDED - 6.3 % of it. ... the projected curve
is 4.000 mm long, 6.3 % of the 63.947 mm outline this session drew`. A closed
sketch has no measurable `Length` at all (Measurable on a sketch raises on B30),
so the source comes from the outline the session recorded, and the reply says
which of the two it used.

The bar is at 25 % and not at 50 % because a CLOSED curve on a round support
legitimately loses half — the far side has nowhere to land. Measured on the
0.3.98 acceptance geometry: a r=6 circle onto a r=40 cylinder keeps **47.2 %**,
and that projection engraves correctly (2.974 mm3 out of a 5.9657 mm3 tube). A
50 % bar would have cried wolf on the one case that works.

**A failed groove now reports the cutter.** `catia_boolean` CONSUMES the tool
body, so after `NO_MATERIAL` the tube is gone and its numbers are unrecoverable —
which is why the report got "shares no VOLUME" and nothing else. The tube's
volume, its swept length and its distance to the body are measured BEFORE the
cut: on the report's geometry, `a 2.0106 mm3 tube swept over 4.000 mm of curve,
its body 0.0000 mm from '零件几何体' at the closest point`. A tube that touches at
0.0000 mm and removes nothing is GRAZING the body, not buried in it, and the
reply now says that and points at the swept length as the comparison to make.

**The cleanup stopped inventing its own failure.** It said "Cleanup could not
remove body 'CurveEngrave_A' - the tree may still hold them" while
`catia_list_bodies` showed one body: the boolean had already consumed the cutter
(`tool_body_consumed: true`), so deleting it BY NAME failed and the failure was
read as "still there". It now checks whether the body exists before speaking,
and ends with the measured tree: `Nothing this call created was left behind (the
cutter body had already been consumed by the boolean, so there was nothing to
delete). Bodies now: 零件几何体.`

**And the modal warning has a cause that can be fixed by construction.** The
deletion order took the reference POINT out before the PLANE that references it,
which is what makes CATIA raise `已移除授权输入 "参考点"`. `created` is now
ordered by dependency, so the reverse pass deletes the plane before the point.
That is a fix by construction, not a verified absence: CATIA's dialog is not
observable from here, and claiming otherwise would be the same defect in a new
place.

**What this release does NOT do, measured today.** The report's P0-2 asks for a
way to make a curve lie on a body. Three routes were tried on its own part and
none produces an engrave-able curve:

* **intersection** — `Bottle ∩ cylinder` gives a genuine 37.699 mm curve lying on
  the face (0.0000 mm), and `catia_surface_engrave` refuses it with
  `ENGRAVE_CURVE_UNPARAMETRISABLE`: **all four** point-on-curve overloads
  (`FromPercent`, `FromDistance`, `WithReferenceFromPercent`,
  `WithReferenceFromDistance`) refuse an intersection curve.
* **`AddNewSweepCircle(guide)` + `SetRadius(1, r)`** — a tube with no profile and
  therefore no normal plane and no point on the curve. Both calls are accepted
  and `UpdateObject` refuses every time, so it joins `AddNewGSDCircPattern` in
  the "configurable and never updated" family.
* **extract, then project onto the extract** — this is the 0.3.98 route, and on
  this part it gives the same 4.000 mm fragment.

So the honest answer to "the tool exists but cannot be used here" is: it can, on
a surface a projection can cover; on this lofted bottle face the projection
never produces the outline, and no other route reaches a curve the chain can
consume. `capability_ceilings` now says exactly that instead of implying the
cylinder acceptance was universal.

1582 tests (+2), 139 tools, `scripts/b30_v0400_audit.py` 8/8 on B30, plus the
report's own `SpecialBottle_Handle.CATPart` reproduced from a copy and never
saved.

## [0.3.99] — 2026-11-10 · 3 277 non-manifold edges that were not there, and a shape nothing could see

A five-lug PET bottle base was built end to end through this server and came out
3.15 % under the tutorial's volume, with the wall thickness back-computed to
0.4953 mm against 0.4954. The report's two structural findings were both right:
the tools measured the wrong thing twice over — once spatially, once
conceptually.

**`catia_check_surface` measured the screen, not the solid.** The STL export
contains every VISIBLE element, so the construction surfaces of a finished part
were measured as part of its geometry: the same solid read 5 boundary + 3 277
non-manifold edges and 11 049 triangles with its geometrical set on screen, and
0 / 0 with 4 568 triangles when hidden. The second pair is the solid; the first
pair reads as "my model is broken". It now hides the sets for the export and puts
every flag back, and it keeps visible whatever CARRIES the solid — a ThickSurface
lives inside its set, and hiding that set is how the same report got a blank
screenshot and an empty STL. Measured on B30: 108 triangles against 540,
0 non-manifold against 162, five flags hidden and five restored, and the set
measured as shown again afterwards. `include_construction=true` restores the old
view, so neither scope is a secret. `brief=true` drops the fixed prose (3 042
characters against 6 931) for a `catia_run_plan` that self-checks at every step.
`catia_screenshot(clean=true)` uses the same helper.

**`catia_shape_audit`: r(theta), because volume cannot see a shape.** The
report's point stands — every check this server had answered "the build worked",
and the tutorial's own appendix describes eight earlier versions that passed all
of them and were a smooth bowl. This bins every mesh vertex by angle about +Z and
reports the outer radius: amplitude, peak angles, peak count, and — with `fold` —
whether the repeats agree. Measured on a five-lug solid on B30: amplitude
13.0 mm (outer 33, inner 20), five peaks at 2.57 / 69.43 / 146.57 / 213.43 /
290.57 degrees, fold-5 deviation 0.0000 mm. The first run of that audit reported
TEN peaks for the five lugs, which is the important part of this entry: a coarse
mesh leaves empty angular bins, and an empty bin split each flat-topped lobe in
two. Bins are now interpolated circularly and maxima are filtered by PROMINENCE
(15 % of the amplitude), not by distance to the global maximum — on a plateau
every bin is near the maximum. The mesh volume and area it prints are computed
from the same triangles, so they cross-check `catia_get_inertia` instead of
copying it.

**The tutorial's three loft parameters now get an answer about the tutorial.**
`{"normal_to_profile": true, "tangent_factor": 1.5, "guide_influence": "To Next
Guide"}` used to die at `root: must NOT have additional properties` three times,
before any CATIA call, saying nothing about what the API can do. The three names
are now accepted as aliases and refused with the measurement:
`NO_TANGENT_FACTOR`, `NO_NORMAL_TO_PROFILE`, `NO_GUIDE_INFLUENCE`. What settled
it was reading HybridShapeLoft's OWN type information — 78 members, not one of
them a tension, factor or per-guide influence. That is the lesson 0.3.97 paid for
with `AddNewSpline`/`SetClosing`: ask the object, not the factory method's
parameter list. And a datum plane IS a legal end-tangency support, which the
schema did not say: two circles r=10 and r=14 loft to 3 030.971 mm2 with no
condition, 2 869.025 with `start_tangent='xy'` and 3 202.807 with
`end_tangent='xy'`. Tangency TO the plane, so the surface leaves flat — visibly
not the same as "normal to profile", and the reply says so rather than pretending
they are equal.

**Four new `capability_ceilings`**, so "can it?" is answerable without reading
133 KB of README: `ShapeFactory.AddNewGSDCircPattern` — the SURFACE pattern —
`UNSUPPORTED_ON_B30`, 16 of 16 flag combinations refused on top of the earlier
attempts, with the contrast that matters in the same entry (the SOLID pattern
works and is `catia_circ_pattern`); `HybridShapeLoft` tangent factor / guide
influence `NOT_IN_TYPELIB`; the sketch frame and `Point2D` readback
`NOT_IN_TYPELIB`; and `Viewer3D` capture size / tree visibility
`NOT_IN_TYPELIB` — 58 members, no HideTree, Width read-only.

**A duplicate that was caught before it shipped.** The same report item produced
a new "solid circular pattern" tool here for about twenty minutes: the
measurement `AddNewCircPattern` needed (`part.InWorkObject` = the feature) turned
out to be what the existing `catia_circ_pattern` had been doing since it was
written. It was deleted rather than merged — the report's claim that a
single-feature pattern is unavailable is true for SURFACES only.

1580 tests (+15), 139 tools, `scripts/b30_v0399_audit.py` 14/14 on B30.

## [0.3.98] — 2026-11-10 · the engraving chain was there all along

Three 2026-11-10 reports asked for "cut text into a curved face". Every route
through the surface is refused (split of a projected curve, fill of it, Sew/Wrap
never update), so 0.3.95 declined to wrap an engrave tool and wrote that refusal
into the changelog: *shipping a tool whose middle step is known to fail would be
the thing these reports keep paying for*. That reasoning was sound and the
conclusion was wrong — wrong about the ROUTE, not about the surface.

**`catia_surface_engrave` — and the measurement that makes it work.** One
controlled run on B30 2026-11-10, one call, seven steps, no new COM member:

    plane normal to the curve -> circle of radius = depth on that plane
    -> sweep the circle along the curve (a tube) -> CloseSurface
    -> catia_boolean(remove)

    r=4 trace projected onto a r=40 cylinder
    tube volume        5.9657 mm3   (2*pi^2*R*r^2 = 5.97)
    removed            2.974 mm3    (exactly the half)

The half is the whole idea: the tube is CENTRED on a curve that lies ON the
surface, so exactly half of it is inside the material. The groove depth is the
radius — measured along the surface NORMAL everywhere, which is precisely what a
planar pocket cannot do, and what the tutorial asked for (0.3~0.5 mm 包覆深度).
The reply prints the removed volume against that prediction, so a groove that
stopped following the surface shows up in the same call rather than three steps
later. It is a groove ALONG the curve, not a filled glyph: a letter is its
outline, and `catia_sketch_strokes` already draws one in a call.

Limits, both measured: the guide must be CLOSED (an open guide sweeps a pipe with
two open ends and `CloseSurface` refuses it — `ENGRAVE_TUBE_NOT_CLOSED`), and the
curve must lie on the body, which this cannot arrange. A failure cleans up after
itself and says what it could not remove.

**The periodic-spline entry 0.3.97 shipped was wrong, and it was two objects.**
0.3.97 wrote that "a periodic flag is not among AddNewSpline's parameters" and
stopped there. `AddNewSpline()` indeed takes no parameters — the flag lives on the
OBJECT as `SetClosing(type)`, and `catia_gsd_spline(closed=true)` has been calling
it since it was written. Measured on B30: four points at the corners of a 20×15
rectangle give an open spline 61.2161 mm long, and `SetClosing(1)` makes it
77.8649 mm. The object that genuinely cannot close is the SKETCH spline:
`Spline2D` exposes 46 members, `IsPeriodic` / `Period` / `Continuity` are
read-only, and there is no `SetClosing` at all. `capability_ceilings` now carries
those as two entries with their own statuses, `catia_sketch_spline(closed=true)`
says why it repeats its first point, and both point at `catia_gsd_spline` for a
curve that has to be genuinely closed.

1565 tests (+18), 138 tools, `scripts/b30_v0398_audit.py` on B30: one call engraves
2.974 mm3 out of the cylinder against a 2.983 mm3 prediction, the curve that does
not lie on the body leaves nothing behind, and `catia_diagnose` lists the sweep
route as available.

## [0.3.97] — 2026-11-10 · the five leftovers, and a half-rule caught by its own audit

The two 2026-11-10 reports on 0.3.94 were answered by 0.3.95 and 0.3.96. This is
what was left over: five items, none of them a headline, all of them the same
shape — **a reply that says something the measurement in front of it does not
support**, which is the defect this whole run of reports keeps paying for.

**`catia_gsd_project` answered a degenerate pair with a bare COM error.** Roughly
three lines of code and no handler, so a projection of a sketch on an XY plane
offset 40 mm onto support `xy` came back as `方法 UpdateObject 失败` and nothing
else. It now raises `PROJECT_FAILED` with the measured distance (40.0000 mm on
that pair) and the rule.

**...and the first version of that rule was half wrong, caught by the audit that
shipped with it.** The draft said "parallel planes collapse". The audit projected
the same rectangle onto `yz` and failed: a curve in a plane PERPENDICULAR to the
projection direction flattens onto a line, which is just as degenerate. One
controlled run settled the matrix on B30: `xy` FAIL, `yz` FAIL, `zx` FAIL, the
block's own top face FAIL, a plane tilted 45 degrees about X **OK** — a 40×40
rectangle, all five supports, one document. So the message states both cases and
names the support that works, and "not parallel" is explicitly called out as not
enough. This is the same failure mode as the reports themselves, caught one step
earlier because the acceptance script asserts what the reply SAYS and not only
what the geometry does.

**`catia_gsd_split`'s advice contradicted its own measurement.** 0.3.95 taught the
message body that a curve projected onto a curved surface is measured-unsupported
on B30, and left `next_actions[0]` telling the caller to measure a few points of
the cutter and rebuild it. That is the instruction the report followed three
times. The list is now ordered by what the measurement says: the unsupported case
first, the join/array and cap routes next, and "measure a few points" last and
scoped to a PLANE patch — the one case where the number decides anything.

**`catia_gsd_offset_surface` can now say what it cannot say.** It used to answer
`0.4 mm from 'BottleSkin'` and leave inside/outside to the caller, with `reverse`
being CATIA's orientation flag rather than a word for a direction. The first fix
measured the surface's area centroid before and after, and the audit run one hour
later reported "the centroid did not move" — investigation found why, and it
retired the idea:

* `SPAWorkbench.GetMeasurable(<reference to a hybrid surface>)` **resolves to the
  enclosing SOLID on B30** (measured 2026-11-10): a 100×100 face extract reports
  `Area` 24000 mm² — the whole 100×100×10 block — and a COG of (0, 0, 5). Two
  centroid readings therefore measure the same block twice.
* the distance from the surface to **either** of its two offsets is 0.4000 mm, so
  a distance cannot tell the directions apart either.

Both are documented in the tool and in `capability_ceilings`' neighbourhood
rather than shipped as a number that happened to look right once. What the reply
does say is the flag that was used, the measured gap (0.4000 mm, which shows the
offset landed where it was asked), and the operation that answers the question by
consequence: thicken it into a tool body, cut, and read the volume —
`catia_boolean(remove)` reports before/after, so a body that removes nothing went
the wrong way.

**`catia_sketch_arc`'s schema described the endpoint form only.** 0.3.95 made the
angle form honour `direction` and `major` and describe the arc it drew; the
description still read "With two endpoints this only matters...", which would
talk an angle-form caller out of a parameter that now works. Both parameters say
they apply to both forms, the short-way rule and `DEGENERATE_ARC` are in the
description, and the README bullet that called `catia_sketch_arc` a 0.3.92
feature was the only place the old rule was written down.

**`catia_diagnose` publishes `capability_ceilings`.** A member in
`typeinfo_addnew` is DECLARED; three reports in a row read that as "it works" and
spent their acceptance runs finding out. The new block keeps the measurement
apart from the reading, with a status per member: `UNSUPPORTED_ON_B30` (Sew
Surface 8/8, Wrap Curve constructs and never updates), `NOT_IN_TYPELIB`
(`Factory2D.CreateText`, the spline's periodic flag), `DECLARED_NOT_MEASURED`
(Rib / Stiffener — explicitly not an answer either way), and
`AVAILABLE_WITH_LIMIT` (`AddNewSplit` is a two-way cut, not a local one).

Not done, and the reason is measured rather than assumed: a periodic-spline flag
still needs a B30 session of its own (the flag is not in the spline's parameter
list, and `closed=true` repeats the first point), and `offset_surface` still
refuses to name inside/outside — for the two reasons above, not for lack of
trying.

1547 tests (+20), 137 tools, `scripts/b30_v0397_audit.py` 10/10 on B30: the arc
says clockwise, the offset reports `0.4000 mm` apart and says the side is
unreadable, the skewed support accepts the projection while `xy` refuses it as
`PROJECT_FAILED / 40.0000 mm`, and `catia_diagnose` lists six ceilings with four
distinct statuses.

## [0.3.96] — 2026-11-10 · the thick-surface message measured the wrong quantity

Split out of 0.3.95 rather than folded into it: that release was already tagged
and published, and a published artefact does not get its history rewritten.

**`catia_gsd_thick_surface` compared the radius with the TOTAL thickness.** A
2026-11-10 report put three attempts side by side and the contradiction was in
the numbers they pasted: `0.1 / 0.1` was answered with "NOT below the 0.200 mm
offset" while the tool's own description - and every other message in this
package - says the limit applies to **each side's** offset. So the one attempt
where the caller had already done the right thing (split the wall in half) was
measured against the sum, and the radius looked like the blocker when it was not.
It now says `0.100 mm single-side offset (of 0.200 mm total)`.
The branch that read `radius < total` when `side` was known was unreachable
anyway - anything that reached it had already passed `radius < side` - so it is
removed rather than repaired twice.

**"Look at a seam" was not something anyone could run.** The sentence now names
the tool that finds one: `catia_check_surface` reports creases and non-manifold
edges (an extract of a periodic loft face carries a seam), and if it is a seam,
`catia_gsd_boundary(edge=N)` takes one piece of that face to thicken instead of
the whole thing.

1527 tests (+3), 137 tools.

## [0.3.95] — 2026-11-10 · the copy that warned about the body it was in

Two reports on 0.3.94. The first confirms every 0.3.93/0.3.94 stability fix (five
P0s, 4/4 on the distance checks, `stale` first in the payload) and then finds the
one thing 0.3.94 got wrong about itself: **its own new feature warned on every
call while doing exactly what it was asked.**

**`catia_sketch_copy(target_body=...)` reported the wrong body.** 0.3.94 read
`sketch.Parent.Name` and compared it to the body's. `Sketch.Parent` is not the
body: measured on B30 the chain is

    草图.1 -> Sketches -> 零件几何体 -> Bodies -> Part -> document

so the comparison was against the string `"Sketches"` and could never match. The
copy landed in the right body (their pad built 50000 mm3 there), and the reply
said "the copy is in the wrong body", 2/2. The question is membership - "is this
sketch in THIS body" - so it is now asked of that body's own `Sketches`
collection: **identity across every body first, name second**, because a part can
hold two sketches called `草图.1` after a rollback and a name match in body order
answers confidently with the wrong one. An unreadable collection answers `None`
("unknown"), which never becomes a warning.

The audit that passed 9/9 in 0.3.94 asked whether the geometry landed in the body,
which it did - it never asked what the reply said. `scripts/b30_v0395_audit.py`
now asserts `"WARNING" not in reply` on the good path, and the new tests cover
the wrong-body case, the right-body case and the unreadable case separately.

**`catia_sketch_strokes` — the bottleneck behind "there is no text tool".** A
glyph outline is 8-20 segments and every sketch tool draws one element per call,
so a letter was dozens of hand-computed calls (their "A" needed 7 control points,
and `catia_sketch_spline` then interpolated it into an omega). This tool takes the
whole outline at once, as the `[[x,y],...]` lists any font or DXF outline arrives
in, and draws STRAIGHT segments - no interpolation, so corners stay corners; a
stroke that repeats its first point is closed; a degenerate segment refuses the
WHOLE batch before anything is drawn, because a zero-length line is accepted by
CATIA and breaks the profile three steps later. Segments are recorded as `line`
records, so a batch-drawn glyph is still copyable by `catia_sketch_copy`.
It is not a text tool: a font is data, and a hand-written font would be a guess
dressed as a feature. What was missing - and is now there - is the one call that
turns an outline into sketch geometry.

**The arc's angle form described a pair that is not an arc.** "from 90° to 0° -
swept 90° counter-clockwise" is self-contradictory: 90 -> 0 is clockwise. The
geometry was right, the sentence was not. The direction now comes from the arc
that was actually drawn, and a `major=true` clockwise arc still says clockwise.

**A boolean that removes nothing keeps both names.** The tool body is consumed by
the call, so `str(tool.Name)` afterwards is CATIA's internal name
(`'TouchTool'` read back as `'几何体.3'`) - and the message silently substituted
it, which reads like a different body was cut. `data` now carries
`tool_body_requested` and `tool_body_internal`, `tool_body_consumed: true`, and
the message uses the caller's name with CATIA's in brackets. The `next_actions`
lost `catia_get_bounding_box(component=...)` - that argument is for assembly
instances and cannot measure a body (their P2-2) - and the wording is now "shares
no VOLUME" instead of "does not overlap", because two bodies that meet along a
face measure 0.0000 mm apart and still remove nothing.

**The consumed tool body no longer leaves a stale handle.** After `NO_MATERIAL`
the session's active body still pointed at the body the boolean had consumed, so
`catia_list_bodies` reported three bodies with every `active: false` and did not
list the one the handle named. The rollback now moves the handle to the target,
and `list_bodies` publishes `active_body` plus `active_body_missing` with a
sentence naming the problem instead of leaving the caller to guess.

**`gsd_split`'s number was a minimum pretending to be a diagnosis.** Three
cutters (a projected curve, its extract, and a projected circle) got "closest
approach 0.0000 mm" three times, and the report spent three controlled experiments
rebuilding a cutter that lay on the surface by construction. A minimum is 0 for a
curve that touches the surface in ONE place, so it cannot answer "does the contour
follow it" - and this build has no way to sample along a curve (`
AddNewPointOnCurveFromPercent` does not update, measured 2026-11-09). The message
now says exactly that, states which combinations the measurements do separate
(plane patch: works; join/array: take the piece first; curve projected onto a
NON-PLANAR surface: unsupported on B30, three ways measured), and points at the
four routes that work.

**`catia_split_solid` says what it is not.** First sentence now: it cuts a body in
two and keeps one half, it is NOT a local cut / engraving / pocket, and CATIA's
Chinese UI calls both it and the surface split 分割. Its reply also prints the
discarded half (`kept 49000.0 mm3, discarded 48500.0 mm3`), which the description
had promised since 0.3.94 while the code printed a percentage.

Not done, with the reason measured rather than assumed: a "surface engrave" tool
(projected curve -> patch -> offset -> solid cutter) needs a way to cut a patch
out of a CURVED surface, and on this build `gsd_split` rejects a curve projected
onto one, `fill` rejects the projected closed curve, and `AddNewSewSurface` /
`AddNewWrapCurve` never update (0.3.94). Shipping a tool whose middle step is
known to fail would be the thing these three reports keep paying for.

1524 tests (+14), 137 tools, `scripts/b30_v0395_audit.py` 7/7 on B30: the copy
warns about nothing and is in `CopyTarget`'s own sketch list, an 8-segment glyph
drawn in one call pockets 2900.0 mm3, `90 -> 0` reads "clockwise", a touching tool
body answers `NO_MATERIAL` with `requested=TouchTool internal=几何体.3`, and
`list_bodies` reports `active_body=零件几何体` with no `active_body_missing`.

## [0.3.94] — 2026-11-10 · the chain, measured instead of promised

0.3.93 listed nine operations as "not done, needs a B30 session". That list was
honest about not shipping untested wrappers and wrong about why: CATIA was
running, so most of it could be settled in twenty minutes. This version settles
it, ships the one that works, and replaces the guesses with numbers.

**`catia_split_solid` — Part Design Split, verified before it was written.**
`ShapeFactory.AddNewSplit(iSplittingElement, iSplitSide)` is declared, takes a
surface or a datum plane, and works: a 100×100×10 block cut by a plane at Z=3
kept 30000 mm³ with one value of `iSplitSide` and 70000 with the other, and the
same block cut by a 400 mm extruded wall split 30000 / 70000. The tool exposes
`keep='front'|'back'` instead of a number, because which half a number keeps
depends on the cutter's own normal (both measurements above are consistent with
"front = the side the normal points to", and neither number means anything to a
caller who cannot see that normal), and every reply prints both volumes so a
wrong half shows in the same call.

**The rule that is not in any documentation, in the failure text.** The cutter
must divide the body **completely**: the same wall shortened to 40 mm failed at
update, and CATIA said only "方法 Update 失败". A partial patch leaves no valid
second half. The tool says that, takes the dead feature back out, and points at
`catia_boolean(remove)` for the "cut only here" case - which is what a Split is
not. Three post-checks make it hard to be lied to: an unchanged volume is
`SPLIT_NO_EFFECT`, an empty kept half is `SPLIT_KEPT_NOTHING`, and both roll the
feature back so the tree keeps updating.

**A cut is now judged BEFORE it is built.** 0.3.93 measured the target body after
a `remove` and reported `NO_MATERIAL`. The distance between the two bodies is
measurable *before* the feature exists, and the test is one-sided: a positive gap
proves the intersection is empty, while 0 proves nothing (two bodies can touch at
an edge and share no volume - the same reason "distance 0" was refused as "fits"
in 0.3.89). A `remove` or `intersect` whose bodies are apart is now
`TOOL_DOES_NOT_TOUCH` with the gap in millimetres, no feature created, nothing to
roll back. `add` is never judged this way: two disjoint bodies join perfectly
well.

**`catia_sketch_copy(target_body=...)`.** The copy went into the active body,
whatever the caller meant, so "draw the label on its own solid" needed a
`catia_set_active_body` detour whose side effect had to be tracked. The body is
named up front, the copy lands there, and the parent is read back afterwards
because `InWorkObject` reports no error while CATIA keeps pointing somewhere else.

**Three capabilities are now recorded as measured limits, not as guesses:**

    AddNewSewSurface   declared, creates a feature, and fails at update in all
                       eight geometries tried - a 400x400 wall and a 40x200 patch
                       against a 100x100x10 block, a wall standing on the top
                       face, a cap hanging over it, and a datum plane, with
                       iSewingSide as 1/0 and as True/False. The engraving route
                       does not go through Sew Surface on this build.
    AddNewWrapCurve    declared and constructible (0 arguments), accepts
                       reference curves and a direction, reports 2 curves - and
                       then UpdateObject refuses it. Third member in this family
                       after AddNewGSDCircPattern (0.3.85) and Sew Surface.
    sketch text        not a gap in this fork: the Factory2D a sketch hands back
                       declares 37 members and none of them creates text. Letter
                       outlines have to arrive as geometry.

**Left out on purpose, still.** `AddNewRib` / `AddNewStiffener` (declared, and a
rib is a sweep whose profile must stay normal to the path - the trap that makes
GSD sweeps fail, so it needs its own session), periodic splines (`AddNewSpline`
is declared but the periodic flag is not in the typelib this fork reads, and
closing a curve on itself achieves the same shape), and `Viewer.HideTree`.

1490 tests before this version, `1508` after (+18), 136 tools. On B30 the tool
itself passed 9/9 (`scripts/b30_v0394_audit.py`): both halves summing to the
block, a partial wall refused with the tree still updatable, a cut 40 mm short
refused before it was built, and the copy landing in the body it was told to.

## [0.3.93] — 2026-11-10 · the tools that broke the model and said they hadn't

A report from a ~200-call session (a hand-built bottle with an engraved label). It
is the most useful report this fork has had, because all three P0s are the same
category: **the tool answered success while the model was broken, or broke it on
its way out.** Long report, so this entry is ordered by what it cost them.

**`catia_boolean(remove)` measured nothing before saying "Boolean 'remove': …".**
Their tool body stopped 0.3 mm short of the material and the call answered success
twice, volume 168607.5 both times. `UpdateObject` had accepted the feature - a
boolean with an empty intersection is a perfectly valid feature - so only a
measurement can tell. It now compares the target body's volume before and after:
a `remove` that changes nothing is `NO_MATERIAL` with both numbers, the feature is
taken back out of the tree (`rolled_back: true`), and `next_actions` point at the
tool body's extent rather than at the boolean. A `remove` that did bite reports
`168902.1 -> 168607.5 mm3` in its own reply. Union and intersect are NOT judged
this way: a body inside the target adds no volume, and a superset tool leaves it
unchanged - both correct.

**A boolean that leaves the tree broken is no longer reported as success.** The
call now ends with `part.Update()`, not just `UpdateObject(feature)` - the old
code checked the feature and never the tree, which is exactly how their part went
bad silently and failed at the NEXT call. If the whole update fails the answer is
`PART_UPDATE_FAILED`, `rolled_back: false` (the feature is left in place on
purpose: deleting it would hide the evidence), the culprits are named, and
`catia_list_bodies` starts saying its numbers are stale.

**`catia_list_bodies` now says when its numbers are stale.** CATIA keeps
answering with the last valid volume and face count while the update is in error,
and gives no hint that it is doing so; the reporter trusted 168607.5 mm3 twice.
The one thing this server knows is its own update results, so a failed full update
sets a flag, a successful one clears it, and `list_bodies` puts `stale: true`,
`stale_because` (the error) and `stale_note` (what to run) FIRST in the payload -
before the numbers they qualify.

**`catia_update_part` / `catia_delete_feature` name the casualties.** Their
culprit was `图案_投影`, a projection inside a geometrical set: the probe that
finds "the feature that fails on its own" only ever walked `bodies[].Shapes`, so
it reported "no single feature reproduces it" about an element it had never
asked. The probe moved to `catia_mcp/update_errors.py`, walks both trees (nested
sets included) and returns EVERY culprit, because a part can carry two
independent casualties and naming one sends the caller round the loop again.
`catia_delete_feature`'s "features that depended on it are now in error" now names
them, or says outright that no single element fails and the damage is a relation.

**A lost sketch is rebuilt even when the part cannot update.** `pocket`'s rollback
takes the input sketch with it (CATIA cascades, and whether it does depends on the
document's history - one call in their session kept it), and the rebuild added in
0.3.30 ended with `part.Update()` - on a part that was in error precisely because
the feature had just failed. So the reply said "it could NOT be re-created:
方法 Update 失败" about drawing calls that had all worked. The rebuild now updates
the SKETCH (`UpdateObject(sketch)`), falls back to the whole-part update without
treating its failure as the rebuild's, and therefore leaves a sketch the caller can
retry with.

I did NOT add `keep_sketch=true`. Whether the sketch survives is CATIA's cascade
during the rollback of the feature node, not something this server chooses; a flag
that claims to control it would be the same kind of lie this release is about. What
it does now is put the sketch back deterministically.

**`catia_sketch_arc`'s angle form obeyed neither `direction` nor `major`.**
Reported as "I ask for 90 degrees and keep getting 270, and major=true/false makes
no difference" - `CreateCircle` only requires start < end, so every descending
pair wrapped the long way round. The angle form now follows the same short-way
rule as the endpoint form (0.3.45), says which way it went, and refuses two equal
angles as `DEGENERATE_ARC` instead of drawing a full circle.

**Not done, and why** - these are their P1s, and every one of them needs a B30
session to earn its place:

    AddNewRib / AddNewStiffener      the ring handle is the real use case, and a
                                     rib is a sweep along a path with a profile
                                     that must stay normal to it - the same trap
                                     that makes GSD sweeps fail. Shipping it
                                     untested would produce exactly the "tool
                                     exists but wrecks the model" this report is
                                     about.
    AddNewSplit / AddNewSewSurface   the engraving chain's missing link. It also
                                     needs the offset that gives the depth, and a
                                     Split on a non-planar projected curve has to
                                     be verified on a real bottle before it is
                                     advertised.
    AddNewWrapCurve / WrapSurface    declared by the typelib and, like
                                     AddNewGSDCircPattern in 0.3.85, quite
                                     possibly not callable - that is a measurement,
                                     not a wrapper.
    catia_sketch_text                letter outlines are a font problem (kerning,
                                     stroke order, curves), not a COM problem.
    sketch_copy(target_body)         small and useful; queued rather than rushed.
    periodic splines                 `AddNewSpline` is exposed, but the periodic
                                     flag is not in the typelib this fork reads,
                                     so it would be another untested guess.
    NO_MATERIAL "distance to the      the number they want is the shortest distance
    material"                        from the profile to the solid, which is not
                                     the same as "depth short by 0.3 mm along the
                                     normal" - publishing it as if it were would be
                                     another number that misleads.
    screenshot hide_tree             `Viewer.HideTree` is worth trying on B30, not
                                     assuming.

1490 tests (+15), 135 tools. Their §4 list of what already works (`catia_solid_loft`,
`catia_gsd_project`, `catia_diagnose`'s typelib tables, `created_by` on faces) is
unchanged - no tool was removed or renamed in this release.

## [0.3.92] — 2026-11-10 · the branch that answered a contradiction with a Save

Two reports. The first confirms the guide diagnostics work (their words: better
than what they suggested) and then isolates the last P0 residue with the
instrumentation 0.3.91 added. The second builds the tutorial's Step 5 properly
(three guides, all 0.0000 mm) and finds no new defect.

**The bare Save is now unreachable for a document that has no path.** Their
envelope — `SAVE_FAILED`, `data.call = "Document.Save"`, `attempts: 3`,
`data.save_route` with nothing but `enter`, on ONE folder while four similar ones
saved — is reproduced here against the doubles, and it comes from a single
contradiction inside one call: `_document_at_path()` says an open document's
FullName IS the target, while `_document_has_path()` says this document has no
path. The old code answered that disagreement by calling `doc.Save()`, which
cannot give a pathless document a path, and it did so with nothing but `enter` on
the route. Two hardenings and one condition:

    _same_file          now requires BOTH FullNames to be non-empty and ABSOLUTE.
                        `str(None)` is "None" and a bare name resolves against the
                        server's own working directory; either one turns "no file"
                        into "the same file".
    _document_at_path   skips a document whose FullName is not an absolute path -
                        it cannot be the holder of a target it does not name.
    bare-Save branch    requires has_path as well. Same-file-but-pathless falls
                        through to the staged route, which is what the description
                        has promised since 0.3.89.

**The route now records its decision** (their first suggestion — and the reason
this report had to *infer* a branch at all). Right after `enter`,
`route_decision` names the branch (`bare Save` / `staged first save` / `direct
SaveAs` / `refused: ...`) with the four facts behind it — `has_path`, `same_file`,
`file_exists`, `holder`. The bare-Save branch also logs `bare_save` with its
`attempts` and its error, so `attempts: 3` no longer travels alone (their second
suggestion). Their third — a regression case with that exact path — is
`tests/test_reported_issues_2026_11_10_v0392.py`, which drives the contradictory
state and asserts the staged route runs and no bare Save is called.

I am NOT claiming the folder is fixed: I cannot produce their CATIA state, and
the two reads that must disagree are both CATIA's. What is fixed is that the state
can no longer produce a Save, and that the next envelope names what it saw.

**`check_surface` puts the visibility hint first.** Their 1373 → 0 non-manifold
counts with the GSD set shown/hidden is the same story as the 2026-11-03 warning,
except the explanation sat in `non_manifold_note`, after the number that caused
the alarm. When the mesh includes visible GSD geometry the reply now opens with
the count, what it probably is, the one call that settles it, and their measured
before/after — quoted as theirs, since I did not measure it.

**Not done, on purpose**: `cap_shape='circle'` (their P2). It is not a flag - a
round cover needs the centre region cut flat first, and the measurements in their
own v6/v7 reports (0.0065 mm at r=8, 0.0000 mm at r=5.5 still not cuttable) are
the evidence that the interpolated surface does not hand over a planar contour.
Adding a flag that would usually fail is worse than the sentence that already says
not to try. The end-condition limit and the build limits they list need no code
either; both are CATIA's.

1475 tests (+11), 135 tools.

## [0.3.91] — 2026-11-10 · "tried" is not "worked", and F: is not a fact

A report that ran the suite on a machine with **no F: drive** (C:/D:/E: only).
`1445 passed, 1 failed`. Following that one failure down turned up two real
defects, both reproducible without CATIA. Nothing here needed a B30 measurement -
which is itself the point: all three were ordinary code, and two of them had been
in the package since 0.3.80.

**A test depended on the author's drive letters.** `dialogs.save_as(doc,
"F:/ascii/x.CATPart")` called the real `os.makedirs("F:\\ascii")` first; on their
machine that raised `PermissionError` before the fake `SaveAs` ever ran, so the
`CodedError` the test expected never appeared. The assertion was right, the
fixture was not. It uses `tmp_path` now, and a guard test scans every
`*save_as(...)`/`*save(...)` call in `tests/` and fails on a drive-letter literal
(same nature as the `//n` AST guard from 0.3.81). Writing the guard found two more:
`test_a_non_ascii_folder_is_not_refused` had been creating `C:\中文目录` on
whatever machine ran the suite, and another test named `C:/any/...`.

**A folder that cannot be created is a save failure, not a COM error.**
`os.makedirs(parent, exist_ok=True)` sat **outside** every `try` in
`dialogs.save_as`, so its `PermissionError` escaped the envelope and
`server._execute_tool` classified it `COM_ERROR` - with the "CATIA reports most
automation failures as a bare 'method failed'… check `in_work_object`" advice,
for a path that CATIA never saw. Reproduced here (`Q:\`: `PermissionError`, code
`COM_ERROR`), then fixed: `SAVE_FAILED`, `modified: false`, `data.call =
"os.makedirs"`, `data.folder`, the raw `OSError` text, and advice about a drive
that does not exist. The message says outright that CATIA was never asked.

**The staging route now knows the difference between "tried" and "saved".**
0.3.89 set `_staging_attempted` *before* the call and the failure prose read it as
*after the return*: "this document was saved to %TEMP% first and then moved … and
THAT move was refused too - so this is not the 'first SaveAs' limitation". Their
minimal reproduction (two `save_as` calls, both raising, no file in `%TEMP%`)
showed all three clauses false and the conclusion resting on the second one. Two
SaveAs calls fail for different reasons, and one flag cannot carry both:

    _staging_attempted   entered the route
    _staging_saved       the %TEMP% SaveAs RETURNED
    _staging_save_error  why it did not (kept, no longer swallowed)
    _staging_move_error  why the second SaveAs failed

`_staging_sentence()` picks the wording from those, and only claims "not the
first SaveAs limitation" where both of its premises hold (staging ran first AND
the document really had a path when the second call ran). Otherwise it says the
cause is undetermined and warns that the bracketed error belongs to the direct
attempt, not to the folder. `data.staging_route` publishes the same four facts,
`data.save_route` now traces `staging_save` and `staging_move` separately (a
single `staging: ok=false` could not say which of them failed), and a SAVE_FAILED
raised by `dialogs.save_as` itself - the production path - gets the same sentence
appended, instead of telling the caller less than the fake-doc path did.

**The tag-without-a-release gap (their §4.4) was mine, and it is closed**:
`v0.3.90` was tagged and pushed before its release existed, so `releases/tags`
answered Not Found while `main` already said 0.3.90. The release, zip and
`.sha256` are published; PUBLISH.md now says the two must leave together.

1464 tests (+8), 135 tools. Their §5 observation is right: `SPLIT_CUTTER_MISSES`
reporting `stage="validate"` after a `GetMinimumDistance` call matches the
documented meaning of that stage (CATIA was not asked to change anything).

## [0.3.90] — 2026-11-09 · the record that did not follow a delete

Two reports on 0.3.89. One is the folder that keeps failing (one folder, on their
machine, 3/3: `SAVE_FAILED` with `data.call = "Document.Save"`). The other is a
tutorial build whose copied section reported "2 spline(s)" with exactly twice the
source's outline.

**The record now follows `catia_sketch_delete_element`.** Measured on B30
2026-11-09: two 20/10 mm lines, delete the second, and the session's drawing
record still held BOTH - so `catia_sketch_copy` replayed a line the sketch no
longer had, the copy's outline came out 30.000 mm against the source's 20.000, and
the profile echo counted a shape that was gone. A rectangle would do worse: it is
ONE entry over four elements. Each recorded entry now carries `_span`, the live
element indices that draw produced, so a delete drops exactly that entry and
re-bases the ones after it - or, when one entry covers several elements, drops the
record whole and says so in the reply ("catia_sketch_copy will refuse this sketch
until it is drawn again") rather than leaving a record that lies about the sketch.
Same fix applies to the profile echo at close time and to the outline record GSD
reads.

**The bare-Save branch decides by FILE, not by name.** `_save_document` takes
"save onto its own file" when the target is the active document's own file, and
that test compared names - while CATIA freely gives two open documents one name
(the reason `document=` by name is refused in this same file). `_same_file`
compares FullName, so a document with no path can never be "the same file" - which
is precisely the case where a bare `Save` cannot work. This is the only bare Save
`new_part` could reach.

**A failed save publishes its route.** `data.save_route` lists every step in
order (`enter` with has_path/folder_ascii, `staging` with its answer, `save_as`
with target or error). The report could only say "the reply blames a bare
doc.Save() while the description promises a staged SaveAs"; those two possibilities
are now distinguishable by reading the envelope.

I could NOT reproduce the folder failure: the reported path was measured through
the staged route here again (two `save_as` calls, 40702 bytes, no bare save), so
this release does not claim it fixed. It removes the one name-based decision in
that path and makes the next report decisive.

**A loft refusal leads with the guides, measured.** The report's five attempts all
got the same prioritised list, whose first item (fold) was wrong every time; they
found by subtraction that 2 guides fail while 1 builds. The refusal now measures,
for each guide, the farthest section from it: a guide that misses one is named
first with its distance, and when every guide reaches every section it says so
outright and warns that touching is necessary but not sufficient - a guide
anchored to a SPLINE's control point touches the hull while missing the
interpolated curve the loft follows.

`SPLIT_FAILED` / `SPLIT_CUTTER_MISSES` now carry `next_actions` naming the cutter
measurement, the join/piece split and `cap_center`, instead of the generic
"This is a state, not a typo" template.

1456 tests (+10), 135 tools, `scripts/b30_v0390_audit.py` 4/4.

## [0.3.89] — 2026-11-09 · the rule that nobody could settle, and a refusal
## that names the number

Two reports on 0.3.88. The first says the staged save never ran for one path
shape - an ASCII ancestor folder containing a space, with a Chinese subfolder
under it. The second is the one that earned real code: `catia_gsd_split` refused a
circle cutter with nothing but `方法 UpdateObject 失败`.

**The folder rule is gone rather than defended.** `_path_is_ascii` is
`str(path).isascii()` on the whole string - no whitespace split, no prefix test -
and the reported path was measured here through the staged route twice (two
`save_as` calls, 40701 bytes on disk, no bare `doc.Save()` anywhere). Since this
can neither be reproduced nor argued down, the branch that decides on it is
removed: **every first save is staged**, so no folder shape can be described as
"the rule did not fire". The cost is one extra `SaveAs` on a document that has no
path to lose. The reply now also names the folder and whether it is ASCII, and the
replaced/new-file note survives the staged route (it is a safety message - a
2026-10-25 verification run silently replaced a finished part).

**`catia_gsd_split` measures before it builds.** A cutter that does not reach the
element is refused as `SPLIT_CUTTER_MISSES` with the distance (measured: 3.0000 mm
for a circle 3 mm above a patch) - previously that case and every other produced
the same generic update error. A refusal AT update is now `SPLIT_FAILED` with
`modified: false`, the closest approach measured after the failure, both candidate
causes named without claiming which one it is, the four control cases, and the
route that needs no coplanar centre (`cap_center` with the hole's own edge).

What those messages are built on, all measured on B30 2026-11-09 on one 40x40
PLANE patch:

    circle r=6 lying on the patch      split OK, 1486.903 mm2 kept
    the same circle 3 mm above it      fail; GetMinimumDistance = 3.0000 mm
    circle on a 45-degree support      fail; distance 0.0000 mm - it CROSSES the
                                       patch without lying on it
    after such a failure               every NEW point also refuses to update

That last one is why the sampling happens before the split and only a
`GetMinimumDistance` can be read afterwards, and it is why the refusal warns that
a second failure is not a second cause.

**The split description stops over-promising its own sample.** The 40x40 patch in
it is a PLANE, and the precondition is the part that matters: the curve has to lie
on the surface, not merely cross it. On a curved surface a planar circle touches
in places and leaves in between, and there is no contour to cut along.

`cap_center` now says outright that the cap has the HOLE'S OWN shape - a
five-sided hole gets a five-sided cap, and a round cover is not something this
build can make there.

1446 tests (+7), 135 tools, `scripts/b30_v0389_audit.py` 4/4.
`gsd_thick_surface`'s two-sided allocation has been in its description since
0.3.86 (EACH SIDE'S OFFSET, at character 598 of 2925, with 0.25/0.25 among the
four measurements) - the report calls it missing for the third time; it is not.

## [0.3.88] — 2026-11-09 · the P0 gets the route that is measured working,
## and the readback stops hiding behind its own refusal

Two reports on 0.3.87. Every information-layer item from the previous round was
confirmed fixed; what was left is the P0 that keeps failing on one machine, and a
readback that worked for lines but not for splines - which is what the tutorial's
sections are.

**The first save of a pathless document now stages through %TEMP% FIRST, and the
measurements are on both sides.** Nine successes here (2026-11-07/08), eight
failures and no success on the reporter's machine across 0.3.81/0.3.83/0.3.85/
0.3.87, empty session and multi-document alike - while `catia_save_document` into
that same folder succeeds EVERY time on BOTH, because by then the document has a
path. So the deterministic part is not the folder, it is "the first save of a
document that has no path", and 0.3.88 uses that: when the folder is non-ASCII,
`catia_new_part` writes to an ASCII staging file and then SaveAs onto the path
asked for. On B30 the staged route lands the file in the reporter's own Chinese
folder (40695 bytes, checked). If staging fails too, the direct SaveAs still runs.

**The save failures now name the COM call that ran**, which settles a contradiction
the reporter could not: the description said "the first save is a SaveAs, not a
Save" while the error said 「方法 Save 失败」. Both sentences were this server's,
about two different members - `doc.Save()` and `doc.SaveAs(path)` - and now the
first line of every failure says which one it was ("this call was a bare
doc.Save()" / "this call was doc.SaveAs('<path>')") and `data.call` carries it for
a machine to branch on. `SAVE_FAILED.next_actions` no longer advises re-running
`catia_new_part(file_path=...)`, which is the call that had just failed; it gives
the two-step order that works.

**"Intermittently" is gone from the description.** It was wrong twice over: nine
successes on one machine is not "intermittent" either, it is a different
environment. The text now carries both counts and the narrower invariant.

**A one-spline sketch hands over its coordinates with the refusal.**
`catia_gsd_spline(element=…)` is the only readback this server has, and it refused
a sketch that already IS one spline - correctly, since wrapping one curve in a 3D
spline is wrong - but that closed the only path to the tutorial's own sections
(a 7-point spline on Plane3_36). The frame is already reconstructed at that point,
so the refusal now ends with the points in global XYZ, checked by the same probe
point as any other readback: measured `(0, 0, 0); (0.9271, 2.8532, 2)` for the
control point (2, 3) on a zx plane rotated 72°, i.e. 3·(cos72, sin72) + 2·Z.

**`catia_create_sketch` stops saying "unknown for this support" about a plane it
can describe.** For a plane built by `catia_gsd_plane_angle` in this session it now
answers `H = (0, 0, 1), V = (0.309017, 0.951057, 0), normal = (-0.951057, 0.309017,
0)`, with the derivation and the note that it is checked by measurement - the same
frame `catia_gsd_spline` was already reporting two calls later. Also fixed while
there: the reply said "created on on the datum plane 'P72'".

`gsd_thick_surface`'s description has carried the two-sided allocation since
0.3.86 (EACH SIDE'S OFFSET, with the four measurements including 0.25/0.25) - the
report says it is still missing; it is not.

1438 tests (+9), 135 tools, `scripts/b30_v0388_audit.py` 3/3.

## [0.3.87] — 2026-11-09 · three things that were left open, and one of them
## was measurable all along

The three items the 2026-11-09 reports left standing, done. The middle one is
the interesting one: the frame of a rotated datum plane **cannot be read**, but
it can be reconstructed and then **checked by measurement**, and the check came
back 0.0000 mm.

**`catia_gsd_fill` now measures what came back.** Reported twice: an open
25.0000 mm line produced "Fill surface created" while the same call with
`Edge.1` was refused for "needs CLOSED boundaries" - two routes, two answers,
and the silent one left a zero-area face that only surfaced later as non-manifold
edges. The area is now read from CATIA (`Measurable.Area`, m², so 100 mm² reads
0.0001) and published: a closed 10 x 10 loop answers "Its area measures 100.0000
mm2, which is what says the boundary really closed a region". Below 0.001 mm² the
fill is **deleted again** and the call raises `FILL_DEGENERATE` with the measured
number and the reason - `catia_gsd_boundary(edge=N)` can return one segment of a
border (25.0000 mm of a 91.1450 mm border), and filling a segment does not fail
on this build, it makes that face. The CATIA-side refusal now carries the same
code family (`FILL_NOT_CLOSED`), so both routes answer alike.

**A sketch on a rotated datum plane can be turned back into global XYZ, and the
frame is checked.** `HybridShapePlaneAngle` has 44 members - `GetOrigin`,
`GetFirstAxis`, `GetSecondAxis`, `GetPosition` - and every one of them answers
「方法 … 失败」: they take by-ref out-parameters, the same wall as
`Sketch.GetAbsoluteAxisData` (measured 2026-11-09 with a typeinfo dump). So the
frame is RECONSTRUCTED from what the plane was built from - the reference plane's
own frame, rotated about the axis by the angle - and the reconstruction is a
claim, so one corner is turned into a real point element at the position it
predicts and the distance from that point to the sketch is measured. On B30:
**0.0000 mm**, i.e. the point IS on the sketch, so the frame matches CATIA.
The probe uses the corner FARTHEST from the origin (the first corner is usually
the sketch origin, which lies on any sketch through it - a probe there would
answer 0.0000 for a frame wrong by 90 degrees). On a mismatch the call refuses
with `SKETCH_FRAME_MISMATCH` and the measured gap.

Measured end to end on B30 2026-11-09 with the reporter's own geometry: sketch on
`P72` (= zx rotated 72° about z), a 6 mm line along V comes back as
`(1.8541, 5.7063, 0)` - 6*(cos72, sin72, 0) - and the frame is CHECKED at
0.0000 mm. The three call sites now share one table (`catia_mcp/sketch_frames.py`)
instead of three copies.

**`catia_sketch_copy` says where the copy landed**, with the coordinates and the
provenance of the frame, so the reporter's own derivation (2·r·sin(A/2) = 7.0534
against 7.053 for r=6 at 72°) no longer has to be done by hand. Found while doing
it: a rename split one sketch's record in two - the placement went under the auto
name `草图.2`, the elements under `COPY` - so GSD refused a sketch it had just
been told about. `_rekey_records` carries the record across.

**The cap failure now names the loft fix.** `cap_curve`'s description has said
since 0.3.86 that on a loft the curve has to be one of the guides; the failure
message still only said "measure the joined border", which is the one thing the
reporter had already tried. It now says it: a loft's inner border is an
interpolated curve, a curve 0.0000 mm from it is still a different edge, and the
fix is to pass that curve as a third guide and make the sections start on it.

Also: `catia_set_visibility` says that one element can be shown alone
(`set_visibility(name='加厚曲面.1', show=true)` brought a solid back without
showing its set - measured 2026-11-09).

1428 tests (+16), 135 tools (no new ones), `scripts/b30_v0387_audit.py` 5/5.

## [0.3.86] — 2026-11-09 · the schema that called its own description a lie

Three reports on 0.3.85. The two capability gaps it closed (angle datum plane,
`cap_center`) were confirmed working with independent geometry - a 1069.9521 mm³
thickened ring against 1069.94 theoretical. What they found instead is a set of
places where this server said something it had not checked.

**`catia_create_sketch` rejected a datum plane NAME for two releases.** Its
`plane` schema offered `enum ["xy","yz","zx"]` while the same field's description
said a datum plane by name was accepted - so `plane="Plane3_36"` died in
validation with "must be equal to one of the allowed values", before the server
ever looked at the tree. The resolver has understood names since 0.3.83. The enum
protected nothing (`"xy"` is a string too) and made the tutorial's Step 4
impossible: copy the end profile to Plane4 worked, DRAW the middle one on Plane3
did not. `anyOf` with a bare string now, and the description names
`_plane_angle` among the tools that produce such a plane.

**A 25 mm straight side was reported as "Loop #1 ... THIS loop only".** Measured
on a four-sided flat sector: the selector returned one edge of 25.0000 mm while
the border is 91.1450 mm in all four. The reply now reports the share -
"Border curve #1 ... (5.8779 mm of this surface's 91.1450 mm of border edges)" -
and says plainly that a piece of a border is not necessarily a closed loop, and
that a fill on an open one succeeds as a degenerate face instead of failing.

**That sum was wrong at first, and wrong in a way worth recording.** A datum
plane's border carries the same `Selection_BorderREdge` label a surface's does
(topo_search reads that label as "datum-plane border" - correct in a body search,
wrong in a set search), and its four borders measure 2e7 mm, CATIA's idea of an
infinite plane. Summing "the border edges" gave 80000091.1450 mm. The collector
now excludes `GSMPlane.N`, and a construction line's own edge
(`Selection_WireREdge`) was already excluded.

**Every `edge=N` failure claimed to be a JOIN result.** True of the one geometry
it was measured on, false for the next caller: the 2026-11-09 report hit it on a
single multi-section surface. A loft is not a join, and being told to "take the
loop from the piece before the join" sent them to check the wrong thing. The
refusal now names both situations and says it cannot tell which one it is.

**`SAVE_FAILED` asserted three things about a document it never looked at.** The
message carried "This document already has a file, so the path is not the problem"
next to "session state: document=`<none>` | no part document". Those sentences
were written for the one caller that always has a file and printed for every
caller. They are conditions now (IF it had a file / IF it never was saved / IF the
name is non-ASCII), and `effects.modified` is `false` instead of `null`.

**The Chinese-folder P0 has an answer, and it is not the one the report expects.**
`new_part(file_path=...)` calls `_save_document`, which takes `dialogs.save_as`.
The failure text every report quotes - "Save failed after 3 attempts:
<document name>" - can only come from `dialogs.save`, the bare `doc.Save()`, and
`new_part` has no such site; its own failure reads "Part '...' was created but
COULD NOT BE SAVED". Measured in the reporter's own folder, instrumented:
`F:/WokrBuddy Catia Space/饮料瓶瓶底曲面建模/_probe86_a.CATPart` saved through
`save_as` alone, 40695 bytes on disk, and a bare `Save()` on that document
afterwards also succeeded. So this is recorded as NOT REPRODUCED for the fifth
time, with the call trace that shows which function ran - and the misleading
suggestion text is fixed either way, because that part of the report was exactly
right.

**Hiding a geometrical set still does not hide the solid** - second measurement,
this time with a clean control: one pad in the body and one surface in the set,
STL triangles 63 solid alone -> 73 with the surface -> 73 after hiding
construction -> 63 after hiding the set. It lands exactly on "solid alone". The
0.5 mm plate seen edge-on is the likeliest explanation for the empty view.

**The angle-plane sketch still has no readable frame**, and now says so with a
way out: `Sketch.GetAbsoluteAxisData` needs an out-array pywin32 cannot deliver,
so the reply explains that the placement is checkable with
`catia_measure_distance` between the copy and the original (a copy rotated by A
degrees moves a point at radius r by 2r·sin(A/2) - measured 7.0534 mm against
7.053), or by passing the corners explicitly.

Also: `catia_gsd_thick_surface`'s description now compares EACH SIDE against the
local radius instead of "total below twice the smallest radius" - the old
sentence reads as "this wall can never be 0.5 mm" and the report abandoned a
0.5 mm wall because of it; `cap_curve` says a loft's inner border has to be one
of the guides; `gsd_fill` says closeness is not checked; `catia_new_part` no
longer promises "nothing else is needed when the path is given".

1412 tests, 135 tools, scripts/b30_v0386_audit.py 5/5 on B30.

## [0.3.85] — 2026-11-09 · the selector that was there, one argument away

The 2026-11-09 report asked for three APIs. Two of them were the right idea
about the wrong object, and the measurements are more useful than the code:

**`AddNewBoundary(edge, support, propagation)` IS the loop selector.** The
report said `AddNewBoundaryOfSurface` cannot pick a loop, and that is true - it
takes one argument and returns one curve carrying every loop. But the three-
argument sibling was in the same factory table the whole time. On a cone, whose
two border circles have deliberately different lengths so the answer cannot be
ambiguous:

    propagation 0 -> 188.496 mm   both loops
    propagation 1 ->  62.832 mm   the r=10 loop, when that edge is named
    propagation 1 -> 125.664 mm   the r=20 loop
    propagation 2 -> the same as 1 on a smooth border

and a fill on one of those loops measured 314.159 and 1256.637 mm², against
1570.796 for the whole border - which is π·400 + π·100, one flat face per loop
STACKED, not the lateral area of the surface it came from. That number is what
broke the report's Step 6: not a "duplicate face" in the abstract, but two discs.

**Where it does not work is worth as much.** On a JOIN of five patches, all 30
border edges refused at `UpdateObject` - while `AddNewBoundaryOfSurface` on that
same joined surface answered fine (border 205.725 mm). So the selector is a
single-feature tool, and an array result cannot use it. That is stated in the
tool, in the refusal, and in README, because "it worked on my cone" would
otherwise send the next caller into the same wall.

**`cap_center` closes the hole with the hole's own edge.** A circle cannot do
it: a five-sided hole's nearest point to its axis is r·cos36 - 4.045 for r=5 -
so a circle drawn at "the distance to the border" lies wholly inside the hole and
splits nothing (measured; that is why the report's circle route failed and not
only the shared-edge business). What works is rotating the hole's own edge
count−1 times, joining the copies into the border, filling that, and joining onto
the base. Measured on a five-lobe base (five 72° sectors, 2080.436 mm², hole at
r=5): joined border 29.3893 mm (the pentagon's perimeter), fill 59.441 mm² (its
area), closed 2139.877 = 2080.436 + 59.441. Exact, because the cap shares an edge
by construction. The curve has to be named - `cap_curve` - and that is not
laziness: a filled patch's border cannot be split into its sides by any call
tried (an extract of one edge came back as all four, 91.1450 mm), so guessing
would be inventing.

**`catia_gsd_fill` takes `Edge.N`.** A raw topological edge is not a curve
(`Fill.AddBound` answers E_INVALIDARG), so it is extracted first - and on a
surface in a geometrical set the search now walks the SET instead of the body,
which is what made every `Edge.N` answer "the active body has no solid shape
yet". The extract returns the whole ring (91.1450 mm for a four-sided sector),
and the description says so instead of implying a single side.

Also: the two `cap_center` refusals happen before any rotation is built, and a
cap that fails at join deletes what it built and says the array was untouched.

1403 tests, 135 tools, scripts/b30_v0385_audit.py 6/6 on B30.

## [0.3.84] — 2026-11-09 · ten members away from the answer

Two reports arrived the same evening and they disagree with each other about one
method. Both were partly right, which is the interesting part.

**The GSD pattern member is on ShapeFactory, and it still does not work.**
0.3.82's description said `AddNewGSDCircPattern` was not declared anywhere; that
came from measuring `HybridShapeFactory` (160 members, 131 AddNew*, none with
"Pattern") and stepping from "not in A" to "not anywhere". The 2026-11-09 report
read the diagnosis output and found the member ten members away, on the Part
Design factory. It is there, with 14 arguments, and it returns an object. What
that object then does is refuse `part.UpdateObject` in all seven shapes tried:
`iType` 0/1/2, `completeCrown` on and off, a GSD surface and a Part Design pad as
the source, and the body set as the in-work object. So the rotation path is not a
preference, it is what this build can do — but the description says that now,
instead of saying the member does not exist. The two factory counts are quoted
together with the reason they differ (whole table vs AddNew* subset), and
`catia_diagnose` gained `typeinfo_members` plus a description that points at the
method tables as the answer to "can this CATIA do X". That capability was already
there and nobody could find it.

**`catia_gsd_plane_angle`** closes the one gap the tutorial route still had: a
datum plane rotated a given angle about an axis, which is how one 1/N sector is
taken. `AddNewPlaneAngle(plane, axis, angle, orientation)`. Two measured rules,
one of which cost eight call shapes to find: THE AXIS HAS TO LIE IN THE REFERENCE
PLANE, because rotating a plane about its own normal leaves it where it was and
CATIA answers with a generic E_FAIL that reads like a bad argument; and the angle
is in DEGREES (72 landed 0.0000 mm from a point at 72°; 1.2566, the same angle in
radians, was read as 1.2566°). The refusal now names both, and names a
combination that works.

**Capping a hole** — the report's Step 6, where both of its routes failed — has a
third route, and it is the tutorial's own: split, fill, join. `AddNewBoundaryOfSurface`
returns ONE curve carrying every loop, so filling it rebuilds the whole face
(their 1714 non-manifold edges); a precise circle has no edge in common with a
wavy hole border, so the join refused. After `catia_gsd_split` with that circle,
the outer piece's inner border IS the circle, and the fill shares it by
construction. Measured end to end on B30: 1600.000 → 1486.903 → 113.097 →
1600.000 mm², thickness 0.5 → 800.0 mm³. Written into `catia_gsd_split`,
`catia_gsd_fill` and `catia_gsd_boundary` at the point of use, and into README's
Known limits, because a capability nobody can find is a missing capability.

**The thickening's blocker is ONE SIDE, not the total.** Four measurements agree:
0.5/0 refused at a 0.355 mm radius, 0.25/0.25 built a 0.500 mm wall, 2.54/0
refused on a 2.30 mm section, 1.27/1.27 refused there too. The old advice —
"keep the total below the radius" — reads as "this wall can never be 0.5 mm" and
is what sent the reporter to abandon the thickness the design needed. It now says
to split the same total across both sides, with those numbers. When the caller has
already split it and it still fails, curvature stops being the explanation
instead of being repeated.

**Hiding a geometrical set** now says where the solid actually is. Measured: a
set and the body are separate branches, so hiding the set took the surface's
triangles out of the STL (3778 → 3244 B) and left the body's solid alone. The
report's empty view was therefore not this tool hiding the body — the thing they
were looking at was inside the set, and the recovery is to show the SET, not
'零件几何体'. That sentence was missing and they had to guess feature names.

**The Chinese-folder regression did not reproduce.** Four path shapes in one
session with several documents open — plain ASCII, spaces, Chinese, spaces+Chinese
(the report's exact shape) — all saved, and `catia_save_document` into the same
folder saved too. Their message is "Save failed after 3 attempts: <document name>",
which is a bare `doc.Save()` (3 tries, name only); a first SaveAs says "SaveAs
failed after 6 attempts" with the full path. No bare-Save site is reachable from
`new_part(file_path=...)`, and 0.3.82's ASCII staging route would have made a
second SaveAs work anyway. Recorded as not reproduced with the measurements,
rather than "fixed" on a guess — the same call that was wrong about the folder in
0.3.74, and the reason that report's cause is not being adopted on faith.

1388 tests, 135 tools, scripts/b30_v0384_audit.py 5/5 on B30.

## [0.3.83] — 2026-11-09 · the tools that did not meet

The acceptance report on 0.3.82 is the best kind: it confirmed the fixes with
the same geometry that had failed before ("上次那条批评撤回"), ran the whole
surface route to a solid for the first time, and then found that two of the
tools added in that release cannot be used together.

**`catia_sketch_copy` refused every datum plane name (P1).** Its own schema said
"`'xy'`/`'yz'`/`'zx'`, or a frame, **or the name of a datum plane**" and the
resolver answered `Unknown plane 'Plane_NormValley'. Use 'xy', 'yz', or 'zx'.`
for all of them - so `catia_gsd_plane_normal_to_curve`, added the same day,
could be called but its output could not be used: the tutorial's Step 4 needs
exactly that plane, and its frame cannot be hand-computed because the curve's
tangent and normal are not readable. The name is now resolved through the tree
(`FindObjectByName`, which reaches into the geometrical sets), a named element
that is not a plane is refused as `SUPPORT_NOT_PLANAR` with its type, and an
unknown name answers `PLANE_NOT_FOUND` with the datum planes the part actually
holds - "Unknown plane" alone reads as a spelling mistake. Measured on B30:
both the report's cases (a plane from `plane_normal_to_curve`, one from
`plane_offset`) now take a sketch. `catia_create_sketch` accepts the same names.

**The profile summary for a closed spline was wrong (P2), and so was its copy's.**
A 6 x 6 square closed spline reported `bbox (10,10) .. (10,10)` and
`outline 18.000 mm`. The bbox came from `_profile_ends` - the endpoint PAIRING
table, where a closed spline repeats its first point - and the length from the
points that were passed in, which is three sides of a four-sided loop. The
extent now comes from the geometry (every recorded point of every element, with
an arc's quarter-turn extremes included) and a closed spline's closing segment
is counted. The number is labelled for what it is: a spline's outline is the
straight line through its control points, so it is a LOWER BOUND and the bbox is
the control polygon's.

**The join refusal asserted a cause it had not measured (P2).** 0.3.82's message
said copies fail to join when they "all touch one common line" - true of the one
experiment behind it, and wrong for the caller's next case, whose sector was a
ring with an arc as its inner boundary, nowhere near the axis. The real reason
was that his sector spans half a period, so its two side boundaries differ and
copy i's trailing edge is not copy i+1's leading edge; he rebuilt three times.
The message now measures the distance between the original and its first copy
and branches on it: a gap means they do not touch, 0.0000 mm means they touch
and the edges merely coincide rather than being the same edge - and if the
distance cannot be measured, the reply says it makes no claim about the cause.

**A failed pattern left visible copies and did not say so (P3).** The copies stay
on purpose (deleting them could take whatever was built on them), but they are
visible, and visible geometry enters the STL that `catia_get_bounding_box` and
`catia_check_surface` measure. The refusal now says that, and names the one call
that removes them: `catia_delete_feature(names=[...])` - which already took a
list, so the bulk delete the report asked for exists and was simply not findable.

134 tools (unchanged), 1377 tests (+11), `scripts/b30_v0383_audit.py` 8/8 on B30.

## [0.3.82] — 2026-11-09 · the endpoints the record never kept

A bottle-base report from a caller who built the whole model through this server
and counted what it cost him. Two of its four "capability gaps" were mine to fix,
one turned out not to exist on this build, and the P0 that led the report did not
reproduce here - but checking it turned up a defect introduced an hour earlier in
the same file.

**`catia_close_sketch` called a closed profile open (P1-1).** The reported sketch
was one 6-point spline plus four lines whose ends coincide to the digit, and the
reply said `closed: false` with a 29.39 mm gap between an end and itself. The
cause was two recorders that never ran: `_draw_arc` called `_note_ends` and
`_note_element` AFTER its `return`, so an arc had never entered the drawing
record since the code was written, and `_draw_spline` never called them at all.
Both are recorded now, and a sketch whose every element is a closed curve answers
`closed: true` with the reason in `basis` instead of `closed: null` ("nothing
recorded") for a plain circle. Measured on B30: the report's profile now answers
`closed: true, endpoints: 10, endpoints_loose: 0, breaks: []`.
*The first version of this fix recorded the arc twice - four endpoints per arc -
and a test written against the drawing helpers caught it.*

**`catia_new_part` into a Chinese FOLDER (P0) did not reproduce.** Nine measured
attempts on B30 (five on 2026-11-07, four today) save an ASCII name in a Chinese
folder, including the report's exact path; only a non-ASCII FILE NAME is refused.
The report's own message says `方法 Save 失败` and `Save failed after 3 attempts` -
that prefix belongs to a bare `Save()` (3 attempts), while a first `SaveAs` says
"SaveAs failed after 6 attempts", and none of the four bare-`Save` sites is
reachable from `catia_new_part(file_path=...)`. So the mechanism in that call
could not be confirmed from the message, and the folder theory is not supported.
What IS done: the message now branches on `isascii()` of the name instead of
telling the caller to work it out ("if this name IS ASCII, that is what to act
on"), and a failed FIRST `SaveAs` gets one more route - save to `%TEMP%`, then
move to the path asked for - because the report's control shows a document that
already has a path saving where a first SaveAs failed.

**Both of those were wrong once.** Re-running the audit hit `overwrite` on an
existing file: the refusal came back as `SAVE_FAILED` with a paragraph about
non-ASCII folders, and the staging fallback then *deleted* the existing target
(`save_as` removes an existing file) - exactly what `overwrite=false` promises
not to do. The fallback now only runs for a raw COM failure, a refusal this
server makes itself keeps its own code and advice, and the "a staging file was
already tried" sentence is printed only when one was.

**`catia_gsd_circ_pattern` (P1-5).** The report said
`AddNewGSDCircPattern` is "in the typeinfo, only not exposed". On B30 it is not
there at all: the `HybridShapeFactory` declares 160 members and NONE contains
"Pattern" (dumped 2026-11-08). So this is rotate-and-join behind one call, the
reply says the tree will hold N-1 rotations plus a join rather than a pattern
node, and `join=false` is the way out when the copies cannot be joined - a join
needs an edge shared by TWO faces, and three coplanar patches meeting the same
axis line are refused (measured; the refusal answers `PATTERN_JOIN_FAILED` and
leaves the rotations).

**`catia_gsd_plane_normal_to_curve` (P1-4).** The tutorial's "Normal to Curve +
Set Origin on Curve", which the report had to fake with a frame sketch. Both
type-library members are real: `AddNewPlaneNormal(iCurve, iPt)` and
`AddNewPointOnCurveFromPercent(iCrv, iLong, iOrientation)` - THREE arguments, and
a two-argument call answers `无效的参数数目` (the first version did, and the audit's
error attribution made it look like the plane call). `iLong` is a FRACTION, not a
length: measured, a point at 0.5 on a 100 mm line put the plane 0.000 mm from a
datum point at z=50. The reply reports the curve's measured length and the
distance along it, because the point's own coordinates cannot be read back
(`GetPoint` answers `方法 GetPoint 失败` - it wants a by-ref array).

**`catia_sketch_copy` (P1-3).** "Copy the profile, paste it on the next plane."
Replays a sketch's recorded geometry into a new sketch: same 2D coordinates
reinterpreted on the new plane, optional in-plane `offset`. Refused when there is
no record (a sketch reopened from disk cannot hand its coordinates back), and the
reply says the copy holds the coordinates that were PASSED IN, not the ones CATIA
solved to after constraints.

**P1-2 named where it is looked for.** The loft description already carried a
paragraph about SolidWorks "maintain tangency, factor 1.0"; it now also names
"Normal to Profile with a strength of 1.5", because the report's reader did not
find the fact under the name he was searching for.

P2-1 (screenshot resolution and the spec tree in frame) was already documented in
0.3.80 and is unchanged: the size is the 3D window's, and `width`/`height` are
advisory, which the schema says. P2-3 (keep the failed part in memory) stays as
it is: 0.3.77's P9 asked for the opposite, and the empty part is closed.

134 tools (+3), 1366 tests (+14), `scripts/b30_v0382_audit.py` 9/9 on B30.

## [0.3.81] — 2026-11-08 · the reply described something the model did not do

Two reports landed on release day. The first is a modelling report with seven
findings; the second reads the same release at source level and adds three. They
agree on the one that matters most:

**`catia_replace_component` announced "the new instance references the file at
that path" without ever reading it.** The only evidence behind that sentence was
"the component count grew by one" and "the twelve pose numbers match" - and on
B30 both are satisfied by an instance that resolved to a completely different
file. Measured 2026-11-08, in the reporter's exact shape: with
`A\PZ81A.CATPart` open, adding `B\PZ81A.CATPart` (a byte copy) produced an
instance whose `ReferenceProduct.Parent.FullName` was **`A\PZ81A.CATPart`**. Same
internal document id, so CATIA answered with the loaded one and ignored the path.
That is the tool's whole reason to exist, and it was the one thing not checked.

### P0 — the reference is read back, and a mismatch undoes the insert

`replace_component` now reads `ReferenceProduct.Parent.FullName` after the insert
and compares it with the path it was given (the same call
`catia_list_components` already used to detect dead links). A mismatch answers
`REPLACE_REFERENCE_MISMATCH`, **removes the instance it just added**, and leaves
the old one exactly as it was - no "free rename" for the caller to absorb:

```
'PZ81R.2' was inserted from '...\B\PZ81R.CATPart' but the instance references
'...\A\PZ81R.CATPart' instead, so 'PZ81R.1' was NOT replaced and nothing was
deleted (the instance this call inserted was removed again). This build
identifies a document by an INTERNAL id, not by its path, so a byte copy of a
file that is already open in the session is silently answered with the loaded
document ...
```

When the path cannot be read at all (a dead link, an unsaved document) the reply
degrades to "the POSE was verified but the REFERENCE was not" instead of claiming
success. On the honest path it states the path it read back. New
`catia_list_components(include_reference=true)` publishes `reference_path` per
instance, so "is this assembly self-contained" is now a question a caller can ask
about an assembly it did not just build.

### M3 — a spline sketch is no longer lost for good, and the message stops contradicting itself

`catia_sketch_spline` recorded how many points it drew and how long the chord
was, but **not where the points were** - so when a failed pad/pocket took the
sketch with the rollback, the rebuild path refused it. Since 0.3.77 forces a loft
section to be "one closed spline", the most ordinary mistake (wrong direction)
cost the entire section. The record now keeps the control points and whether the
profile was closed, and `rebuild_lost_sketch` replays them - repeating the first
point so the result stays ONE curve.

The old reply also said both things at once: "catia_create_sketch + the same
drawing calls + catia_close_sketch rebuilds it" and "It could NOT be re-created".
The failure branch no longer borrows the success advice, and the envelope's
`next_actions` no longer says "retry once with direction='normal'" when there is
no sketch left to retry with - `_recover_lost_sketch` returns
`(sentence, a_retry_can_work)` and all four raise sites use it.

### M6 — the drawing record follows the rebuilt sketch

Two stores hold the same elements: `conn.sketch_outlines` (which the rebuild
migrated) and `self._drawn` (which `catia_sketch_get_geometry` reads, and which
nothing migrated). After a rebuild the record stayed under the dead name, so
`drawn_this_session` vanished, and `catia_solid_loft`'s per-section point count -
which can only come from this record, CATIA cannot read a spline's points back -
silently stopped comparing. The guard was off precisely on the sections that had
been through a rollback. Both stores are now written.

### M1 — a duplicate geometric set is renamed; an ambiguous name is refused

`catia_gsd_create_geoset` assigned `hb.Name` and never looked. Two sets called
`OUTER` were therefore possible, and the three tools disagreed about them:
`set_visibility` hid BOTH, `gsd_spline` drew into one, `set_active_geoset`
answered "Active geometrical set: 'OUTER'" about the first match. A duplicate is
now named `OUTER#2` and the reply says why; `parent=` and `set_active_geoset`
refuse an ambiguous name with `GEOSET_AMBIGUOUS` and list the candidates
(`#1`, `#2`, in `catia_gsd_list_elements` order - two same-named sets at the same
depth are otherwise indistinguishable in prose).

### M2 — the tree can be read back

`catia_gsd_list_elements` walked recursively and printed every set flat, so the
one thing `parent=` promises could not be verified. Each entry now carries
`parent` (null at the root), `depth` and `index`, and the session line in a
failure message separates the two counts: `geometrical_sets=2 at the root, 3
including nested`.

### M4 — closing the document the advice names

`open_document`'s `DOCUMENT_IDENTITY_CONFLICT` told the caller to run
`catia_close_document(name='...')`, and `catia_close_document` had no such
parameter - it closed whatever was active. The parameter now exists
(`document=`, matched by full path first, then by name), an ambiguous name is
refused with the candidates rather than picked, and the advice names the full
path. It does NOT activate first: `Activate()` returns success on a document with
no window of its own and moves nothing (measured 0.3.74), so "activate, then
close the active one" can close the wrong document.

### M5 — `by alias` names the name that found it

`{"sketch": "草图.4", "found": "by alias '草图.4'"}` after asking for 草图.3 read
as "found 草图.4 by the alias 草图.4". It is now
`by alias '草图.3' -> '草图.4'`.

### //n — two user-visible messages, fifteen versions

`assembly.py` carried the literal `//n` in `_CONSTRAINT_EXPLAIN` (since
2026-10-23) and in the new `replace_component` success text. 1352 tests did not
look, so a mechanical guard does now: any string constant in `catia_mcp/**`
containing `//n`, `//r`, `//t` or a doubled backslash-escape fails the suite.
The class is machine-detectable, which makes not checking it a choice.

### P3 — the count label follows the mode

`colorize_assembly` said "25 part(s) were at the assembly default" about 25
instances in the same sentence that had just declared "one per INSTANCE". The
unit now follows `per_instance`.

### P1-1 again — a colour reset to the default is not "already carried a colour"

0.3.80 separated the two defaults but still tested `== (255,255,255)`, so a caller
who reset all 11 parts to `#D2D2FF` was told "11 already carried a colour" a
second time. Measured on B30, one body, four states - never coloured, explicitly
set to (210,210,255) with the displaying flag, set with the non-displaying flag,
set to (228,87,46):

```
(0, 210, 210, 255)  (0, 210, 210, 255)  (0, 210, 210, 255)  (0, 228, 87, 46)
```

The tuple's first element is 0 in every state, so nothing can distinguish "never
set" from "set to the appearance of never set". `is_default` now accepts
(210,210,255) in both contexts, and (255,255,255) on INSTANCES only - white on a
body is a colour somebody chose and it renders white. `structured=true` also
publishes `default_appearances`.

### The pocket reply bounds the cut

A removed volume cannot be predicted from `depth` alone: depth is how far the
cutter travels, not how thick the wall is. Measured on B30: profile 30 mm²,
depth 400, one 40 mm wall → 1200 mm³, not 12000. So the reply publishes the
BOUND it can defend - profile area, travel, and the product - for a single
rectangle or circle profile, and says a thinner wall removes less.

### M7 — not reproduced, and the arithmetic says why

The report's three runs of one pocket call, rebuilt here in the same geometry:

| the report | measured on B30 2026-11-08 |
|---|---|
| A: one block, profile x 10..20 / z 1..4, depth 400 → 1200 mm³ | **1200 mm³** (8000 → 6800) ✅ same |
| B: TWO disconnected blocks → "NO_MATERIAL twice, UpdateObject failed" | **succeeded, 1200 mm³** (16000 → 14800) - two lumps are not a problem |
| C: nine blocks, profile 30×30 → auto-flipped, 29 747.4 mm³ | **12000 mm³**, no auto-flip - and 12000 is exactly what the arithmetic gives (6000 for the y 0..40 lump + 6000 for y −60..−100, which the report's own 6000 ignored) |

So this build cuts frame-sketch pockets on multi-lump bodies correctly, and the
one number that "did not match any direction hypothesis" matches the plain
arithmetic once both lumps in the cutter's path are counted. **Not reproduced**;
if it reproduces on B32 the missing ingredient is in the report's own recipe
(its blocks came out of a rollback-rebuilt pad, not from clean pads).

### About `.damaged-082006`

The second report asks whether that suffix comes from this server. It does not.
It is the backup **the author** left while repairing an assembly that a
verification script of theirs had modified and saved on 2026-11-08 08:20 - a
mistake on this side, documented in the project notes. The server has no
`.damaged-<HHMMSS>` naming anywhere: nothing in `catia_mcp/` writes such a file.

### Numbers

1352 tests (was 1332), 131 tools, `scripts/b30_v0381_audit.py` **14/14** on B30.

## [0.3.80] — 2026-11-08 · two defaults, one missing capability

The 0.3.79 acceptance report, in one line: the colour work succeeded (11 parts,
25 instances, saved, reopened, read back identical) and four things around it
were wrong.

### P1-1 — "11 already carried a colour" about a file that had never been coloured

`catia_colorize_assembly` compared every instance's read-back with
`(210, 210, 255)` — the default measured on a **part body**. An uncoloured
**component** reads `(255, 255, 255)`. Measured on B30 with one part in one
session: the body in its own document answered (210, 210, 255) while all three
instances in the assembly answered (255, 255, 255). So every instance of a fresh
assembly counted as "already coloured", and a 25-instance / 11-part assembly was
told 11 of them had a colour.

Two defaults now, in `catia_mcp/colours.py` (`UNCOLOURED`,
`UNCOLOURED_INSTANCE`), and the reply names the one it compared against:

```
2 part(s) were at the assembly default #FFFFFF (no colour set); every colour read back exactly.
```

A second run then says what it really overwrites. `catia_get_color` and
`catia_list_components(include_color=true)` use the instance default too.

### P2-2 — the mapping was text, and the part number was case-folded

The reply printed the grouping key (`p01`) while the tree, the part number and
every other tool say `P01`. Fixed, and `structured=true` now returns
`data.mapping[]`:

```json
{"part_number": "P01", "colour": "#E4572E", "rgb": [228, 87, 46],
 "instances": ["P01.1", "P01.2"], "previous_colour": null,
 "previous_was_default": true}
```

plus `generated`, `were_at_default`, `were_coloured`, `failed`,
`default_colour`. `previous_colour` is **null** when there was nothing to
overwrite — a caller must not see CATIA's default dressed up as an existing
colour. Default stays text: making the envelope the default would break every
existing caller, the same rule 0.3.76 followed.

### P1-2 — no way to re-point a component (`catia_replace_component`, new)

The report could not make an assembly self-contained after byte-copying its parts,
because `Documents.Open` on a copy answers `DOCUMENT_IDENTITY_CONFLICT` (CATIA
identifies a document by an internal id, not a path) and nothing could change what
an instance references.

Measured on B30: this build's `Product` and `ProductDocument` expose **no**
`ReplaceComponent` / `Replace` / `Relink` / `Repath`, while `Products.Remove` and
`AddComponent` work and the twelve placement numbers can be written onto a fresh
instance with **zero** drift. So the new tool does what is available — insert,
copy the pose, **read it back**, then remove the old instance:

* a pose that does not match leaves **both** instances and answers
  `REPLACE_POSE_MISMATCH` — nothing is deleted on a guess;
* a constraint that holds the old instance answers `REPLACE_STUCK` with both
  still in the tree;
* the instance colour is carried over, and the reply says so;
* the reply states plainly that this is a **rebuild**: the constraints that
  referenced the old instance went with it.

### P2-3 — the white frame that survived `kind="construction"`

`set_visibility(kind="construction")` hid every sketch and the **three origin
planes** — 33 for 11 parts, exactly what the reporter saw — and never looked
inside a solid body, where a frame sketch puts its three points and its plane.
It walks `body.HybridShapes` now and reports them separately
(`4 datum element(s) inside bodies`). Geometrical sets are deliberately not
descended: a surface there is usually the design.

### P2-1 and 7-2 — documentation, because there is no honest fix

* A screenshot is the **window's client area**, so the specification tree and the
  axis are in it, and the size is the viewer's. There is no supported way to
  suppress the tree from automation: `Application.StartCommand` **does not
  validate the command name** — an unknown one is accepted and then opens a modal
  未知命令 dialog on the automation thread (measured the hard way, 2026-11-08). A
  guessed command is not a shortcut, it is a freeze. Both facts are in the
  `catia_screenshot` description now.
* The save limit is the **first SaveAs to a new non-ASCII NAME**. A Chinese
  folder is fine, and a document that already has a path saves normally
  (`catia_save_document` on a CATProduct under `…\WokrBuddy Catia Space\…\out\`
  took 200 ms and its colours were on disk afterwards). The `SAVE_FAILED` message
  said "first save, not later ones"; it now says both halves explicitly, because
  the report shows the old wording was read as "the whole Chinese workspace is
  unusable".

`1315 → 1332 tests`, 130 → **131 tools**.
`scripts/b30_v0380_audit.py`: **15/15** on B30.

## [0.3.79] — 2026-11-08 · colour, and the flag that made it invisible

Asked whether the server could colour different parts of an assembly differently.
It could not: 127 tools, not one of them touched colour. `catia_set_visibility`
had been driving `Selection.VisProperties` for the show flag since 0.3.2 and the
other half of that interface was never wired up, so every part came out the same
CATIA grey.

Three tools: `catia_colorize_assembly` (one colour per part, or per instance),
`catia_set_color` (one component, one tree node, or the whole solid) and
`catia_get_color`. `catia_list_components` gained `include_color`.

### The three signatures that are not the documented ones

Measured on V5-6R2020 B30, 2026-11-08, before anything was written:

* `SetRealColor(R, G, B)` is **refused** — 无效的参数数目, "invalid number of
  arguments". It takes four.
* The fourth is **not a dummy**. Even values (0, 2) store the colour and leave
  the view alone; odd ones (1, 3) apply it. The property reads back the new value
  in both cases, so the obvious implementation — pass 0, read back, report
  success — is a tool that answers `#3CA03C` about a gray solid. That is exactly
  what this feature's first version did, and what the acceptance screenshot
  caught: read-back is not display.
* `GetRealColor()` returns **four** values with the RGB **last**:
  `SetRealColor(220, 30, 30, 1)` reads back `(0, 220, 30, 30)`. Slicing `[0:3]`
  reports black for every colour — the same trap as `GetShow()`'s flag at `[1]`.
* An untouched part reads **`(210, 210, 255)`**, not white, so the read tools say
  when a value matches that default and never claim nobody set it.
* `Selection.Add(part)` — the Part node, not a body — is accepted and reads
  `(0, 0, 0)`: it is not a colour target. The body is.

The primitives live in `catia_mcp/colours.py` once, because `list_components`
needs the read side too and a second copy of those layouts is how the `GetShow`
index stayed wrong for a release.

### What the tools promise, and what they refuse to guess

* **Instance colour vs part colour, stated in every reply.** In an assembly a
  colour goes on the OCCURRENCE and lives in the CATProduct: two instances of one
  part carried (220, 30, 30) and (30, 120, 220) at once, both survived save +
  close + reopen, and the .CATPart still read its default. In a part it goes on
  the body and lives in the CATPart, inherited by every feature inside it — and a
  feature can carry its own on top of that.
* **The palette never wraps.** Past twelve parts the colours are generated by
  golden-angle hue, because two parts of one colour is the one outcome
  `catia_colorize_assembly` must not produce. The reply says how many were
  generated.
* **A geometrical set colours its contents.** A set's colour does not reach what
  is inside it — each element carries its own, the same asymmetry visibility has —
  so the descent is explicit and bounded at four levels.
* **Every node with a name, not the first one.** `Item(name)` returns the first
  match and says nothing about the rest (four `Datum_frame` in one tested part);
  colouring one while the reply says "coloured" is the defect 0.3.74 withdrew for
  hiding.
* A colour that does not take is reported, and a colour that was already there is
  reported as overwritten.

Refusals rather than silent no-ops: a Part document for `colorize_assembly` (it
names `catia_set_color`), an empty product (it names `catia_add_component`), a
missing target in a product (it lists the components), an unknown hex/name (it
lists the accepted forms), a part with no body.

### Verification

`scripts/b30_v0379_colour_*.py` are the probes: interface shape, instance vs
part storage, scope (body / feature / geoset), and the flag matrix that found the
display bug. `scripts/b30_v0379_audit.py` is acceptance through the tools —
**28/28** — and two of its checks are pixels, not properties: the palette colour
must be on screen after colouring and again after a reopen. The pixel comparison
is by HUE with a saturation floor, because comparing RGB distances "failed" a
perfectly coloured picture — `#E4572E` renders as `(181, 68, 36)` on a shaded
face.

`1266 → 1315 tests`, 127 → **130 tools**.

## [0.3.78] — 2026-11-08 · the sign my own audit could not see

Two reports: the B32 acceptance of 0.3.77 (a documentation item) and the B30
acceptance, which found six things — one of them in 0.3.77's own verification.

### N1 — `dir1_axis` was still wrong, and my audit was how it stayed wrong

0.3.77 fixed the AXIS and verified it by comparing `dimensions` before and after:
"x/y/z each grow only their own axis by exactly 200 mm". A **length delta cannot
see a sign** — a pattern that mirrors by 200 mm grows the same length — so a
reversed pattern passed 12/12. The acceptance measured the box ENDPOINTS and
found every label inverted: `axis x+` moved the copies to −X.

Measured again here, on endpoints, and the model is different from what 0.3.77
assumed (`scripts/b30_v0378_sign.py`):

```
slot 1 -> the plane's H axis, NEGATED     PlaneXY -> -X, PlaneYZ -> -Y, PlaneZX -> -Z
slot 2 -> the plane's V axis, NEGATED     PlaneXY -> -Y, PlaneYZ -> -Z, PlaneZX -> -X
```

So the two slots need different tables (`by_h` / `by_v`), and both need the
reverse flags flipped before `AddNewRectPattern` — the reply now says `axis x+`
and the copies really do go to +X. The default pair (no axis arguments) keeps
its geometry, and its sentence states the measured dirs: `dir1 (-Y), dir2 (-X)`.
The schema said `PlaneYZ -> X and PlaneZX -> Y` — two errors in one sentence, and
the third time that line has been rewritten (N6).

### N2 — two sketches with one name made every by-name tool ambiguous

A part ended up holding `草图.1 / 草图.3 / 草图.2 / 草图.4 / 草图.1 / 草图.2`.
CATIA numbers a new sketch from its own counter and does not check for a
conflict, and every downstream tool resolves BY NAME — loft sections, pad's
`feature_name`, `delete_feature`, `sketch_edit` — so a duplicate silently
re-points at the other object mid-session, and the drawing record (keyed
`document::name`) merged the two profiles, which is how a 4-line rectangle got
described as a 7-point spline.

* a new sketch whose name the PART already uses is renamed at creation
  (`草图.1#2`), and the reply says so. `Sketch.Name` is settable on B30 and
  CATIA keeps numbering from its own counter, so the check runs every time.
* `catia_list_features` reports `name_shared_by` per entry, plus
  `sketch_name_conflicts` and a note, for trees that already hold one.
* `catia_sketch_get_geometry` publishes `drawn_this_session_key` and, when the
  name is shared, a note that the record may describe the other sketch.

### N3 — the warning was cut off exactly where the advice was

`catia_run_plan` trimmed each step's result to 600 chars BEFORE deciding whether
it carried a warning, so a 735-char loft reply lost its `WARNING: ...` tail
entirely: the step looked clean and `step_warnings` — the machine-readable
channel the `summary_note` promises — was never written.

* warnings are detected on the **untrimmed** reply, and the warning text is kept
  (capped at 1500 chars) instead of the truncated head;
* `step_warnings` is **always present** under `summary=true`, empty or not.

### N4 — `catia_open_document` announced a password it did not open

CATIA can hand back the session's copy of a file whose identity is already
loaded, while showing a modal ("会话中已存在具有相同标识的文件"), and the reply
announced the requested path anyway. The opened document's `FullName` is now read
back and compared: a different file is a `DOCUMENT_IDENTITY_CONFLICT` (nothing
reloaded, nothing discarded), and the modal is dismissed so the next call is not
blocked. **Not reproduced on B30 with a byte-identical copy** — that opens
normally — so what this release verifies is the invariant (the reply names a file
that really is open at that path), not the conflict branch itself.

### N5 — P8's recursive descent was unreachable

`catia_gsd_create_geoset` had no `parent`, so no caller could build a set inside
a set — and 0.3.77's recursive visibility descent therefore could never run in
practice. `parent` now creates it inside the named set, and refuses by name when
the parent is missing.

### Also

* the solid loft's failure now carries `code="LOFT_REJECTED"`: it answered
  `STEP_EXCEPTION` before 0.3.77 and `COM_ERROR` after it, purely because the
  message was rewritten — a silent change for a caller branching on the code.
* **the B32 documentation item**: the README Requirements lists **two** known
  build differences now (the multi-section surface *and* the threaded hole), and
  `catia_hole`'s `threaded` description carries the same limit at the call site,
  which is where 0.3.59's rule puts it. Registering a limitation in the CHANGELOG
  is not a fix, and the README no longer claims the rest is build-agnostic.

`1244 → 1266 tests`. `scripts/b30_v0378_audit.py` — 17/17 on B30, and every
direction check now records which **endpoint** moved: x/y/z each move towards
their own positive axis, `reverse_dir1` moves the other way, `dir2_axis='y'`
lands on Y, a duplicate sketch name is renamed, `INNER` sits inside `OUTER`, a
plan's `step_warnings` carries the untruncated advice, and a rejected loft
answers `LOFT_REJECTED`.

## [0.3.77] — 2026-11-07 · eleven items from an 85 m frigate built out of a text file

The report came from a run that built a frigate from a natural-language
description in ~500 `catia_*` steps. Two items were **silent wrong geometry**,
and one of them had been carried as an "unreliable, check the bounding box"
WARNING since 2026-11-02 — a warning is not a fix.

### P3 — `dir1_axis` was one axis off, and now the table is the measurement

`catia_rect_pattern` mapped `x -> PlaneYZ`, `y -> PlaneZX`, `z -> PlaneXY` on
the assumption that "a datum plane's reference gives its normal". Measured on
B30 by patterning a 10x10x5 pad 3x1 at 100 mm and reading the body box after
each call:

```
PlaneYZ -> +Y      PlaneZX -> +Z      PlaneXY -> +X
```

A plane reference drives the plane's **own horizontal axis**, one axis past the
one the table assumed — which is exactly the "`dir1_axis='x'` moved the copies
along Y" the reporters kept hitting. The table is now `x -> XY, y -> YZ,
z -> ZX`, the warning is gone, and the reply states the axis instead of
hedging. The default pair (no axis arguments) is unchanged geometrically
(PlaneYZ, PlaneZX), but its sentence was wrong too and now says **dir1 = Y,
dir2 = X**, which is what it has always built. Anyone who wants X first should
pass `dir1_axis='x'`.

### P2 — a point-count mismatch is named instead of silently twisting the hull

Two closed splines of 59 and 60 points were lofted into a hull whose stern
bulged +49.8% (min y -10335 mm against a nominal -6900) while the tool answered
`ok:true`, printed a plausible 4039 m³ and raised no warning: CATIA couples
sections **by parameter**, so the sections were paired index by index.

`catia_solid_loft` now reads the drawing record (the only place a sketch's
point count exists — CATIA cannot give it back) and:

* prints each section's shape in every reply: `'草图.3' one closed curve, 180
  points; '草图.4' 4 curves (1 rectangle(s))`;
* **warns on a point-count mismatch**, naming both counts and the measured
  consequence, so a shape that cannot be seen from the volume is at least
  visible in the reply.

### P5 — the recovery path accepts the plane the creating path documents

A frame sketch could be created and then could not be **re-created**: the
outline record stores `base: "frame"` (the form the GSD side replays) and the
resolver reads `type`, so a rollback answered `Unknown plane type None` about a
plane type `catia_create_sketch` documents and supports. The frame is converted
on the way in now.

### P6 — `direction: "normal"` is the default side, not a pin

`catia_pocket` only flipped a no-effect cut when the caller had **not** named a
direction, so naming the default (`direction="normal"`) turned a flip into a
guaranteed failed round trip: measured on B30, a frame sketch whose material sat
on the far side answered `NO_MATERIAL` for `normal` and cut for `reverse`.
`normal` now flips like `catia_pad` always has, and says so
("the requested side had no material, so the cut was auto-flipped"). `reverse`
stays literal (0.3.5's rule) — but its `NO_MATERIAL` now carries the way back
("retry once with `direction='normal'`").

### P8 — hiding a geometrical set now reaches a set inside it

Descending one level was the 0.3.73 fix and it was not enough: a set holding
another set was skipped, and the reply said "hidden and 12 element(s) inside
it" while the bounding box still measured the wireframe. The descent is
recursive (bounded at four levels).

### P9 — a part that cannot be saved is closed again

`catia_new_part` with a non-ASCII file name raised `SAVE_FAILED` and left an
empty, pathless document open — which no assembly can reference and which a run
that ignores `ok:false` builds on for hundreds of steps. The empty part is
closed again, `modified` follows that (nothing is left modified), and the
`next_actions` say to create it under an ASCII name. Same for
`catia_new_product`.

### P4 / P10 / P7 / P1 / P11 — what was measured, what was not fixed

* **P4 (`through_all` + `both` removing nothing on a frame sketch) does not
  reproduce here**: the same combination cut 4000 mm³ from a 40x40x40 block
  under a frame sketch on B30. Since the reporter's workaround (an explicit
  depth) is measured to work, the `NO_MATERIAL` reply for a `through_all` cut
  now names it — "retry the same profile with `depth=..., direction='both'`" —
  instead of blaming the profile.
* **P10**: with P2's section facts, a refusal now separates the two cases. If a
  section holds several curves it says which one and how many; if none does, it
  says that too ("No section in this call was recorded as multi-element, so look
  at the second cause instead") rather than repeating a hint that does not fit.
* **P7** is documented, not added: `catia_pocket` cuts everything it passes
  through in the active body. The schema now says so and names the way to
  isolate a cut (own body + `catia_boolean`).
* **P1 (loft over a multi-element section) is a real limitation and stays one.**
  Measured: four separate lines are refused; the same four points as a closed
  spline build. Four ways to merge a sketch into one curve were tried and all
  failed on this build — a join of the sketch's 2D elements (no usable
  `AddNewJoin` methods through late binding), the `Sketch` object itself (type
  mismatch), and an `Extract` of the sketch (update fails). The error now names
  the offending section and its curve count instead of hinting.
* **P11 (steps referencing an earlier step's return value)** is not done: it is
  a new language for `catia_run_plan`, not a defect, and the reporter's 109-step
  plan ran with hard-coded sketch names.

`1224 → 1244 tests`. `scripts/b30_v0377_audit.py` — 12/12 on B30: `x`/`y`/`z`
each grow only their own axis by exactly 200 mm, `normal` flips and cuts, the
59-vs-60 loft warns with both counts, a 4-line section is named as 4 curves, and
a refused save leaves the session at 32 documents rather than 33.

## [0.3.76] — 2026-11-07 · the gap list as data, without changing the sentence

The last open item of the 2026-11-06 batch. Its third bullet asked for the full
loose-endpoint list in a structured field "rather than truncated in natural
language": on a six-arc outline the reply had been cut to `... (1242 chars)`,
so the coordinates needed to repair the profile were exactly the part that
disappeared. 0.3.71 had already moved the summary and the advice to the front
of the sentence (so a truncated reply keeps the actionable part) and 0.3.74 put
the coordinates last, but neither made the complete list *reachable*.

The pairing that used to build the sentence is now computed once in
`SketcherTools._profile_breaks()` and the sentence is derived from it, so the
text reply is character-for-character what it was. `catia_close_sketch` takes a
new **optional** `structured` argument:

```
catia_close_sketch {"structured": true}
  -> ok / code=SKETCH_CLOSED / message (the same sentence)
     data.breaks = {
       "closed": false, "endpoints": 8, "endpoints_loose": 2,
       "breaks": [{"from": [0.0, 0.0], "to": [0.0, 0.0002],
                   "gap_mm": 0.0002}],
       "unpaired": [], "smallest_gap_mm": 0.0002,
       "widest_gap_mm": 0.0002, "within_tolerance": 1,
       "tolerance_mm": 0.05, "endpoint_tolerance_mm": 0.0001,
       "measured_from": "..."}
```

`closed` has three states, not two: `true` (every endpoint matched), `false`
(the list says where), and **`null`** — no coordinates were recorded in this
session, i.e. a sketch reopened from disk whose points cannot be read back.
The last one matters: an empty echo is not a closed sketch, and a Boolean could
only have said `true` and quietly lied about a sketch nobody looked at. A gap
of 12 mm is still reported in the data but still does not raise the sentence's
WARNING: an intentionally open profile (a sweep guide) is not a defect, and
that distinction was settled in 0.3.71.

`effects.modified` follows whether this session actually drew geometry: a
reopen-and-close wrote nothing and does not claim it did.

**Default `false`.** Making the envelope the default would change the reply of
every existing caller from text to JSON, which is exactly the kind of
compatibility break this batch of reports kept finding. The schema documents
the flag, the description says how to ask for it, and an existing caller needs
to change nothing.

`1213 → 1224 tests` (11 new). `scripts/b30_v0376_breaks.py` measured on
V5-6R2020 B30: 14/14 — an open profile returns the full break with its
0.0002 mm gap, a closed one answers `closed: true` with no warning, the default
reply is still the plain sentence, and the pad on the closed profile still
gives 4000.0 mm³. The 19 documents that were open before the run were left
untouched and the active one put back in front.

## [0.3.75] — 2026-11-07 · the file name is refused in both directions

A measurement made while answering "should we build the ASCII-staging fallback
the 2026-11-07 report suggested". The answer is no, and the reason corrects
advice this package has been giving since 0.3.71.

**A non-ASCII file NAME cannot be opened either, only saved.** Measured on B30
(`scripts/b30_v0374_zh_copy.py`, plus an isolating run):

| step | result |
|---|---|
| `catia_save_as_copy` → `F:\…\中文目录\副本.CATPart` | the copy is written, 57 022 B |
| `Documents.Open` on that file | **REFUSED**, `DISP_E_EXCEPTION` |
| `Documents.Open` on an ASCII name, same folder | opened |

So this build's document layer is ANSI in **both** directions, and the copy the
fallback would produce is a file CATIA cannot read back. What makes the refusal
worse than an error message: it pops a modal **突发事件报告** window on the
automation thread, so the call does not just fail - the next tool call finds a
dialog in front (the reporter photographed exactly that, at
`F:\catia_probe_v0374\副本.CATPart`).

Which means four messages were telling callers to produce an unusable file:

    "save it to an ASCII path, then rename the file afterwards -
     the .CATPart does not care what it is called, only CATIA's SaveAs does"

That sentence is gone from `results.PathNotSupported`, `dialogs.save_as`,
`dialogs.save`, `catia_new_part` and `catia_new_product`. They now say: keep the
**file name** ASCII (the folder may be Chinese, that half still holds), and put
the Chinese wording in the **part number** - which is what the tree and the BOM
show - or in a parameter. A test scans the package for the old phrasing and fails
if it comes back.

**`catia_open_document` refuses a non-ASCII file name before CATIA sees it**, for
the same reason `save_as` refuses one: prevention is the only way to keep the
modal dialog off the worker thread. Verified on B30 - the call answers
`PATH_NOT_ASCII`, no document is opened, no dialog is left behind, and the
session still holds its 12 documents afterwards. The message names the
measurement and says the check is what to remove if a build ever accepts such a
name.

`1206 → 1213 tests`.

## [0.3.74] — 2026-11-07 · "activated it" was a guess, and a datum plane nobody could turn off

Two reports this round: a new one against 0.3.70 (two defects), and the re-check
appended to the 0.3.73 one, which had left three items at "未确认，仍需复现".
Every item below was reproduced on B30 before it was changed, except the one
described as not reproducing.

**`catia_open_document` reported an activation it never got.** For a file CATIA
already holds, the tool calls `Activate()` and answered "already open - **activated
it**". `Activate()` also returns without an error for a document that has **no
window of its own** — a part being edited in context as a component of an open
product — and leaves `ActiveDocument` where it was. So the caller was told the
switch had happened, the next tool answered `ActiveDocument 'Drawing1.CATDrawing'
exposes no 'Part'`, and `catia_activate_document` **refused the same part** with
`ACTIVATION_FAILED` in the same state: two tools, one fact, opposite answers
(reported 2026-11-07, 70-1 — four follow-up calls were rejected, all pointing back
at that sentence).

The read-back moved into one place (`_activate_or_refuse` / `_activation_refusal`)
that both tools now use, so the "already open" branch cannot succeed where the
other refuses.

**And the advice those tools printed could not work.** Both `ACTIVATION_FAILED`
route (b) and the `catia_list_documents` note said *"open it with
catia_open_document"* — which, while the product is open, takes the "already open"
branch and cannot give the part a window. The route now says what actually works:
measure it by name (`document=`), or close the product and open the part again.
The `DOCUMENT_NOT_FOUND` next action carried the same dead end and says the same
thing now.

**A CATDrawing was typed `Other`.** `catia_list_documents` decided the type by
trying `Part`, then `Product`, then giving up — and a drawing has neither, so it
landed on `Other`, the label this listing also uses for a `.CATfct` catalogue. A
drawing now answers `CATDrawing` (`DrawingDocument.Sheets` is the probe, and the
other two document types do not expose it) and the two can be told apart
(reported 2026-11-07, 70-2).

**The frame sketch's datum plane: visible, four of them with one name, and not
findable by name at all.** `create_sketch(plane={'type':'frame', …})` builds a
plane from three points and inserts all four **into the solid body** (a plane in a
geometrical set poisons the fillet on the pad built on it). Nothing hid them, so a
finished part carried a white diamond plus three crosses drawn over the solid —
the 2026-11-06 report read them as geometry defects and could not remove them:

* `set_visibility(kind='construction'/'sketch'/'datum_plane', show=false)`
  returned success and left the picture byte-identical — that walk covers sketches
  and the three origin planes, and these live in `body.HybridShapes`;
* hiding by name answered `ARGUMENT_REJECTED: No tree node named '平面.1'` —
  the by-name walk did not look in `body.HybridShapes` either, so the tool could
  not see features **this server had created**;
* and the name it would have needed was the wrong one anyway: every frame plane was
  called `Datum_frame`, so P04 of that build holds **four** features with one
  name, and `Collection.Item(name)` returns the first and says nothing about the
  rest.

Now: the plane gets a free name (`Datum_frame`, `Datum_frame.2`, …), the plane and
its three points are **hidden where they are created**, and the sketch reply names
them so `catia_set_visibility(name='Datum_frame', show=true)` brings one back. The
by-name walk covers hybrid shapes inside solid bodies, and `set_visibility` sets
**every** node that answers to the name and says how many others there were.

Measured on B30 (`scripts/b30_v0374_audit.py`, 15/15): after `create_sketch`
`GetShow()[1]` reads **1** for all four features; a 40×20 pad on that hidden plane
still builds **4000.0 mm3**; `set_visibility(name='Datum_frame', show=true)` reads
back **0**. On the reporter's own P04 (four same-named planes, read back one by
one): hide → `[1,1,1,1]`, show → `[0,0,0,0]`, reply "and 3 other tree node(s) that
carry the same name - all of them were set".

**The SaveAs message blamed the folder, and the folder is innocent.** 0.3.71 wrote
"the folder counts, not only the file name" from the 2026-11-06 report; the
package's own `PathNotSupported` docstring has said the opposite since
2026-10-31, so two messages disagreed about one limit. Measured on B30 in all four
combinations (`scripts/b30_v0374_paths.py`, same session, same document type):

| folder | file name | result |
|---|---|---|
| ASCII | ASCII | saved |
| ASCII | 中文 | **REFUSED** (DISP_E_EXCEPTION) |
| 中文 | ASCII | **saved** |
| 中文 | 中文 | **REFUSED** |

So the limit is the **file name**, exactly as the first measurement said; the
message in `tools/document.py` and the two `dialogs.py` next-actions were corrected
to match. The reporter's second step — "an ASCII name in the Chinese folder also
fails" — does not reproduce through this package either
(`scripts/b30_v0374_zh_save.py`: the same call answers "Document saved as:
…\中文目录\probe_ascii.CATPart"). Their first step, the silent one, was already
fixed in 0.3.71: `catia_new_part` now raises `SAVE_FAILED` instead of returning
`ok: true` with a sentence inside.

The report came back a second time with "evidence B" for the folder claim, so it
was measured one more time — `catia_new_part` with an ASCII name, in **their exact
path** (typo included), in a short Chinese folder, and in an ASCII control
(`scripts/b30_v0374_their_path.py`): **all three saved**, file on disk. That is
five controlled attempts against one unexplained observation, so the message no
longer asserts a cause it cannot reproduce: it states what was measured and tells
the caller to read the CATIA error it already carries in brackets ("if this name
IS ASCII, that is what to act on").

Two things the report asked for and got: `catia_new_product` is **aligned** with
`catia_new_part` — a Chinese file name answers `SAVE_FAILED`, `stage=execute`,
`modified=true`, and an ASCII name in a Chinese folder saves
(`scripts/b30_v0374_new_product.py`, 3/3) — and the refusal now quotes CATIA's own
wording for the case, `上述文件名无效` / "the above file name is invalid", which is
the same limit seen through the UI (the report's screenshot evidence A, matched by
this probe's DISP_E_EXCEPTION).

**A name holding an undecoded escape is now flagged.** `\u4e3b\u89c6\u56fe`
arrived as six literal characters, CATIA created a view with backslashes in its
name, and every later error echoed them back (reported 2026-11-07, observation 4).
The four view-creating tools now add a note naming the characters those codes
spell. Ordinary Windows paths (`F:\Users\…`) are not flagged — the match requires
the full `\uXXXX` shape.

**`close_sketch`'s gap warning was truncated where it mattered.** The coordinate
list came first, so a client cutting the message at ~1200 characters threw away
the only actionable part (the rounding-artefact advice). The summary and the
advice now come first, the coordinates last.

**Not done, and why.** `data.breaks[]` (the report's third suggestion) would change
`catia_close_sketch`'s reply from text to a JSON envelope for every caller — the
reordering above addresses the truncation without that. `catia_screenshot`'s
`width`/`height` descriptions already say ADVISORY and "the reply reports what was
written" (the round's first observation); a request that differs is ignored, not
scaled.

`1190 → 1206 tests`.

## [0.3.73] — 2026-11-07 · the last two open items from 2026-11-06

Both were left open on purpose in 0.3.71/0.3.72 and recorded as such; this closes
them. Nothing else in those four reports is still open.

**`matches_request` was a bit-equality test pretending to be a verification.**
The check was `deviation < 1e-6`, so a placement whose unit vectors came from a
spec table rounded to 4 decimals - deviation 1e-5…1e-4 **by construction** -
answered `ok: true` beside `matches_request: false`, 13 times in 25 correct
placements, with no threshold to compare against (reported 2026-11-06, P2-4).

`catia_set_component_transform` now takes `tolerance` (default **0.001 mm = 1
micron**, must be > 0) and publishes it in `verified.tolerance`. A batch hands
the same threshold to every entry and republishes it once, so one verdict rule
covers all 25 rows. Measured on B30 with a 30-degree row set rounded to 4
decimals: deviation **1.9052629e-05**, `matches_request: true`, no warning; the
same call with `tolerance: 1e-6` still answers `false` and says
"did not store the requested placement within 1e-06 mm (off by 1.91e-05 mm)".
The deviation is unchanged either way - only the verdict the caller asked for.

**`catia_set_visibility` refused a Product, so cleaning an assembly took a call
per part.** It began with `get_active_part()`, so on `ASM.CATProduct` it answered
`PRECONDITION_FAILED` "exposes no 'Part'" - the report's 11-part cleanup was 33
calls of activate / hide / save, each one moving the active document (reported
2026-11-06, P2-6).

On a Product it now walks the component tree (sub-assemblies included, depth 6),
takes **one entry per part** - a 70-instance assembly repeats a handful of
documents - and applies the change through **that part's own `Selection`**, so
the active document never moves. `kind=` and `name=` both work there; the reply
says how many of how many parts it touched and names them, and a name that exists
in no part is refused with that scope ("in any of the 2 part(s) of …") instead of
the part-only message. The single-part wording is unchanged.

Measured on B30 (2 parts, `GetShow` read back per part): `kind='construction'`
hides 2 sketches and 6 datum planes in 2 of 2 parts with the assembly still
active, both sketches read `1` (hidden); the same call with `show=true` reads
`0`; `name='RA_ONLY'`, a body in one part, answers "in 1 of 2 part(s)".
`GetShow()` answers a 2-tuple on this build and the flag is **[1]** - worth
knowing, because reading `[0]` returns 0 in both states and makes any check of
this look like it passed when it has not.

`1173 → 1190 tests`.

## [0.3.72] — 2026-11-06 · the assembly envelope, and a cache that ran too late

The 2026-11-06 report's P1-3 and P3-10, both about `catia_get_bounding_box` on a
Product. One of the three complaints was a **documentation** defect, which is why
it survived four releases of a working feature.

**`method='mesh'` had not been refused since 0.3.45 — the schema still said it
was.** The report quotes the sentence, and it is the sentence a caller reads
before deciding whether to try: `document`'s description ended
"(method='mesh' is refused for one, because a mesh box is per part)". Nobody
updated it when the refusal was removed, so the only official route to a precise
assembly envelope looked non-existent. Verified on B30 before changing the text:
`document='QA_ASM.CATProduct', method='mesh'` answers the exact envelope
x [-50, 220], y [-30, 65] — including a rotated instance, whose box exists only
because every mesh vertex is transformed rather than the local diagonal.

**`complete` and `bounds` answered different questions in the same reply.**
`complete: true` means "every instance got a box"; `bounds` said "lower bound:
each component's box came from its vertices". Both were true and together read as
a contradiction, which is exactly how the report read them. Two new fields say
what was missing:

| field | values | meaning |
|---|---|---|
| `exact` | true / false | no vertex sweep is involved and nothing was skipped |
| `bounds_code` | `mesh_chord` / `vertex_sweep` / `mixed` / `complete_failed` / `empty` | which way the numbers can be short |
| `complete_note` | text | `complete` is coverage, not accuracy |

Measured on the same product: `auto` returns x max **205** where the true
envelope is **220** — 15 mm, in the direction the report was checking — and now
answers `exact: false` / `bounds_code: "vertex_sweep"` instead of leaving the
reader to reconcile prose.

**The per-part cache was consulted too late to save anything.** The file-keyed
mesh cache has existed since 0.3.32, but the lookup sat inside
`_mesh_from_copy` — i.e. after `part.Update()` and after `_edited_in_context`.
On a part of an open assembly those two are **4.2 s of window switching**
(measured: `Activate()` 2.4 s, restore 1.8 s) around an export that takes 8-10 ms,
so a cache HIT still cost 4 s to avoid 0.6 ms. Every call paid it again:
8.9 s and 9.0 s for the same two-part product, twice in a row.

The lookup now runs before any COM call, and the gate is `Document.Saved`:

* `Saved: true` → the live part IS the file, so the file key describes the answer
  → return it with `mesh_cache: "reused"` and no export at all;
* `Saved: false` → the live part differs from its file → measure it, report
  `mesh_cache: "unsaved"`, and never answer it from that cache.

`part.Update()` is skipped when the document is clean (a clean document has
nothing pending, and `Update()` clears `Saved` — measured: it flips a freshly
reopened part from `True` to `False` while the file and the exported 3244 bytes
stay identical). An export of a clean part is then stored under its file, so the
next call over the same assembly is free.

Measured on the same three-instance product, reopened from disk: **32 938 ms →
184 ms**, both parts `reused` in 16 ms each, identical numbers. A part edited
without saving answers `unsaved` and reports the edit (x max 105, not the cached
65).

The `visit` callback — how `catia_check_surface` gets the STL itself — disables
the hit: it reads the file, and a cached answer has no file to hand it.

`1146 → 1173 tests`. Neither `exact` nor `bounds_code` is new information; the
numbers never changed. What changed is that the reply now says which of the two
questions it just answered.

## [0.3.71] — 2026-11-06 · the last two exemptions, and four replies that lied

Four reports arrived together against 0.3.70. Two are about the envelope; the
other two are about replies that state a cause the code never measured.

**P2-A — the `except` exemption housed nine lookups.** The rule was "a raise
inside `except` is re-reporting a CATIA failure". But the common pattern there is
translating a lookup miss into a sentence, and nine of them still answered
`COM_ERROR` / `execute` / `modified:null`:

`connection.active_document` ("No active document in CATIA"), six
`No <thing> named '…'` sites across Part Design / Knowledge / Drafting, and the
"smooth bore is not a design table" state. That first one is **every tool call of
a cold session**. All now `PRECONDITION_FAILED` / `ARGUMENT_REJECTED` / validate,
and the guard fails on any `except`-block raise whose message prints a list to
choose from.

**P2-B — seven `CodedError`s never declared a stage.** `DOCUMENT_NOT_FOUND`,
`DOCUMENT_NAME_AMBIGUOUS`, `SKETCH_NOT_FOUND` all said `execute`: "CATIA was asked
and failed" for a typo. They carry `stage="validate"` now, and a static test fails
on any `CodedError` whose code is in the validate family without it.

**The note told the wrong story.** `data.next_actions_note` said "they are about
the ARGUMENT this call used" on every refusal, including `PreconditionRejected`,
whose own next action says "this is a state, not a typo". The subject now comes
from the code (argument / state / index / name / server defect).

**`threaded=true` (B32): not supported on that build, and now it says so.**
Five failures across three reports, each leaving `孔.1` in the tree with no
geometry. The update failure now removes the feature again, reports
`FEATURE_INCOMPLETE` / `execute` with a **measured** `modified` (false when the
remove worked, true when it did not) and `rolled_back`, instead of
`COM_ERROR` / `modified:null` / "inspect the model". When the write itself is
refused the hole is a valid plain bore and the reply says exactly that.
**Recorded as a known B32 limitation**: this server cannot thread a hole through
`ThreadingMode` alone there; B30 reports `NO_MATERIAL` before the write, so the
failure cannot be reproduced here.

**`document=` no longer pays for a tensor it cannot return.** The route's own
`does_not_answer` has said `inertia_tensor` for releases, and the attempt plus the
"why" walked every open document: 11 ms with one open, 790 ms with three (B32
2026-11-06). `tensor_ms` is 0.0 now, and the reason is about the route instead of
a "focus refusal" that told the caller to activate a document that was already
active.

**`seam_hint` was popped and then added straight back.** `if boundary:` emptied
the bucket for a surface patch, and two lines later `if seam_hint:` put it back —
which is why a reply carried `skin_note` ("cross_wall is NOT reported on a
patch") beside "38 creases run THROUGH the wall". One `and not boundary`.

**`catia_close_sketch` called a plate with a hole self-intersecting.** The loop
check used bounding-box overlap, so a rectangle with an inscribed circle (and a
rectangle with a smaller rectangle) was reported as a self-intersection whose pad
then built the right solid. Containment is a HOLE; only partial intersection
warns. The 0.0002 mm gap text no longer asserts "CATIA still refuses the feature"
— this server cannot know that, and on the three parts measured the pad succeeded.

**Saving to a non-ASCII path stopped being a warning.** `catia_new_part` /
`catia_new_product` answered a successful-looking reply ("Created …") with the
failure buried in prose, so `catia_run_plan` marked the step done and the loss
surfaced at the last save (reported as the worst item of the round). They raise
`SAVE_FAILED` / `execute` / `modified:true` now, naming the ASCII workaround, and
`SAVE_FAILED`'s advice says "first save of a document whose path is non-ASCII"
instead of blaming a dialog.

Smaller, same reports: `radius_chord_mm` is published in the curvature blocks
(the note asked the caller to compare two radii and only one was there);
`catia_set_visibility` names the hidden parent set; `catia_add_component(count=N)`
lists every instance it created; a clockwise arc reports "from p1 … to p2 …
clockwise (stored as the reverse angles)" instead of only the stored form;
`catia_new_product` reports the name `document=` should use after SaveAs.

**Not in this release** (measured, not forgotten): `method='mesh'` for a Product
document and the systematic vertex-scan underestimate it causes;
`matches_request`'s 4-decimal tolerance; product-level `catia_set_visibility`;
the structured gap list from `close_sketch`. The first needs a per-part mesh cache
shared across instances, which is a design change rather than a fix.

B30, `scripts/b30_v0371_envelopes.py`, 16/16: cold start is
`PRECONDITION_FAILED` / validate / modified:false with no recovery;
`document:"NOPE"` is `DOCUMENT_NOT_FOUND` / validate; `tensor_ms` is 0.0 with
`not_on_this_route`; the plate still builds 8000.0 mm³.

1161 tests, 127 tools.

## [0.3.70] — 2026-11-06 · the core layer, where a bug looked like a COM failure

0.3.69 emptied `catia_mcp/tools/`: 169 sites, every one with a code. The same
scan over `catia_mcp/` — the package, not just its tools — still found **eleven**,
and they were the ones a caller is least able to interpret:

| Site | Was | Now |
|---|---|---|
| `server.__init__` duplicate tool | `ValueError` | `INTERNAL_ERROR` / `internal` |
| `guard.run` unknown operation | `ValueError` | same |
| `regime.describe` invented route | `ValueError` | same |
| `topo_search._enumerate_cells` "unreachable" | `RuntimeError` | same |
| `arguments.alias_properties` no names | `ValueError` | same |
| `connection.connect` no pywin32 | `RuntimeError` | `DEPENDENCY_MISSING` / `connect` |
| `connection._interface` no Part behind the document | `RuntimeError` | `PRECONDITION_FAILED` / `validate` |
| `topo_search.topology_reference(s)` no solid shape | `RuntimeError` | `PRECONDITION_FAILED` / `validate` |
| `dialogs.save_as` / `dialogs.save` after 6 attempts | `RuntimeError` | `SAVE_FAILED` / `execute` |

**A fourth stage, `internal`.** "Duplicate tool: X" is not an argument the caller
got wrong and it is not CATIA refusing anything — it is this package
contradicting its own tables, and telling the caller to inspect the model for it
is worse than useless. `server._execute_tool` treats `internal` like `connect`
and `validate`: `modified:false`, no `recovery` block, and the next action is
"report the tool and this message".

Two of the eleven were not defects at all. "The active document exposes no
'Part'" and "the active body has no solid shape yet" are **states**, and a state
is fixed by opening or building something — not by changing an argument, and not
by reading a COM error. They are `PreconditionRejected` now, the class 0.3.69
added for exactly this.

**The guard covers the package now.** `scan_bare_raises()` walks
`catia_mcp/**.py` instead of `catia_mcp/tools/*.py`, so the next core-layer
`raise RuntimeError` fails CI the same way a tool's would. Zero left.

`InternalError` subclasses `ValueError` like the other refusals, because
`guard.run("format_hard_disk")` and `describe(route="probe")` have been asserted
with `pytest.raises(ValueError)` for several releases, and an operation name that
is not in the table IS a value problem — just one only this package can cause.

B30, `scripts/b30_v0370_core_envelopes.py`, 20/20: `catia_list_components` on a
Part answers `PRECONDITION_FAILED` / `validate` / `modified:false`; `catia_pad`
with a drawing active answers the same about the missing Part; an injected
internal defect answers `INTERNAL_ERROR` / `internal` with no recovery block; and
a 40 × 20 × 8 pad still builds at 6400.0 mm³.

1146 tests, 127 tools.

## [0.3.69] — 2026-11-06 · every refusal has a code, and the register is gone

0.3.68 converted twenty raise sites and registered the other 81 in
`tests/argument_rejection_baseline.json`. That register was the wrong shape of
fix twice over: it made "unfixed" a state somebody could add to, and the scan
that fed it matched **words** — "must", "unknown", "requires", "out of range" —
so it never saw `"Pass either 'points' or 'element', not both"` or `"No active
sketch"`, which are refusals too.

**169 sites, 0 left.** The number went UP from 81 because the measurement was
incomplete, not because new problems appeared: 88 bare raises were invisible to
the vocabulary scan, and the four that were neither argument nor state (a CATIA
result that came back wrong) needed a fourth answer rather than a code of their
own invention.

**Three refusal classes**, because the caller's fix differs:

| Class | Code | Means |
|---|---|---|
| `ArgumentRejected` | `ARGUMENT_REJECTED` | a typo: change the value |
| `PreconditionRejected` (new) | `PRECONDITION_FAILED` | the model is not in that state; changing the argument will not help |
| `ArgumentOutOfRange` | `ARGUMENT_OUT_OF_RANGE` | enumerate first, the number is in the reply |

All three carry `stage:"validate"` and `modified:false`, and all three subclass
`ValueError` — 80+ existing handlers and tests catch that type, and moving the
raises must not break them.

A failure that really is CATIA's answer keeps `stage:"execute"` and stops being
`COM_ERROR`: `COMPONENT_NOT_ADDED`, `CALL_ABANDONED`, `CLOSE_NOT_CONFIRMED`,
`ACTIVATION_FAILED`, `DRAW_FAILED`, `VIEW_LINK_LOST`, `NO_VISIBLE_GEOMETRY`,
`COM_RESULT_UNEXPECTED`, `FEATURE_INCOMPLETE`, `FEATURE_REJECTED`,
`DELETE_NOT_CONFIRMED`, `INTERNAL_ERROR`.

**The guard is structural now.** A raise inside an `except` block re-wraps a
failure CATIA produced (execute stage, nothing for the caller to fix); a raise
anywhere else is a decision the tool made, and a decision carries a code. The
baseline file is deleted — there is nothing left to register, and no list to grow.

**A `NameError` wearing an envelope.** `sketcher` and `document` raised
`PreconditionRejected` before importing it; the caller got `COM_ERROR` /
`execute` / `modified:null` with the message `'PreconditionRejected' is not
defined`. pytest stayed green because no test walked those two paths — the B30
acceptance script found it on the first run. Added
`test_every_class_a_tool_raises_is_reachable_from_that_module`, which parses the
package and fails on any raise whose class is not imported in that module.

B30, `scripts/b30_v0369_envelopes.py`, 37/37: the three classes each answer with
their own code, `validate`, `modified:false`, no `recovery`, one next action and
no "inspect the CATIA model"; five refusals leave the volume at 115 200.0 mm³ and
the document count at 1; a second pad still builds (117 713.3 mm³) and a GSD point
and translate behave, so the sweep did not break the ordinary path.

1140 tests, 127 tools.

## [0.3.68] — 2026-11-05 · the refusal envelope, which the new modules never got

Reported 2026-11-05, P1. `catia_fillet {radius:3, edge_name:"NO_SUCH_EDGE"}`
answered `COM_ERROR` / `failure_stage: execute` / `modified: null`, with a
`recovery` block and the "check in_work_object" paragraph — on a call that never
touched CATIA. That exact call is **row three of the 0.3.43 fix table**: the
release that introduced the envelope missed its own example, and both modules
written since (Knowledge 0.3.63, Drafting 0.3.64–0.3.66) started from the old
shape. The report counts 104 uncoded raise sites whose message is about a
parameter, against 48 coded ones.

**The server-layer inference was tried and reverted the same hour.** The obvious
fix — treat a bare `ValueError`/`TypeError`/`KeyError` as a validate-stage
argument refusal — broke `test_server_runtime` immediately: it raises
`ValueError("Wrong sketch")` as its stand-in for an ordinary failure, and the
inference reported that as `ARGUMENT_REJECTED` with `modified: false`. A
**claimed fact about a model nobody had read**. A Python type is not evidence
that a tool only looked at its arguments, so the envelope stays something the
raise site *declares*. That decision is recorded in `server.py` where the note
would otherwise have been, because "why not just check the type" is the first
question the next reader will ask.

**What is actually fixed**

| Site | Was | Now |
|---|---|---|
| `_parse_edge_spec` (part_design) | `ValueError` → COM_ERROR | `ArgumentRejected`, next action points at `catia_list_edges` |
| `circ_pattern` count 0 (×2), `shell` walls, `set_part_number ""` | named in the report as leaks | `ArgumentRejected` |
| Drafting: paper, orientation, margins, label keys, block size, plane, dimension pairing, face format, section, detail, table, direction | 13 sites | `ArgumentRejected` |
| `catia_create_parameter` unknown type, non-numeric value | `ValueError` | `ArgumentRejected` |

`ArgumentRejected` is now a `ValueError` as well as a `CodedError` (like
`ComponentNotFound`), so the tool code and tests that have caught that type for
years keep working while the envelope gains its code.

**Schema took what schema can express.** `language` is an enum
(`zh`/`en`/`zh-CN`/`cn`/`chinese`/`中文`/`en-US`/`english`/`英文`), `margin` and
`margin_left` are `exclusiveMinimum: 0`, `title_block.width/.height` likewise.
Those four frame refusals now never reach the tool, which is why the matrix test
below runs **offline**.

**The guard, which is the part that keeps it fixed.** `tests/
test_argument_envelopes.py` does three things:

1. A 9-case matrix through `_execute_tool` asserting the validate shape
   (ok false, `failure_stage: validate`, `modified: false`, no `recovery`, no
   "inspect the CATIA model", next actions present) for every refusal the fix
   touched, including all four of the report's drawing cases.
2. A static scan: every bare `raise ValueError/RuntimeError/TypeError/KeyError`
   whose message talks about an argument and which is **not** inside an `except`
   block must be in `tests/argument_rejection_baseline.json`. 81 sites are
   registered there as the honest current state; a NEW one fails CI with the
   message and the fix. The count can only go down — a site that disappears
   fails too, so the register cannot rot.
3. The named call sites, called directly, plus a stub `Parameters` proving
   `catia_create_parameter` creates nothing before it converts.

**P2 — a failed call that wrote the model.** `catia_create_parameter{value:"abc"}`
answered a failure and left `LEN366B = 0` in the parameter tree, because the old
order was `CreateDimension(...)` **then** `float(value)`. Values are converted
before anything is created now; if CATIA still refuses the assignment after
creation, the parameter is removed again and the reply says which of the two
happened (`rolled_back`). Measured on B30 2026-11-05: the parameter list is
byte-identical before and after the failed call.

**P3 — one mistake, two codes.** A step argument the tool does not declare
answered `INVALID_PLAN` inside a plan and `UNKNOWN_ARGUMENT` on its bare call.
The plan keeps its own code (a plan-level refusal is a different fact) and now
carries `data.problem_code: "UNKNOWN_ARGUMENT"`, so a caller branching on `code`
does not need two paths.

**On the test count the report flagged.** 0.3.65's CHANGELOG says 1083 tests
because that is what 0.3.65 shipped; 0.3.66 added 17 (1100) and 0.3.68 adds 30
(1130). Each entry states its own release's number rather than being rewritten
later — the `--collect-only` figure is the one CI checks.

Verified on B30 through the real server envelope (`scripts/b30_v0368_envelopes.py`,
24/24): six refusals all validate / not modified / no recovery / next actions,
volume unchanged across all six, no orphan parameter, plan and bare call agreeing.

1130 tests, 127 tools, and 81 registered sites still to migrate.

## [0.3.67] — 2026-11-05 · the smoke script checked 108 of 127, and said so only outside CI

Reported 2026-11-05 (B32, v0.3.66), P1. Two commands, two answers:

```
python tests/test_server.py   -> "Mismatch: 108 tools defined but 127 in router", exit 1
pytest tests/test_server.py   -> 3 passed
```

Both were right. `test_imports()` and `_collect_tool_definitions()` each held a
**hand-written list of nine modules**; `knowledge.py` (0.3.63, 6 tools) and
`drawing.py` (0.3.64, 13 tools) were registered by the server and validated by
nothing. Nineteen tools had never been through the name/description/
`inputSchema.type`/duplicate/prefix assertions — 15 % of the guard's nominal
coverage, and neither `pytest` nor CI would have noticed a bad schema in them.
The equality assert lived only in `main()`, so the strong check was the one
CI does not run — the same "one command, one number" failure 0.3.53 fixed,
reappearing at the module dimension.

**All three fixes, not just the one that turns the light green**

- **Root cause**: `_collect_tool_definitions()` now walks `server._tool_modules`
  — the same list `_tool_router` is built from. A module added to the server can
  no longer be missing from the scan, because there is no second list to forget.
- **Imports**: `_import_sweep()` discovers every `.py` under `catia_mcp.tools`
  with `pkgutil.iter_modules`, instead of importing nine names.
- **Recurrence**: `_check_tools_match_router()` is one function used by both
  `main()` and the new `test_tool_definitions_match_the_router`, so
  `python -m pytest tests -q` now runs the equality assert too. `tests/
  test_reported_issues_2026_11_05_v0367.py` pins the fix from the side that
  keeps it fixed: fake servers with a missing description, a non-object schema,
  a duplicate name, a missing prefix, a ghost tool in the router and a tool
  missing from it. A test that only counted 127 would pass again the day
  someone pastes a new list in.

Verified after the fix: `ALL TESTS PASSED — 127 tools ready`, exit 0, and the
scan now prints Knowledge: 6 / Drafting: 13 alongside the other nine.

**P3 — a document about stale numbers whose own numbers were stale.**
`docs/upstream-diff.md` said "currently 108 tools, 951 test functions / 1020
collected" (0.3.62 figures) and told readers to update `FORK.md`, whose
"98 → 96" and "# 72 passed" were 0.3.5-era. Both updated. The FORK.md test
command now runs the full suite and **deliberately states no passed count** —
a hard-coded number has been wrong twice, so the third time it is not written.
The count was 72 → 31 over five releases, which is exactly how a stale number
stops being harmless.

**The two suggestions from the 0.3.60 report, open for three releases**

- *Is copy-mode explicit?* It is: both `HybridShapeRotate` and
  `HybridShapeTranslate` expose `SetCreationMode` / `GetCreationMode`. Measured
  on B30 2026-11-05, one part per condition: a fresh rotate reads mode 1,
  `SetCreationMode(0)` reads back as **2**, modes 1 and 2 read back as 1, and
  in every case the source line is still in the geometrical set
  (`scripts/b30_v0367_creation_mode.py`, `..._translate.py`). So no mode
  consumes the original and **nothing is set**: hard-coding a value whose enum
  the type library does not name would be inventing a constant. The finding is
  in both tool descriptions with its date, so it is not re-investigated a
  fourth time.
- *Two names for one count.* `non_manifold_edges` (whole mesh) and
  `excluded.ambiguous_edges` (curvature pass, region-limited) are one rule at
  two scopes. They now point at each other in the `catia_check_surface`
  description and in the report's `non_manifold_note` / `region_note`.

1113 tests, 127 tools.

## [0.3.66] — 2026-11-05 · the sheet furniture speaks Chinese by default

The user asked why their drawing came out covered in English. Nothing about that
came from CATIA: the field labels were hard-coded in `_add_frame`, and every
default view name ("Front View", "right view", "section view") was English too.
Chinese was never a font problem — CATIA's default drafting font `SICH` renders
it, verified by writing 材料/图号/比例/制图/审核 into table cells, exporting a
PDF and looking at it (`scripts/b30_v0366_zh_font.py`). 127 tools, unchanged.

**What is Chinese now**

- Title-block labels: 材料 / 比例 / 制图 / 日期 / 审核 / 张次 (was MATERIAL /
  SCALE / DRAWN / DATE / CHECKED / SHEET).
- Default view names: 主视图, 右视图 / 左视图 / 俯视图 / 仰视图 / 后视图,
  剖视图, 局部视图. A view's `Name` is what gets printed under it, so this is
  visible output, not just an API handle. Chinese names work as handles too —
  `catia_drawing_projection_view {"parent_view": "主视图"}` resolves by name on
  B30 (10/10 checks in `scripts/b30_v0366_zh_accept.py`).

**Two escape hatches, because a Chinese sheet is not always wanted**

- `language: "zh" | "en"` — ISO-wording sheets are one argument away. Aliases
  `zh-CN` / `cn` / `中文` / `chinese` normalise to Chinese.
- `labels: {"checked": "校对", "sheet": "SHEET NO."}` — overrides one field
  without flipping the whole block; takes precedence over `language`.

Your own strings (title, material, drawn_by, notes, footer) are never
translated. An unknown `language` or label key is refused **before** the border
is drawn, and the acceptance script asserts the Background view element count is
unchanged after the refusal — the same rule the oversized-block check follows.
The reply now states which language the labels came out in.

**Font: measured, and deliberately not touched.** Both `DrawingText.SetFontName`
and `DrawingText.TextProperties.FontName` accept a Windows font name and read it
back (`宋体`, `FangSong`, `SimHei`, `Arial` all "ok"), but **the exported PDF
renders every one of them in SICH**. Four lines set to four different fonts came
out identical (`scripts/b30_v0366_font_faces.py`). So the odd glyph is not
something this server sets: `SICH` is the ISO single-stroke font, and its digit
`1` looks like `н`, which is why `1:1` reads as `1|1` and `0.05` as `0.05` with
a hooked five. Changing it means changing the Drafting **standard** in CATIA,
not calling a COM setter — nothing here pretends otherwise.

## [0.3.65] — 2026-11-05 · the frame, which was not where the numbers said

Upstream's drafting module ends with "frame/title-block generators are the next
step". They exist now: `catia_drawing_set_sheet` and `catia_drawing_add_frame`.
127 tools.

**A new drawing is not A3.** It comes up as `catPaperUser` (13) — an oversized
custom sheet — and `GetPaperWidth()` **raises** on it (`方法 GetPaperWidth 失败`)
until a real ISO size is set. So the first thing a frame has to do is establish
the paper, and the first thing the tool has to survive is a sheet whose size
CATIA will not state. `catPaperSize` also names Letter, Legal and A..F; writing
any of them raises too (values 0, 1 and 7-12, measured), so only A0=2 … A4=6 are
offered, and the refusal says why. `Orientation = 2` (best fit) is accepted and
silently reads back as landscape.

**`Tables.Add(x, y)` anchors the TOP-left corner and the block grows DOWN.**
Passing the bottom margin put the whole title block below the sheet — visible in
the exported PDF, invisible in the reply, which printed a position and 6 cells
filled. The block now sits at `y0 + height` and is flush with the border.

**A refused call used to draw first.** The block-size check ran after the border
went down, so an oversized title block left four stray lines behind (Background
view: 5 elements → 9). Every number is now resolved before anything touches the
sheet, and the acceptance script asserts the element count is unchanged after a
refusal.

The border is ISO 5457 (20 mm filing margin, 10 mm elsewhere). The title block is
a **real table**, 8 columns × 5 rows merged into title / drawing number /
material / scale / drawn / date / checked / sheet / footer, so it stays editable
in CATIA afterwards (`SetCellString`, `SetCellAlignment`, `MergeCells`,
`SetRowSize` all confirmed). Notes are placed above it, anchored bottom-left.

Two things are deliberately not done: **zone markings and the ISO corner grid**
are not drawn, and the tool does **not** move views — it reports the drawing area
(`x 20..410, y 10..287`) instead, because a projection placed at x=20 landed on
the border in the A3 run and moving the caller's views would be worse than
telling them where the border is.

1 083 tests, 16 of them for this.

## [0.3.64] — 2026-11-05 · drafting, which could not work here at all

Upstream's eleven Drafting tools were the last module this fork had dropped. They
are in, and the port is a rewrite of two paths because **face-driven projection
could not work on this machine** and neither could hand dimensioning. 125 tools.

**`"Topology.Face,sel"` is an English query.** A Chinese CATIA raises a bare
`方法 Search 失败` for it and answers `拓扑.面,sel` with the six faces of the same
plate. Upstream's own note says "field-proven on V5R20" — true, on an English
install. This fork already had the localized fallback in `topo_search`; the
drafting module just did not use it. Its face indices were also the last FEATURE's
rather than the body's, so `Face.3` meant different geometry to `add_view` and to
`catia_list_faces`. Both fixed by resolving through `topology_cells`.

**A view's `GeometricElements` item 1 is the absolute axis.** Exactly as in a
sketch — the same defect fixed for `catia_sketch_constraint` in 0.3.62, repeated
in a new module. `element_index_1: 1` reached `Dimensions.Add` and CATIA answered
`方法 Add 失败`, naming neither the axis nor the index. Both slots refuse it now.

**`Dimensions.Add` failures are usually the geometry, not the call.** Measured
before writing any fix: two parallel lines give a distance (0 → 1, 1 → 2), while a
horizontal line and a vertical one raise the same bare error, and a radius on a
line does too. The reply explains which pairings work instead of forwarding COM.

**`add_view` demanded `part_name` whenever two parts were open** — including when
the caller had just built one of them and CATIA had named it `Part1.CATPart`. The
connection remembers the last part it created or opened, and that is used when the
name is ambiguous. An explicit `part_name` still wins.

Measured working, unchanged: drawing creation, plane-driven generative view (0.3 s
for a 60×40×10 plate), projection with the sheet's first-angle layout, section
view with hatching, circular detail, text, filled tables, and `GenerateDimensions`
producing one `DimStatus 7` (3d_driven) radius from one sketch constraint — and
zero where the profile carries no constraint, which the note now says instead of
pointing at a `length` constraint that does not exist.

Two limits recorded rather than worked around: a generative view cannot be
hand-dimensioned at all (its curves are not addressable through automation), and
**`Face.N` is session-scoped** — the same plate gave its hole's cylinder at
`Face.1` in one build and `Face.7` in another.

1 067 tests. Probes kept: `scripts/b30_v0364_drawing_two.py` (what Search and Dimensions.Add
really do), `_fix.py` (GetPlane via topology_cells), `_accept.py` (19/19).

## [0.3.63] — 2026-11-05 · knowledge came back, after being measured

Upstream's five Knowledgeware tools were dropped when this fork was cut. They are
back — but not as a copy. Each attribute name was exercised on B30 first, and
**four of them did not behave as written**. That makes 114 tools.

**A design table could be created and never applied.** Upstream calls
`ConfigurationName`, `Configurations` and `NumberOfConfigurations`. The
DesignTable interface — 52 members, read out of its own type library — has none of
those. What it has is:

```
Configuration    (get AND put)      ConfigurationsNb     ColumnsNb
Activate         Deactivate         Activated            Synchronize
```

So the property upstream wanted is `Configuration`, it is writable, and writing
`2` on a two-row sheet did move the part: LEN 20 → 30, REAL 3.5 → 4.5 (measured
2026-11-05). `catia_apply_design_table` is the sixth tool here because without it
a design table is a file association a human has to activate by hand.

**A length cell with no unit is read in METRES.** A sheet row reading `30` set a
20 mm parameter to **30000 mm**; `30mm` and `0.03m` both gave 30. A product family
built from a plain Excel column would come out a thousand times too large and
every reply would still say success. Both the create and the apply reply carry the
rule now.

**`bool("false")` is True**, so the boolean parameter type inverted every false
that arrived as text. `_as_bool` parses true/false/1/0/yes/no/on/off and refuses
text it does not understand instead of guessing.

**A feature's own dimension is named in the build's language.** A pad's height on
this Chinese B30 is `零件几何体\凸台.1\第一限制\长度`, not
`PartBody\Pad.1\FirstLimit\Length` — so upstream's own docstring example is not
findable here. The failure now lists the parameter names that end the same way,
and the reply points at `catia_get_parameters` for the exact one.

**A parameter a design table is associated with can no longer be re-valued** —
`ValuateFromString` fails with a bare COM error. The tool says which table owns it
and points at `catia_apply_design_table`.

What upstream got right, and is kept: a relation's `Value` **is** its expression
(CATIA rewrites it to full parameter paths — measured), `AddAssociation(parameter,
column)` takes them in that order, and a length has to go through
`ValuateFromString` rather than a bare `.Value` assignment.

## [0.3.62] — 2026-11-05 · two numbers that came from comments, not from CATIA

Checked the two real upstream commits (`f9751a1`, `b59a95b` — both field-verified
on V5-6R2020 by @Hemir95) against this fork. Six of their eight claims were
already covered here, sometimes more thoroughly; one was a live defect of ours,
and one turned into a second defect while being fixed.

**Every "threaded" hole since 0.3.0 was smooth.** `catia_hole` wrote
`hole.ThreadingMode = 1  # catThreaded`. The comment was the source; CATIA's own
type library, read out of the Hole interface on B30, says otherwise:

```
ENUM CatHoleThreadingMode
  catThreadedHoleThreading = 0
  catSmoothHoleThreading   = 1
```

Nothing caught it because **1 is also what a hole in a fresh part already
carries** — the write was a no-op on a property nothing read back, and both values
update without complaint. Feature names do not differ either (both are `孔.1`).

Measured while fixing it, a second trap upstream does not mention: **a hole
inherits the threading mode of the hole before it in the same part.** Three holes
built in a row read 0 / 0 / 0 after the first was threaded, and the two plain ones
had never been touched. So `threaded: false` has to be written too — "leave it
alone" keeps the previous bore's thread. Both holes are now explicit, the mode is
set **after** the first update (threading a hole that has not materialized breaks
the rebuild), and the reply says THREADED when it took.

**`geometry_index_1: 1` was the sketch's absolute axis.** `GeometricElements`
reads item 1 = `绝对轴`, item 2 = the first line drawn. The constraint path passed
the index straight through, so the natural reading of "my first line" produced
CATIA's bare `方法 AddMonoEltCst 失败` — naming neither the axis nor the index. The
delete path had refused index 1 for releases; the constraint path had not. Now the
listing marks `absolute_axis: true` on that entry, and both slots refuse it with
the index that would have worked.

**Checked and NOT adopted**, because the measurement did not support the claim on
this build:

- SPA `Measurable` scalars re-wrapped in `win32com.client.Dispatch` "so Volume and
  Area read correctly": on a 20 mm cube whose values are exact, raw and re-wrapped
  both read **8000.0000 mm³ and 2400.0000 mm²**. Adding the wrap to make two code
  paths look alike would risk an object that already works.
- `fix` constraints forced to `ReferenceType = 1`: a fresh fix reads 0, setting 1
  and back both read back fine, and there is no `CatConstraintReferenceType` enum
  in that library to say what either value means. Nothing written.
- `Mode = 0` before assigning `Dimension.Value`: a new constraint already reads 0,
  and `CatConstraintMode` is 0 = driving, 1 = driven. Nothing written.

Also confirmed by reading the enum, not by trusting the comment block: this
project's `_CST_*` constants are right throughout (Reference 0, Distance 1,
Length 5, Angle 6, Horizontality 10, Perpendicularity 11, Verticality 13,
Radius 14).

## [0.3.61] — 2026-11-04 · a verdict that contradicted the model it measured

Two reports on 0.3.60, both about one failure mode from different ends: a number
the mesh cannot support, quoted as geometry. Reproduced on B30 with this
project's own delivered bottle base, which is a 0.3 mm surface CATIA thickened
successfully.

**The verdict said "cannot be built" about a surface that had just been built.**
`check_surface(thickness=0.3)` on that solid: 103 edges below 0.3 mm, the tightest
a **0.0888 mm radius across a 3.3218 mm edge** — 2.7 % of its own length, with
7.16° of fold, which is a bend of about 27 mm, not 0.09. The reply's own `limits`
string has said since 0.3.51 that "a radius below the edge length is smaller than
this mesh can measure, not a measured value". Nothing acted on it; the reporter
found the same at 0.0141 mm across 2.2146 mm (0.6 %).

Now it acts. Edges whose radius is under a **tenth** of their own length go to
`excluded.unresolvable_edges`, out of the ranking and out of the verdict, and the
verdict is decided by the **5th percentile** instead of one edge: a minimum is a
single triangle, a verdict is about a surface. Same solid after: min 0.1412,
p5 1.326, 49 edges below 0.3 → **INCONCLUSIVE**, with the worst edge's
`radius_over_edge` published so the caller can see why. A r=1 tube against a 5 mm
offset still says "cannot be built", because there every edge agrees.

The tenth, rather than "below the edge length", is an order-of-magnitude
judgement and it is documented as one: it has to pass a cylinder's seam-direction
edge (L 30, R 10, L/R = 3 — the edge runs where there is no curvature, and its
reading is the same one the ring edges give) while dropping L/R = 37 and 157. A
first draft used radius < edge length and threw away every cylinder; the test
that caught it is in the suite.

A second rule was written, measured and **removed**: comparing the circumcentre
radius with L/(2 sin(f/2)) and dropping disagreements beyond 4×. On the same
solid it excluded 3388 of 9411 edges and changed neither the minimum (0.1412
either way) nor the count below the offset (49 either way). A rule that removes a
third of the evidence and moves no conclusion is a rule that gets quoted later as
if it did something.

**`thick_surface` now retries once by itself.** The operator is session-sensitive
the way the loft is — reported 2026-11-04: a 0.3 mm thickening failed on the last
step of a 13-step plan, succeeded when called alone, and succeeded again with the
whole tree visible, same document, same session, same numbers. One failure is not
evidence about the geometry; two are. The reply says so when the retry is what
worked, and the second failure's message states that it already retried.

**Its diagnosis was reading the wrong mesh and prescribing from it.** The measured
radius came from the document's whole visible geometry — nine overlapping lofts
plus a skirt in the report — while the element being thickened was one of them.
The message now carries a SCOPE line naming how many elements the mesh covered,
and a tight reading that sits on an open border gets a **conditional**
prescription ("IF THE BEND IS REAL: widen… / IF IT IS THE BORDER: nothing in the
model needs changing") instead of a flat "keep the total below 0.079 mm".

**An export with nothing visible writes 37 bytes and reports success.** Measured
on B30 too, and reproduced: every GSD element hidden, `catia_export` returns ok,
the STL holds 0 triangles. The empty file is now deleted and the call refuses,
after the export rather than before it — `HybridShape.Visible` is not readable
through automation at all (`AttributeError: Item.Visible`), so a pre-check would
have to spend one selection round trip per element. The same size check ends the
misdiagnosis in `check_surface`, where an empty mesh used to be reported as "the
part is loaded inside an assembly and has no window of its own" — a different
failure with advice that cannot help. It has its own exception now
(`EmptyMesh`) and is re-raised rather than wrapped.

**`catia_export` hung on an existing target.** ExportData runs CATIA's file-alert
path, so exporting over a file raised a modal "要覆盖它吗?" that nothing on the
automation thread can answer. `measurement._export_stl` has switched
`DisplayFileAlerts` off since 0.3.23; this tool never did. Found by hanging on it.

**Two smaller ones.** `catia_gsd_revolve` takes `axis='z'` like rotate does — it
used to answer "Element 'z' not found in ... searched 12 tree name(s)", which
reads like a data problem rather than a parameter one. And the plane aliases are
in the **schema** now: 0.3.60's CHANGELOG said "all three answer to all three"
while `required: [support_plane]` made two of them unreachable, because a client
validates before the server can normalise. The canonical name left `required`,
the alias list went into `properties`, and the server answers a missing one with
all three spellings named.

Measured: `tensor_ms` on a part with no product open **3103.8 ms → 42.0 ms**, by
asking whether any Product document is open before walking every assembly to
explain a tensor that was never available. 1006 offline tests.

## [0.3.60] — 2026-11-04 · a surface that could not be moved

No acceptance report this time. These five came out of building the five-petal
bottle base, in the order they cost time, and the first one changed the shape of
the build rather than just costing minutes.

**GSD had no way to move anything.** A five-lobe base is one lobe plus four
rotations of 72°, and the only transform in the tool set was
`catia_gsd_symmetry` (mirror). `catia_circ_pattern` is a Part Design feature and
wants a solid, so the lobe was rebuilt five times, once per angular position -
four extra constructions of identical geometry, and positions that could not be
changed afterwards without doing it again. `AddNewRotate` had been in the
typelib the whole time. `catia_gsd_rotate` and `catia_gsd_translate` now exist.
Measured on B30 2026-11-04: a cylinder whose axis sits at (20,0) rotated +90°
about z lands at (0,20) — counter-clockwise by the right-hand rule, original
kept — and a cylinder spanning z 0..20 translated 30 along +z spans 30..50 and
no longer meets z=0. `axis` takes 'x'/'y'/'z' (built as a line on demand, named
after the element it rotates) or a line element.

The two members of that family take **different argument kinds**, which is worth
stating because nothing about their names suggests it: `AddNewRotate` wants a
REFERENCE to an axis line, `AddNewTranslate` wants the Direction OBJECT and
raises "type mismatch, argument 2" if handed a reference. Both are pinned by
tests, so a future tidy-up that makes the code look consistent will fail loudly
instead of breaking one of them.

**`catia_gsd_revolve`'s angles were documented as a start and an end.** They are
the typelib's `iOffsetDebut` / `iOffsetFin` —
`AddNewRevol(iObjectToExtrude, iOffsetDebut, iOffsetFin, iAxis)` — a sweep from
the profile plane toward each side, so the surface spans their SUM. `(72, 72)`
is a 144° sector centred on the profile, not a zero-width one, and finding that
out cost a rebuild and an STL measurement. The angles only ever say how much, so
position comes from where the profile is drawn; the reply now names the total,
and the description says both of those things.

**A closed spline whose last point repeats the first is refused by CATIA** — the
whole spline, with a generic invalid-parameter error that reads like bad
coordinates. Closing the ring by hand is the intuitive thing to do (a hand-built
ten-point section was rejected until the repeat came out). The repeat is now
dropped before the call and the reply says so: 5 points in, 4 on the curve.

**One concept, three argument names.** "The plane this sits on" is
`support_plane` in `catia_gsd_circle`, `support` in `catia_gsd_project` and
`base_plane` in `catia_gsd_plane_offset`; a wrong spelling surfaces as
`KeyError: 'support_plane'`, which reads like a server bug. All three now answer
to all three. The one that mattered more: `catia_gsd_intersection` takes
`element2`, so a caller who wrote `cutter` (the name `catia_gsd_split` uses for
the same job) got a KeyError that a try/except turned into "the surfaces do not
intersect" — a wrong answer rather than an error.

**The wall thickness nobody published.** A 0.3 mm thick-surface base answered
volume 10099.5 mm³ and area 67392.8 mm², and 2V/A = 0.2997 mm was the only way to
say what the wall came out at. `catia_get_inertia` now returns
`uniform_thickness_mm` when both are readable, named "uniform" because it is
meaningless for a solid block or a part with one thick boss and one thin panel.

**A mesh export with nothing to export** hung for five minutes with no output and
had to be killed, so an empty part is refused before the call. The first draft of
that guard also claimed a curve-only part would raise a modal dialog — measured
the same day, a part holding one spline exported an STL fine, and the claim was
corrected in the message rather than kept for its tidiness.

## [0.3.59] — 2026-11-04 · a duplicated sheet is not a 0.034 mm radius

Two reports on 0.3.58. The technical one was right about the conclusion and its
mechanism needed correcting, which changed the fix.

**A steep dihedral is not always a bend, and the border was not the reason.**
0.3.58's thick-surface failure reported its tightest radius as 0.034 mm at
r=32.99, z=123.04 - the open top border of a skirt the split was about to cut
away, where there was nothing to widen. The report read that as "the surface
ends here", and that reading is wrong in a way worth recording: a plain open
patch does NOT produce a steep dihedral at its border. Measured on B30
2026-11-04, a 30 mm open tube's worst fold is 22.50 deg (its own chording) and a
flat patch's is 0.00 - the border contributes nothing. What does produce it is
two coincident sheets with opposite orientation: every edge they share measures
exactly 180.00 deg, because the two triangles face opposite ways. That is a
duplicated or double-sided sheet, which is what a split-and-copied surface
leaves visible - and with `radius = span / pi` a 0.1 mm facet becomes 0.03 mm.

So fold-back is now judged before the span, which matters twice over: two
exactly coincident sheets have coincident circumcentres, so 0.3.58 dropped them
as "degenerate" and they vanished from the count, while a nearly-coincident pair
(span 0.1 mm, fold 180.00) became the invented radius. Same fault, two different
silences. `catia_check_surface` now reports `excluded.fold_back_edges` with a
sample (`fold_deg`, `edge_length_mm`, `radius_this_would_have_read_mm`, r/theta/z,
`at_open_border`), counts edges shared by more than two triangles as
`excluded.ambiguous_edges`, and keeps both out of the radius ranking and out of
the thickness verdict. `min_radius_at_open_border` and
`tightest_edges[*].at_open_border` still flag a REAL reading whose edge ends on a
border, because that case exists too. A genuine zero-radius knife edge reads
exactly like a duplicated sheet and the note says so instead of choosing.

Measured end to end on B30 2026-11-04, one tube built once and then with a
coincident second extrusion of the same circle: one surface reads 16 edges,
min radius 9.745 mm, 0 fold-back; with the duplicate, 32 fold-back at 180.00 deg
plus 32 ambiguous and no radius at all; hide the duplicate and the reading is
9.745 again. The real geometry survives, the artifact does not.

**`region` now scopes the curvature block.** It only ever scoped the fold
statistics, so "exclude the skirt and look at the base" changed the angles and
left the radii whole-mesh - the most natural way to work around the problem
above was the one that did nothing. Both passes now share one region predicate
and each reports its own count (`region_note`, `curvature.region_note`,
`excluded.outside_region`).

**The failure message repeats what it excluded.** A number that silently
disappears is as bad as a wrong one, so `catia_gsd_thick_surface` names the
fold-back and ambiguous counts, states how many open boundary edges the mesh has,
marks a reading whose edge ends on a border, and points at
`catia_check_surface` with a `region`. It says "widen that feature" only when the
radius it quotes is a real bend - both directions are pinned by tests, so the
advice did not get quietly neutered.

**One docstring that described the estimator 0.3.58 replaced.** The acceptance
report caught it: `_curvature_stats` documented `kappa = angle / edge length`
while the code used the distance between the two triangles' circumcentres - the
edge-length formula is the one that read 57.3 mm on a r=10 cylinder and was
written off two revisions ago. Fixed, and a test now refuses "kappa" in that
docstring, because that sentence would have led a reader to "fix" a correct
implementation.

**And one standing item answered at the point of call.** `set_view` has been
documented as absolute-axes-only in README since 0.3.57, but the report asked
why six versions of it went unanswered. The limitation is now in the tool
description itself, where a caller reads it, with what to do about it.

What could NOT be measured: the report's own model is V5-6R2022 B32 SP6 and
does not open on B30, so the 0.034 mm figure was not reproduced on their
geometry. The mechanism was measured on constructed geometry instead, and the
failure TEXT with stubs over known STL files - B30 still refuses to fail a
thicken (0.1 mm slot at 0.6, r=0.2 cylinder at 0.3, r=5 cylinder at 400, all
built).

970 tests, 7 new. Tools 106, unchanged: this release adds fields and a region
scope, not tools.
## [0.3.58] — 2026-11-04 · the number a failed offset never gave

Two reports on 0.3.57, both about things 0.3.57 introduced or claimed, and both
were right.

**`seam_hint` fired on a surface patch.** The caller had a model whose thickening
had failed, so only the surface was left. Three creases at 180.0 deg on the
skirt's top edge - r=33, z=110, which is a BORDER - came back as cross-wall, and
the hint told them to re-measure with r=33 excluded. On a 66 mm bottle that
excludes everything. The split needs two skins; a patch has one, and a border can
therefore look like a wall crossing. `cross_wall` is now withheld whenever
`boundary_edges > 0`, the hint is withheld with it, and `skin_note` says which
question does not apply and why. The synthesised fixture that used to assert the
opposite now asserts this - a bridging triangle necessarily leaves the mesh open,
which is exactly the condition being excluded.

**A failed `catia_gsd_thick_surface` now carries the radius.** The report rebuilt a
22-section model twice before working out by hand that its valley walls were
0.19-0.24 mm against a 0.3 mm wall. The mesh answers that:
`catia_check_surface` has a `curvature` block (smallest radius, where it is, and
with the new `thickness` argument how many edges bend tighter than that), and the
thick-surface failure message measures the document's visible mesh and puts the
number and the location in the error - falling back to pointing at the tool when
the part is too broken to export.

The estimator is `radius = dual length / normal angle`, with the dual length taken
between the two triangles' CIRCUMCENTRES. Two cheaper lengths were wrong and are
recorded here so they are not tried again: the edge's own length gave 57.3 mm on a
vertical edge of a r=10 cylinder, and centroid-to-centroid gave 20.15 - both on a
surface whose radius is 10. Measured accuracy on B30 2026-11-04 against known
geometry: an extruded r=10 circle reads 9.74 (-2.6 %) and a r=5 fillet band reads
4.77 (-4.5 %). It runs LOW, i.e. it can call a surface tighter than it is, and the
reply says so rather than presenting the number as exact. A feature smaller than
the mesh's own facets cannot be resolved at all and reads as a crease; `limits`
says that too.

**Documents: the catalogs are named, and the note is about geometry.** 0.3.57's
`note` told the caller to close documents; the report found that 15 of the 18 were
`.CATfct` function catalogs that `Documents.Close()` accepts and CATIA re-mounts.
`session.open_documents` now counts and names `function_catalogs`, and the note
says catalogs cannot be released through automation, and that what costs time is
documents that HOLD GEOMETRY: 15 catalogs plus one Part ran a 90-point spline in
1.09 s, the same as a lone Part, while two finished Parts took it to 1.6 s and a
9-element join from 962 to 1957 ms - against eight EMPTY Parts changing nothing
measurable here (0.3.57). Same file, same author, three conditions: the variable
was never the count.

**One more loft case, in the message where the fold is explained.** A section with
no feature beside one carrying a deep one self-intersects the same way a
non-monotone stack does: r=8 was a plain circle and r=14 already carried an 8.6 mm
valley, so the loft had to create the whole feature inside one span; splitting it
into two lofts built.

963 tests, 13 new. What could NOT be measured: no surface built on B30 refused to
thicken - not a 0.1 mm slot at 0.6 mm, not a r=0.2 cylinder at 0.3, not a r=5
cylinder at 400 - so the failure TEXT was pinned with a stubbed export and a known
STL rather than by a real failing part. The measurement itself is exercised on
real geometry through `check_surface`.

## [0.3.57] — 2026-11-04 · a sliver is not a fold, and the documents CATIA opens for you

The 0.3.56 acceptance report retracted its own root cause and asked for the split
that would have saved it the retraction.

**Slivers get their own bucket.** It had read 124 deg on a 0.3 mm wall and
explained it as the inner skin of a thin wall. The explanation was wrong - two
solid controls had already shown both skins reading identically - and the real
shape of the fault is a triangulation bridge: where a joined seam cuts a nearly
FLAT region the mesh uses its largest triangles, one of them spans the two skins,
and its normal sits between them, so the dihedral reads like a fold that the
surface does not have.

`fold_deg_by_side.cross_wall` is that bucket, as a SUBSET of `mixed`: an edge
whose two endpoints belong to opposite skins. Vertex skins are a majority vote of
each vertex's triangles, so no wall thickness has to be guessed. The distinction
that matters is what stays out: a rim fold is `mixed` and NOT `cross_wall`,
because both of its endpoints sit on one skin and only the adjacent triangles
disagree. Measured on a synthesised 0.3 mm tube (36 segments, outer r=10, inner
r=9.7): 0 cross-wall edges clean - all 64 rim edges at 90.0 deg and un-flagged -
and exactly 1 at 169.98 deg, sitting at r 9.81 between the skins, once one
triangle was made to bridge. Every `worst_creases` entry now carries
`cross_wall`, and when three or more cross-wall creases share a radius band
`seam_hint` says so in words: which radius, why the mesh did it, and that the
answer is to re-measure with `region` excluding it and move the seam into a
curved region. The seam advice also went into `catia_gsd_join`'s description,
because that is where a seam is made.

**`catia_diagnose` now lists the open documents.** The same report measured every
GSD call roughly twice as slow in a session it believed held one document, and
found 18 CATIA sample catalogs loaded at startup. `session.open_documents` gives
the count, the names, and how many of them live under `CATInstallPath` - the ones
CATIA brought with it - plus a note above five documents.

**The 2x itself did not reproduce here, and the note says so.** Measured on B30
2026-11-04 with one CATIA process per condition: 90-point spline 855/872/873/898/
904/923/940 ms with ONE document open against 858/885/885/994 ms with NINE, join
467/541/550/560 ms against 558/600/631 ms. Eight extra empty Part documents cost
nothing measurable, so document COUNT is not the mechanism; eighteen sample
catalogs may well be, but that is their measurement, not ours. The note therefore
tells the caller what to look at instead of what caused it - a wrong cause is
worse than no cause, and this repository has already paid for that lesson twice.

**Two limits that only lived in release notes are now in README.** That a
`.CATPart` written by a newer CATIA fails to open on an older one with a bare
"method Open failed" (B30 on a B32 SP6 file, 2026-11-04), and that a seam on a
thin wall belongs in a curved region.

950 tests, 10 new. The fixture is synthesised in the test, so the split is
asserted without a CATIA session; the tool's own plumbing was checked once on B30
(a 30 mm extruded r=10 circle reports the five buckets, `cross_wall` empty,
`seam_hint` absent).

## [0.3.56] — 2026-11-04 · the fillet and the spine were never unusable

Two sentences from 0.3.53 came off the "Known limits" list. Both were wrong, and
wrong the same way: a declared call was tried once, in one arrangement, and its
failure was read as a property of the object.

**The surface fillet builds a true rolling-ball fillet.** 0.3.53 wrote "what it
builds is unverified". It is verified now, with the walls hidden so the STL
carried the fillet alone - the isolation 0.3.55 had to learn for healing, where
three features exported together read as their union:

    90 deg wedge, r=5, 40 mm edge   every vertex 5.0000 mm from the rolling-ball
                                    axis (min = max), area 314.159 mm2 = (pi/2)rL
    60 deg / 120 deg, r=5           radius min = max = 5.0000, areas 418.879 and
                                    209.440 mm2 = (pi - theta) r L
    floor z=0 + wall x=0, r=5       radius min = max = 5.0000, area 471.239 exact

The working pair was (o1 = -1, o2 = +1) in all four cases, including the
floor-and-wall corner built in a completely different direction, so it is a
property of the call and not of the build order. What 0.3.53 could not see is
why only one pair works - and what it never tried: the same call between a disc
and a cylinder standing on it builds TWO surfaces, (+1,+1) 573.4 mm2 and (+1,-1)
391.3 mm2. So `catia_gsd_fillet_surface` searches the four pairs, keeps the
survivor, and refuses in both other cases: none (two disjoint parallel
cylinders, the arrangement 0.3.53 mistook for a verdict) and more than one
(because two survivors are two different surfaces, and choosing one would be a
guess dressed as a result). Failed attempts are deleted immediately - a fillet
left in ERROR makes every later `part.Update()` fail, which is why the first
probe had to split its matrix and its geometry check across two documents.

**The spine has always had `AddSection`.** 0.3.53 wrote "the typelib names no way
to give it sections". The typelib declares 40 members on `HybridShapeSpine`,
`AddSection(iSection)` and `AddGuide(iGuide)` among them; the probe behind that
sentence listed `dir(spine)` filtered for "Add" and found nothing, which for a
late-bound COM object proves nothing. Measured: sections register, the count
moves, and `UpdateObject` succeeds with two or more (the 0.3.53 failure was on an
EMPTY spine - a different statement). The curve is the spine and not a line
through the centres: three parallel rings 40 mm apart gave 40.0000 mm along their
common axis and did not bend for a 30 mm sideways offset, because a spine follows
the sections' NORMALS; a second ring tilted 45 deg made it a 37.9224 mm curve
that leaves that axis by 7.05 mm at z=10.

**One measurement corrected on the way.** `Measurable.Area` is not always 0.0 for
a surface after all: the r=5 band read 0.000314, i.e. 314.159 mm2 in the MKS
units the SPA workbench uses, on every healthy document. In a document that
already carried six broken fillets the same kind of element read 0.0 and 0.005 -
so a zero area is evidence that the part is in error, not that a surface has no
area. The tools do not publish an area for this reason; they report the
orientation and point at `catia_check_surface`.

940 tests, 14 new. Measured on B30 before and after, with the geometry read from
the STL the same way the tool's own numbers are.

## [0.3.55] — 2026-11-04 · healing stitches, it does not smooth - and 0.3.51 measured air

The five-petal bottle model report asked for one thing: its five seams are "same
source sections, geometrically continuous, only parametrically broken", so would
AddNewHealing close them? The project had refused a healing tool since 0.3.51,
where the measurement said Continuity 0, 1 and 2 all left a 90 degree fold at
90.0. That measurement was taken on a feature with NO BODY REGISTERED.

`HybridShapeHealing` exposes `AddBodyToHeal(iBody)`, `SetMergingDistance`,
`SetTangencyAngle`, `SetDistanceObjective`, `SetSharpnessAngle` and
`ReplaceToHealElement`. With an empty body list it updates cleanly and changes
nothing - which is exactly what 0.3.51 recorded, and what this round's own first
probe reproduced (Continuity 0, 1 and 2, byte-identical meshes) before the type
info was read.

**`catia_gsd_heal` (104th tool)** registers every element with `AddBodyToHeal`,
sets the continuity and a merging distance. Measured on B30 2026-11-03 with every
state isolated in its own STL export:

    two lofts 0.05 mm apart        112 tris,  0 interior edges, 112 open
    heal C1, merging 0.5           112 tris, 24 interior edges,  64 open  <- closed
    heal C1, merging 0.001         112 tris,  0 interior edges, 112 open  <- no-op
    two lofts sharing a section    0.52 deg before, 0.52 deg at C1 and C2
    two walls at 90 deg            90.0 deg before and after, 4 tris either way

So the operator closes gaps up to the merging distance and does not change
continuity. Both halves are in the schema, in the reply and in README, because
"heal" reads like "smooth" and a caller who expects the second will get a
successful call with no change.

**The answer to the report is no** - not because healing is broken but because
its seams are already joined: a seam that is closed needs the surfaces rebuilt
tangent, and this automation has no smoothing operator.

Also measured, and worth recording: the five-petal bottle's CATParts cannot be
opened here at all. They were written by V5-6R2022 B32 SP6; `Documents.Open` on
this B30 fails with the generic "method Open failed". Its STL exports can be read
(and were - they reproduce the report's 124.05 deg worst crease, on a mixed edge),
but a solid exported at 4 degrees per facet carries 1-25 degree folds everywhere,
so a seam cannot be isolated from it. The synthetic arrangement above is what
answered the question.

`catia_check_surface` takes `top_creases` (default 8, previously a fixed cap):
two reports hit the cap with thousands of creases and got "the top 8", which
cannot answer "where are they". `creases` remains the total, and
`worst_creases_shown` says how much of the list you got.

926 tests, 9 new.

## [0.3.54] — 2026-11-04 · the two skins of a wall, and the refusals that were not written down

The 0.3.53 acceptance came back clean and then found one thing: the fillet and
spine refusals existed only in a release note and a test header, so the next
caller asking for a surface fillet would find nothing. That is fixed, together
with the thin-wall reading the model report asked for - measured first, and the
measurement changed what got written.

**`catia_check_surface` reports the two skins apart.** Every triangle is sorted
by the radial component of its outward normal (>= +0.5 outer, <= -0.5 inner,
otherwise axial) and every interior edge lands in `outer` / `inner` / `axial` /
`mixed`, each with its own edge count, median, p90 and max. Each `worst_creases`
entry now carries `r`, `theta_deg`, `z` and `side`, so the region keys and the
crease list speak the same language.

**But the mechanism the report proposed is not what the measurement showed.**
It reported 28.53 deg on the outer face of a 0.3 mm wall against 124.05 deg on
the inner one, and attributed it to the inner skin being the outer offset inwards
(R3 -> R2.7), where the mesh must chord harder. Two solids whose skins are known,
measured on B30 2026-11-04 (scripts/b30_v0354_wall.py):

    tube R10, wall 0.3             outer 32 edges, median/max 22.50  |  inner 32, 22.50
    shell 0.3 around an R3 fillet  outer 208 edges, median 13.38, max 29.89  |  inner 208, 13.38, 29.89

Identical on both skins, twice. And where the honest 90 degree folds are, is the
"mixed" bucket: on the tube all 64 rim edges score 90.0 there, because a wall's
END faces meet both skins at a right angle. So a 124 degree reading on an inner
face is a sliver along a seam, not a property of thin walls - and the reply says
that, with both measurements, instead of repeating the offset-radius story. The
`side_rule` field also says outright that the split means something only for a
part that wraps around the Z axis.

**The spline description now carries the technique that replaced the "deadlock".**
The same report retracted its own claim and handed back the way through: do not
put a plateau and a narrow transition band side by side in one closed section
(the band falls between two samples at 4 deg, and sampling it drives the spacing
under 0.1 mm), change the SHAPE of one continuous function instead -
`z = z_valley + (z_foot - z_valley) * smoothstep((psi/11)**n)` with
`n = ln(0.5)/ln(W_half/11)` setting the half-height width directly. Attributed as
reported, with the arithmetic in the text, because the caller does that work.

**README Known limits now says why there is no surface fillet and no spine.**
`AddNewFilletBiTangent(surface1, surface2, radius, o1, o2, trimMode,
relimitation)` updates for one orientation pair out of four on a 90° corner
(o1 = -1, o2 = +1) and fails at update for all nine combinations between two
disjoint parallel cylinders; `AddNewSpine()` takes no parameters and the typelib
names no way to add sections. Same rule as `AddNewHealing` in 0.3.51: declared is
not usable.

917 tests, 8 new. Measured on B30 before and after; the tool's numbers match an
independent reading of the same STL to the edge.

## [0.3.53] — 2026-11-03 · one number for the test count, one argument for boundary

Three reports arrived together: the 0.3.52 acceptance, a "what is still missing
for 100 %" gap list, and a curvature-deadlock post-mortem. Measurements first
(scripts/b30_v0353_probe.py, _signatures.py, _fillet.py, _corner.py), code after.

**The test count had two answers, and the report was right.** `pytest tests`
collected 888 while 0.3.51 and 0.3.52 both reported 891, because three tests
lived in a root-level `test_server.py` that only the CI command named. The file
now sits in `tests/`, so `pytest tests -q` is the one command and one number
(909 here), and CI, CONTRIBUTING and docs/server-runtime.md all say it.

**`catia_measure_distance {}` no longer answers COM_ERROR.** The empty call was
reported on 2026-10-31 and stayed open for seven versions: `_pick` raised a bare
ValueError, which carries no code and no stage, so the server fell back to
`COM_ERROR` / `failure_stage: execute` and attached the "check in_work_object"
paragraph to a call that never reached CATIA. It raises `ArgumentRejected` now,
names every accepted spelling, and the envelope says `validate`.

**`step_warnings` stops firing on `"warnings": []`.** Same report date, same
seven versions. Every envelope carries that key, and the substring test
`"WARNING" in result.upper()` matched the KEY, so a tool that always emits it put
every step into the warnings list. Empty arrays are stripped first; a non-empty
`warnings` field or a " WARNING:" anywhere in a paragraph still counts.

**`catia_gsd_boundary`** (103rd tool): the border curve of a surface. Measured on
B30 - `AddNewBoundaryOfSurface` takes ONE argument and updates, and on the 30 mm
extrusion of a r=10 circle the boundary measured 125.664 mm, exactly the two
circles. It is what "keep the outline, delete the face, build it again" needs;
`catia_gsd_extract` cannot do it, because an extract of a face returns a surface.

**`catia_check_surface` takes a `region`**: `{"r": [24, 28]}` or `z` or
`theta_deg` (wrapping when lo > hi) restricts the fold statistics to edges whose
midpoint falls inside, and the reply reports how many edges that excluded. The
whole-part median mixes a tight transition band with a smooth wall and hides the
band, which is the question the report could not answer. Boundary and
non-manifold counts stay whole-mesh and say so.

**The "angular features out of phase" failure mode is documented as a report,
not as a fact.** Measured on B30 on an isolated three-ring lobed loft
(r = R + 2·cos(5t + phase)) with a 30° lobe shift - far more than the 10-12° in
the model that reported it - the loft BUILT and THICKENED 0.3 mm, at 40 and at 90
points per section, as did 0/15/0 and 0/0/0. The loft and thick_surface
descriptions now say that and point at the joined seams (`region={}`, six patches
and a split in that model) instead of repeating a mechanism that did not
reproduce.

**Boundary could be shipped; the fillet and the spine could not.** The gap list
calls all three P0 and says the factory "already declares" them. `ITypeInfo`
gives the real signatures: `AddNewFilletBiTangent(el1, el2, radius, o1, o2,
trimMode, relimitation)` and `AddNewSpine()` with no arguments at all. The fillet
updates for exactly one orientation pair out of four on a 90° corner (o1 = −1,
o2 = +1) and fails at update for all nine combinations between two disjoint
parallel cylinders; the spine cannot be given sections, which the typelib does
not name. Neither ships until the geometry is verified - the same rule that
refused `catia_gsd_healing` in 0.3.51.

Also: the reply for a taken name said later calls would "pick one of two
elements at random"; measured, the OLD element keeps the name and keeps answering
to it, so it says that now. `_free_name` returns whether the lookup worked and
the reply admits it when it did not - the silent fallback was the one path that
could recreate the duplicate 0.3.52 removed. And `.sha256` is uploaded with the
zip again (it had been missing from three releases).

909 tests, 18 of them new. All measured on B30 before and after.

## [0.3.52] — 2026-11-03 · the rebuild was innocent; the duplicate name was not

The fourth report on the same bottle says that deleting a loft and rebuilding it
under the same name breaks its shared-edge topology, so join, split and thick all
fail, and that sections sampled finer than 1° produce a loft that will not join.
Both were reproduced on B30 before any code moved
(`scripts/b30_v0352_reloft.py`, `b30_v0352_join.py`,
`b30_v0352_names.py`). Neither holds. Something else does, and it explains the
two hours the report spent.

**A rebuild does not break a join.** Four orders, one document each, two lofts
sharing a middle section, join after each step: delete one piece and rebuild it
(join OK); delete both and rebuild both (OK); delete the shared section too and
rebuild it (OK); two lofts taking geometrically identical but *different* curve
objects for the shared section (OK). Join compares coincidence, not object
identity, so a new internal id cannot break it.

**Sampling density does not break a join either.** 60 / 90 / 120 / 180 / 600
points per closed section — 6.0° down to 0.60° apart, 0.29 mm of arc at r=28 —
two lofts sharing one section, and every combination built *and* joined. The
report's "below 1° the border stops joining" did not appear at any density.

**What is real: CATIA lets two elements carry the same name, and this server
made them.** Assigning `Name` checks nothing, so building `P_04_06` twice left
two elements called `P_04_06`; `FindObjectByName` returns one of them and a delete
removes one of them. Measured: a tree with two `C_P`, one `catia_delete_feature
{"feature_name": "C_P"}`, and one `C_P` left, still answering to that name. So
"deleted it, rebuilt it, still fails" is a true description of a tree that never
lost the old element — which is exactly the loop the report was in, and why the
same sequence succeeded once it deleted twice.

Three changes follow from that:

* a new element never creates a duplicate — a taken name comes back as
  `P_04_06.2` and the reply says so;
* deleting *by* a name that two elements carry is refused with the count and the
  way out, instead of removing an arbitrary one;
* `names=['P_04_06']` deletes **every** element carrying that name and reports
  `'P_04_06' x2`, so the tree can be cleared once the duplicates are known.
  A batch now counts elements removed rather than names given.

The join description also records what a shared edge is not, so the next session
does not spend two hours proving a rebuild innocent, and Known limits carries the
whole measurement.

891 tests, 9 of them new (`tests/test_reported_issues_2026_11_03_v0352.py`).

## [0.3.51] — 2026-11-03 · the 636 points were a choice, and healing does nothing

The third report on the same surface model asks for a healing tool, a zebra
check and a curvature comb, and says two items from 0.3.49 are still open.
Measured on B30 first (`scripts/b30_v0351_probe.py`, `b30_v0351_probe2.py`,
`b30_v0351_healing.py`, `b30_v0351_healing2.py`), which changed three of the four
answers.

**Two of the items were closed in 0.3.50, not open.** `catia_delete_feature`
gained `cascade` and `names[]` and `catia_gsd_join` gained the shared-edge
diagnosis in that release; the report's own §3.4 says the join failure was not
retriggered this round, and §3.3 describes a per-name delete that no longer
exists. Nothing was changed for them here beyond making the batch fast (below).

**Coordinate points need not be tree elements.** Measured before touching code:
90 points created with `AddNewPointCoord` and never appended, a spline built on
their references, saved, closed and reopened — the tree holds ONE element (the
spline) and the curve still measures 188.496 mm for r=30, the analytic answer,
before and after a `part.Update()`. So the 636 Point features the report counted
were the old code's choice, not the API's. `catia_gsd_spline` takes
`create_points` (default **false**) and says which route it took. Cost, one CATIA
process per condition, two runs each: 2.49 s with the points in the tree against
1.80 / 1.81 s without — a 1.4× difference, not an order of magnitude, because
building the points is the work; what changes is everything that walks the tree
afterwards.

**Deleting them is 25× faster.** A `names[]` batch used to call the single-name
path per element, and each name re-walked the whole tree and updated the part:
91 elements took 49.9 s. The GSD names now go into one selection after one tree
walk — **1.9 s** for the same 91. Part Design features still take the per-name
path, which is where body and index handling lives.

**`AddNewHealing` exists and does not do what the report expects.** It takes one
reference and exposes a writable `Continuity` — and a 90° join stayed at 90.0°
at Continuity 0, 1 and 2, with 4 triangles before and 4 after. It heals
discontinuities within a surface; it does not turn a G0 fold into a G1 blend. So
there is no `catia_gsd_healing` tool here: it would report success and change
nothing. `README` says so under Known limits, together with what to use instead
(`catia_gsd_blend`, `catia_gsd_connect`).

**Zebra, curvature comb and Match are unreachable, so quality is measured
instead.** New tool `catia_check_surface`: the dihedral angle between the two
triangle normals across every interior edge of the exported mesh, with the
distribution, the crease list and the endpoints of the worst edges, plus boundary
and non-manifold edge counts. Measured on B30: a smooth 20 mm cylinder reports
median 15.0° / max 15.0° / 0 creases (that is the mesh chord, not a defect), while
a 90° join reports median 0.0° / max 90.0° / 1 crease at exactly the shared edge.
The reply states its scope — the STL contains every visible element — and says
outright that CATIA offers no zebra here, so the tool is not mistaken for one.

**A loft that builds is not a loft that can be thickened.** The report's §3.1 is
right and was missing from the docs: a smooth loft interpolates through its
sections, so a rapid size change tightens the curvature between two of them, and
that region is what refuses a thin-wall offset later. Six of ten sections built
and then refused 0.3 mm where every 2–3 section span thickened. Both
`catia_gsd_multi_section_surface` and `catia_gsd_thick_surface` now say it, with
that case.

882 tests, 11 of them new (`tests/test_reported_issues_2026_11_03_v0351.py`).
Adds one tool: 102.

## [0.3.50] — 2026-11-03 · the view table was wrong, and five smaller lies

Two reports arrived: the acceptance receipt for 0.3.49 (which found the two
remaining P0s) and a capability report asking for sheet metal. Everything below
was measured on B30 first — including the one the 0.3.49 note had called
"not reproduced", which was a misdiagnosis on this side.

### Fixed — `catia_set_view` had front/back and top/bottom swapped

The 0.3.49 acceptance report said `set_view('bottom')` produced something that
looked like a front view, `set_view('top')` merely flipped the part 180°, and two
screenshots taken around a view change came back with the same md5 — which it
read as an asynchronous capture. It is not asynchronous: the direction table was
wrong, so "a view change" often was not one.

Measured on B30 with a plate 40 x 10 x 4 carrying a tower on its +Z face at +X,
one screenshot per view:

    through 0.3.49            sight          what it actually showed
    set_view('front')        (0, 0, -1)   top-down: the plate flat, the tower a square
    set_view('top')          (0, -1, 0)   an UPSIDE-DOWN front elevation (tower down)
    set_view('bottom')       (0, 1, 0)    a front elevation (tower up)

The camera had Z as its up axis everywhere, so every side view came out rotated
one quarter, and the two "front/back" entries were in fact top and bottom. The
new table, verified by looking at the pictures:

    front     sight (0, 1, 0)    up (0, 0, 1)     X right, Z up
    back      sight (0, -1, 0)   up (0, 0, 1)
    top       sight (0, 0, -1)   up (0, 1, 0)     X right, Y up
    bottom    sight (0, 0, 1)    up (0, -1, 0)
    left      sight (1, 0, 0)    up (0, 0, 1)
    right     sight (-1, 0, 0)   up (0, 0, 1)
    isometric sight (-1, -1, -1) up (-1, -1, 2)  perpendicular to the sight

The isometric up vector was `(0, 0, 1)` as well until a test pointed out that it
is not perpendicular to a `(-1, -1, -1)` sight; `(-1, -1, 2)` is.

### Fixed — `catia_screenshot` reported the size it was asked for, not the size it wrote

`width`/`height` were accepted, passed down, and never used: CATIA V5 captures
the 3D window's client area and exposes no capture-resolution setting (measured:
900 x 900 requested, 300 x 400 written, and setting `Window.Width/Height` changed
nothing). The reply printed the request anyway — so a caller resizing for a
report got a picture at a resolution nobody mentioned. It now reads the pixel
size out of the file it just wrote (JPEG SOF / BMP header, no image library) and
says explicitly when that differs from the request. The schema calls the two
arguments advisory, because that is what they are.

### Fixed — `catia_gsd_join` failed with 167 characters of raw COM

The 0.3.49 note had put "join needs a shared edge — join first, split afterwards"
in the docstring, which the caller cannot read at the moment it matters. Measured
on B30: two coaxial surfaces sharing an r10 circle join while untouched; split the
lower one at z=10, join the kept piece with the upper one, and the update fails
with nothing to go on. The failure now names what was joined, with its automation
types (`'J_LOW_BOT' (HybridShapeSplit), 'J_HIGH' (HybridShapeExtrude)`), states
that a join needs a shared edge, names the split as the usual cause, and lists the
two fixes (join first then split, or `catia_gsd_trim`, which needs an
intersection rather than a shared edge). 167 characters became 1044, all of them
actionable.

### Fixed — the mesh-box warning fired on hidden geometrical sets

0.3.49 warned whenever a part held a geometrical set, so a part whose sets were
all hidden got a correct box and a false alarm on it. The warning is now driven by
the set's own visibility flag (`GetShow()` answers `(0, 0)` shown / `(0, 1)`
hidden, measured on B30), and `box_scope` distinguishes the three cases: no sets,
all hidden, some shown. Measured: surface visible → z max 35 and one warning;
set hidden → z max 10 and none.

### Added — `catia_delete_feature` takes `cascade` and `names`

Deleting a coordinate spline left its points behind — six stayed after a
six-point spline was deleted, and a real session grew from 666 to 801 elements
that way, 28 s to hide and 2.1 MB of file for construction points nobody could
use. CATIA has no reverse dependency query, so the creator records the pairing:
`_point_refs` remembers the names it made, the tool that consumed them publishes
them as owned, and `cascade=true` deletes them with the feature. Without
`cascade` the reply says how many it left behind and by what name. Only what THIS
session created can be named, and the reply does not pretend otherwise.

`names` deletes several elements in one call — that cleanup took fifteen calls of
2.0-2.4 s each in the acceptance session — with per-name failures reported rather
than aborting the batch.

### Added — sheet metal: the limit is stated, and `catia_diagnose` probes it

The server has no sheet-metal capability at all: no wall, flange, bend, unfold or
flat-pattern tool, no K-factor or bend radius. A 2 mm bracket with two bends came
out 76 faces against the source part's 57 (+19, +0.49 % volume) because every
bend has to be approximated prismatically. README now says so in Known limits.

`catia_diagnose` reports what can honestly be reported: whether the workbench's
DLLs are installed beside the running `CNEXT.exe`, and that the automation
objects this server drives expose no sheet-metal feature either way. NOT via
`GetWorkbench`, which was the obvious probe and does not work: on B32 SP6 it
resolves `SPAWorkbench` and nothing else — `Drafting` and `PartDesign` fail the
same way — so a probe built on it would answer "no sheet metal" for every machine.
The licence is not readable from disk and the reply says that too.

## [0.3.49] — 2026-11-03 · the surface report: one cause misattributed, four replies that said nothing

The 2026-11-03 report is a real modelling session — a five-petal bottle base
built from ten wavy concentric rings lofted into one NURBS face — and it lists
seven findings. They were measured on B30 in three rounds
(`scripts/b30_loft_surface_claims.py`, `b30_surface_probe2.py`,
`b30_surface_probe3.py`, plus `b30_spline_bench.py`), one variable at a time.
Six survived; one was a misattribution, and correcting it is the most useful
thing in this release.

### Corrected — the loft failure is the section ARRANGEMENT, not the curve type

The report's headline conclusion was "`catia_gsd_circle` is more fragile than a
closed spline as a loft section", and its minimal reproduction was the trio
r 2.9 / 3.0 / 8 with the middle section at z −17.58, *above* both neighbours
(−19 and −25). Measured on B30, that trio fails as circles, as 12-point closed
splines **and** as 90-point closed splines — the last one is a circle to within
0.001 mm, so the curve type cannot be what changed. The same three radii in a
monotone stack build, and the outer pair alone builds:

    r2.9@-19, r3.0@-17.58, r8@-25   circles        FAIL
    same three, closed splines 12pt               FAIL
    same three, closed splines 90pt               FAIL
    r2.9@-25, r3.0@-20, r8@-17      circles        builds
    r2.9@-19, r8@-25 (pair)         circles        builds

What fails is the fold-back: the loft interpolates *through* the sections and
stays inside their hull, so a section sitting past the turn of its neighbours
forces a self-intersection and CATIA refuses the update. Swapping a circle for a
spline changes nothing — the report's own "same geometry as splines → ✓" run had
also changed the radii to 3/5/8 in a monotone stack. The tool description and
the failure text now say this instead of recommending the substitution.

### Changed — a failed loft now names the call it failed on

The six-line "common causes" speech came back verbatim for every failure and
never said what had been attempted. The reply now starts with the call's own
numbers — `sections: 3 (3 curve), guides: 0, ruled: false` — and puts the fold
first, with the measured numbers above, followed by the three older causes. A
point or vertex section is no longer among them: it is refused before anything
is built (below).

### Fixed — a point or vertex section is refused before the tree is touched

Both forms fail, one stage apart, and neither failure says why (measured on B30
2026-11-03, both orders):

    datum point     AddSectionToLoft ACCEPTS it; UpdateObject then fails with
                    the generic "CATIA rejected the feature" text
    Vertex.N        AddSectionToLoft fails at once with "invalid number of
                    arguments", which reads like a wrong argument count

The CATIA UI does let you pick a vertex as an end section; this automation
object does not. Both are now rejected in the validate stage — nothing is
appended, nothing is deleted — with the workaround in the message (end the loft
on a small closed section and cap it with `catia_gsd_fill`).

### Fixed — `catia_gsd_split` says which side it kept

A split of a 133 mm bottle at z=100 returned 742.80 mm³ instead of 9488.98 and
looked like a broken model. Nothing was wrong with the geometry: the default
kept the stub **above** the plane. Measured the same day with a cylinder r10
z 0..40 cut at z=10, the kept side read off the STL of the result (Measurable.Area
answers 0.0 for a surface, so it cannot answer this):

    reverse=false (default)   kept z 10.0 .. 40.0   the cutter's normal side
    reverse=true              kept z  0.0 .. 10.0

The reply now names the side, and the tool description carries the same table.

### Fixed — the mesh bounding box says what it measured

`method='mesh'` exports the document to STL, and that STL holds every **visible**
element, surfaces included — a Part and a Body have no `ExportData` of their own,
so "export the solid only" is not available. A 10 mm pad with a construction
surface at z 30..35 measured z max **35**; hide the set and it reads **10**.
The reply now carries `box_scope` and a warning with those numbers, instead of
letting a caller read the drawing's envelope as the part's:

    box_scope: the whole document as exported: the solid plus every VISIBLE
               wireframe/surface element in its geometrical sets

### Changed — a spline reports the tree elements it creates, and stops updating points twice

`catia_gsd_spline` with coordinates leaves one Point feature per point in the
tree — 90 for a 90-point ring, which is how a geometrical set reached 666
elements and 28 s to hide. That is the API: a spline references points, so the
points cannot be dropped. Two things changed: the reply now states the count
("90 of them were coordinate lists … expect 90 extra tree elements"), and the
redundant per-point `UpdateObject` is gone, along with two `ActiveDocument`
round trips per point, because the feature-level update cascades.

**This is not a speed fix, and the first measurement said it was.** Inside one
CATIA session, the same 90-point spline measured 5.21 s and 0.97 s a few minutes
apart. With one CATIA process per condition (cold both times) it is:

    per-point UpdateObject kept     3.50 s   4.68 s
    removed                         4.08 s   4.19 s

i.e. the update costs nothing measurable, and what a 90-point spline really
spends is the 90 datum points at ~39 ms each. Session drift inside one CATIA run
spanned 2.35 s to 13.65 s for identical work, which is why a within-session A/B
is worthless here.

### Fixed — `catia_diagnose` reports a pywin32 build

`win32com` has no `__build__`, so the field read `unknown` on every machine. The
DLL's file version carries the same number: this machine answers `3.13.312.0`,
i.e. built for Python 3.13, build 312.

### Documented — join first, split afterwards

A split piece has no shared edge left to join on, so joining it with the
neighbour it used to touch fails with the same generic update error, and the
message says nothing about it (measured: 167 characters, no diagnosis). The
`catia_gsd_join` and `catia_gsd_split` descriptions now carry the workflow note.
This is a geometric consequence, not something the tool can decide for you.

### Not reproduced — screenshot after `set_view`

`set_view → fit_all → screenshot` produced three distinct captures for three
views (front / bottom / isometric), and `viewer.Update()` before the capture did
not change the frame. Whatever produced the stale image in that session was not
reproducible here, and no change was made for it.

## [0.3.48] — 2026-11-02 · the two array findings that could be fixed, and the one that could not

The 2026-10-31 report listed three array problems and asked for them to be
reproduced on real geometry. They were, on B30, with a 4x4x10 pad and one
bounding box per call — and the three turned out to be three different things.

### Fixed — `circ_pattern` had no way to ask for the other direction (#7)

A 4x4 pad seeded at (30, 0), two copies at 90 degrees about Z, lands the copy at
(0, -30): **clockwise**, the opposite of the right-hand rule a caller reads off
"axis z". The flag that controls it (`AddNewCircPattern`'s reversed-axis) was
hardcoded `False`, so the only workaround was a negative `angular_spacing`.

    reverse=false (default)  copy at (0, -30)   unchanged behaviour
    reverse=true             copy at (0, +30)

The default is unchanged — a model built with negative angles keeps its geometry
— the argument is new, and the reply now says which way the copies went instead
of leaving it to be discovered.

### Fixed — `user_pattern` reported a number CATIA ignores (#6)

A 1000 mm3 through pocket, a 3-point locate sketch, and the same plate measured
after each call:

    count=1 -> 3000 mm3 removed (3 copies)
    count=3 -> 3000 mm3 removed
    count=5 -> 3000 mm3 removed

`count` does not decide anything: the locating points do. The reply used to
repeat the argument back — "5 instances placed" beside a tree holding three
copies — which is how a caller ends up explaining a volume that looks like twice
what he asked for. It now counts the sketch's locating points (subtracting the
sketch's own absolute axis, which is one of its geometric elements: three points
read as four elements, the first named "绝对轴") and says so when the argument
disagrees.

### NOT fixed — `rect_pattern` puts the copies on the wrong axis (#5)

Measured, and worse than reported: with `dir1_axis="x"`, three copies at 20 mm
came out along **-Y**, and `dir2_axis="y"` came out along **-X** — the roles are
exchanged *and* both directions are negative, on both the axis form and the
default. The reply said "axis x+ -> dir1" for all of it.

It is not a one-line mapping error, which is why this release does not touch it:

* the direction a plane reference produces depends on its **partner** — the same
  `PlaneYZ` drove Y next to `PlaneZX` and Z next to `PlaneXY`;
* swapping the two references is rejected at `UpdateObject`, so the order is not
  ours to choose;
* line references (the way `circ_pattern` builds its axis) are rejected outright
  by `AddNewRectPattern`.

A candidate fix was written and thrown away: it made (x, y) correct and (y, z)
wrong, which is worse than a known-wrong default because it moves the error
around. The next attempt has to check the result at run time — build, measure
which axis grew, rebuild with the slots exchanged if it disagrees — rather than
encode a table that this API contradicts.

Until then: **do not trust `dir1_axis`/`dir2_axis` to name the axis.** Read the
body's box after the call and use `reverse_dir1`/`reverse_dir2` or exchanged
spacings to get what you meant. The reply now says the reference pair may be
reordered; the README's known-limits section says the rest.

### Also measured, and not a defect — P12_Fan rebuilds

The 0.3.41 incident left an open question: after three R5 fillets were added to
`P12_Fan.CATPart` in memory (never saved) its `Update()` failed, and it was never
established whether the part or the probe was at fault. Opened from disk and
updated on 2026-11-02: **`Update()` succeeds**, with all four features intact
(凸台.1, 凹槽.1, 加厚曲面.5, 圆形阵列.11). The failure does not reproduce on the
file as it stands, and the file was written after that session, so the most it
can prove is that nothing in the part is broken today.

**Tests:** 830 passed (823 -> +7).

## [0.3.47] — 2026-11-02 · a remainder clamped to zero is a breakdown that does not add up

Not from a report: from the one test in this suite that failed about once per full
run and always passed on its own.

    test_the_documented_part_route_names_the_remainder_that_used_to_vanish
    -> assert abs(round(closed, 1) - reply["parts_ms"]) <= 0.1

`parts_ms` is split into `measure_ms` + `tensor_ms` + `parts_other_ms`, and the note
beside them says the three **add up exactly**. They did not, occasionally:

    parts_other_ms = round(max(parts_ms - measure_ms - tensor_ms, 0.0), 1)

Three separate clock readings, each rounded to 0.1 ms. Round both windows up by
0.05 and the total down by 0.05, and the two windows come out 0.15 ms past the
total — at which point `max(..., 0.0)` publishes a remainder of 0.0 and the reply
adds up to 0.15 ms more than the field it claims to decompose. The clamp was there
to avoid printing a negative number, and it bought that by breaking the one thing a
breakdown is for.

### Fixed — the last bucket absorbs the rounding, unclamped

    parts_other_ms, note = _cost_remainder(parts_ms, measure_ms, tensor_ms)

The remainder is now the rounded difference, signed. The three fields close to the
digit (|error| <= 0.05 ms, from rounding the remainder itself and nothing else), and
when it lands below zero the reply says why, in `parts_other_note`:

> the windows above were each rounded to 0.1 ms and round 0.1 ms past this part's
> total, so the remainder is negative by that much - no step took negative time, and
> the three fields still add up to parts_ms exactly

Both routes publish it the same way: `document=<name>` (`_part_inertia`) and the
active-part route (`_get_inertia`).

### Tests — `tests/test_cost_breakdown.py` (7)

* a positive remainder is just the difference, with no note;
* 5.1 + 5.0 against a total of 10.0 gives -0.1 **and** the sentence that says it is
  not negative time;
* 2 000 randomised cases of independently rounded totals and windows, asserting the
  closure holds every time;
* a source guard: `max(parts_ms - measure_ms - tensor_ms` may not come back;
* both routes, end to end, through their real payloads;
* a scripted monotonic clock (5.06 + 5.06 inside 10.12) that produces the negative
  remainder for real — no fake clock that runs backwards, which would have proved
  nothing about the failure being reproduced.

**Suite: 823 passed** (816 -> +7), run three times back to back to check the flake
is gone rather than merely absent this time: 823 / 823 / 823.

### Why this took a release of its own

A test that only fails in company is worse than a failing test: it teaches everyone
to re-run until green, and the next real regression gets re-run too. The arithmetic
is one line; the reason it survived four releases is that the failure was never
reproduced, only re-run.

## [0.3.46] — 2026-11-01 · a new spelling of a field, and five readers that never heard

The report is one paragraph and one line of traceback, and it is right: 0.3.45
promised "method='mesh' on an assembly now means every part from its mesh", and
the first real call died with

    STEP_EXCEPTION: 'float' object is not subscriptable

after the STL export had already been paid for (1.3 s for the whole product,
4.6 s for one component). Five of the six release items passed; this one crashed.

### Root cause — the producer learned a third value, the readers did not

`_part_box_entry(force_mesh=True)` returns a box bounded from the mesh:

    {"points": [x0, y0, z0, x1, ...], "source": "mesh"}      <- FLAT list

The existing mesh value, from the fallback path, is `source: "mesh_fallback"` —
same flat list, different word. `_box_walk` asked `if cached["source"] ==
"mesh_fallback"` to decide whether to transform the points one vertex at a time,
so `source: "mesh"` fell into the vertices branch, which indexes each element as
a triplet: `p[j]` on a float.

The report found the two lines in `_box_walk`. There were **five** readers
spelling the same question out by hand, and two of them were wrong in a way that
does not raise:

    _box_walk, world box        == "mesh_fallback"   -> TypeError (the crash)
    _box_walk, part detail      == "mesh_fallback"   -> mesh_vertices / points_route
                                                        / sweep_route silently absent
    cold_reasons                == "mesh_fallback"   -> a mesh-bounded part counted
                                                        as a topology build
    part_boxes_by_mesh          keyed "mesh_fallback" -> 0, while part_boxes was 46:
                                                        three numbers contradicting
                                                        each other in one reply
    from_mesh / _BOOKS.note     already correct, written as a two-item tuple

Fixing only the two lines the report named would have shipped three more silent
wrong numbers. The question is asked in **one** place now:

    MESH_SOURCES = frozenset({"mesh", "mesh_fallback"})

    def _from_mesh(source) -> bool: ...

and the one reader that genuinely needs to know *which* mesh route ran reads a
field the producer records rather than re-deriving it: `mesh_reason` is
`method_mesh` or `no_vertex_at_extremum`, so the sentence under the number can
say "because you asked for it" or "because no vertex lies at this part's
extremum" without guessing from a string.

`tests/test_reported_issues_2026_11_01_v0346.py` refuses the sixth spelling: an
AST scan fails the suite if any `["source"]` / `.get("source")` value is compared
against a mesh spelling anywhere in the package, or if the pair is written out by
hand. (Injected to check: putting `== "mesh_fallback"` back in `_box_walk` fails
8 tests, this one among them.)

### Measured on B30, same day — the call that crashed, and its control

A box 40×20×20, a cylinder R12 × h10, three instances, one placed at (100, 0, 50):

    whole product, method=mesh        ok  x[-20, 112] y[±11.8177] z[0, 60]
                                         counters (by_mesh, by_vertices, part_boxes) = (2, 0, 2)
    whole product, method=vertices    ok  same integers, counters (1, 1, 2)
    component MESH_DRUM.1, mesh       ok  x[88, 112] y[±11.8177] z[50, 60]
    component MESH_DRUM.1, vertices   ok  same, via the fallback

`scripts/b30_mesh_assembly.py` reproduces it: it creates its own three documents,
closes them without saving, and never activates anything it did not create.

### The number in the prose was too narrow, and the measurement says so

The mesh notes claimed "0.47–0.73 % small" without saying on what. An R12
cylinder's mesh box reads ±11.8177, which is **1.52 %** short of 12 — the STL
chord tolerance scales with the feature. Both spellings now name what was
measured and say to read the figure as an order of magnitude: a wrong-looking
constant is exactly the kind of thing the next acceptance runs into.

### Changed

* `parts[].mesh_reason` is published, alongside `source` / `points_route` /
  `sweep_route`; `source_note` distinguishes "you asked for the mesh" from "no
  vertex lies at an extremum".
* `bounds` on a fully meshed assembly says "every component's box came from its
  mesh" instead of the generic lower-bound sentence; a mixed one still says
  "mixed: N instance(s)".
* README: the assembly paragraph no longer tells you to fall back to per-part
  `document=...` calls — `method="mesh"` on the assembly does that now.
* `sketch_arc.major` says it has no effect on an arc already ≤ 180° (reported as
  a possible defect; it is not one).

### Not changed, and why

* `DOCUMENT_ALREADY_OPEN` was reported as having no way forward. It has three
  `next_actions` — activate it, close it, or pick another path — plus an explicit
  `next_actions_note`. Nothing to add.
* The fillet anchor error message the report calls high quality stays as it is.

## [0.3.45] — 2026-11-01 · two documents on one path, and an arc that went the long way

The first report from a finished build rather than a probe: a 20-part monitor
bracket plus a 46-instance rigid assembly, all of it built through this server on
B32, nine parts with volume, area and topology all exact. Six findings; four fixed
here, one added, one documented.

### Fixed — `catia_new_part(file_path=X)` twice left two documents on one path

`new_part` always calls `Documents.Add`, and the SaveAs onto a path another open
document holds then fails — correctly, the file is locked. What was left is a
second document with the same name and **no path**, holding all the geometry,
beside the empty part the first call had already written to disk.

    catia_list_documents ->
      { name: "P05.CATPart", path: "E:\\...\\P05.CATPart" }   <- empty on disk
      { name: "P05.CATPart", path: "P05.CATPart" }              <- everything built

After that every `document="P05"` answered "matches 2 open documents", and the
file looked finished but had no solid. Hit three times in one 20-part build.

Refused now, **before** the document is created — the failure is unrecoverable
once one exists. `DOCUMENT_ALREADY_OPEN`, validate stage, with the three ways
forward (activate it, close it, or pick another path).

### Fixed — an arc from two endpoints took the 355-degree way round

    arc(cx, cy, R, p1, p2, direction="ccw")
    -> "swept 355.6117 deg counter-clockwise, arc length 1608.4415 mm"

The endpoints were 4.39 degrees apart. `ccw` from -71.0 to -75.4 degrees really is
355.6 degrees, so the code was not wrong — it was doing what the argument said,
to a caller who did not mean it. The shaft built on that arc then failed with
`UpdateObject 失败`, which points at nothing, and the only clue had been a
parenthetical "MAJOR arc" two calls earlier.

`major` is now an argument, **default false**: with two endpoints the arc takes
the short way and the reply says so, naming both sweeps. `major=true` restores the
old behaviour for the 240-degree arcs that are legitimate. Two smaller things in
the same call: two endpoints at the same angle are refused (`DEGENERATE_ARC`,
previously a 360-degree sweep that failed three steps later), and an exact half
circle says that direction decides nothing there.

**Breaking**: an arc that used to come out as a major arc now comes out minor
unless `major=true`.

### Fixed — `summary` dropped a successful step's warning

The MAJOR-arc line was the only thing that explained the shaft failure, and
`summary=true` keeps only the steps that failed — so finding it cost a re-run of
the whole plan without summary. Successful steps whose reply carries a `WARNING`
line are now kept in `data.step_warnings`, because such a step is usually the
reason a later one fails.

### Fixed — an assembly box could not use the parts' meshes

`get_bounding_box(method="mesh")` on a product was refused outright. The refusal
was right about the cost (a mesh per part) and wrong about the need, and the
reason is narrower than it looked: the per-part mesh route already existed, but it
only fired for a part with **no vertices at all**. A part whose extremum sits on a
curved face has vertices, so the fallback never fired and its contribution was
short by however far the surface bulges — measured on the bracket as 2.392 mm (a
drum-shaped end cap) and 8.99 mm (a spherical boss), in exactly the two directions
its acceptance criterion was checking.

`method="mesh"` on an assembly now means what it says: every part from its mesh,
one per distinct part rather than per instance. `auto` keeps the old vertices-first
route, and the reply now states which route produced the box in `mesh_route`.

### Added — `catia_new_product(file_path=...)`

`new_part` had it and `new_product` did not, so "create an assembly" was always
two calls and the second is the one people forget — and an assembly with no path
cannot be referenced by `catia_add_component`, which surfaces three steps later as
"the component is missing". Same duplicate-path guard as `new_part`.

### Documented — which way a `frame` plane's normal points

The schema said "the sketch's H direction" and "the sketch's V direction" and
nothing about the normal, so a side lip landed at +Z where -Z was meant. It now
says: **normal = u × v** (right-hand rule), the axes are `u` and `v` exactly as
given, `origin` is in global coordinates — and to put material on the other side,
reverse `v` rather than mirroring the profile, because those two are not the same
operation.

### Recorded, not fixed

`catia_fillet` on an R6.35 edge of a 2 mm plate: 4 of 12 succeeded, and the reply
explained the topology reasons well but never said what the report calls the real
one — **R larger than the local thickness is a full round**, a different operation
that CATIA's edge fillet will not approximate. Also listed: no solid rib/slot, no
pad draft, no sketch fillet, and `catia_shaft` only turns about the sketch's own
H/V axes.

## [0.3.44] — 2026-10-31 · the check that refused a spelling the tool reads

Two more reports against 0.3.43, plus the first feedback from a real 2 700-step
build (a 63-link tracked belt, 143 029 376 mm3, +0.84 % against the analytic
integral). Everything here is a defect 0.3.43 introduced, worsened, or left behind.

### Fixed — `UNKNOWN_ARGUMENT` refused a spelling the tool accepts

`catia_measure_distance` takes `element1`, `elem1_name`, `element1_name` and
`elem1` — `_pick()` reads all four, and the tool's own description said so:

    "Aliases accepted: elem1_name, element1_name, elem1."

The schema declared two of them. Before 0.3.43 that was invisible, because the
server trusted every argument. The new check made it a refusal of a spelling the
tool documents as valid: the same class of defect this project keeps closing — the
code knew something the declaration did not — reintroduced by a fix.

The list now lives in `catia_mcp/arguments.py` and **both sides read it**:
`_pick(arguments, *ELEMENT1_NAMES)` and `**alias_properties(ELEMENT1_NAMES, …)`.
Listing the names twice would have fixed four tools and re-opened the gap on the
fifth.

Two things found while checking the report's table, which was not accurate about
them:

- `catia_coincidence_constraint` declared `element1` / `element2` and **read
  neither** — `AddBiEltCst(0, comp1, comp2)` aligns two whole components. Passing
  one was accepted, ignored, and answered with "Coincidence constraint created".
  Removed, so the call now says it does not take that.
- `catia_gsd_intersection` / `catia_gsd_trim` read `args["element1"]` and have
  never accepted an alias. Refusing `elem1_name` there is **correct**; the reply
  lists what the tool does take. Left alone.

Guard: every spelling passed to `_pick()` must be declared by some tool's schema.

### Fixed — the ghost-field guard could not see a bare word

The reviewer put `cold_parts` back into a `warm_up` description and the guard
**passed**: it scanned quoted tokens, and that ghost was never quoted anywhere
(`"(parts_measured, cold_parts, elapsed_ms, …)"`). Re-injected here; the old guard
passes, the new one fails.

- `RETIRED_FIELD_NAMES` — every renamed field, searched for as a **bare word** in
  any schema prose. Renaming a field now means adding to it, and a test keeps the
  list honest by checking that each replacement really is emitted.
- The emit-key set counted only `Dict` literals (435 keys); `payload["k"] = …`
  is a subscript store and was invisible. 548 now.

### Fixed — a plan of 285 steps answered with 285 step records

The client truncated the reply and the two failed steps were inside the cut, so
finding them cost a re-run of the whole plan. `catia_run_plan {summary: true}`
returns only the failed steps plus `steps_omitted`, `failed_indices` and the
totals. The default is unchanged.

### Fixed — a file name CATIA will not write

`catia_save_document {file_path: "零件.CATPart"}` failed after six attempts, each
one popping a modal dialog, and reported "could not be saved" — which reads like a
lock, and no retry can help. Measured on V5-6R2020 B30, same folder, same length,
only the name differing:

| path | result |
|---|---|
| `…\zh_probe\ascii_probe.CATPart` | saved |
| `…\zh_probe\中文探针.CATPart` | `DISP_E_EXCEPTION`, 6 attempts |
| `…\zh_probe\中文目录\probe.CATPart` | saved |

So the limit is the file **name**; a non-ASCII **folder** is fine. Refused now
before CATIA is asked (`PATH_NOT_ASCII`, validate stage), with the measured table
and the one route that works: save under an ASCII name, rename the file after.

### Changed — an unknown key is reported before a missing one

`catia_coincidence_constraint {element1: …, elem2_name: …}` answered
`INVALID_ARGUMENT` (missing `element2`). The typo is the cause and the missing
argument is its symptom, so the unknown key is checked first.

### Upgrading

0.3.43 renamed three test files to match their contents
(`…_v0339.py` → `…_v0340.py`, `…_v0340.py` → `…_v0341.py`,
`…_v0341.py` → `…_v0342.py`). An install that copies over an existing checkout
leaves the old names behind and runs those tests twice — which shows up as
`802 passed` instead of `783`. Delete the three old files, or unpack into a clean
directory.

## [0.3.43] — 2026-10-31 · the refusal that never reached CATIA

Two acceptance reports against 0.3.42, both dated 2026-10-31. Both found real
defects; neither asked for a new tool.

### Fixed — a tool's own refusal still answered COM_ERROR

0.3.39 promised one envelope for every pre-execution refusal and shipped three of
the four entry points. The missing one was the largest: the lookups a TOOL does
for itself after the schema passed. Those raised a bare `RuntimeError`, so the
server saw no declared code and reached for the worst defaults it has.

| call | before | now |
|---|---|---|
| `catia_delete_feature {}` | `COM_ERROR` / `execute` / `modified: null` | `ARGUMENT_REJECTED` / `validate` / `false` |
| `catia_delete_feature {index: 99}` | same | `ARGUMENT_OUT_OF_RANGE` / `validate` / `false` |
| `catia_fillet {edge_names: ["Edge.99"]}` | same | `ARGUMENT_OUT_OF_RANGE` / `validate` / `false` |
| `catia_fillet {edge_name: "NO_SUCH_EDGE"}` | same | `ARGUMENT_REJECTED` / `validate` / `false` |
| `catia_shell {faces_to_remove: ["Face.99"]}` | same | `ARGUMENT_OUT_OF_RANGE` / `validate` / `false` |
| `catia_fillet {edge_anchors: [[999, 999, 999]]}` | same | `ARGUMENT_REJECTED` / `validate` / `false` |

The code was the least of it. The envelope also carried a `recovery` block
telling the caller to inspect a model nothing had opened, and the COM_ERROR
paragraph — *"check the state above: a Part Design factory called while
in_work_object is a geometrical set fails exactly this way"* — printed directly
under a message that had just said the edge number was too high. Read by anyone
branching on fields, the fixable argument (T3) and the feature CATIA had rejected
and the tool had rolled back (R2) were the same failure.

The raise site now says whether CATIA was ever reached: `ArgumentRejected` and
`ArgumentOutOfRange` carry `stage = "validate"`, `modified = False` and their own
`next_actions`, and `_execute_tool` reads `stage` off the exception **before** it
chooses a message. Fifteen sites across five modules; the messages themselves are
unchanged, because they were always right — only the envelope was wrong.

The distinction the fix had to preserve is tested: a real `FeatureRejected` still
answers `failure_stage: "execute"` with `rolled_back: true`. A rejection and a
rejection you have to repair must not look alike.

### Fixed — an argument the tool never reads is no longer dropped in silence

`catia_get_inertia({component: "NP42.1"})` answered **5760.0 mm³** — the ACTIVE
part's volume — for a part that is 1536.0 mm³, with `isError: false` and no
warning. `component` is declared by `catia_get_bounding_box`; nothing in the
measurement module reads it; so a habit learned from the sister tool became a
silently wrong number. A nonsense key (`componentx`) succeeded too.

Rejected now, at the validate stage, by the server rather than tool by tool:
`UNKNOWN_ARGUMENT`, with `data.unknown_arguments` and `data.declared_arguments`
so the reply says what to pass instead of only what not to. `catia_run_plan`
applies the same check to each step, because a plan could otherwise pass an
argument the tool never reads and come back as a list of successful, wrong steps.

`document_name` was the one argument the dispatcher read without declaring it — a
real alias, so it is now in the schema rather than on a whitelist.

### Fixed — `cold_parts`, three versions after the rename

0.3.39 renamed the field to `session_first_parts`. Two schema descriptions kept
naming `cold_parts`, and the reason they survived is worth more than the fix:
a 0.3.30 test asserted that the bounding box description **contained the string
"cold_parts"**. The suite was holding the ghost in place. That assertion now
quotes the live name.

Two guards, so the class of defect does not need another round:

- **Ghost fields.** Every string used as a dict key anywhere in the package is
  collected by parsing the source; every quoted snake_case token in a schema
  description is checked against that set when it is shaped like a published
  field (`*_parts`, `*_ms`, `*_total`, `*_note`, `*_reason`, …). 433 emit keys,
  zero false positives today.
- **Routes.** `SessionBooks.describe` now refuses a `route` outside
  `KNOWN_ROUTES` at runtime, and the matrix test reads `route=` values from the
  syntax tree instead of a regex. The regex only saw `route="literal"`, so
  `route=route` — which `measurement.py` really does, on the mass-properties path
  — was invisible to it, and `route=f"box.{kind}"` would have been too. A regex
  cannot follow a variable; a runtime check does not have to.

### Changed — an undeclared argument is refused (breaking)

A call that passes a key the tool does not declare now fails instead of
succeeding with a number about something else. If you have been passing
`component=` to `catia_get_inertia`, it never worked — the number you got was the
active document's. Use `document="<name>.CATPart"`.

### Fixed — test files named one version behind

`test_reported_issues_2026_10_29_v0339.py` contained 0.3.40, `..._v0340.py`
contained 0.3.41, `..._v0341.py` contained 0.3.42. Renamed to their contents, so
"which version fixed this" is answerable from the filename again.

## [0.3.42] — 2026-10-30 · eight blades that were placed at 45° and never turned

`catia_circ_pattern` passed `False` in the last slot of `AddNewCircPattern` -
CATIA's "radius aligned" flag. That flag is what applies the angle to the
instance BODY; without it CATIA moves each copy to its angular position and
leaves it parallel to the seed. The volume is `count × seed` either way, so the
tool, its docs and its self-check all called it a success.

### Fixed — a circular pattern that only translated its instances

- Measured through the tool on B30, 8 copies of a 400 mm bar around X:

  ```
  radius_aligned=false   Y +-500   Z +-305     <- what shipped until 0.3.41
  radius_aligned=true    Y +-500   Z +-500     <- 8-fold symmetry, correct
  ```

- `Z +-305` is exactly `p → p + (R·c − c)`: the copies sit at 0/45/…/315° and
  each keeps the seed's orientation. Eight copies of one body at 45° must produce
  an 8-fold symmetric union, so the difference is not subtle - it is a fan whose
  blades point the wrong way, or a crank that does not crank.
- `radius_aligned` is now an argument, **default true**, and the reply states
  which mode produced the copies: "rotated with the pattern" or "placed at its
  angle but NOT rotated". `false` remains available for the case where it is
  right - a ring of identical bosses, where orientation carries no meaning.
  **This default is a breaking change**: a script that never passed the flag gets
  different geometry from 0.3.42 on, and the geometry it gets now is the one the
  call was always meant to produce. (Noted 2026-10-31 — the value changed in
  silence, which is the same mistake the flag itself had been making.)
- The tool description used to say the volume change "is the only trustworthy
  signal that the instances were actually built". That sentence is why this
  survived eleven rounds: the volume proves the count, not the orientation. It
  now says so, and names the bounding box of an asymmetric seed as the check.

### Note for anyone verifying this

A cube or a cylinder cannot tell the two modes apart: their envelope is the same
whichever way they are turned. The report's own `PatternProbe2` measured ±505 and
looked correct for that reason. Use a bar, an off-centre block, or anything
without rotational symmetry.

### Reviewed after shipment, and deliberately not changed

Re-verified 2026-10-31 against the scanner's two probe parts, independently:
`PatternProbe42` (default) gives bbox X ±5 / Y ±500 / **Z ±500**, inertia
Ixx 0.0330693 with **Iyy = Izz = 0.0165373**, all three products of inertia 0,
centroid (0, 0, 0), volume 320 000 mm³ - all three criteria hold.
`PatternProbe42b` (explicit `false`) gives Z ±305, reproducing the old envelope
digit for digit, which also proves the preserved behaviour is what it claims.

One suggestion came back with that check: put the expected bbox shortfall in the
`false` reply, along the lines of "Z will lack the 45° component". It is not
being done, and here is why, so it does not come round again:

- The number cannot be produced without knowing the seed's transverse extent,
  which `circ_pattern` does not measure. Getting it means one more envelope
  read (0.1-10 s depending on regime) added to the degraded path, for a branch
  the caller asked for explicitly.
- Whatever "the missing component" would say is already said, without the
  measurement: the `false` reply states the copies stay parallel to the seed and
  that the volume cannot show it. A tolerance printed in advance invites the
  reader to trust a number instead of looking at their own part.
- This layer is frozen. The rule agreed at 0.3.39 was: once two consecutive
  acceptance rounds bring no P1/P2 and every remaining finding is wording, stop
  shipping versions for findings of that kind. This round had none of either
  kind.

If a caller really wants the number, `catia_get_bounding_box` is one call away,
and it is the only answer that describes the part instead of predicting it.

### Measured

```
773 tests (3 added: the flag reaches the factory as True by default, the
translation-only mode says so, and the schema advertises both).

B30, one run, same document builder each time:
  shipped call (default)   Y +-500  Z +-500   correct
  radius_aligned=false     Y +-500  Z +-305   the reported defect
  radius_aligned=true      Y +-500  Z +-500   correct
```

`scripts/circ_pattern_probe.py` reproduces that comparison.

## [0.3.41] — 2026-10-30 · a scratch set that left the body out of work

0.3.40 said the fillet failures of 2026-10-29 were "not reproduced, probably edge
references rounded through 4-6 decimals". That was measured on a fresh document,
which is exactly the case that works. The 2026-10-30 report found the variable:
**any GSD write**. Both observations were true; the attribution in 0.3.40 is
withdrawn here.

### Fixed — `catia_fillet(edge_anchors=...)` failed in any document that had seen a GSD write

- Measured on B30 with one box and one `catia_gsd_point`:

  ```
  pure document          anchors CREATED    name CREATED
  after one gsd_point    anchors REFUSED    name CREATED
  after deleting it      anchors REFUSED    name CREATED
  ```

- The reference was never the problem. Adding a HybridBody leaves CATIA's
  `Part.InWorkObject` on the geometrical set, and a Part Design factory called in
  that state answers `AddNewSolidEdgeFilletWithConstantRadius 失败` about a good
  edge. The same reference builds the fillet the moment `InWorkObject` is set
  back to the body - measured one line apart.
- Why only the anchor path: it creates a scratch point set to measure distances
  (`_ProbePoints`), and creating that set is itself a HybridBody write. Deleting
  it does not move the in-work object back. In a pure document deleting the only
  set happens to fall back to the body, which is why the path looked healthy
  there.
- `_ProbePoints` now remembers what was in work when it was constructed and
  hands it back after the delete and the rebuild. A caller who deliberately put
  a datum plane in work gets that back, not the body.

### Fixed — a rejected single feature raised `NameError: name 'body' is not defined`

- `_safe_update`'s rollback line read a free variable `body` that no caller
  passed, so the first refused fillet/chamfer/mirror/shell/thickness/boolean
  raised a Python error instead of the "rolled_back: true/false" sentence - and
  the dead node stayed in the tree, which is the state that makes every later
  update of the part fail.
- `_remove_feature`'s docstring already promised to restore the in-work object
  after a rollback; the code did not. Both are now true, and the body is passed
  through from the fillet path.

### Not a defect — `catia_set_active_body` "does nothing the first time"

- The tool sets `Part.InWorkObject` and reads it back, and answers with a warning
  naming both values when CATIA kept a different one. The report's own note says
  a document switch happened between the two calls; no change made.

### Measured

```
770 tests (4 added: the probe set hands the body back, a foreign in-work object
is left alone, a rejected feature rolls back, the body reaches the rollback).

B30, one matrix run, same edge and same anchor each time:
  stage 1  pure document        anchors CREATED   name CREATED
  stage 2  + one gsd_point      anchors CREATED   name CREATED   (was REFUSED)
  stage 3  point deleted        anchors CREATED   name CREATED
```

`scripts/fillet_anchor_matrix.py` reproduces that matrix. It - and the other two
probe scripts - now assert the active document before every mutation, because
one run placed three fillets in an acceptance user's finished part: `catia_new_
part` does not reliably leave the new part active, and a mutation lands in
whatever is active instead.

## [0.3.40] — 2026-10-29 · a batch that forgot what it was told, a loft that added itself twice

The 2026-10-29 report was written against 0.3.39 by someone rebuilding a 12-part,
80-instance Strandbeest from a text specification. Nine findings. Four of them
were settled by one measurement each — reproduced on B30 in documents this
release creates and closes — and three of those four were code. The fourth is
recorded below as NOT reproduced, because "five fillets failed" and "fillets
always fail" are different claims and only one of them is true.

### Fixed — a `placements` batch dropped the rotation convention (report §1, P1)

- `catia_set_component_transform` read `rotation_convention` **inside** the
  `rotation_rows` branch, but the batch branch returned first. So
  `placements=[...]` plus a top-level `'basis'` applied every entry as `matrix`:
  the nine numbers went in transposed, the reply said `convention=matrix`, and
  nothing errored.
- 32 of 80 instances were placed wrong. The 48 mirrored instances hid it: a
  mirrored rotation is symmetric, and a symmetric matrix is its own transpose.
  Volume stayed correct to the digit, because a rigid transpose does not change
  a volume — only the per-instance centroid did, and the assembly centroid was
  off by ~38 mm.
- The convention is now read and validated **before** the batch branch, inherited
  by every entry that does not set its own, with `overridden_by` counted. The
  schema says so, and top-level keys the batch did not consume are named in
  `ignored_top_level_keys` instead of disappearing.
- The report's suggested fix — transpose in the `basis` branch — would have
  broken the single-call path, which was correct all along. Measured on B30 after
  the fix: two instances, `rotation_convention='basis'` at the top level,
  `inherited_by: 2`, local X reads back as `(0, 1, 0)` where `(0, 1, 0)` was
  asked for. Before the fix the same call stored `(0, -1, 0)`.

### Fixed — a two-section ruled loft failed with `AppendHybridShape 失败` (report §3)

- `_ruled_loft` appends each blend to the geometrical set as it builds it, then
  handed a **single** blend to `_finish`, which appends again. Appending an
  element that is already in a body fails with
  `方法 AppendHybridShape 失败`, which is the error the report measured twice.
- It only happens with exactly **two** sections: three or more end in a new Join,
  which is appended once. That is why the 2026-10-24 smoke test (three circles
  r=10/20/10) passed and a fan blade lofted from y=40 to y=540 did not.
- Measured on B30, two circles r=10 at z=0 and r=20 at z=100: before, `ruled=true`
  answered `方法 AppendHybridShape 失败`; after, the surface is created and the
  same pair still lofts smooth with `ruled=false`. Regression test asserts the
  geoset receives exactly one append for two sections and three for three.

### Added — `catia_delete_feature` reaches into geometrical sets (report §4)

- The search walked `body.Shapes` and `body.Sketches` only, so every GSD element
  answered "No feature or sketch named ...", stayed visible, and was measured by
  the STL envelope it was supposed to be out of.
- It now also walks `HybridBodies` depth-first — `HybridShapes`, `HybridSketches`
  and the sets themselves (nested sets included) — and reports the kind it
  deleted (`GSD element`, `sketch in a set`, `geometrical set`). A solid feature
  of the same name still wins, because that is the one a caller rebuilding a
  solid means.
- Measured on B30: `Deleted GSD element 'TMP_CIRCLE'.` and it is gone from
  `catia_list_features`.

### Changed — a closed spline says what its closure costs (report §5, §8)

- `closed=true` closes by repeating the first point. That is documented, but the
  consequence was not: the seam has no tangent continuity, so the curve can
  overshoot there, and a project + split + thick_surface chain built on it can
  leave a zero-volume sliver that **both** bounding-box routes then measure.
  The report's 81-point aerofoil did exactly that: volume correct to +0.085 %,
  envelope wrong by 2.8 mm, one 12.75 mm degenerate edge outside every source
  surface.
- The reply now says this at the moment the spline is drawn. The geometry is
  unchanged — a periodic spline is a different API, not a different flag.

### NOT reproduced — `catia_fillet` failing on every edge (report §2)

- The report read five failures across four parts and three radii as "systematic,
  not a usage problem". A fresh 40 x 20 x 20 box, R10 on its first edge, succeeds
  on B30 with 0.3.40 unchanged in that code path.
- So the failures are real but specific to those parts or those edges — most
  likely the edge references, since all four parts had sketches whose arcs had
  been round-tripped through 4-6 decimals (the report's §7 records open-profile
  failures from exactly that). Keeping this as a "known failure" would have sent
  the next reader looking for a bug in the fillet call that is not there.
- `scripts/b30_repro_v0339.py` repeats all four measurements; it creates its own
  documents and closes them, and never activates an open user document.

### Measured

```
766 tests (15 added).

B30, one run each:
  #1 batch basis        inherited_by 2/2, local X -> (0,1,0) == asked   MATCH
  #2 fillet R10 box     succeeded on Edge.1                            not systematic
  #3 ruled loft 2 sec   before: 方法 AppendHybridShape 失败 / after: created
  #4 delete GSD element Deleted 'TMP_CIRCLE', absent from the tree      ok
```

## [0.3.39] — 2026-10-29 · the acceptance table, done by a machine

This release adds no field. It deletes three implementations of one function,
renames a field that asserted a cause it never measured, and turns the
"which route is missing which key" table into a test. The previous eleven rounds
each closed one or two cells of that table — three fields across seven routes is
twenty-one cells, and every one was filled in by hand, which is why two people
were still finding one or two empty cells per round after eleven rounds.

### Added — one `regime` function, seven routes, and a matrix test that keeps it

- `catia_mcp/regime.py`: `SessionBooks.describe` returns the same six keys on
  every measuring route — `regime`, `after_cold`, `session_first_parts`,
  `parts_total`, `cold_reasons`, `elapsed_note` — including the two EMPTY
  branches, which published none of them.
- `tests/test_route_matrix.py` walks all seven routes (box: assembly / empty /
  single part; mass properties: assembly / empty / named part / active part) and
  asserts the key set, the arithmetic (`sum(cold_reasons) == session_first_parts`,
  `session_first_parts <= parts_total`), the cost closure
  (`parts_ms + overhead_ms == elapsed_ms`) and the three-key `overhead_breakdown`.
- It also reads the `route=` literals out of `measurement.py` and compares them
  with its own table, so a new branch cannot be added without a row. That is the
  seam the acceptance table rotted through: the code grew a route, the table did
  not.
- Measured on B30 through the server, one call each: box cold/warm/warm =
  `cold`/`warm`/`warm` with `after_cold` `null`/`true`/`false`; empty product =
  `not_measured` and it does not move the flag for the next real call; mass
  properties on the named part and on the active part answer the same six keys;
  closure exact on all seven (833.1 = 487.7 + 345.4; 394.0 = 141.6 + 252.4;
  9.8 = 0.0 + 9.8).

### Changed — `cold_parts` is `session_first_parts`, and each part says why

- The old name asserted a cause the count never measured: "these parts were
  cold". The 2026-10-29 run falsified it — 26 of 28 parts were **no slower at
  all** on their second reading (0.97×–1.13×), and the two that read 21×–26× were
  paying for an **STL export**, not for a build.
- `parts[].cold_reason` now says which JOB a part's first reading was:
  `topology`, `mesh_export` or `mass_properties`. Recorded at the moment of the
  reading, because a part's route is only known once its box exists.
- The cold note no longer claims "CATIA builds a part's internal representation on
  the first topology read". It says what the book counts, names the jobs in that
  count, and points at this call's own fields. Nothing in it is a multiplier, a
  range, or a cause.

### Fixed — a warm reply quoted a delta between two different scopes

- `elapsed_note` compared this call against the previous warm call on the same
  document, whatever either call had measured. A `component='P05.1'` narrowing
  (one instance) against the whole 70-instance assembly printed **−67 %**, which
  is the scope, not the machine.
- Each book now stores the scope with the warm time (component filter and instance
  count) and quotes a delta only between two calls of the same scope. Two
  different scopes get a sentence naming both. Measured on B30: the narrowed call
  after two full ones says "the previous warm call on this document measured a
  different scope (the whole assembly, 1 instance(s), against component 'REL38.1',
  1 instance(s) here), so no delta is quoted" — and contains no `%`.

### Fixed — every pre-execution rejection has one envelope (report B §5.1, §5.5)

- `catia_run_plan(steps=[])` raised `ValueError`, which the server turned into
  `COM_ERROR` plus "inspect the CATIA model before retrying" and a `recovery`
  block — for a plan that never opened a document.
- A **writer** whose arguments failed the outer schema got the same recovery block
  (`recovery=NO_RECOVERY if read_only else None`), so `catia_pad {}` was told the
  model changes were not verified. A validate-stage rejection happens before the
  first COM call, whoever the tool is.
- `catia_mcp.results.reject_validation` writes all of them: `ok: false`,
  `data.failure_stage: "validate"`, `effects.modified: false`, no `recovery`,
  `data.next_actions`. Measured on B30: unknown tool, `catia_pad {}`, empty plan,
  bad step args and bad `expect` all answer that shape, and a valid plan still
  runs (`PLAN_OK`) and still dry-runs (`PLAN_VALID`).
- `expect` is validated like `steps`. A value that is not a number is
  `INVALID_EXPECT` **before** the model changes, not `ASSERTION_FAILED` after it;
  an entry that is not an object used to be skipped silently, so a plan whose
  assertions were malformed answered `PLAN_OK` with an empty `assertions` list.

### Note — the tests that asserted wording were rewritten to assert facts

- Sixteen assertions across v0325–v0338 checked a sentence fragment in a source
  file ("324 ms and then 549 ms", "FIRST time in this ", `cold_parts`). Those are
  the same failure as the code: a contract bound to a phrase. They now assert the
  fields, the notes' properties (no multiplier, no unlabelled constant) and, where
  the sentence matters, that the one implementation contains it.
- `_MEASURED_PARTS`, `_part_times`, `_inertia_times`, `_last_call_was_cold`,
  `_last_inertia_cold`, `_warm_elapsed` and `_inertia_warm_elapsed` are gone.
  Session state is one `SessionBooks` at module level (`M.reset_session_books()`
  for tests), because two tool objects talking to one CATIA share a session and a
  second book answers "first time" about a part this server already read.

- 754 tests pass (37 new in `tests/test_route_matrix.py`), plus sixteen assertions
  in eleven older files updated — they required the field names and phrases this
  release removed.

## [0.3.38] — 2026-10-29 · one wrong name is one code, and the cost a narrowed call never reported

### Fixed — a wrong document name was a CATIA fault on the one tool about document names (report 1, P1)

- Four tools, one input (`document='NOPE37.CATPart'`), two answers: three said
  `DOCUMENT_NOT_FOUND` and `catia_activate_document` said **`COM_ERROR`** - and
  then appended the blanket paragraph *"CATIA reports most automation failures as
  a bare 'method failed' … check whether `in_work_object` is a geometrical set"*
  to a call that never touched a body and had already printed the list of open
  documents. The message said *"No open document named"*, the phrase table looked
  for *"matches"*, and the mismatch fell through to the bare-call default.
- The raise site now carries the code itself (`CodedError(code=
  "DOCUMENT_NOT_FOUND")`, `modified=False`, two next actions about the ARGUMENT:
  use a name from `catia_list_documents`, or open the file first). The phrase
  table gained `"no open document named"` as well - not because the contract
  should rest on wording (0.3.32/0.3.33 both fixed that mistake), but so a future
  raise site that forgets the code still cannot answer `COM_ERROR`.
- Measured on B30: all four tools answer `DOCUMENT_NOT_FOUND`; the reply has no
  `recovery` block, no `in_work_object` paragraph, and
  `data.next_actions` + `data.next_actions_note`.

### Fixed — two notes were glued together, and one of them contradicted the other (report 1, P3 / report 2, §6.4)

- A document that is both a component of an open assembly and one of two copies
  with the same name read:

  ```
  … open it with catia_open_document (or measure it by name with document=) 2 open
  documents carry this exact name …
  ```

  No full stop, and `document=) 2` reads like an argument. Worse, the first half
  ADVISES the name and the second half REFUSES it.
- Notes are now collected as sentences and joined; the component advice is
  dropped when the name is shared, because for that document only the path works.
  Measured on B30 with a real case (`REL38.CATPart` saved + a second unsaved copy,
  and used by `ASM38C.CATProduct`):

  ```
  used by an open assembly, so it may have no window of its own; if
  catia_activate_document refuses it, open it with catia_open_document. This exact
  name is carried by 2 open documents (CATIA names an unsaved document after its
  part number), so document='<name>' is ambiguous and is refused with
  DOCUMENT_NAME_AMBIGUOUS - pass this entry's path instead.
  ```

### Fixed — `parts_ms` said "these two terms" and had three (report 2, §6.1, P2)

- The part route's note described `parts_ms` as *"`measure_ms` reading volume /
  area / centroid, `tensor_ms` borrowing the activation"*, and three samples were
  **18.9 / 18.9 / 17.9 % short** of it (791.6 / 727.7 / 28.8 ms) - a stable gap,
  not jitter. Same failure as the four-key `overhead_breakdown` this project had
  just fixed, one field over: a caller who adds what the note names gets a number
  that disagrees with the field beside it.
- `parts_other_ms` names the remainder (main body, shape count, density
  arithmetic, building the reply) on **both** part routes, and
  `measure_ms + tensor_ms + parts_other_ms = parts_ms` closes to 0.1 ms. Measured
  on B30: `4432.4 = 101.6 + 4318.0 + 12.8`, delta 0.0.
- The window also moved: `tensor_ms` used to stop right after `_tensor_for`, so
  the work of explaining WHY the tensor is missing - which asks the connection
  which assemblies hold the part, walking every open product - landed in no field
  at all. That was most of the 18.9 %.

### Added — the assembly inertia route answers the same regime question (report 1, §5.1)

- `catia_get_bounding_box` has published `after_cold` / `cold_parts` /
  `elapsed_note` since 0.3.34-0.3.36; `catia_get_inertia` on an assembly - the
  route that reads every part's mass properties - published none of them, so "is
  this number cold or warm" had no answer on the route where it matters most.
- It publishes `cold_parts`, `parts_total`, `parts[]` (`part`, `instances`,
  `volume_mm3`, `area_mm2`, `elapsed_ms`, `first_measure`, and `cold_ms` /
  `cold_warm_ratio` once both regimes have been seen), `after_cold` and
  `elapsed_note`. The book is **separate** from the box route's: those numbers are
  the vertex sweep, these are mass properties, and a part whose box is warm can be
  cold here - dividing one by the other would produce a ratio that means nothing.
- Measured on B30, 10 instances of a 24 000 mm³ pad: cold 411.1 ms
  (`parts_ms` 138.8), then 371.0, then 371.1, with `after_cold` `null` → `true` →
  `false`, real per-part `cold_warm_ratio` 1.04 → 1.07, and
  `parts_ms + overhead_ms = elapsed_ms` exact on all three.
- An empty product says `after_cold: null` with a note that it is *not
  applicable* and does not move the flag for the next real call.

### Fixed — a narrowed call spent time it did not report, on a re-read it did not need (report 2, §3.1)

- `component=` narrows to one instance, and then asked "is the same part also
  nested in a sub-assembly?" by re-reading the WHOLE component list, poses
  included. On 70 instances that is a second full placement read for a question
  about structure - which is how a narrowed call came out **+31 % dearer than the
  full scan it replaced** (6 309.9 ms against 4 815.1 ms on one part).
- Two things were wrong, and the second is worse than the first: the re-read was
  unnecessary (`_top_level_sub_assemblies` asks each child whether it holds
  products - one call per child, no placement read at all), and it happened
  **after `elapsed_ms` had already been stamped**, so the reply was short by
  exactly the time it took. A call costing 1.31 s reported 1.02 s.
- Same-session A/B on B30, 10 instances, 6 calls each, alternating checkouts:

  | | 0.3.37 | 0.3.38 |
  |---|---|---|
  | wall clock | 1 110-1 314 ms | 934-1 078 ms |
  | spent after `elapsed_ms` was stamped | 247-288 ms | 93-118 ms |
  | reading the component list | 340-360 ms | 170-195 ms |

  On the report's 70-instance assembly the removed read is ~800 ms, which is the
  +31 % they measured; the tool now reads the list once.

### Changed — no multiplier without three sessions (report 2, §6.2 and §6.5)

- 0.3.37 replaced one session's `1.30x / 15.10x` with a range from the 0.3.36
  run. The next session falsified the range: all seven 12-cell parts read
  1.93x-3.70x, **above** its 1.81x ceiling, and P01 read 18.84x against 17.25x.
  Fourth time this pattern has appeared (0.3.34 `overhead_note`, 0.3.35
  `elapsed_note`, 0.3.36 and 0.3.37 `cold_warm_note`).
- `cold_warm_note` and the cold `elapsed_note` now quote **no** multiplier at
  all - not a range, not a version-tagged pair. They publish the mechanism and
  point at `parts[].cold_warm_ratio`, which is this call's reading. The rule the
  report proposed is adopted as the standard: **a range is published only if it
  holds in three independent sessions; otherwise mechanism + the field.**

### Fixed — an empty product got the cost block from one aggregator only (report 2, §6.3)

- `catia_get_inertia` answered an empty product with `parts_ms: 0.0`,
  `overhead_ms`, a three-key `overhead_breakdown` and `poses_route`;
  `catia_get_bounding_box` answered with `elapsed_ms` and nothing else - while the
  inertia note says *"the same three buckets `catia_get_bounding_box` publishes"*.
  The numbers are trivial (7.6 ms); the vocabulary is not, because a caller that
  reads the block had to branch on which tool answered.
- Measured on B30 (`v36_empty.CATProduct`): `parts_ms 0.0`,
  `overhead_ms 7.6`, `overhead_breakdown {7.4, 0.0, 0.2}` summing to it,
  `poses_route: one_call`, `after_cold: null`.

### Changed — the two ambiguity refusals share one formatter (report 1, §5.2)

- `catia_get_inertia` described a candidate as `'X' (never saved - no path to name
  it by)`, `catia_run_plan` as `'X'` - dropping the one fact the advice depends on
  ("pass the path instead" is impossible for a copy that has no path).
  `CATIAConnection.format_matches` now writes both sentences. Measured on B30:
  `'REL38.CATPart' at 'F://cat_bench//REL38.CATPart'; 'REL38.CATPart' (never saved
  - no path to name it by) (active)`.

### Changed — `poses_route_note`'s 303.3 ms has an owner (report 2, §6.6)

- It said *"in the 2026-10-28 acceptance run"*, which reads as the reporter's own
  run - the one where the same field read 166.5 ms (and 378.8 ms a day later). It
  now says "one B30 run on 2026-10-28" and quotes the other two readings as what
  they are: the same line, three machines, three numbers.

### Note — `tensor_partial_route` is from 0.3.24, not new (report 2, §5.4)

- It is documented under `[0.3.24]` ("replaces the seventh line of
  `tensor_reason` prose with a `{code, tool, shape, answers, does_not_answer}`
  object") and has been in every reply of that shape since. Nothing in 0.3.37
  added it; the previous report's harness did not reach the branch.

### Note — the warm number is not a baseline (report 2, §8.8)

- The report asks that this release's 16.2 s warm figure not be written into the
  CHANGELOG as the new baseline, because the same code measured 22.1 s one
  session earlier and the per-call resolver can account for ~10 ms of a 5 900 ms
  change. Agreed, and not written. What this release claims about performance is
  only what it measured itself: the narrowed route's removed re-read (table
  above), and nothing about the assembly's steady state, whose spread is
  session-shaped.

- 717 tests pass (12 new in `tests/test_reported_issues_2026_10_29_v0338.py`),
  plus two 0.3.32/0.3.34 assertions updated: they required the multipliers this
  release removed.

## [0.3.37] — 2026-10-28 · every document was its own twin, and the cost that was not per cell

### Fixed — the duplicate-name WARNING counted every document as its own twin (reported P1)

- 0.3.36 taught the resolver to refuse a name that means two documents, and then
  built a warning on top of it with a comparison that cannot work:

  ```python
  return [row for row in rows() if row["name"] == name and row["doc"] is not doc]
  ```

  `Documents.Item(i)` builds a **new Python wrapper** on every access, so `is` is
  false even for two handles to one document - measured on B30 and quoted by the
  reporter from B32: `Item(1) is Item(1) → False`, `Item(1) == Item(1) → True`.
  Every document therefore had one twin - itself - and one sentence was wrong
  twice: a part created under a name the session had never used was told
  *"Another open document is already called `SOLO36.CATPart` (1 of them)"*, and
  activating a unique name said *"2 open documents carry that name"* while
  `catia_list_documents` said 1 in the same reply.
- Identity now comes from one place, `CATIAConnection.same_document`, which
  compares through COM (`==`) and falls back to name+path only when the build
  refuses to compare. `_document_rows` marks the active row with it too - that
  line was already right, and having two definitions was the defect.
- Consequences: a warning appears only when there IS another document
  (`(1 of them)` for a pair), `catia_activate_document` counts the pair as 2, and
  a fresh name says nothing at all. Measured on B30 with a real pair
  (`v36_dup.CATPart`, one saved one unsaved): unique name → plain
  `Activated document: 'v36_part.CATPart'`; the pair → `2 open documents carry
  that name`; `catia_new_part('SOLO37B')` → no warning.

### Fixed — a read-only failure lost its `next_actions` (reported P2)

- `DOCUMENT_NAME_AMBIGUOUS` carries two next actions, and it is raised almost
  only by `catia_get_*` / `catia_measure_*` - which are read-only, and read-only
  failures publish no `recovery` block (0.3.34: a tool that cannot write has no
  model to repair). The block was doing double duty: it carried both the repair
  advice and the ARGUMENT advice, so suppressing it dropped the two sentences
  the CHANGELOG promised.
- When the block is suppressed and the raise site knows what to do, the actions
  now travel in `data.next_actions`, beside the `candidates` they describe, with
  `data.next_actions_note` saying why they are there. A tool that DOES write
  still gets them inside `recovery`; nothing is invented when the raise site said
  nothing.

### Fixed — `sum(overhead_breakdown.values())` over-counted (reported P3)

- 0.3.36 added `component_lookup_ms` INSIDE `overhead_breakdown` and said in the
  same release that *"the three terms still add up to `overhead_ms` exactly"* -
  true of the three, false of the dict, which now had four keys. A caller who
  followed 0.3.34's note and summed the block silently added 5.8 ms it should
  not have. Renaming the key would not have helped: `sum()` does not read names.
- It is published **beside** the block now (`reply["component_lookup_ms"]`, in the
  cost-first order), the block has exactly three keys again, and `overhead_note`
  says so in words: summing the dict is safe; the lookup is a part of
  `components_doc_ms`, so subtract it, do not add it.

### Fixed — one session's cold/warm multipliers were written as the fact (reported §6.1, third time)

- `cold_warm_note` quoted `1.30x on a 12-cell part, 15.10x on a 1207-cell part,
  measured in one session` - 0.3.35's run. The same model in the 0.3.36 run read
  1.15x-1.32x and 12.29x. Both versions and both ranges are in the note now, and
  it says out loud that any single multiplier is a reading, not a constant.
- This is the same failure as 0.3.34's `overhead_note` and 0.3.35's
  `elapsed_note`, in the release that fixed the second one. The rule that keeps
  being relearned: a number measured once is published with its version and its
  range, or not at all.

### Fixed — `catia_get_inertia`'s PART route had no cost account (reported §6.2)

- The assembly route has published `parts_ms` / `overhead_ms` /
  `overhead_breakdown` since 0.3.36; the part route published `elapsed_ms` and
  nothing else, which made "174.3 ms here, 2 117.3 ms there, same tool" a
  question the reply could not answer. Both part routes now publish
  `parts_ms`, `overhead_ms`, `measure_ms`, `tensor_ms` and an `overhead_note`,
  with `parts_ms + overhead_ms = elapsed_ms` closing exactly (measured on B30:
  173.4 = 173.4 for the active part).
- `tensor_ms` is the field that answers the report's question: on B30 a part
  reached by `document=` spent **10 210 ms of its 14 855 ms borrowing an
  activation that failed** - the cost was in the attempt, not the measurement.

### Fixed — `tensor_reason` accused an independent part of being a component (reported §6.3)

- One code, `no_own_window`, asserted *"this part is a component of an open
  assembly"* about every part whose tensor could not be read - including parts
  reached through `document=` that no assembly references, where
  `catia_list_documents` printed no `component_of` in the same breath. The
  advice was wrong in the same way: it sent the caller to look for an assembly
  that does not hold the part.
- Two codes now, decided by the reading the listing already prints
  (`CATIAConnection.component_usage`, one definition shared by both tools):
  - `nested_in_assembly`, naming the assemblies that DO hold the part;
  - `not_activated`, when none does - a focus refusal, fixed by
    `catia_activate_document`, not by looking for an assembly;
  - and `unreadable` when CATIA raised on the query itself.

### Fixed — the post-cold note cited a field that is not in the reply (reported §6.4)

- On the FIRST warm call after a cold pass the note ended *"compare it with the
  previous warm call quoted above"* - but that call is the session's first warm
  one, so the only numbers "above" were the other session's, which the same
  sentence had just told the reader not to use. Three cases now: no previous
  warm call at all (say so), a previous one that is not quoted here (say the
  number and that it is not a trend), or the steady state, where the delta IS
  quoted.

### Added — `walk_other_ms` is 50x smaller on the inertia route, and now says why (reported §6.5)

- Same field name, different job: `get_inertia` moves one centroid per instance,
  `get_bounding_box` moves each part's whole vertex cloud (9.4 ms against
  463-486 ms for one 70-instance assembly in the acceptance run). The inertia
  route's `overhead_note` says so, so the next reader does not conclude that one
  of them has been optimised.

### Performance — the regression was the name resolver, not the per-cell sweep (report 2, §3)

The report asked for a decision rather than a guess ("`k` went up is a fact, why
is unknown"), and gave three experiments. Two of them are done here.

- **The sweep is unchanged.** `git diff v0.3.35..v0.3.36` touches no line of the
  vertex-sweep path (the only measurement.py changes are notes, the narrowed
  lookup timer, and `_mesh_export`'s restore-by-object). A same-session A/B on
  B30 (`v36_part.CATPart`, alternating checkouts, 8 calls each, twice) measures
  the sweep itself at **38-40 ms on both** - identical within noise.
- **But `document=` calls DID get slower in 0.3.36, and by a fixed amount.** The
  duplicate-name check enumerates every open document and reads `Name` AND
  `FullName` for each. On B30 each late-bound property read costs 1.3-1.9 ms
  (`Item(i)` 0.82 ms, `+Name` 1.27 ms, `+FullName` 1.94 ms; 8 documents: full
  rows 28.5 ms, names alone 16.7 ms), so every `document=` call paid +28 ms on a
  call that used to take 56 ms. Measured A/B: 0.3.35 **56 ms**, 0.3.36 **80 ms**
  (+43 %), same part, same session.
- Fixed by reading the cheap thing first: `_document_rows(with_paths=False)`
  reads names only, and `document_matches` uses it unless the key looks like a
  path or the name is shared (both cases still get the full rows, and both are
  the rare answer). A/B after the change: **56 ms vs 66 ms** (+18 %), and the
  remaining 10 ms is one name-only enumeration - the price of never answering
  with the other model. The part routes pay it once per call, not per cell.
- Still unverified: the report's own +16.4 % warm figure. Its machine had 19 open
  documents (~40 ms of resolver per call), which cannot account for 3 259 ms.
  Their `f`/`k` separation stays unexplained, and this release does not claim to
  explain it.

- 705 tests pass (22 new in `tests/test_reported_issues_2026_10_28_v0337.py`),
  including one that pins the pywin32 behaviour the P1 came from: a collection
  that mints a fresh wrapper per access.

## [0.3.36] — 2026-10-28 · two documents can have one name, and a number you cannot tell apart is worse than an error

### Fixed — `document=` returned the OTHER model when two documents shared a name (reported P1)

- `_resolve_open_document` documented its own premise: *"A name is unambiguous"*.
  That premise was false, and this server is what breaks it - `catia_new_part` /
  `catia_new_product` set the part number, CATIA uses it as the document name, so
  calling either twice with one name leaves **two documents called
  `DUP35.CATPart`**. The resolver returned on the first hit, so
  `catia_get_inertia{document='DUP35.CATPart'}` answered **16000 mm³ for the
  24000 mm³ model that was in front** - no error, no hint, the name echoed back.
  The reporter nearly filed it as a regression of 0.3.28's sub-assembly work.
- Name resolution now lives on the connection, one definition for every tool
  (`_document_rows`, `document_matches`, `resolve_document`,
  `describe_matches`), and it **collects every match instead of stopping at the
  first**. Rules: a full-PATH match beats a name match (a saved document's
  `FullName` is the only thing that tells two same-named copies apart); one match
  is that match; anything else raises `DOCUMENT_NAME_AMBIGUOUS` with
  `data.candidates` (`document`, `path`, `active`, `saved`) and two next actions.
  Measured on B30: bare name → refused, listing both copies with paths;
  `document='F:\cat_bench\v36_dup.CATPart'` → 16000 (the saved one);
  `catia_get_inertia{}` right after → 24000 (still the document that was in front).
- `catia_measure_topology` had a second copy of the same loop; it calls the same
  resolver now and refuses with the same code.
- The tool that CREATES the duplicate says so: `catia_new_part` /
  `catia_new_product` compare the new document's name against every open document
  and warn at creation time, when renaming is still cheap. `catia_activate_document`
  says it activated the first of N same-named documents, and
  `catia_list_documents` flags each entry with `name_shared_by` plus a note
  pointing at the path.
- **Found while verifying the above, not reported:** `_tensor_for` and
  `_mesh_export` borrow the activation (the tensor only exists for the active
  document) and restored it **by name**. With a duplicate pair that restore
  activated the wrong twin - measured: the active document went from the unsaved
  `v36_dup.CATPart` to the saved copy after a named `catia_get_inertia`, so the
  NEXT no-argument call measured the other model. Both now keep the previous
  document as an OBJECT and re-activate that. `_tensor_for` also checks identity,
  not name, before believing that `Activate()` worked.

### Fixed — `after_cold` was a missing key, and its sentence pointed the wrong way (reported P2 ×2)

- The cold reply omitted `after_cold` entirely, so `reply["after_cold"]` raised
  KeyError on the one call where "which regime is this?" is the whole question -
  two fields away from the `poses_route` hole 0.3.35 had just closed, in the same
  object. It is three values now and always present: `null` (this call was
  cold), `true` (first call after a cold pass), `false` (steady state).
- The post-cold sentence asserted "read it as an upper bound" from one
  afternoon's numbers (0.3.34: +27.4 %; **0.3.35 measured -0.8 %, the opposite
  direction**). It now names both measurements, says the direction is session
  state rather than a property of this code, and stops calling it an upper bound.
  The quoted seconds carry their version, like `overhead_note` already did.
- The reply also publishes **this session's own difference**: the previous warm
  `elapsed_ms` for the same document, and the current call's delta against it.
  A number from another session is now a fallback, not the default.

### Fixed — per-part cold/warm ratio, because the aggregate is a weighted sum (reported observation)

- `parts[]` entries now carry `cold_ms` and `cold_warm_ratio` once both regimes
  have been seen, plus a note. On one unchanged model the aggregate read 4.65×
  (0.3.30), 7.6× (0.3.31), 7.24× (0.3.33), 9.11× (0.3.35) - not drift, a weighted
  sum: the acceptance run measured **1.30× on a 12-cell part and 15.10× on a
  1207-cell one in the same session**. The cold note says so and points at the
  terms instead of quoting the total as a property of CATIA.

### Fixed — the narrowed call's cost was labelled as "that one read" (reported P2)

- `components_doc_ms` for `component=…` was 303.3 ms on 70 instances - 33.5 % of
  the full sweep's placement cost for ONE pose, and 3× the 95-101 ms a single
  unfiltered read costs. The difference is matching the requested name against
  every component. `overhead_breakdown.component_lookup_ms` now times that
  separately (sub-bucket, so the three terms still add up to `overhead_ms`
  exactly), and the note says what it covers.

### Fixed — a customised failure no longer ends with the COM_ERROR sermon (reported P3)

- `SKETCH_NOT_FOUND` / `DOCUMENT_NOT_FOUND` / `NO_MATERIAL` got their own
  `next_actions`, but `message` still appended *"CATIA reports most automation
  failures as a bare 'method failed' … before reading that as a bad sketch, check
  the state above"* - directly below a line saying the sketch name does not
  exist, and for a document that is not open it pointed at a body the caller does
  not have. That paragraph is now only added when the failure came from COM, i.e.
  when the exception carries no code of its own. `Session state:` stays either
  way - it is a reading, not a diagnosis.

### Fixed — `recovery` on a read-only tool when it failed validation (reported P3)

- `is_read_only` was queried only in the `except` branch, so
  `catia_list_components{names_only: 'yes please'}` answered with a full recovery
  block ("inspect the CATIA model before retrying") while the same tool failing at
  execution answered with none. It is computed once, before the first failure
  path, and `UNKNOWN_TOOL` / `INVALID_ARGUMENT` publish no recovery block at all -
  nothing was opened, read or written.

### Fixed — an empty assembly named the wrong document, and the two routes disagreed (reported P2)

- `skipped[0].component` was `self._active_name()` - the ACTIVE WINDOW, so
  `EMPTY35.CATProduct` measured while `F35S.CATPart` was in front reported
  `skipped: [{component: 'F35S.CATPart'}]`, a document the call never mentioned.
  The placeholder is gone: an entry in `skipped` means "here is a component and
  here is why its box is missing", and an empty product has none. The reason
  lives in `empty_assembly` + `incomplete_because` (which names the MEASURED
  document) and `instances` is 0/0/0 on **both** routes - the box route used to
  say `total: 1` while `catia_get_inertia` said 0 for the same document in the
  same second. `instances.skipped == len(skipped)` now holds everywhere.
- `catia_list_documents` returns `[]` for an empty session instead of the string
  `"No documents open in CATIA"` - the same type-depends-on-data defect as the
  three listings fixed in 0.3.34.

### Fixed — three small fields (reported P3)

- `catia_list_features[].catia_type` was `shape.Type`, which answers `None` (no
  attribute) or a raw id (a hole came back as `0`) on this API - null on every
  feature of every part, forever. It now carries the host's own word for the
  feature (`凸台`, `盒体`, `Pocket`), i.e. the prefix the `type` mapping read, so
  the mapping can be audited instead of trusted.
- `sketches_note` described an `aliases` key that is absent from a reply with no
  rebuilt sketch; it now says the array appears only when a sketch has one.
- `catia_get_inertia` publishes `parts_ms`, `overhead_ms`, `overhead_breakdown`
  (`components_doc_ms` / `walk_other_ms` / `report_ms`) and `poses_route`, the same
  vocabulary as `catia_get_bounding_box`, so the two aggregators on one assembly
  can be compared. Measured on B30, 4 instances: `parts_ms 111.7 + overhead_ms
  136.9 = 248.6`, and `elapsed_ms 248.6`; the three buckets close to the digit.

### Changed

- `CodedError` carries `data`, and `failure()` merges it into the envelope's
  `data`, so a refusal can publish structure (`candidates`) instead of prose.
- `catia_list_documents` gains `name_shared_by` on a duplicated entry.

### Verified

- 683 tests pass (`pytest tests -q`), 30 of them new. (This line said 680
  when 0.3.36 shipped; the suite was already 3 tests further on.)
- On B30 2026-10-28, through the tool layer (`catia_probe/probe_v0336a`): the
  duplicate-name refusal and its path escape hatch, the creation warning, the
  empty product on both routes, `after_cold` null/true/false, the per-part ratio,
  the narrowed lookup, the inertia cost account, and the shortened message.

### Not fixed / not verified

- **The 70-instance `M113_asm_v21` model was not measured again.** Its `CATPart`
  files are B32 and this machine runs B30: `Documents.Open` raises CATIA's own
  file dialog and the assembly never loads. The report's 18.8-19.2 s warm timings
  are theirs, not reproduced here; the per-part ratios quoted above come from
  their run plus this machine's small assemblies.
- **`component_lookup_ms` is only measured on the narrowed path.** The unfiltered
  route does no name matching, so the field is absent there rather than 0 - and
  the three cost terms stay comparable across both.
- **`catia_type` is the localised prefix.** On a build whose UI language differs
  the string differs with it; `type` is the stable field, `catia_type` is the
  evidence behind it.

## [0.3.35] — 2026-10-28 · the third honest value, and a constant that read as the opposite

### Fixed — `poses_route` disappeared on the narrowed path (reported P1)

- `catia_get_bounding_box{component: 'H34P.6'}` shipped no `poses_route` at all:
  not `null`, not a value - the key was absent, so `reply["poses_route"]` raised
  KeyError on the one path that deliberately reads a single pose. And a caller
  that got `one_call` everywhere else would have read the narrowed call as
  "all seventy were batched", which is the opposite of what it did.
- It reads `"single"` now, with a note of its own ("this call was narrowed to one
  component, so exactly one placement was read … reading the rest is the
  per-instance entry fee 0.3.26 removed"). Three routes, three sentences:
  `one_call` / `per_component` / `single`. This is the rule 0.3.32 set for
  `sweep_route: mesh` - the third honest value, never a missing key.
- The route is captured right after the first component read, because a narrowed
  reply re-reads the component list (to find a nested twin) and that second read
  would have answered `one_call`.

### Fixed — `recovery.rollback_supported` was false next to `rolled_back: true` (reported P2)

- Both reviewers hit this. The field was a constant: no tool takes a rollback
  argument, so it was false in every reply, and next to `rolled_back: true` it
  read as "this failure could not be rolled back" - the opposite of what had just
  happened. A constant that carries no information and reads as a contradiction is
  worse than no field.
- It is `can_request_rollback` now (the name says what the constant means), and
  when there is a rollback story to tell (`rolled_back` is not null) the block
  carries `rollback_note`: "no tool in this server takes a rollback argument …
  'rolled_back' answers the different question of whether THIS failure already
  removed the feature it created".

### Fixed — `SKETCH_NOT_FOUND` still got the default "inspect the model" advice (reported P3)

- `catia_pad{sketch_name: '草图.99'}` answered `effects.modified: null` and
  "Inspect the CATIA model before retrying; model changes were not verified" for a
  call that only walked `Body.Sketches`. `NO_MATERIAL` had been given bespoke
  advice in 0.3.34; this one was missed.
- `CodedError` now carries `modified` and `next_actions` like `FeatureRejected`
  does, and both sketch lookups (`part_design`, `sketcher`) fill them:
  `modified: false` plus "pick a name from `Available` … this call created
  nothing, so nothing has to be undone".

### Fixed — a document that is not open is no longer `COM_ERROR` (reported P3, optional ask)

- `catia_get_bounding_box{document: 'NOPE.CATProduct'}` answers
  `DOCUMENT_NOT_FOUND`: "I typed the name wrong / it is not open" and "CATIA
  failed" lead to different next steps, and `COM_ERROR` said neither. Both raise
  sites carry it, and the phrase table knows it for anything that does not.

### Fixed — small items from the same report

- `catia_list_features` said `type: "unknown"` for `盒体.1` - CATIA's Chinese name
  for Shell was missing from the type table, so a shell built by `catia_shell`
  listed as nothing while the pad above it said `"pad"`.
- The `overhead_note` still said "90.5 % … five seconds" although
  `components_doc_ms` was 911.8 ms by then - the only sentence explaining where
  the overhead went described a number that no longer existed. It is version-tagged
  now ("in 0.3.33 and earlier …") and points at `poses_route` for this call.
- `elapsed_note` said warm calls "vary by a few percent" while the call right
  after a cold pass measured 23.6 % above the third one, on both 0.3.33 and
  0.3.34. The reply now carries `after_cold: true` on that call and says so:
  "read a single post-cold number as an upper bound, not as the warm cost".

### Changed — `error_type` in a plan step

- A failed step that this server refuses on purpose now reports
  `error_type: "CodedError"` (or `"FeatureRejected"`), not `"RuntimeError"`. Both
  are `RuntimeError` subclasses, so `except RuntimeError` keeps working, but a
  caller matching the string `error_type == "RuntimeError"` would stop. Called out
  here because the reporter asked for it.

### Measured, not fixed — the fixed/marginal split moved, and nothing in that path changed

- The report measured warm `parts[]` fixed cost `f` rising ~182 → ~243 ms while
  the marginal cost fell 3.2-4.2 → 2.7-3.7 ms/cell: small parts slower, big parts
  faster, net −5.6 %. Worth recording that **no code on the per-part reader
  changed between 0.3.33 and 0.3.35** (the sweep is byte-identical), so this is a
  session-shaped shift rather than a trade this release made. It is the same
  reason the docstrings no longer quote `f` and `k` as constants.

### Verified

- 651 tests pass (12 new in `tests/test_reported_issues_2026_10_28_v0335.py`).
- On B30 through the tool layer (`catia_probe/probe_v0335a`): narrowed call →
  `poses_route: single`; cold → no `after_cold`, first warm → `after_cold: true`,
  second warm → `false`; `SKETCH_NOT_FOUND` with `modified: false` and bespoke
  `next_actions`; `DOCUMENT_NOT_FOUND` on a missing document; `盒体.1` → `shell`;
  `overhead_note` free of "five seconds".
- Still not verifiable here: the reporter's B32 model (this machine runs B30 and
  cannot open those `CATPart`s), so the 20.0 s warm call remains their number.

## [0.3.34] — 2026-10-28 · one failure one code, and a listing that keeps its shape

### Fixed — a bare call flattened `NO_MATERIAL` into `COM_ERROR` (reported P0)

- 0.3.30 gave failures machine-readable codes so a caller could branch:
  `NO_MATERIAL` means change the offset or profile, `SKETCH_NOT_FOUND` means read
  `Available`. 0.3.33 kept them **inside `catia_run_plan`** and lost them
  everywhere else: the server derived the code from the Python exception type
  (`"UNSUPPORTED_CAPABILITY" if isinstance(error, AttributeError) else
  "COM_ERROR"`), while the planner read the message. One failed pad, two answers.
- There is one table now (`results.failure_code`), and the planner calls it. Order:
  the code the raise site declares, then the exception type, then the phrase table,
  then the caller's default (`COM_ERROR` on the bare path, `STEP_EXCEPTION` in a
  plan). The raise sites that know what they are refusing carry it:
  `FeatureRejected` for pad/pocket/hole no-material, `CodedError(...,
  code="SKETCH_NOT_FOUND")` for both sketch lookups.
- `tests/...v0334` asserts the two paths agree on the same exception object, which
  is the check the report asked for.

### Fixed — the `recovery` block contradicted the message (reported P1)

- `catia_pad` answering "so it was rolled back … Volume stayed 96750.0 mm3" shipped
  `recovery.rolled_back: null`, `rollback_supported: false` and "Inspect the CATIA
  model before retrying; model changes were not verified" in the same reply.
- `FeatureRejected` now carries `next_actions`, so the envelope says what the text
  says: `modified: false`, `rolled_back: true`, "change the sketch's offset or
  profile, then retry - retrying the same call IS the call that failed".
- A tool that cannot write no longer gets a recovery block at all: `is_read_only`
  covers `catia_get_*` / `catia_list_*` / `catia_measure_*` / `catia_diagnose` /
  `catia_export` plus six named exceptions, and their failures report
  `effects.modified: false` instead of asking a human to inspect a model nothing
  touched. `catia_get_bounding_box{document: '<not open>'}` was the example in the
  report - a lookup in the `Documents` collection that told the caller the model
  might be half-built.

### Fixed — a listing changed its TYPE when it was empty (reported P1)

- `catia_list_features` answered the bare string `"No features in the active body"`
  when a body held sketches and no feature - the exact moment its own description
  says to call it ("this is how to check whether a sketch still exists after a
  failed pad/pocket/hole"). `resp["sketches"]` raised instead of returning the
  caller's sketch.
- It always returns an object now (`count: 0`, `features: []`, the sketches listed,
  and a `note` explaining that an empty feature list is not a failure). Same for
  `catia_list_components` (the report called the pattern out) and for
  `catia_list_constraints`, which was worse: a bare LIST when full, a STRING when
  empty.

### Fixed — an empty product was described as "every component failed" (reported P2)

- `skipped: []` next to "each one's reason is in 'skipped'". An empty product now
  says "the active product holds no component, so there is nothing to measure -
  `complete: false` here means 'nothing was asked for'", and `skipped` carries one
  entry, the way `catia_get_inertia` already did for the same document.

### Fixed — the cost block did not add up (reported P3)

- `components_doc_ms + walk_other_ms + report_ms` was consistently 0.1-0.2 ms MORE
  than `overhead_ms` on every sample, in the one reply that promises to reconcile
  to the millisecond. `report_ms` is the remainder now, and if rounding pushed the
  sum past the total the excess comes off the largest bucket. Measured after the
  change: sum == `overhead_ms` exactly (0.0, three samples).

### Changed — `components_doc_ms`: 866 → 205-267 ms on 10 instances

- The report's P2 asked where the 5 seconds of a 70-instance call go, and the answer
  its own `overhead_breakdown` gave was "reading the component tree": 5 036 ms of
  5 563 ms. That is one `Evaluate` per instance for twelve numbers (measured here:
  86 ms each).
- `batch_positions` reads every child's 12 placement numbers in ONE script call,
  with a status byte per instance so a refused pose falls back to the
  per-component reader instead of reporting zeros. Measured on B30, 10 instances:
  `components_doc_ms` 866 / 851 / 868 → **267 / 253 / 205**. One instance is
  unchanged (95 → 101 ms): there is nothing to batch.
- The reply publishes `poses_route` (`one_call` / `per_component`) next to the cost,
  and `component=` narrowing still reads ONE pose - batching all of them would bring
  back the 5.8 s entry fee 0.3.26 removed.

### Changed — the docstring stopped quoting one afternoon

- `200 ms + 3.2 ms/cell` and `173.4 s against 22.9 s` were true when measured and
  wrong one release later (the same model measured 3.8-4.9 ms/cell and 183 / 25.9 s
  on 0.3.33), so a reader whose environment matched neither read the release as a
  regression. Both are ranges with version labels now, and the cold note quotes
  **this call's** `parts_ms` / `overhead_ms` / `elapsed_ms` instead of a constant.
- Warm `parts[]` was reported 12.6-17.3 % slower than 0.3.31. Not reproduced here:
  `git diff v0.3.31..v0.3.34` touches nothing in the per-part reader except
  publishing two fields, and on a 204-cell part the sweep route measures 1 348 ms
  against 2 398 ms for the per-cell route (one_call 1.78× faster, identical box) -
  so the ranking of the two routes did not flip at scale. Recorded as a measured
  "not reproduced" rather than fixed.

### Fixed — small items from the same reports

- `catia_run_plan` publishes `measurements_status` (`taken` / `not_taken` /
  `not_requested`); a stopping plan says why `measurements` is empty instead of
  leaving it silently `{}` (reported P3, the same hole `assertions_status` closed
  on 2026-10-27).
- `_remove_feature` restores `part.InWorkObject = body`. A pocket rollback left
  `in_work_object=Datum_xy_45`, which is the state this server's own error text
  warns makes the next Part Design call fail (reported P3). Fixing it in one place
  covers pad, pocket, hole, chamfer, draft and pattern.
- `catia_shell` reports the volume it added (`Volume 96000.0 -> 157500.0 mm3
  (delta +61500.0)`), like every other feature tool (reported P3).
- A rebuild in the caller's vocabulary now opens with the caller's name:
  "('草图.2' resolves to '草图.3', which CATIA just removed.)" - the third retry
  used to reply only about 草图.3 → 草图.4 (reported P4).

### Verified

- 638 tests pass (25 new in `tests/test_reported_issues_2026_10_28_v0334.py`).
- On B30 through the tool layer (`catia_probe/probe_v0334a/b/c`): 204-cell part,
  one_call vs per_cell with identical boxes; 10-instance product, the pose batching
  and the exact reconciliation of the cost block.
- Not verifiable here: the reporter's own model. Its `CATPart`s are B32 files and
  this machine runs B30, so `Documents.Open` raises CATIA's file dialog and the
  70-instance assembly cannot be loaded at all - the 5 s / 25 s figures remain
  theirs, and the batching gain above is measured on a 10-instance stand-in.

## [0.3.33] — 2026-10-28 · the remedies in the errors point at tools that exist

### Fixed — three error messages offered `catia_list_sketches`, which is not a tool

- This server serves 101 tools and `catia_list_sketches` is not one of them, yet
  three messages sent the caller there: `gsd.py` ("Run catia_list_sketches and use
  the name it reports"), and two in `part_design.py` (the delete-feature failure and
  the unknown loft section). The caller - an agent, most likely - followed the only
  remedy offered and got "unknown tool", in exactly the situation 0.3.31 had
  created: a sketch deleted by a rollback and rebuilt under a new name (reported
  2026-10-28).
- All three now name `catia_list_features`, whose `sketches[]` carries the rebuilt
  name and its aliases, and say which array to read.
- **There is a guard now**, because this class of defect is invisible to reading and
  to every earlier test: `tests/test_reported_issues_2026_10_28_v0333.py` scans every
  string constant in `catia_mcp/**/*.py` for `catia_*` and fails unless the name is
  a served tool (or a known structural name: the package, the VBScript entry points
  the sweep injects, the `catia_gsd_` / `catia_bbox_` prefix templates). Its first
  run found a fourth phantom nobody had reported: `catia_list_faces`' description
  told the caller to "use the same body_name in catia_drawing_add_view" - a tool this
  lite fork dropped. That sentence is gone.

### Fixed — GSD did not resolve a rebuilt sketch's old name

- `catia_gsd_spline(element='草图.2')` searched the tree verbatim
  (`hb.HybridSketches.Item(name)`, `bodies.Item(i).Sketches.Item(name)`), and
  `_sketch_exists` compared names literally, so after a rollback rebuilt 草图.2 as
  草图.4 it answered "No outline recorded for sketch '草图.2'" and then suggested
  three things that were all wrong: the sketch was in the tree, the record existed
  (under the new name), and nothing needed redrawing - one alias lookup was missing
  (reported 2026-10-28). This contradicted 0.3.32's own release note, which said
  every read path goes through the resolver.
- `_find_element`, `_sketch_exists` and `_outline_points` all resolve through
  `conn.sketch_alias` now. The outline record is looked up under both the old and
  the rebuilt name (a rebuild keeps the old record and copies it to the new key), and
  the success note says which name was used: "Corners taken from sketch '草图.2'
  (rebuilt as '草图.3')".
- Measured on B30 2026-10-28: `gsd_spline(element='草图.2')` → 4 points, spline
  created; then `pad` failed and rebuilt 草图.3; the **same call** then produced
  样条线.2 from "草图.2 (rebuilt as 草图.3)" instead of the "No outline recorded"
  error. `catia_sketch_get_geometry('草图.2')` answered `by alias '草图.3'` in the
  same state.
- The "no outline" message now also names the rebuild when there is one ("'草图.2'
  was re-created as '草图.3' after a rollback; no outline was recorded for either
  name"), instead of implying the caller never drew it.

- The guard found a second path while it was being written: `_section_reference`
  (a loft section) also looked names up verbatim. A rebuilt sketch is the same
  profile under a new name, so a section may now name it by either; the failure
  message names the rebuild when there is one.

### Verified

- 613 tests pass (`pytest tests -q`), 11 of them new - including the tool-name guard,
  which is the part that keeps this from coming back.
- On B30 2026-10-28, through the tool layer (`catia_probe/probe_v0333a`): the
  before/after of `gsd_spline(element='草图.2')` around a rollback, the alias read,
  the listing with aliases, and the error path with no phantom name.

### Not fixed

- **The guard reads string constants, not message templates.** A name assembled at
  runtime (`f"catia_{verb}_sketch"`) would slip through; none exists today (the only
  f-string prefixes are `catia_gsd_` / `catia_bbox_`, both allowlisted explicitly).
- **The loft-section path is covered by a unit test only** - the real-machine run
  exercised `gsd_spline(element=… )`, not `catia_loft` with a rebuilt section.

## [0.3.32] — 2026-10-28 · one meaning for a sketch name, and the cost no part owns

### Fixed — a rebuilt sketch's old name was only understood by Part Design

- 0.3.31 promised "'草图.2' now resolves to it". It resolved in `catia_pad` /
  `catia_pocket` / `catia_hole` and nowhere else: for the same live sketch,
  `catia_sketch_get_geometry` answered "No sketch named '草图.2' in the active
  body" — the one tool a caller reaches for after a rollback (reported 2026-10-27).
  There are now four methods on the connection — `sketch_alias`,
  `note_sketch_alias`, `sketch_aliases_of`, `sketch_scope` — and both tool groups
  delegate to them; `SketcherTools._locate_sketch` is the single entry every read
  and edit tool goes through, so "what does this name mean" has one answer.
- The table held **one hop**: `草图.2 -> 草图.3`. A second rollback deleted 草图.3,
  rebuilt it as 草图.4 and wrote `草图.3 -> 草图.4`, so the name the caller actually
  held stopped resolving on the third retry while the sketch was in the tree the
  whole time (reported: retry 1 and 2 answered NO_MATERIAL, retry 3 answered
  SKETCH_NOT_FOUND). A rebuild now re-points every entry that pointed at the lost
  name, so the caller's original name stays valid for the session *and* the table
  stays one level deep. Lookups still follow a chain when one exists (an older
  build's table, or a lost re-point), with cycle detection.
- Measured on B30 2026-10-28, three consecutive rollbacks, only ever naming
  草图.2: rebuilds 草图.3 → 草图.4 → 草图.5, all three retries resolved (each failed
  on the geometry, not on the name), and `catia_sketch_get_geometry('草图.2')`
  answered `found: "by alias '草图.5'"` with the profile's elements.

### Fixed — the rebuilt sketch says what it holds again

- 0.3.31 rebuilt the sketch from its record and then dropped the `It held: …`
  sentence that 0.3.30 printed on the way out, so the caller could not see the
  profile from the reply, could not read it from the sketch tools and could not
  find it in the listing (reported 2026-10-27). The rebuild path prints it now, and
  with a different tail — "the rebuilt sketch holds the same elements" instead of
  "catia_create_sketch + the same drawing calls rebuilds it", which told the caller
  to redo work this server had just done.

### Fixed — a name that works is a name that is listed

- `catia_list_features.sketches[]` entries carry `aliases: ["草图.2", …]`, and the
  `Available:` line of a `SKETCH_NOT_FOUND` prints `草图.6 (alias: 草图.2, 草图.3,
  草图.4, 草图.5)`. Until then the listing was the only authoritative place a caller
  could check "is my sketch still there", and a rebuilt sketch was missing from it
  while working perfectly (reported 2026-10-27).

### Fixed — `sweep_route` on the assembly route too

- `parts[]` published `points_route` (`batched` / `per_point`) and not
  `sweep_route`, although 0.3.31's changelog said both routes published it, so
  "read `sweep_route` to see which reader ran" was false exactly where it mattered
  (reported 2026-10-27). Every part entry now says `one_call`, `per_cell`, or
  `mesh` when no vertex sweep ran at all — the third honest value of the same
  field, rather than a missing key.

### Added — the cost that belongs to no part is published

- On the 70-instance assembly, `elapsed_ms` minus the sum of `parts[].elapsed_ms`
  was 5 394.6 ms — 23.6 % of a warm call, and larger than the most expensive part
  in the table — but it appeared nowhere, so a share-of-total analysis built from
  `parts` was short by that much (reported 2026-10-27). The reply now carries
  `parts_ms`, `overhead_ms` and `overhead_breakdown`
  (`components_doc_ms` / `walk_other_ms` / `report_ms`), all ahead of `components`.
- The breakdown answers the question the report could only guess at. On a 5-instance
  product measured here: `elapsed_ms` 1 308.1, `parts_ms` 856.8, `overhead_ms`
  451.3, of which **`components_doc_ms` 413.3** — the component-tree read, once per
  document, not per part. So the residual scales with the number of instances, and
  it is identical cold and warm for the same reason; it is one read, not 28 slices.

### Added — `warm_up`: pay the cold pass on purpose

- The first topology read of a part costs 4–7× the later ones, and it lands inside
  whichever call happens to come first — on the acceptance model 173.4 s against
  22.9 s for the identical call right after (reported 2026-10-27: "暖态砍 46.3 %，
  冷态只砍 12.3 %，冷热差拉到 7.6×"). `catia_get_bounding_box{warm_up: true}` runs
  the same measurement, throws the geometry away and returns what it cost:
  `parts_measured`, `cold_parts`, `elapsed_ms`, and per part `elapsed_ms` /
  `first_measure` / `cells_scanned` / `sweep_route`. Warm up after opening an
  assembly, then measure.
- Measured on B30: a 2-part / 5-instance product, `warm_up: true` → `cold_parts: 2`,
  1 345.9 ms; the next ordinary call → `cold_parts: 0`, 1 308.1 ms. On parts this
  small cold and warm are within 7 % of each other, so the saving shows on a real
  model, not on a toy one — stated here rather than claimed.
- The report also asked why the mesh box can be cached from `(size, mtime)` and the
  vertex box cannot. It cannot because the mesh box describes a **file** and is
  reused only for a part that is not open, while the vertex box describes the
  **live** part, whose state includes edits that were never saved; a file-keyed
  cache would answer for the part as it was on disk. That reasoning is in
  `warm_up_note`, in the tool description and in the README, so the next reader
  does not have to rediscover it.

### Changed — the numbers quoted in the cost notes are this release's

- The cold `elapsed_note` and the tool description said "194.7 s for the first call
  and 41.4 s for the next one". They now quote 173.4 s / 22.9 s, say the ratio
  **grew** from 4.65× because the warm side got twice as fast, and point at
  `warm_up=true` (reported 2026-10-27). The warm per-cell model is 3.2 ms/cell
  after 0.3.31's one-call sweep, not 9.5 ms.

### Verified

- 602 tests pass (`pytest tests -q`), 21 of them new in
  `tests/test_reported_issues_2026_10_28_v0332.py`.
- On B30 2026-10-28, through the tool layer (`catia_probe/probe_v0332a`): the three
  consecutive rollbacks above, the alias read, the alias listing, `It held:` on the
  rebuild path, `sweep_route` per part, `overhead_ms` reconciling to the millisecond
  (451.3 = 1 308.1 − 856.8) and `warm_up` turning `cold_parts: 2` into `0`.

### Not fixed

- **CATIA's first-read cost is still there.** 0.3.32 makes it schedulable and
  legible; it does not remove it, and the 173 s first call on the 28-part
  acceptance assembly would still be 173 s. What changed is that a caller can now
  ask for it separately.
- **`components_doc_ms` is attributed, not optimised.** It was 413 ms of the 451 ms
  overhead on a 5-instance product; cutting it is a separate job (it is one read of
  the product tree, and the reply now says so instead of calling it "per part").
- **The 70-instance `WB_CATIA_M113` assembly still cannot be measured on this
  machine** (all instances `part not loaded`), so the overhead figures quoted from
  that model are the report's, and the breakdown above comes from a product built
  here.

## [0.3.31] — 2026-10-27 · the bore goes where the profile is, and a lost sketch comes back

### Fixed — `catia_hole` drilled at the sketch origin, whatever the circle said

- CATIA's `Hole` feature takes the bore's axis from a **POINT in the sketch**, not
  from the circle's centre. A sketch holding one circle and nothing else was
  therefore drilled at (0, 0) - measured on B30 2026-10-27, circles at (0, 0) and
  at (10, 0) produced **bit-identical parts** (volume 15246.0178, COG
  (0, 0, −0.1236) in both), and a circle at (100, 100) on a 40 × 20 block drilled
  a bore through the middle of the block and reported success. The removed volume
  was exactly `pi*r^2*h` in every one of those cases, so nothing downstream could
  see it (reported 2026-10-27).
- When the sketch was drawn in this session and holds a circle with no point, a
  **construction point is added at the circle's centre** before the hole is built,
  and the reply says so. Measured after the fix: COG x −0.4945, removed-material
  centroid (10.000, 0.000, 2.500), `0.000 mm from the profile's circle`.
- A sketch that holds a point *away* from its circle - the shape that used to move
  the bore silently - is refused **before** anything is created: "holds a point at
  (0, 0) and a circle centred at (10, 0), 10.000 mm apart … Nothing was created."
- The bore's position is now **verified, not assumed**: the centroid of the removed
  material is recovered from the volume and centre-of-gravity readings taken before
  and after the cut (`V0·G0 − V1·G1 = v·g`), compared with the profile in the sketch
  plane, and a bore that missed is rolled back and reported. Amplification above
  500× (a nick in a large part) is arithmetic rather than geometry, so the check
  declines to accuse in that case instead of inventing a position error.
- The tool description no longer claims "The sketch supplies the bore's position."
  It states where the axis actually comes from, with the measurement behind it.

### Fixed — `depth` is measured from the sketch plane, and the reply converts it

- `depth` is applied through the hole's bottom limit, measured **from the sketch
  plane**. With the sketch on a datum plane offset away from the material - the
  route this server's own error messages recommend - `depth 5` in a 20 mm block
  drilled **15 mm**, and the reply said nothing (reported 2026-10-27). The reply
  now converts the removed volume into the length it drilled: "Bore length 15.00
  mm, not 5 mm: 'depth' is measured from the SKETCH PLANE, which sits 10.00 mm
  from the face the bore broke out of, so the two add up." The schema says it too.
- A bore that removes nothing on the far side of the sketch plane now lists that
  as a cause, and says `catia_hole` has **no reverse argument** because CATIA's
  `Hole` does not expose one (`DirectionOrientation` raises `Property
  'Item.DirectionOrientation' can not be set.` on B30), and points at `through_all`
  or a sketch on the face to be drilled.

### Fixed — a rollback that takes the input sketch rebuilds it from its record

- 0.3.30 disclosed that punch-back; the state after the error still differed from
  run to run, so `NO_MATERIAL` had two recoveries and a retry could answer
  `SKETCH_NOT_FOUND` (reported 2026-10-27). The sketch is now **re-created from
  this session's own drawing record** - same plane, same drawing calls, replayed
  through `body.Sketches.Add` - and the old name is aliased to it: "It has been
  re-created from its recorded definition as '草图.3' … and '草图.2' now resolves
  to it, so retrying the same call works." Measured on B30: after a failed pad,
  retrying with the **old** name answered `NO_MATERIAL` again, not
  `SKETCH_NOT_FOUND`; a second rollback rebuilt 草图.3 as 草图.4.
- The rebuild refuses out loud when the record cannot reproduce the sketch: no
  record (a sketch from a reopened file), a support that is not a datum plane, or
  an element whose start angle is not in the record (an arc). It never pretends.
- `catia_sketch_point` gained `construction` (default `false`), so a caller can
  supply the locating point itself and keep it out of the profile.

### Changed — one script call per part instead of one COM round trip per cell

- The vertex sweep now runs **inside CATIA**: one `SystemService.Evaluate` call
  enumerates the selection, applies the construction filter by NLS name and reads
  each survivor's coordinates, instead of paying a Python→COM round trip per
  topology cell. Measured on B30 2026-10-27, 60 cells with 28 holes:
  **827 ms one-call vs 1134 ms per-cell (−27 %)**, with identical boxes and the
  same 8 kept vertices. The per-cell reader stays as the fallback, and
  `sweep_route` (`one_call` / `per_cell`) publishes which one ran on both routes.
- A build that refuses CATScript still measures the same numbers: the script route
  falls back silently, and the tests assert both routes return the same box.

### Fixed — the cold/warm gap is now labelled on every route, and the cost is first

- A part's **first** topology read in a session costs 4–7× the later ones for the
  same work. That is CATIA building its internal representation, and 0.3.31 cannot
  remove it; it is now stated where the number is, on the single-part route as well
  as the assembly route: `first_measure: true` plus `elapsed_note: "this part's
  topology is being read for the FIRST time in this session …"`. Measured here:
  86.9 ms cold, 70.1 ms warm on the same block.
- The assembly reply is **ordered by cost**: `dimensions`, `min`, `max`,
  `complete`, `elapsed_ms`, `cold_parts`, `part_boxes_total`, `part_boxes`,
  `elapsed_note`, `document` … come before the 70 `components` entries, so
  truncation no longer eats the one field that explains the time.
- `nls_chars` travels with its counter-evidence on both routes (`nls_chars_note`:
  the 1.31× / 5.49× / r = 0.34 measurement that falsified "NLS length is the
  per-cell cost"), and the B30-specific constants are labelled as B30's rather than
  as properties of the model.
- The warm assembly note warns about jitter: "12 cells measured at 324 ms and then
  549 ms in one session", so one part's time is not read to three digits.

### Fixed — error codes come from the exception, not from the message

- `COMPONENT_NOT_FOUND` used to fire for `get_bounding_box` only, because the
  planner matched a phrase that one tool happened to use. A missing component now
  raises `ComponentNotFound` from all three raise sites (assembly, document,
  measurement) and the planner prefers `error.code`, so the same failure carries
  the same code whichever tool produced it.
- A plan that stops on the first error now says how much of it did not run: "1 of
  5 planned steps failed at step 2 (catia_pad); 3 step(s) were not run."

### Verified

- 581 tests pass (`pytest tests -q`), 30 of them new in
  `tests/test_reported_issues_2026_10_27_v0331.py`.
- On B30 2026-10-27: the hole position, the point-vs-circle refusal, the bore
  length sentence, the far-side sentence, the pad rollback rebuild and the retry
  with the old sketch name were all exercised through the tool layer
  (`catia_probe/probe_v0331d`, `v0331e`), and the sweep A/B and the single-part
  cost fields on real documents (`v0331i`, `v0331j`).

### Not fixed

- The 70-instance `WB_CATIA_M113` assembly could not be re-measured in this
  session: opening the product leaves all 70 instances unloaded
  (`part not loaded: ReferenceProduct failed`), so the box comes back
  `complete: false` with 70 `skipped` entries. That is the same on 0.3.29
  (`probe_v0329a`), i.e. a property of this machine's CATIA, not of this version -
  but it means the assembly-level cold/warm ratio in 0.3.31 is quoted from the
  report, not re-measured here.

## [0.3.30] — 2026-10-27 · the rollback took the sketch, so say it took the sketch

### Fixed — a failed pad/pocket/hole took the sketch, and one of them said it hadn't

- `catia_pad` answered "Your sketch '草图.7' is still in the tree - only the pad
  node was removed" while CATIA had removed the sketch together with the feature
  it was consumed by. The caller then read "changing the offset or the profile
  does" and had nothing left to change: the next call answered `No sketch named`,
  which reads like a typo in their own naming (reported 2026-10-27).
- The check behind that sentence had been answering True for every input since it
  was written: it walked `body.Parent.Bodies`, a Body has no `Parent` in the V5
  automation model, the fallback called `.Count` on a Python list, and the outer
  `except` returned "cannot tell, do not accuse" - as True. It reads `Part.Bodies`
  now and has three answers: present, gone, and *could not be read back*. Measured
  on B30: 5 of 5 rollbacks left no sketch, and 3 of 5 claimed otherwise; with the
  fix, 0 of 5 claim otherwise.
- When the sketch is gone the message says so, and echoes what it held from this
  session's own drawing record - `It held: rectangle (30, 15) .. (35, 25) on plane
  'xy' at offset 20 - catia_create_sketch + the same drawing calls +
  catia_close_sketch rebuilds it.` A rollback that cannot be prevented has to
  leave the caller something to act on.
- `catia_pocket` and `catia_hole` consume the sketch the same way and said nothing
  about it at all; all three now share one sentence (`_sketch_after_rollback`).

### Fixed — `component=` narrowing called a partial box complete

- `get_bounding_box(component='P26A.1')` matches TOP-LEVEL components only, and
  when the same part is ALSO installed inside a sub-assembly the reply carried
  `complete: true`, `instances: {total: 1}` and a `note_scope` saying "a
  sub-assembly is EXPANDED" - three statements, two of them false, in one reply
  (reported 2026-10-27). Same class as the 0.3.28 partial sum, one size smaller.
- The reply now finds the instances the narrowing left out: `complete: false`,
  `scope: "top_level_only"`, `also_nested: [{path, depth}]`, one `skipped` entry
  per nested instance, and `note_scope` that says the box covers the top-level
  instance only. The un-narrowed reply keeps the "expanded" wording, which is
  true there.

### Changed — the cost model has two regimes, and the reply says which one it ran in

- One acceptance run measured the same 70-instance assembly three times in one
  session: **194.7 s, then 41.4 s, then 41.5 s**, with `cells_scanned`,
  `vertices_used` and `nls_chars` IDENTICAL all three times. The work is the same;
  the first pass pays CATIA's own setup per part. Every per-part number published
  so far - including the "17-93 ms per cell" calibration of 0.3.27 - was a COLD
  number being read as a property of the part (reported 2026-10-27).
- `parts[].first_measure`, `part_boxes_total`, `cold_parts` and `elapsed_note` say
  which regime a call ran in. The single-part route publishes `first_measure` too.
  Warm the fit is `~200 ms + 9.5 ms per cell` (26 parts: 8.6-11 ms per cell); cold
  it is 16-90 ms per cell, and the description says both.

### Changed — `nls_chars` is a size, not a cost predictor

- 0.3.29 published it with "divide by cells_scanned … that is the filter's whole
  per-cell cost". The same report falsified that on 26 parts: `nls/cell` varies
  1.31x while `ms/cell` varies 5.49x (r = 0.34), and the part with the longest
  paths was the fastest. The claim is withdrawn; the field stays as a size
  indicator with the counter-evidence in its note.

### Added — a step error a script can branch on

- Every failed step in `run_plan` answered `code: "STEP_EXCEPTION"` with
  `error: "RuntimeError: …"` in front of a sentence that already explained itself,
  so "the sketch went with the rollback" and "the licence is missing" looked the
  same (reported 2026-10-27). The class name moved to `error_type`, and the
  failures this server raises on purpose get their own code:
  `SKETCH_NOT_FOUND`, `NO_MATERIAL`, `UNSUPPORTED_CAPABILITY`,
  `COMPONENT_NOT_FOUND`, `PART_NOT_LOADED`.

### Added — a failed plan reports the document's final state

- With `stop_on_error: false` and every step run, `measurements` was `{}` even
  when the later steps built and saved their part. It now measures the final state
  and says in `measurements_note` that `expect` was NOT evaluated against it.
  A plan that stopped at the failure still reports nothing - there is no final
  state to report.

### Added — `catia_list_features` lists the sketches

- 14 sketches in a body and `count: 3`, so "what is in the tree" could only be read
  side-on from the `Available:` list a failed pad prints - and that channel was the
  one lying about survival. Sketches now come back as `sketches` /
  `sketch_count`, not folded into `count` (they are not features).

### Changed — `get_inertia` publishes `elapsed_ms` on the part routes too

- The assembly route had it, the two part routes did not, so the field existed or
  not depending on which document was active (reported 2026-10-27). Same field,
  every exit.

### Fixed — the "Not covered" note in 0.3.29 named the wrong machine

- It said the 70-instance acceptance model "could not be re-measured here" because
  "this machine runs B30". True of the B30 dev box; the acceptance machine is B32
  and measured it completely. The B32 numbers are now recorded as the regression
  baseline they are: `get_inertia` 76 362 861.6798 mm3 / area 10 547 327.351 mm2 /
  COG (-419.2233, 41.6144, 275.4612) / `complete: true` / 70 of 70 instances, and
  the box `(-978.182, -210.526, -566.9) .. (141.608, 316.793, 1049.910)`.

## [0.3.29] — 2026-10-27 · a sub-assembly is not a hole in the box either

### Changed — the bounding box expands sub-assemblies too

- 0.3.28 taught `get_inertia` to expand a sub-assembly; `get_bounding_box` on the
  same document still listed it in `skipped` (`complete: false`, `kind:
  "sub-assembly"`). Honest, but it left a nested assembly unbounded and made the
  two aggregators differ in capability (reported 2026-10-27). The walk is
  recursive now: placements compose on the way down, every entry carries `path`
  (`ASM/PART.1`) and `depth`, and `assembly_depth_max` says how deep the reply
  went.
- A part is still bounded ONCE per identity, however many levels it appears at -
  the local box does not depend on the placement - so nesting adds no cost for a
  part that is used twice.
- Verified live on B30 with a two-level fixture: a plate at the origin plus a
  40x40x40 block inside a sub-assembly placed at (200,0,0) whose own instance sits
  at (150,0,0) returns `min (-50, -30, 0)` / `max (370, 30, 40)` - **bit-identical
  to the same block placed flat at (350,0,0)**, with `instances 2/2`, `part_boxes
  2`, `assembly_depth_max 2` and paths `Part1.1` / `Product1.1/Part2.1`.
- `skipped[]` entries now carry `path` and `depth` as well, so a branch that could
  not be expanded is named by where it sits, not just by its part number.
- `component=` still matches TOP-LEVEL components; the "no component matches"
  error now says that a nested instance has to be measured through its
  sub-assembly instead of reading as "this instance does not exist".
- Not covered: the acceptance model (`M113_asm_v21`, 70 instances) could not be
  re-measured here - it was written by CATIA **B32** (V5-6R2022) and this machine
  runs **B30** (V5-6R2020, release 30), which refuses its parts ("不能打开文件 …
  P12.CATPart"; the product opens, its 28 part links do not). The flat numbers are
  unaffected by construction - at depth 1 the composition is the identity, and
  `_mat_mul(I, A) = A` exactly - and the unit tests assert the depth-1 path.

## [0.3.28] — 2026-10-27 · a sub-assembly is not a part, and a partial sum is not a total

### Fixed — a sub-assembly was a partial sum wearing the assembly's name

- `get_inertia` on an assembly that holds a SUB-ASSEMBLY summed the components it
  could read and returned that as `volume_mm3` / `center_of_gravity_mm`: a
  two-level model holding 60 000 + 60 000 mm3 answered `60000.0` with the centroid
  at the wrong end, no `complete`, no count of what was left out, and a `note`
  that described the aggregation as if it were the whole. The same assembly's
  `get_bounding_box` said `complete: false`, so the two aggregators disagreed
  about what "complete" means (reported 2026-10-27).
- Root cause: `_components_doc` reached for `part_of(child.ReferenceProduct.Parent)`
  and a sub-assembly's parent is a ProductDocument. Fifth time this project read a
  Product as a Part (0.3.15 `add_component`, 0.3.20 `run_plan`, 0.3.25
  `list_components`, 0.3.27 top level) - this one was one level DOWN.
- The recursion composes the two placements and reports each leaf with a path, so
  `components` now adds up to the totals. Verified live on B30: a 100x60x10 plate
  (60 000 mm3, COG in its centre) plus the same plate inside a sub-assembly moved
  to x=100 returns `120000.0` and `center_of_gravity_mm.x = 50.0`
  (`assembly_depth_max: 2`, `instances: {2, 2, 0}`, paths `Part1.1` and
  `Product1.1/Part1.1`), identical through `document=` and through the no-argument
  route.
- `skipped[].error` for that case no longer says "part not loaded" - which sent the
  caller to `catia_open_document`, where opening the file changes nothing, because
  the component really is an assembly. It says "sub-assembly, not a part", names
  the two routes that work, and carries `kind`.

### Fixed — the totals now say whether they are the whole assembly

- `complete`, `instances: {total, measured, skipped}`, `incomplete_because` and
  `assembly_depth_max` on the inertia reply, the same vocabulary the bounding box
  uses. When anything is missing, `incomplete_because` says the number is a
  PARTIAL sum and names the alternatives; a 0 total is still `null` rather than 0.
- Surface area is aggregated too (`area_mm2` / `area_cm2`): it is additive for
  disjoint solids and it was missing from the assembly route entirely, although the
  tool description listed it as an output. Per component: `area_mm2` on each entry.
- One part is measured once, not once per instance: volume / area / COG are
  properties of the PART, so 70 instances of 28 parts pay 28 reads.

### Fixed — `get_inertia` published a different key set per call shape

- `volume_cm3`, `area_cm2`, `mass_g`, `density_kg_m3` and `mass_note` existed only
  on the active-part route; `document='<part>.CATPart'` returned the same numbers
  without them, so `r["area_cm2"]` worked in one call shape and raised KeyError in
  the other (reported 2026-10-27). Both routes now read through one function
  (`_measured_quantities`) and publish one key table.
- A quantity that cannot be read is `null` with `volume_error` / `area_error` /
  `center_of_gravity_error` beside it - never absent, and no longer the string
  `"unavailable: …"` in a field a caller compares as a number.

### Fixed — `catia_diagnose` now reports the session state messages point at

- Every `execute`-stage failure ends with "catia_diagnose reports both" and a
  `Session state:` line - while `catia_diagnose` returned six keys, none of them
  document, in_work_object, body or selection (reported 2026-10-27). It has a
  `session` block now: document, document kind, part, in_work_object, body, shape
  count, selection size, geometrical-set count, a one-line `line` form, and a
  `note` wherever a reading has no meaning (no document, or no Part open).
- Both presentations read the same function (`connection.session_snapshot`), so the
  line in an error message and the block in a diagnosis cannot drift apart.

### Changed — the mesh-cache claim states the condition it depends on

- "a part opened as its own document is exported in place every time" was not
  reproducible: an acceptance run opened a component, activated the assembly, then
  measured it and still got `(reused: …)` in 551 ms (reported 2026-10-27). The
  cause is that opening an ALREADY-LOADED component does not give it a window -
  `catia_open_document` activates it instead (0.3.26) - so the copy route, and its
  cache, still runs.
- The description now states the test the code actually makes (does `Activate()`
  change `ActiveDocument`), says that a part which does change it is exported in
  place and never cached, and says that `catia_open_document` cannot put a loaded
  component into that state. Same claim, one that can be checked.

### Added — `nls_chars`: what the construction filter actually costs

- `parts[]` and the single-part reply publish the total length of the NLS paths the
  construction filter read (one path per cell, free to collect - the string is
  already in hand). Two parts with 239 and 246 cells cost 66.4 and 30.5 ms per
  cell, so cell count does not explain the spread; path length is the candidate
  that does, and now the comparison needs no extra run (reported 2026-10-27, §3.4).
  The single-part route caps its sweep at 200 cells, so there it also publishes
  `nls_chars_cells` when the number is a sample.

### Note — two things this version does NOT do

- `get_bounding_box` still does not recurse into sub-assemblies. It keeps saying
  `complete: false` with `kind: "sub-assembly"` in `skipped` (honest, and unchanged
  behaviour), but the branch is still missing; `get_inertia` now does recurse, so
  the two aggregators differ in capability, not in honesty.
- P05 / P01 / P07 were not profiled here: the acceptance model they come from
  (`E:\WB_CATIA_M113\parts\`) is not on this machine. What was added instead is the
  number the comparison needs (`nls_chars`), and the fact that the three parts
  cost 66-92 ms per cell against 17-31 for the rest of the same batch is recorded
  in the README rather than explained away.

## [0.3.27] — 2026-10-27 · a component that was not looked for, and a cost that was not reported

### Fixed — `component=` was accepted and ignored when a Part was active

- `catia_get_bounding_box(component='P26B.1')` measured the ACTIVE PART and
  returned its box: no error, no warning, not even the name in the reply. A loop
  over instances produced N identical, plausible, wrong numbers — and the tool
  already refuses `method='mesh'` in Product mode because "a wrong number that
  looks plausible is worse than an error" (reported 2026-10-27).
- `component=` now looks the name up in the open assemblies when the active
  document is not one: one match is measured there and the reply says so
  (`measured_in: "'ASM.CATProduct' - the active document is not an assembly, so
  'X' was looked up in the open assembly that contains it"); two matches are named
  and refused rather than guessed; no match is refused with the active document's
  name and the two routes that work. Verified live: with a standalone part active,
  `component='drone body I001'` returned the drone body's 227×132×227 box (not the
  active part's 139.7×41.4×76.2) plus `measured_in`.

### Fixed — `elapsed_ms` on the single-part replies too

- The field existed only on assembly replies, so the route that costs 5.2 s for
  535 cells said nothing about its cost and a batch script could not find its slow
  part (reported 2026-10-27). All three part exits (named document, active part
  vertices, active part mesh) now stamp it: `elapsed_ms: 165.4` on a small part.

### Changed — `points_route` is present on every route

- The default single-part call (`auto` → mesh) published neither `points_route`
  nor any of the vertex counters, so "the batch worked" and "this build has no
  such field" were again indistinguishable - on the path most calls take. The mesh
  branches now report `points_route: "mesh"` with `mesh_vertices`, and every entry
  of `parts[]` carries `points_route` (`batched` / `batched_retried` /
  `per_point` for a vertex sweep, `mesh` for an STL extent).

### Fixed — `run_plan`: one grammar for failures, and a skipped `expect` says so

- A plan with ONE failed step reverted to "Step 6 (catia_fillet) failed" while a
  plan with two used "2 of 15 steps failed: …", so a script parsing the message
  had to handle both. One failure now reads "1 of 8 steps failed: step 6 (…)";
  a stopping plan keeps "Step 2 (…) failed", where the steps after it never ran
  (reported 2026-10-27).
- When a step failed, `expect` was skipped and the reply carried
  `measurements: {}` / `assertions: []` with nothing saying so — `assert
  r["assertions"][0]["pass"]` then raised IndexError, and `if r["assertions"]`
  read as "none were asked for". The reply now carries
  `assertions_status: "skipped"` with the reason, and the message ends
  "(assertions not evaluated: N step(s) ran, M failed)".

### Fixed — `get_inertia(document='<assembly>.CATProduct')`

- It reached for `.Part` on a Product and failed with "Active document 'X'
  exposes no 'Part'. Open or create a Part document first." — about a document the
  caller had just NAMED, with advice that is backwards for "measure the assembly"
  (reported 2026-10-27). A Product document is now measured through the same
  per-component path the no-argument call uses when the assembly is active.

### Note — the cost calibration was too optimistic

- The tool description said "about 15 ms per cell … a 500-cell part costs ~5 s".
  Measured on two acceptance models the per-cell cost rises with the part: 17 ms
  on a 24-cell plate, 41–49 ms on 220–246-cell parts, 93 ms on a 504-cell body
  (47 s), 70 ms on a 1 207-cell part (84 s, 38.8 % of a 70-instance call). The
  description and the README now give the range and the "cost concentrates in a
  few parts" structure that `elapsed_ms` makes visible, and the mesh-cache claim is
  scoped: it saves one export per curved part (≈10 s of a 204 s call when only 2
  of 28 parts are curved), not "the second call is much cheaper" in general.

## [0.3.26] — 2026-10-27 · a saved file's box does not change

### Added — the reply says what the box cost, and the docs say it before you wait

- `elapsed_ms` on the reply and on every entry of `parts[]`. The total says "this
  call was slow"; the per-part value says WHICH part - 1 207 cells and 24 cells
  differ by 40x, and the estimate alone does not say where the time went.
- The `catia_get_bounding_box` description and a README section ("What an exact box
  costs") now state the price: ~15 ms per topology cell on B30, so a 500-cell part
  is ~5 s, a 70-instance assembly is minutes (not seconds), and the server runs
  tools one at a time - nothing else runs meanwhile.

### Changed — a mesh box measured from a saved file is reused

- The copy route reads the SAVED file (it has to: CATIA refuses to export a part
  that is edited in context), so its answer is a function of that file. It is now
  cached under the file's identity - path, size, modified time to the nanosecond -
  and an unchanged file is not copied, opened, updated, exported and closed again.
  That lifecycle was the whole cost: 12-17 s per curved part on B30.
  Measured on the 24-instance drone assembly (5 curved parts): **129.5 s for the
  first call, 15.96 s for the second (8.1x)**, with `dims`, `min` and `max`
  bit-identical. Per part, the curved ones went 11.9-16.9 s -> 44-564 ms.
- Only the copy route is cached. An in-place export may include unsaved edits, and
  no file identity describes those, so that path is measured every time.
- The reply says which happened: a reused box carries "reused: the same file was
  already measured in this session and its size and modified time have not
  changed" in its `source_note`.
- Bounded and conservative: 48 entries, vertex clouds kept only up to 50 000
  points, and a truncated cloud is never stored. A cached entry that has no cloud
  cannot answer a world-box request - falling back to its two corners would be the
  diagonal bug of 0.3.23, so that request goes back to the file instead.

### Fixed — `open_document` on a file CATIA already holds

- `catia_open_document` called `Documents.Open` unconditionally. For a file that is
  already open CATIA raises "the document is already open, reopen?" - a modal on
  the automation thread, and its **Yes reloads the document, discarding unsaved
  edits**. Nobody answers a dialog raised there, so the call never returns
  (measured 2026-10-26: a probe sat on it until it was killed at 300 s). It now
  finds the open document by path (the helper `save_document` already used),
  activates it, and says so instead of asking the question.

## [0.3.25] — 2026-10-26 · a part is not an assembly

### Fixed — "Open assemblies" listed .CATPart files as assemblies

- `catia_list_components`'s refusal on a Part document offered the caller a list
  of "Open assemblies" built by probing `.Product` - which a `PartDocument`
  answers with a stub. On a session with 16 documents it printed **13 .CATPart
  files as assemblies**, and following that advice (`catia_activate_document`)
  gets refused again (reported 2026-10-26). It now uses `_is_product_document`,
  the type-based judgement `add_component` has used since 0.3.15 - the same
  question answered twice in one file, once right and once wrong.

### Fixed — `occurrence` meant two different numbers

- In a full listing `occurrence` was the component's position in the assembly
  (1..70), while `{"part_number": ..., "occurrence": n}` resolved against the
  ordinal within that part. The 3rd component overall was labelled occurrence 3,
  but resolving `P02_motor` with occurrence 3 found the THIRD motor, not the one
  listed (reported 2026-10-26). `occurrence` is now per part everywhere, `index`
  keeps the assembly position (which is what a bare index resolves against), and
  the reply states `occurrence_scope: "per_part"`. Verified on a 24-instance
  assembly: motors are 1..4, and occurrence 2 resolves to exactly the instance
  listed as occurrence 2.

### Changed — the per-part cost model is published per part

- `vertices_used` / `cells_scanned` are properties of the PART, and they were
  repeated on every instance entry: 70 entries carried 28 distinct values, 20 of
  them duplicated ten times over (reported 2026-10-26). They now live in
  `parts[]` (one entry per part, with `instances`, `local_dimensions`, `source`
  and, for curved parts, the mesh caveat); instance entries keep the geometry.
- `cells_scanned` also says what it counts: topology cells returned by the vertex
  search **before** construction geometry was filtered out (sketch-wire vertices,
  datum-plane corners). It is not a mesh grid count - an acceptance report read it
  as one, because the field name did not say.
- `points_route` is now published on the happy path (`"batched"`), not only when
  the reader degraded to `"per_point"`: "the batch worked" and "this build has no
  such field" used to look identical. It appears on the single-part branch too,
  next to `vertices_used` and `cells_scanned`.

### Fixed — `component=` no longer reads every placement to answer about one

- `catia_get_bounding_box(component='P24.1')` built the component list with all
  its placements before filtering, so a one-component question on a 70-instance
  assembly paid ~70 pose reads (~5 s on B30, and exactly the "5.8 s per part
  entry fee" a report measured on a 16-vertex block). `_components_doc` now
  filters by name/part number before the pose is read - the same rule
  `list_components` has followed since 0.3.22. Measured: one pose read instead of
  70.

### Note — where the remaining per-part time goes (measured, B30)

- A 535-cell / 335-vertex part: `_local_box` takes **5.2 s**, of which the vertex
  search is ~1 s, the construction filter ~4 s (`Selection.Item` 2.9 ms +
  `Value.Name` 9.6 ms + `Reference` 2.5 ms per cell) and the batched coordinate
  read 0.4 s. That cell loop is the "entry fee" the acceptance reports keep
  measuring; it is not the vertex count and it is not a mesh step. Cutting it
  further means either reading the NLS path only for cells near an extreme or
  bounding from the mesh - both change what "exact" means, so neither is done
  here.
- **Two calls on the same assembly are not the same measurement.** One 24-instance
  drone assembly: 130.0 s right after opening it, 94.4 s on an immediate second
  call (1.38x). Per part, the difference is concentrated: `drone body` (535 cells)
  36.1 s cold / 5.9 s warm (6.2x), the small parts 1.2-2.1x - the first sweep of a
  part pays for its update.
- **In an assembly with curved parts, the mesh fallback costs more than the vertex
  work.** Those parts are in context, so each is copied to a temp file, opened,
  updated, exported to STL and closed: 12-17 s per part, and warming does not help
  (5 parts = 74.2 s of that 94.4 s; the 6 vertex-bounded parts are 13.1 s
  together). `include_curved: false` is the cheap route when `complete: true` is
  not needed - it reports those instances in `skipped` instead of measuring them.

## [0.3.24] — 2026-10-26 · a diagonal is not a box

### Fixed — a mesh-bounded part was being rotated as a diagonal, not as a part

- The mesh fallback took the local box's **two opposite corners**, transformed
  those two points and used their extent as the instance's world box. A diagonal,
  rotated, is a line: its extent across the rotation is almost nothing, so a disc
  whose true world box is ±72.5 in x and y came back as **±100.29 / ±21.32** - and
  because one axis grew, the aggregate min/max still looked like a full cover with
  `complete: true`, `skipped: 0` and no warning (reported 2026-10-26). A part with
  an identity placement was unaffected, which is why it survived the previous
  round's checks.
- The mesh route now returns the **vertex cloud** (`_mesh_cloud`, capped at
  200 000 vertices per part, ~1.2 MB flat) and `_world_extent` transforms every
  vertex, per instance, without materialising points. On the 24-instance drone
  assembly one faceplate's world box shrank from a 26.57 mm to a 19.21 mm x-span -
  the previous number was 38 % too wide - while the assembly envelope stayed
  bit-identical (it is driven by vertex-bounded parts).

### Fixed — the STL export no longer leaves a modal "Save As" on the desktop

- `ExportData` is a save, so CATIA ran its file-alert path: every mesh
  measurement put up a modal "另存为 / 保存操作失败：导入的数据位于会话中…" and, with
  nobody to answer it on the automation thread, **blocked the call for 89.4 s**
  (reported 2026-10-26, with the raw-COM control: `DisplayFileAlerts = False` → 0
  dialogs, 0.00 s, same 16 071-byte STL). Since 0.3.23 the mesh route runs once per
  curved part of an assembly, so an occasional annoyance became a guaranteed one -
  in the reporter's words, "按默认参数调一次包围盒，CATIA 里就会留下一个没人点的框".
- Both export sites now go through `_export_stl`, which sets `DisplayFileAlerts =
  False` and restores it in `finally` (the same switch `add_component` has used
  since 0.3.9). The temporary STL also gets a unique name. Measured on B30:
  export 13.1 ms, zero #32770 windows before and after, flag still `True`
  afterwards. B30 does not raise the dialog at all - it refuses in place and writes
  0 bytes - so this fix is only observable on B32, where the report measured it.

### Changed — the assembly vertex route reads its points in one call, and says when it cannot

- `_local_box` was still on the per-vertex reader: 0.3.23's batch reached the
  single-part route but not the assembly one. Measured on B30, 335 vertices:
  **27.3 s one at a time, 424 ms batched** (60x, not the 6x that 8 vertices
  suggested).
- The batch is retried once before falling back, and the route is reported: an
  entry whose points came one-by-one carries `points_route: "per_point"`. The
  silent fallback is how a 60x slowdown once went unnoticed - 335 references took
  27.3 s right after an assembly opened and 424 ms on a warm session, with nothing
  in the reply to tell the two apart.
- Vertex entries now carry `cells_scanned`. The remaining per-part cost is the
  construction filter, not the vertices: on B30 each topology cell costs ~15 ms
  (`Selection.Item` 2.9 ms, `Value.Name` 9.6 ms to read the NLS path,
  `Reference` 2.5 ms), so a 535-cell body pays ~8 s before a single coordinate is
  read. That is the "6 s per part entry fee" the acceptance report measured on a
  16-vertex block. Whole assembly: 137.9 s → **106.8 s** for 24 instances
  (6 vertex-bounded parts, 5 mesh-bounded).

### Changed — route counts are numbers, and `mesh_fallback` counts parts

- `part_boxes_by_vertices` / `part_boxes_by_mesh` state the split that used to
  live only in the `bounds` sentence, so "this assembly should have 2 curved
  parts" is now an assertion instead of a parsing job.
- `mesh_fallback` lists **parts** (unique) and `mesh_fallback_instances` gives the
  instance count: it used to list instances while `warnings` listed parts, and
  6-versus-2 in one reply read like a defect.
- `tensor_partial_route` replaces the seventh line of `tensor_reason` prose with
  a `{code, tool, shape, answers, does_not_answer}` object - nine identical
  paragraphs in a nine-part sweep was the second-longest block in the reply.

### Fixed — `list_components` on a Part says no assembly is active

- A `PartDocument` has a `Product` (the part's own tree node) whose `Products`
  collection is empty, so asking it for components answered "No components in the
  active assembly" - which reads like "the assembly is empty". It now says which
  document is active, that a component list needs a Product document, and which
  assemblies ARE open (reported 2026-10-26).

### Note — `by_reason` keys need re-baselining

- 0.3.23 renamed one fall-through value: `construction_borderfvertex` →
  `construction_border_f_vertex` (CATIA's letters `BorderFVertex`, our missing
  separators). Every explicitly named reason is unchanged, but a stored comparison
  table keyed on the old string will not match (reported 2026-10-26 by an
  acceptance harness that keeps one).

## [0.3.23] — 2026-10-26 · a box that covers the curved parts

### Fixed — an assembly box now bounds curved parts instead of skipping them

- `catia_get_bounding_box(document='<assembly>.CATProduct')` took
  `include_curved` (default `true`): a part with no vertex at any extremum is
  bounded from its STL mesh instead of being left out, so `complete: true` now
  means every instance is inside the box. Measured on the 24-instance drone
  assembly (B30, 2026-10-26): `complete: true`, 11 of 24 instances came from
  the mesh, 137.9 s. Before this, those 11 instances were `skipped` and the box
  was a lower bound in six directions.
- A mesh-bounded instance says so in its own entry - `source: "mesh_fallback"`,
  `source_note`, and `mesh_vertices` - and the reply lists it in
  `mesh_fallback`. `bounds` distinguishes the two cases: "lower bound: each
  component's box came from its vertices…" or "mixed: N instance(s) are
  bounded from their mesh…".
- The mesh route returns two extent corners, so the entry used to publish
  `vertices_used: 2` for a 474-vertex part. `vertices_used` now exists only for
  a vertex-bounded entry; a mesh entry reports `mesh_vertices`.
- The "measured from a copy of the saved file" warning is repeated once per
  PART, not once per instance (11 identical sentences -> 5), and no longer
  starts with the `"; "` it was written to be appended with.
- `incomplete_because` and `method` no longer tell the caller to "place the box
  with `catia_get_component_transform`" - that tool READS a placement. Both now
  say to read the placement (`catia_list_components` /
  `catia_get_component_transform`) and apply the rotation/translation yourself.

### Changed — a vertex sweep is one CATScript call, not one per vertex

- `Measurable.GetPoint` only answers through `SystemService.Evaluate`, so a
  vertex sweep paid one round trip per vertex. `read_measurable_points` batches
  the whole list into a single script call: measured on B30 (2026-10-26), 8
  vertices took 605 ms one by one and 98 ms batched (6.2x, identical
  coordinates).

### Fixed — a plan that kept going now names every failed step

- `run_plan{stop_on_error: false}` marked each failed step in `data.steps` but
  the top-level `message` named only the last one, so a 5-step plan with two
  failures read as one failure wherever `message` is the only field that
  reaches a log. Measured after the change: "2 of 3 steps failed: step 2
  (catia_activate_document), step 3 (catia_activate_document)". A stopping plan
  keeps the plain "Step 2 (…) failed", because the steps after it never ran.

### Fixed — `names_only` no longer names a rotation it did not read

- `list_components{names_only: true}` put `"convention": "matrix"` on every
  entry next to a rotation that was deliberately skipped. The key now exists
  exactly when a rotation does, at both levels, and the reply carries a `read`
  line saying what was omitted. Measured on the 24-instance assembly: 94.4 ms,
  entries are `index / name / part_number / occurrence` only.

### Fixed — `by_reason` keeps CATIA's letters and adds the separators back

- `Selection_BorderFVertex` fell through to the generic branch and produced
  `construction_borderfvertex`, which a report read as a typo (the extra letter
  is CATIA's, the missing underscores were ours). The fall-through now splits
  camel-case: `construction_border_f_vertex`. Every explicitly named reason
  (`sketch_wire_edge`, `datum_plane_border_edge`, `datum_plane_corner`, …) is
  unchanged, so existing diffs keep working.

### Fixed — a deferred close says where the focus went

- `catia_close_document` on a part that an open assembly references returns
  `closed: false` and now adds `active_document_now: '<assembly>'` - "which
  document will the next tool act on" stopped being answerable from the reply
  once the close was deferred.
- `catia_activate_document`'s refusal no longer asserts "no window of its own"
  about a part that has one. Measured on B30 the same day: `Application.Windows`
  answers and its caption is the document name without the extension (`'Part1'`
  for `Part1.CATPart`), while `Document.Windows` raises `Add.Windows` - which is
  what an earlier probe had concluded "not exposed" from. The refusal now says
  either "HAS a window of its own, so this is a foreground/focus refusal" or "has
  no window of its own", and falls back to "CATIA reported no usable window
  list, so the cause cannot be told apart" when it cannot tell. Captions are
  compared whole, never as substrings (`'P1'` must not match `'P10_prop'`).

### Fixed — `new_part` says which name a plan has to assert on

- `catia_new_part(name=…, file_path=…)` now ends with "expect.document (and
  every document= argument) must use the FILE name '<file>.CATPart', not the
  part name '<part-number>'" - two round trips in a 2026-10-26 acceptance run
  went into discovering exactly that.
- `get_inertia`'s `tensor_reason` ("no own window") now also names the route
  that does work without opening anything: a plan's `expect` can name the
  document and borrows the activation itself, which answers volume, area and
  centroid (not the tensor).

## [0.3.22] — 2026-10-26 · a pattern that keeps its reversal

### Fixed — a reversed pattern direction is not a left-handed axis pair

- `catia_rect_pattern` decided handedness with
  `(x,y)|(y,z)|(z,x)` AND `reverse_dir1 == reverse_dir2`. Reversing ONE
  direction therefore looked left-handed, the tool swapped the two slots, the
  reversed axis landed in dir2, and `AddNewRectPattern` refused it at update -
  so the two recommendations the tool itself prints ("prefer dir1_axis",
  "set reverse_dir1 to flip that side") could not be combined. Reported
  2026-10-26 with a full matrix; reproduced on B30 the same day:
  `reverse_dir1` alone builds (-1 005.31 mm3), `dir1_axis:"x" + reverse_dir1`
  was rolled back, reversing BOTH sides built again.
- Only the axis pair now decides handedness; the swap stays for genuinely
  left-handed pairs, with counts, spacings and reversals travelling with their
  slot. Re-measured after the fix: `dir1_axis:"x" + reverse_dir1` -1 005.31 mm3,
  `dir1_axis:"z" + reverse_dir1` -502.65 mm3, `(x,z)` still swapped.

### Fixed — the topology counter can no longer answer two numbers for one part

- `catia_measure_topology` kept its own copy of the construction filter beside
  `catia_list_edges`. It now calls the same enumeration, so a count, an
  `Edge.N` and an edge fingerprint always describe the same set - and the
  exclusion breakdown is reported per reason (`by_reason`) instead of a single
  total.
- An enumeration that makes almost everything look like construction (1 of 20
  cells) is repeated and the larger answer kept, flagged as `edges_retried` with
  a sentence saying which reading to distrust. Reported 2026-10-26: the same
  untouched part answered `edges 1` and then `edges 12` in one session, which
  makes `expect.vertices` unusable as a gate. Verified after the change: five
  consecutive counts on one part, all `6 / 12 / 8`.
- A `Selection.Item` failure is retried once and then reported as what it is:
  "the SELECTION being unavailable, not the model having no edges: a modal
  dialog (often a '闭合' prompt raised while a sketch is still in edition) can
  hold it". It used to read like a broken model.

### Fixed — an assembly can be measured by name, and each part only once

- `catia_get_bounding_box(document='<assembly>.CATProduct')` works. The world box
  never needed the assembly to be active - it is arithmetic on each component's
  placement - so naming it is now the unambiguous route even when a second
  client changes `ActiveDocument` between two calls (reported 2026-10-26, twice:
  the failure surfaced as a bare `CATIAPart.MainBody failed` with the real
  document name only in the session line). `method='mesh'` is still refused for
  an assembly, because a mesh box is per part.
- The per-component box is computed once per PART, not once per instance: 70
  instances of 28 parts took 11 min 37 s at ~6 s per component. The reply now
  states `part_boxes` and `note_scope`, so the cost model is visible. Measured:
  5 instances of 2 parts -> `part_boxes: 2`.
- The part branch names the document it measured, in the reply and in the
  failure: "this measured 'V21_fillet.CATPart', which is not a part with a solid
  body ... If you meant the assembly, pass document='<assembly>.CATProduct'".

### Fixed — `list_components` no longer reads 70 placements to answer a filter

- `part_number` filters BEFORE the placement is read (a pose read costs ~70 ms,
  so "list just P24" out of 70 instances took 5 s), and `names_only: true`
  returns index / name / part_number / occurrence without any pose read at all.
  Measured on a 5-instance assembly: all+poses 370 ms, `part_number` 233 ms,
  `names_only` 32 ms.

### Fixed — the small ones from the same three reports

- `catia_pad`'s tool description now states the auto-flip, because an AI caller
  picks its arguments from `tools/list`, not from the runtime reply: a pad that
  adds nothing in the requested direction is flipped, kept, and reported as
  `direction auto-flipped to reach material`; only both-sides-empty rolls back.
- After a rolled-back pad, `part.InWorkObject` is put back to the body (on B32 it
  stayed on the sketch's datum plane, and the next Part Design call then failed
  with a bare "method failed" that reads like a bad sketch). `set_active_body`
  now reads `InWorkObject` back and says so when CATIA did not take it.
- `...or the profile does..` lost its second full stop, and a close of a part
  referenced by two assemblies says `'A', 'B' do.` instead of `does.`

## [0.3.21] — 2026-10-26 · a pad that flips, an assertion that cannot vanish

### Fixed — a failed pad no longer deletes its input sketch

- 0.3.20 diagnosed a pad that built nothing by creating a SECOND pad from the
  same sketch and deleting it again. That probe was built from a sketch the
  failed pad had already consumed, so (a) removing it took the caller's sketch
  out of the tree - the next call answered `No sketch named '草图.5'. Available:
  草图.1, 草图.4.`, which reads like a typo in the caller's own naming - and
  (b) it answered "nothing either way" for a direction that works, because the
  probe itself could not build. Reported 2026-10-26 with a 16-line reproduction.
- The diagnosis now flips the SAME pad node (`DirectionOrientation`) and
  re-measures, so nothing extra is created and nothing but that pad is ever
  removed. The reply states whether the sketch survived:
  `Your sketch '草图.5' is still in the tree - only the pad node was removed.`
  Verified: after a two-way failure the listing still answers
  `Available: 草图.1, 草图.2, 草图.3`.

### Fixed — a pad that adds nothing in the requested direction now flips itself

- `catia_pad` copies what `catia_pocket` has done since 0.3.4: when the requested
  side adds no material, the same feature is flipped and re-measured, and if that
  grows the body the feature is KEPT and reported as
  `Pad created: 40.000 mm (reverse) ... (direction auto-flipped to reach
  material: the requested side was empty, and the same feature keeps the material
  it was asked for on the other side)`. Measured on a 60x40x40 box with a
  10x10 sketch on its bottom face: +4 000.0 mm3, exactly 10 x 10 x 40.
- The two-way failure message now states a measured fact - both orientations were
  tried on the same node - and lists the cause that was missing: the sketch plane
  sits ON the material boundary and the sweep runs INTO the body, so the whole
  sweep is absorbed. It no longer says "the direction is not the problem", and no
  longer tells the caller that retrying cannot help: retrying with a different
  offset does.

### Fixed — an assertion that cannot be measured is a failure, not a silent pass

- `catia_run_plan` dropped an assertion whose value was missing, so
  `expect: {"document": "M113_asm", "volume_mm3": 1.0}` against a 76 million mm3
  assembly answered `PLAN_OK` with `assertions: []`. Every key that was asked for
  now produces a check; when the value is unavailable the check carries
  `pass: false` and an `unavailable` reason, and the failure line names the
  document: `A.CATProduct: volume_mm3: expected 1.0, got 800.0`.
- An assembly named in `expect` is measured by activating it for the measurement
  and restoring the previous active document, because `catia_get_inertia(
  document=…)` needs a Part. Verified: an assembly's volume now compares, instead
  of answering "exposes no 'Part'".
- `area_mm2` on a Product (`"n/a (Product document)"`) and a `cog` with a missing
  component are failures too, not skips.

### Fixed — a part an open assembly references closes with a state, not an error

- `catia_close_document` reported `CLOSE NOT CONFIRMED` when the document was a
  component of an assembly in the same session. That is CATIA's ordinary
  semantics - the caller did nothing wrong by opening the assembly first - so it
  is now a normal reply: `is STILL OPEN (closed: false). This is not a failure:
  CATIA keeps a document that an open assembly references, and
  'P00_Assembly.CATProduct' does.` The genuine anomaly (still open, and nothing
  references it) stays an error, and now says that is what it means.

### Fixed — frame sketches land in the body, datum points included

- 0.3.20 kept the frame plane's three datum points in a geometrical set. Measured
  on B30 2026-10-26: a pad on such a sketch built 400 mm3 and then REFUSED a
  R1 fillet on its own edge (`AddNewSolidEdgeFilletWithConstantRadius failed`),
  while the same pad with the points and the plane inserted into the body takes
  the fillet (`[applied Edge.1@R1]`). One tree, one update order.
- The B32 SP6 report of a frame pad that creates and never updates (faces 0,
  volume 0.0, `UpdateObject 失败`) is the same fault one step earlier, so this is
  the fix that addresses it directly rather than by refusing the feature on a
  version. Verified after the change on B30: frame sketch at
  O(10, -20, 20), u(0.970143, 0, -0.242536), v(0, 1, 0) -> pad 1 000.0 mm3, and
  a R1 fillet on Edge.1 applies with the anchor at 0.0000 mm.

### Added — edge anchors: every miss reported, and a mode to use the rest

- `catia_fillet` / `catia_chamfer` list ALL anchors that are beyond `anchor_tol`
  or ambiguous, with each one's nearest edge, its length and the measured
  distance - not just the first. Twenty anchors with one bad coordinate used to
  cost one round trip per bad anchor, and the report that hit it collapsed twenty
  to nine by hand.
- `on_anchor_miss: "fail" | "skip"` (default `fail`, unchanged semantics). With
  `skip`, the anchors that do match are filleted and the misses come back as
  `SKIPPED (on_anchor_miss='skip'): 1 anchor(s) beyond anchor_tol=0.5: [999, 999,
  999] is 1710.727 mm from the nearest edge (Edge.3, L20.0)`.

### Changed — a fillet refusal names a cause it can read

- The retry explanation blamed `catia_gsd_close_surface` for edges that come out
  of it. The reporter's four rejected edges were all bounded by `Sketch.N` and
  `Pad.N` - no GSD surface anywhere - while an existing R2.5 fillet met them at a
  corner. The fingerprint carries the bounding faces, so the reply now reads
  them: an edge bounded by `Fillet.N` / `Chamfer.N` is called out as a round
  meeting an existing one at a corner, and GSD surfaces are named only when the
  fingerprint actually contains them.

### Added — a purely outward shell

- `catia_shell` accepts `thickness: 0` together with `external_thickness > 0`,
  which is the only way to say "the wall grows outside the envelope and the
  original surface stays hollow". Measured on a 60x40x40 box (96 000 mm3) with
  one face removed: `thickness 0 / external 5` gives 61 500.0 mm3, exactly the
  analytic 70x50x45 minus 60x40x40. The 0.3.20 workaround was
  `thickness: 0.001`, which left a 10.4 mm3 inner membrane on a 10 400 mm2 wall.
- The reply names the side the wall grew on: `5 mm OUTWARD wall (the original
  surface stays hollow)` instead of `0.0 mm wall`, and
  `2.5 mm inward + 2.5 mm outward wall` for the symmetric case.

### Fixed — the small things the same reports listed

- `catia_activate_document` accepts `document` / `document_name` as well as
  `name`; a plan step that uses either validates (`BAD_ARGS` now understands a
  schema whose requirement is `anyOf: [{required: [name]}, …]` and names the
  shortest unsatisfied branch).
- `catia_get_inertia` adds `tensor_reason_code: "no_own_window"` beside
  `tensor_reason`, so nine parts in a row do not repeat nine identical sentences
  to say one word.
- `catia_close_sketch` warns when the sketch holds several closed loops that
  overlap: `this sketch holds 2 closed loops and 1 pair(s) of them overlap: loop
  1 (rectangle, 600.0 mm2) overlaps loop 2 (rectangle, 200.0 mm2) … Total loop
  area 800.0 mm2 is NOT the profile area when they overlap.` Two separate
  rectangles stay silent - that is a legitimate profile. `catia_sketch_rectangle`
  now says that ONE call draws the complete rectangle.
- `catia_run_plan` documents which tools cannot be nested
  (`catia_run_plan`, `catia_measure_topology`) and that each step is validated
  against its own schema before anything runs.
- Fixed a `//n` typo and a doubled full stop in the pad failure text.

## [0.3.20] — 2026-10-26 · a sketch on any plane, an edge by coordinate

### Added — sketch on an arbitrary plane (`{"type": "frame"}`)

- `catia_create_sketch` takes `{"type": "frame", "origin": [...], "u": [...],
  "v": [...]}` and builds a datum plane through that origin whose H axis is `u`
  and whose V axis is `v`, so a spec sheet's `(u, v)` numbers can be typed
  straight in. Ten steps in the 2026-10-25 report could not be modelled at all
  without it (eight 5.39°-tilted groove sketches on a track pad, two 14.04°
  inclined faces), because `plane: xy|yz|zx + offset` cannot express a normal
  that is not on a coordinate axis.
- Mechanism, measured on B30: `AddNewPlane3Points` (there is no `AddNewPlane`)
  on three points built from the frame, then `part.InWorkObject = body` before
  `body.InsertHybridShape(plane)` - without that assignment the call fails with
  E_FAIL. Verified: a 10 x 4 mm profile drawn in a frame at
  `(17.525, 185.862, 0)` with `u = (0.995584, -0.093875, 0)`, `v = -Z` pads to a
  box spanning x 17.525…27.6686, y 184.9233…187.8532, z -4…0 - i.e. exactly the
  frame, not an approximation of it.
- `catia_gsd_spline(element=...)` converts frame sketches back to global
  coordinates, so a frame profile can still become a 3D spline.

### Added — edges addressed by a coordinate that lies on them

- `catia_list_edges(coords=true)` adds `point_on_edge` and
  `distance_to_centre_mm` to every edge: a point ON the edge, taken as the
  closest point to the body's centre of gravity - the midpoint for a straight
  edge. Verified on a 60 x 40 x 40 box: all twelve edges come back exactly at
  their midpoints.
- `catia_fillet` / `catia_chamfer` take `edge_anchors: [[x, y, z], ...]` with
  `anchor_tol` (default 0.5 mm), and the reply states the matched edge name and
  the measured distance for each anchor. An anchor beyond the tolerance, or one
  equally close to two edges, is refused with the candidates listed - a fillet
  on the wrong edge is a legal feature nobody asked for. In the report, 22
  edges given as coordinates could be mapped to 4; the other 18 were given up
  because `catia_list_edges` returned no coordinates at all.
- How, measured: `Measurable.GetMinimumDistance` takes a POINT REFERENCE (it
  rejects a Measurable with "type mismatch"), `GetPoint`/`GetCOG`/
  `GetBoundingBox` all fail on an edge, and `GetPointsOnCurve` fails on solid
  edges too. The scratch points live in a temporary geometrical set that is
  deleted before the reply, so the model tree is left as it was.
- `catia_list_edges` now always answers one shape (`components`/`edges` inside
  an object, `convention` included) instead of returning a bare list in one case
  and an object in another.

### Added — arc from its two endpoints

- `catia_sketch_arc` accepts `p1`/`p2` plus `direction` instead of
  `start_angle`/`end_angle`. The source data that drove this gives "centre, R,
  (x1,y1) -> (x2,y2)" and no angles; of 236 arcs exactly one was a 240° major
  arc, and converting by hand is what turns it into a 120° one that puts the
  boss on the wrong side. Measured: `p1` at 10°, `p2` at 250° gives "swept
  240.0000° MAJOR arc" counter-clockwise and "swept 120.0000°" clockwise.
- Every arc reply now states the swept angle and the arc length, and a radius
  that does not fit its endpoints by more than 1 µm is called out - that is how
  a reverse-engineered profile acquires a gap.

### Added — batch assembly work

- `catia_add_component(count=N)` inserts N instances of one file. Each insert
  still runs as its own guarded process (the isolation is what keeps a CATIA
  dialog from blocking the session); a failure part-way reports how many landed
  rather than claiming success.
- `catia_set_component_transform(placements=[...])` places many components in
  one call with one display refresh, and reports each one's `max_deviation`.
  Measured: two instances, `worst_max_deviation` 0.0.
- `catia_new_part(file_path=...)` saves the new part immediately. A part with
  geometry and no path cannot be saved later and cannot be inserted into an
  assembly either - the caller only finds out when the insert cannot find the
  file.

### Added — plan steps are validated before the model changes

- `catia_run_plan` checks every step's `args` against that tool's own
  `inputSchema` and answers `BAD_ARGS` with `details: [{step, tool, missing,
  path, message, schema}]`. A step with a missing argument used to surface as
  `STEP_EXCEPTION / KeyError: 'name'` after the plan had already changed the
  model, while the same call made directly was rejected with a readable message.
- A step may carry `measure: true`; the report then holds that step's
  measurements. That is how one plan that builds several parts keeps one volume
  per part.
- `expect` may be a LIST, and an entry with `"document": "P06.CATPart"` is
  measured on that document - verified: PA.CATPart 800 mm3 and PB.CATPart
  1200 mm3 asserted in the same plan, both passing, each assertion tagged with
  its document.

### Fixed — a part is no longer described as a Product

- `catia_run_plan`'s measurements said `topology: "n/a (Product document)"` for
  every PART, because the test was "does `.Product` resolve" and a
  `PartDocument` carries a stub Product. Face/edge/vertex counts were therefore
  thrown away for parts (found 2026-10-25 while adding per-document assertions -
  the same trap that made `catia_add_component` fail on a Part document). The
  test is now the document type.
- On a real Product, `area_mm2` is `"n/a (Product document)"` instead of `null`,
  which read as "this assembly has no surface area".
- `catia_get_bounding_box` gains a `bounds` field beside `dimensions`: `exact`
  for a planar-faced solid, `lower bound` for a mesh sweep (measured 0.47-0.73 %
  small on curved faces) and for the assembly's vertex aggregation. It used to
  live only inside the prose of `method`, where a caller reading `dimensions`
  never sees it.

### Fixed — pad/pocket no longer blame the profile for a zero-volume sweep

- When a pad builds no material, the tool now pads the SAME sketch in the
  opposite direction before saying anything about the profile. Measured on B30:
  "THE PROFILE IS FINE: the same sketch padded in the opposite direction adds
  64.0 mm3 ... Pass direction='reverse'", or "It adds nothing in EITHER
  direction". Both of the report's real cases (a reversed direction, and a
  profile lying inside existing material) were previously answered with "the
  profile may be open - call this once more", and no number of retries can fix
  either.

### Fixed — the diagnosis names the server, even with no Part open

- `catia_diagnose` reports `mcp: {name, version, tool_count}` as its FIRST key.
  It previously sat behind the factory probe's early return, so a report written
  on an empty CATIA quoted no version at all (measured: `"mcp": null`).
  Verified: `{"name": "MCP_CATIA_MechDog", "version": "0.3.19",
  "tool_count": 101}`.

### Fixed — close_sketch names every breakpoint

- The warning lists ALL loose endpoints with the gap at each one, not just the
  closest pair: point lists rounded to 0.001 mm break at several joints at once.
  Verified with two gaps (0.0004 mm and 0.0006 mm): "4 loose endpoint(s) in 2
  break(s)". A profile that is open on purpose (a sweep guide) is still not
  nagged about.

### Fixed — sketch_delete_element keeps the sketch open

- The edition session is reopened on both paths, so a second delete does not
  need `catia_sketch_edit` first, and after a failed rebuild the sketch is open
  for the repair. The reply states the element count before and after, and says
  that every later index moved down by one. Index 1 remains the absolute axis.

### Fixed — the assembly bounding box says whether it covers everything

- The aggregated box carries `complete`, `instances: {total, measured, skipped}`
  and `incomplete_because`. `skipped` used to sit beside `min`/`max` as a
  sibling key, so a caller reading only the numbers never learned that six of
  seventy instances were excluded.
- `catia_shell` takes `external_thickness` - the third argument of
  `AddNewShell(face, internal, external)` is the only route to material OUTSIDE
  the surface. Measured on a 96 000 mm3 box with one face removed: internal 5
  gives 43 500 mm3, external 5 gives 61 500, and 2.5/2.5 gives 52 125, so the
  side has to be stated. A negative `thickness` is refused up front: CATIA
  answers it with a bare "UpdateObject failed", which reads like a bad feature
  name. A closed shell (no face removed) is refused with the measurement that
  `AddNewShell(None, ...)` builds an EMPTY feature (volume 0.0).

## [0.3.19] — 2026-10-25 · instances of one reference

### Added — `catia_copy_component`: instances of one reference, in one call

- A 24-instance assembly had to be built by calling `catia_add_component` once
  per instance: N isolated processes, and N peer components rather than N
  instances of one reference - which is a different thing in a BOM or a drawing
  (reported 2026-10-25).
- `Products.AddComponent(component.ReferenceProduct)` does it in one call.
  Measured on B30: the new component `INST2.2` has the same `ReferenceProduct` as
  `INST2.1`, so it is a true instance. `Selection.Copy` + `Paste` is NOT the way:
  Paste fails with E_FAIL and puts up CATIA's "this product does not have a valid
  type" dialog.
- The reply lists every instance of that part afterwards, so "which motor is
  number 3" is answered by the tool instead of by counting suffixes.

### Added — one instance can be addressed by part and occurrence

- `{"part_number": "P02_motor", "occurrence": 3}` is accepted wherever a
  `component_name` is taken (transform, rename, visibility, copy). The name
  suffix is CATIA-assigned: after one silent insert failure `P02_motor.3` is not
  the third motor anyone meant, and an assembly-wide index has to be counted by
  hand. Out-of-range names the instances that do exist.
- `catia_list_components` takes `part_number` to list just those, reports
  `occurrence`, and labels every entry `convention: "matrix"` - its `rotation` is
  the transpose of what `catia_set_component_transform` reads with
  `rotation_convention='basis'`, and a first comparison otherwise looks like a
  wrong placement (reported 2026-10-25).

### Fixed — the two Save As refusals now speak the same language

- The "an open document holds this file" branch reported neither size nor mtime,
  so a caller could not tell a finished part from a stale one, and could not tell
  which of the two guards it had hit - while the two guards lead to different
  next steps. Both now start with `already exists (<size>, last modified <time>)`,
  and the holder branch adds that `overwrite=true` does NOT help, because the
  file is locked by the open document.
- The success path says which case it was: `(new file - nothing was overwritten)`
  or `(replaced the existing file: …)`. Nobody should have to check the folder
  afterwards to know whether they just replaced something.

### Fixed — deleting "the last feature" has to be asked for

- A no-argument `catia_delete_feature` deleted whatever was created most
  recently, which on a long tree was the tip fillet the user had just added, not
  the test sketch they meant (reported 2026-10-25, one fillet lost). It now
  refuses and names the feature it would have deleted; pass `last=true` to mean
  it.

### Changed — a missing inertia tensor is a field, not a paragraph

- `get_inertia(document=…)` replied with five lines of prose in every one of the
  nine parts of a sweep. It now sets `"tensor": null` and `"tensor_reason": "…"`,
  and the prose shrinks to one sentence pointing at the field. A caller branches
  on the field instead of parsing a paragraph (reported 2026-10-25).

### Documented

- `measure_topology` adds `vertices_note` when the count is zero and cells were
  excluded: a revolved or fully curved solid has no corner to count, so
  "0 vertices, 20 excluded" is a correct answer, not a broken measurement.
- The 0.3.17 claim that thin sections can only be padded polygons is superseded -
  `catia_solid_loft` covers the lens-shaped case. No tool description still says
  "there is no solid loft"; the phrase survives only inside `catia_solid_loft`'s
  own history note and in a comment recording why diagnosis was rewritten.

## [0.3.18] — 2026-10-25 · there was a solid loft all along

### Added — `catia_solid_loft`: the solid loft this server said did not exist

- **`ShapeFactory.AddNewLoft()` exists and builds a closed solid in one update.**
  A user found it after `catia_diagnose` reported no such capability, and built a
  smooth propeller blade with it. The claim in 0.3.17's `thick_surface` text -
  "there is no solid loft to fall back on" - was wrong, and it was wrong because
  the probe checked a hand-written method list instead of the object.
- Reproduced here on B30 2026-10-25 with two circles (r8 at z=0, r16 at z=40):
  feature `多截面实体.1`, **volume 18 765.8 mm³**, area 4080.97 mm², CoG z=24.286.
  A Part Design solid, `list_features` shows it as `loft`.
- The case it exists for: a 2.30 mm lens section that refuses **every** thick
  surface offset (1.27/1.27 and 2.54/0 both fail) lofts to a **720.5 mm³** solid.
  Sections may be sketches, GSD curves or `Edge.N` / `Face.N`; the one-curve rule
  is the same as the surface loft, and a four-line sketch is still refused - with
  its own hint and a rollback that leaves the tree clean.

### Fixed — `catia_diagnose` reads the method table instead of a sample

- Both factories now report `typeinfo_addnew`: every `AddNew*` method read from
  the object's own type library (B30: 88 on `ShapeFactory`, 131 on
  `HybridShapeFactory`, including `AddNewLoft`, `AddNewRib`, `AddNewSplit`).
- The note says which list is which: the hand-written one is a licence and
  regression sample, **not** the capability list, so a method missing from it
  must not be read as "CATIA cannot do this".

### Fixed — Save As no longer replaces a file silently

- `catia_save_document(file_path=...)` **refuses by default** when the target
  already exists and is not this document's own file, and reports its size and
  last-modified time. `overwrite=true` replaces it and says what it replaced.
- This comes from a real loss: a verification run saved a new empty part onto a
  finished `P03_prop.CATPart`; the finished file was gone, and only a saved
  run_plan JSON made the rebuild possible (reported 2026-10-25).

### Fixed — a fingerprint collision is now solvable, not just reported

- Two edges can share length *and* both bounding faces at a fillet boundary: the
  fillet cuts a new edge beside the original one. The refusal now says the
  fingerprints are identical, names the `Edge.N` values as the disambiguator, and
  explains that they are still valid because nothing rebuilt in between.
- `{"index": N, "faces": [...]}` is accepted for that case, and the faces are
  cross-checked against the indexed edge - if they disagree the tree moved and
  the call stops instead of filleting the wrong edge.
- A batch fillet reply now lists the radius per edge: `[applied Edge.1@R3.81, …]`,
  after a run where two edges were rebuilt at the wrong radius because the reply
  named the edges without saying what had been applied to them.

### Documented

- **The spline bulge can be cancelled**, which the 0.3.16 text did not say:
  scale the control points toward the section centroid by
  `k = sqrt(target area / measured area)` and rebuild once. A nine-section blade
  at k=0.76 landed within 2 % of its 11 382 mm³ target, where the unscaled spline
  was +70 %. This is now in both the sketch spline and the GSD spline text.
- `catia_close_sketch` says what its `Profile:` echo covers: what this session
  drew in this document, nothing after a reopen - an empty echo is not an empty
  sketch.
- `thick_surface` points at `catia_solid_loft` instead of ending in "no solid
  loft exists".
- `pyproject.toml` sets `addopts = "-ra"`, so a run that skips tests says so;
  a B32 run reporting 329 against a B30 332 had no column explaining the gap.

## [0.3.17] — 2026-10-25 · every part has a 草图.1

### Fixed — the sketch memory was keyed by name, so every part shared one record

- **A fresh part's `close_sketch` echo listed the previous part's rectangle.**
  Reproduced on B30: part A draws a rectangle (echo "1 rectangle(s)"), part B
  draws only a circle and the echo says "1 circle(s), 1 rectangle(s)".
  `_drawn` was keyed by sketch name, and every part names its first sketch
  `草图.1`. Reported twice (2026-10-25) with independent traces, including a part
  whose first sketch echoed "1 rectangle(s), 1 spline(s)" it never drew.
- The outline record behind `catia_gsd_spline(element=...)` had the same key, so
  a reopened file could inherit **another document's corners**. Both are now
  keyed `document::sketch`, and creating a sketch clears its record.
- `element=` with no record now says so and names the document, instead of
  falling through: "No outline recorded for sketch '草图.3' in 'SAVED.CATPart' …
  reopening a file does not restore them". A record whose sketch has since been
  renamed or deleted is refused too. This is the case any reopened file hits —
  the nine parts of a rebuilt assembly all have a `草图.1`.

### Added — `catia_delete_body`, so an experiment can be cleaned up

- `catia_delete_feature` searches inside bodies and never sees one, so an
  experimental body could be emptied but never removed: one part ended up
  carrying nine empty bodies (reported 2026-10-25). The MainBody is refused, and
  a body that still holds features is refused unless `force` is true.
- Live: empty body deleted (3 → 2 bodies), body with a feature refused, forced
  deletion reports what went with it, MainBody refused by name.

### Added — `catia_measure_topology(document=...)`, and "there is no solid"

- Same argument `catia_get_inertia` and `catia_get_bounding_box` already take, so
  checking nine parts no longer costs nine open + activate pairs. An unknown name
  lists the open documents instead of a bare failure.
- An empty part now answers `solid: false` plus `note_empty` instead of three
  silent zeroes: "0 faces" and "this body holds no solid" are different verdicts
  and only the second means the counts cannot be used at all.

### Fixed — Save As onto a file that is already open fails in one step, not six

- With an assembly open that references `P03_prop.CATPart`, saving a new part
  onto that same path retried six times and failed after ~14 s. The reason is
  that the target file is held by the open document. The tool now finds the
  holder first and names it (plus the assembly that references it) before trying,
  and routes the "save onto its own path" case to a plain `Save`.

### Documented — the four geometry answers people needed and did not get

- **`thick_surface` has a real limit**: the total offset must stay below twice
  the surface's smallest radius of curvature. Measured on B30 2026-10-25 on a
  lens-shaped loft 2.30 mm thick: `1.27/1.27` failed **and `2.54/0` failed**, so
  it is not a two-sided problem — at the sharp corners the radius goes to zero
  and the offset self-intersects whichever side it goes. A 6 mm hexagonal
  section of the same shape thickens fine. Thin wing sections cannot be thickened
  at all; model them as padded polygons.
- **A spline is not a polyline, and the difference is the volume**: a six-point
  aerofoil-like outline padded +29.3 % as a closed spline against **+0.48 %** for
  the same six points joined with straight lines (reporter's measurement,
  2026-10-25; matches the +20 %/+79 % rectangle already in the loft text). So if
  the profile is a specification, draw lines and accept that it will not loft, or
  draw the spline and re-measure the envelope.
- **`pad`/`pocket` "built no material"** now names two causes beyond an open
  profile: a self-intersecting outline (check the signed area) and a closed
  outline CATIA simply failed to solve — which is intermittent, and the reporter's
  six-point polygon padded on the retry. The message says to call it once more
  before rebuilding the sketch.
- **A three-face edge has a second cause worth naming**: if it shares an endpoint
  with an edge you have already filleted, the fillet's own faces are the extra
  pair. Fillet the chain in ONE call (`edge_names=[...]`) instead of one by one.
- **`fill` failures** explain that boundaries must be closed and must meet each
  other, and that a session-sensitive failure is retried in a fresh session
  before falling back to a swept-and-thickened section.

## [0.3.16] — 2026-10-25 · a spline through four corners is not the four corners

### Corrected — the loft section rule I wrote in 0.3.15 was wrong

- 0.3.15 said a section must be "one continuous wire", and that a sketch profile
  from `catia_sketch_rectangle` **is** one wire and therefore works. Measured on
  B30 2026-10-25, section pairs of the same size:

  | section | result |
  |---|---|
  | `gsd_circle` ×2 | builds |
  | **sketch circle** ×2 | builds |
  | closed 3D spline through the same corners ×2 | builds |
  | `sketch_rectangle` ×2 | **fails** |
  | that rectangle → `gsd_extract` ×2 | **fails** |

  So "wire" was the wrong unit: a closed polyline is stored as four curves, and
  a loft section is ONE curve - CATIA does not associate a loop, and an Extract
  of the profile is still four cells. The description and the failure message
  now say that, and no longer recommend an Extract that does not work.
- This matters beyond wording: it is why a spec that gives corner coordinates
  ends up as a spline section (a spline through the corners is the only measured
  form that builds). A spline interpolates, so it does not reproduce a source
  part whose surface bulges past its sections - the P03 propeller envelope
  question, which is a modelling route and not a tool fix.

### Added — `catia_gsd_spline(element=...)`, so a polygon's corners need typing once

- A loft section is one curve and a polygon is four, so the way through is a
  curve through the same corners - which needs their coordinates, and a sketch
  cannot hand them back (a CATIA Point2D exposes no readable X/Y through
  automation on this build). So the server now remembers the outline it drew and
  where the sketch sits, and `element='草图.1'` turns that into a closed spline:
  corners in loop order, in global XYZ, converted through the plane the sketch
  was created on.
- The plane mapping is measured, not assumed (B30 2026-10-25, a 20 x 6 rectangle
  padded on each datum plane): `xy` -> `(u, v, offset)`, `yz` -> `(offset, u, v)`,
  `zx` -> `(v, offset, u)`. Verified end to end: a 4-line sketch on `zx` at
  offset 25 became a spline whose thickened solid measured x 0..6, y 25..27,
  z 0..20.
- Refused rather than guessed in three cases, each with its own sentence: a
  sketch this server never drew (or one from a reopened file), a sketch on a
  face (no readable frame), and a sketch holding a circle or a spline (already
  one curve - pass the sketch itself as the section).
- Closed lines are chained back into a loop, including segments drawn backwards;
  a chain that does not close names the point where it stops.

### Added — the loft description now carries the two routes that actually work

- **`catia_sketch_spline(closed=true)`** draws the same interpolating curve
  *inside* the sketch, so the sketch is one curve and lofts directly. Measured:
  such a sketch lofted through two sections and closed into a solid.
- **When the source bulges past its own sections** (a tangency with a tension
  factor, which CATIA's GSM loft does not expose), model the bulge instead of
  asking the loft for it: add sections where the source is thickest, with area
  and span read off measured cross-sections. Worked example included (a blade
  whose sections span x -4.604..16.256 while the part reaches x ±23.222: add
  z=30 / 78.0 mm² and z=70 / 106.4 mm², lands within 5 %; `ruled` came out 67 %
  short on that same part).
- **A spline is not the polygon.** Measured: a closed spline through the corners
  of a 20 x 12 rectangle swept 24.04 x 21.46 - +20 % in x and +79 % in y. The
  bulge is worst across the short side, so replacing a thin quadrilateral
  section with a spline thickens exactly the direction that had to stay thin.
  That is a substitution, and both descriptions now say so.

## [0.3.15] — 2026-10-25 · the box was 60 mm wide because of a sketch corner

Four reports against 0.3.14. Two of them reproduced exactly as written, and one
of those had a root cause nobody had named.

### Fixed — a sketch's wire corners were counted as vertices of the solid

- **A 40×20×10 pad measured 60×80×10 in an assembly.** Reproduced on B30, then
  traced: the vertex search returns 20 cells for that pad, and 4 of them are the
  corners of a sketch that is no longer part of the solid. `is_construction`
  knew about construction *edges* and *faces* but had **no vertex prefix at
  all** - `Selection_BorderREdge`, `Selection_WireREdge`, `Selection_BorderRSur`
  and nothing else - so every wire corner passed the filter and went into the
  box. `Selection_WireFVertex` is what CATIA calls them; a vertex of the solid
  is `Selection_FVertex`. The single-part box looked right only because the
  polluted corners happened to sit inside the solid.
- The rule is now "the leading type token carries `Wire` or `Border`" rather
  than an exhaustive list, so variants nobody has met yet are covered too, and
  it is checked against the head of the NLS path only (`Brp:(Sketch.1;...)`
  appears in every path and means nothing).
- Live check after the fix: that pad reports **8 vertices** in
  `catia_measure_topology` and **40×20×10** both on its own and per component.

### Fixed — the "activate the only open assembly for you" branch was dead code

- **`catia_add_component` failed with a Part Design diagnostic whenever a Part
  was active.** Every `PartDocument` answers `.Product` with a stub, so
  `get_active_product()` succeeded on a Part document, the `except` that was
  supposed to fall back never ran, and the insert then failed on the stub. The
  document is now identified by `Type` (`CATProduct`), and only then asked for
  its Product.
- Live check: with the part active and one assembly open, the insert now
  succeeds and the reply says so - "(activated 'ASMP.CATProduct' first: it was
  the only assembly open and a Part document was active)".
- `catia_add_new_part` had the same trap and got the same fix.

### Fixed — the failure envelope contradicted the message

- **`recovery.rollback_supported` was hard-coded `false` and `next_actions` said
  "recovery is manual" even when the tool had just removed the feature CATIA
  rejected.** Reported twice. A rolled-back failure now reports
  `effects.modified: false`, `recovery.rolled_back: true` and "Nothing to
  repair: ..."; a rollback that failed says which feature is poisoning the tree.
  `rollback_supported` stays `false` because there is still no rollback *request*
  a client can send - that is a different question from whether this failure
  already undid itself, and the new field answers it.
- The rollback state travels as an attribute on `FeatureRejected` (a
  `RuntimeError` subclass) instead of being re-parsed out of the message.
- Live check: `fillet R25` on the same block → `UpdateObject failed`,
  `effects.modified: false`, `recovery.rolled_back: true`, tree back to one
  feature, and `catia_update_part` succeeds immediately afterwards.

### Fixed — smaller things the reports named

- **`rect_pattern` reported a pattern that added no material as a plain
  success.** When the model's volume does not change and the grid is larger
  than 1×1, the reply now says so and names the cause: CATIA places copies only
  on the side each direction points to, so a seed at the far end of the part
  puts them all outside it. The direction line also carries its sign now
  (`axis x+ -> dir1`) instead of only saying "(reversed)".
- **`list_features` did not mention geometrical sets at all**, so the
  `PatternAxis` set every circular pattern leaves behind (a line plus its two
  points, which must stay - the pattern references them) was invisible in the
  listing while being obvious in CATIA's tree. It is now reported with its
  element count, and the payload says why it cannot be deleted.
- **A fillet's reply now says where the feature landed** ("feature 2 of 2 in
  '零件几何体'") and that CATIA exposes no reorder, so a fillet cannot be placed
  before an existing feature. Measured: `Part` and `Body` have no
  Insert / Reorder / Move at all.
- **An edge bounded by three or more faces is now explained instead of merely
  rejected.** A real edge has two; the extra pair is a coplanar seam left by a
  boolean union of two coplanar bosses, with no dihedral angle and no material
  to remove. Deliberately a hint, not a refusal: a part that legitimately ends
  up with three bounding faces should still be attemptable.
- **A multi-cell wire is the first thing a failing loft should blame.**
  `catia_gsd_multi_section_surface` now says, in both the description and the
  error, that a section must be ONE continuous wire - four separate sketch
  lines, a multi-cell Extract or a Join of disjoint curves all fail the same
  way, while `catia_sketch_rectangle` / `catia_sketch_circle` profiles work.
- **`measure_topology` publishes its counting rule** (`counting_rule`), so a
  stored `expect.vertices/faces/edges` that is no longer met reads as "the rule
  changed" rather than "the model is wrong". It changed twice: 0.3.11 excluded
  construction geometry, 0.3.15 excludes sketch-wire vertex corners.
- **`save_document` no longer claims Save As is impossible after modelling.**
  That was measured on B30 with the raw `Document.SaveAs`; this tool uses the
  FileSystem route and the reporter saved a 35-feature part on B32 SP6 in one
  call. Both are stated, and the order that always works is still recommended.
- **`_insert_blocked_hint` no longer asserts that an activated part blocks the
  insert.** It did not reproduce on B32, so the hint names the open document as
  the first thing to rule out and says the measurement was build-specific.

## [0.3.14] — 2026-10-24 · one rejected fillet used to kill the whole part

Five reports against 0.3.11. The first one is the serious one, and it reproduced
exactly as reported.

### Fixed — a failed feature no longer poisons the part

- **Single-feature failures left the dead node in the tree, and from then on every
  update of the part failed at it.** Reproduced on B30: `fillet R40` on a
  40×20×10 block → shape_count 1 → 2, `catia_update_part` fails, and the next
  `pad` fails too, until `倒圆角.1` is deleted. The batch paths rolled back since
  0.3.7; `fillet` (single), `mirror`, `shell`, `thickness` and `boolean` called
  `part.UpdateObject` raw. They all go through `_safe_update` now, whose reply
  says `rolled_back: true/false` - and when the removal itself fails it says the
  feature must be deleted by name before anything else.
- **`catia_update_part` now names the feature that blocks the update** instead of
  answering a bare "方法 Update 失败": it tries each feature on its own and reports
  the first that fails, with the `catia_delete_feature` call that fixes it.
- **`catia_list_features` publishes `count` (and `body`)**, so "did my feature get
  created, or is a dead one hanging around" is answerable from the success path -
  the failure state line already showed `shape_count`, which is how the reporter
  located this.

### Fixed — the rest of the reports

- **`catia_add_component` now checks the active document.** `AddComponentsFromFiles`
  is a method of `Products`, so it needs a Product to be active; after a
  `document=` measurement (or an explicit `activate_document`) a PART is active and
  the insert failed with a bare `AddComponentsFromFiles 失败` plus a diagnostic
  about Part Design factories that had nothing to do with it. It now activates the
  assembly when exactly one is open, and otherwise says which documents are open
  and what to do.
- **Inserting a file whose document was ACTIVATED fails, and now says why.**
  Measured on B30: the same insert works while the part is open but never
  activated, and fails right after `activate_document` on it - nothing in the COM
  error or in any listing distinguishes those two states. The message names the
  open document and the recovery step (save, close, insert again; existing
  components are untouched).
- **`catia_list_documents` now says which assemblies use each part**
  (`component_of`). A component's part IS listed and CANNOT be activated, so the
  listing and `activate_document`'s refusal used to contradict each other; one
  reporter wrote the wrong call order from it and wasted two round trips.
- **`get_bounding_box(document=..., mesh)` no longer exports a part edited in
  context.** On B32 that export puts up a modal dialog that nobody can answer,
  and the call still returns a correct box - so the size check could not tell, and
  six parts meant six dialogs. The state is detected first (activate + read back
  `ActiveDocument`, the same test `activate_document` uses) and the copy route
  runs instead. A box that came from the copy now carries a structured
  `warnings: [...]` entry, not just prose inside `method`.
- **`get_inertia` on an assembly where nothing is measurable returns a partial
  result** (`volume_mm3: null`, `components: []`, `skipped` with each reason),
  matching what the bounding box has done since 0.3.11. The tool that needed the
  diagnosis most was the one throwing it away.
- **`get_inertia(document=...)` now also returns the inertia tensor.** CATIA only
  computes it for the ACTIVE document, so this route used to need
  open + activate per part (18 calls for nine parts). It borrows the activation and
  restores the previous document; when the part has no window of its own it says
  so rather than returning a silently matrix-free payload. Side effect, measured
  and documented in the message above: a part activated this way cannot then be
  inserted as a component until it is closed.
- **Products of inertia below 1e-12 of the largest principal moment are reported as
  `0.0`** instead of -4.28e-50 dust.
- **`rect_pattern` takes `dir1_axis` / `dir2_axis` (x/y/z) and
  `reverse_dir1` / `reverse_dir2`.** An edge's direction cannot be read back from
  any listing, so two edges of equal length gave opposite directions and the only
  way to tell which one you got was the volume delta. Two things were found while
  verifying it: the no-`feature_name` path patterned the BODY (the trap
  `circ_pattern` had in 0.3.7) so every such call failed, and CATIA only accepts a
  RIGHT-handed direction pair - `(x,y)`, `(y,z)`, `(z,x)` build, `(x,z)`, `(z,y)`,
  `(y,x)` fail. A left-handed pair is now swapped internally (counts and spacings
  with it, so the geometry is unchanged) and the reply says so.
- **`list_bodies.faces` uses the same definition as `measure_topology`** -
  191 vs 186 on the same body was the same bug family as the old edge counts.
- **`draft` blames the direction before the neutral face.** A face cannot be
  drafted along its own normal and then no neutral face helps; the reporter tried
  all five and concluded the tool was broken.
- **`add_new_part(name=...)` reports when the name did not take** (tries `Name`
  then `PartNumber`, like `new_product`) instead of returning CATIA's name as if
  the argument had applied.
- **`run_plan` on a Product says `topology: "n/a (...)"`** instead of
  `topology_error` next to a perfectly good volume.
- **`new_product`'s reply no longer contradicts itself** ("Created 'ASMV.CATProduct'"
  followed by "an unsaved assembly is always 'Product1.CATProduct'").

### Metric semantics changed — re-baseline topology assertions

`faces` / `edges` / `vertices` are now counted by ONE rule everywhere
(`catia_measure_topology`, `catia_list_faces`, `catia_list_edges`,
`catia_list_bodies`): the NLS filter, excluding consumed sketch wires and the
datum planes' own borders. Consequences against 0.3.10 and earlier, measured by
the reporter on a 9-solid body: P02_motor faces 48 → 46, edges 109 → 101,
**vertices 72 → 96** (the old counter dropped 32 wire elements and now drops only
the datum borders). Any `expect.faces/edges/vertices` stored before 0.3.11 must be
re-baselined before it is used as an acceptance criterion again.

### Reported, not reproduced on B30

Both were reported as deterministic P1s on B32; neither reproduces here, so
nothing was changed for them - a workaround for a build we cannot reproduce is
just another silent branch:

- `circ_pattern(count=2, angular_spacing=90)` builds normally on B30 with a Pad
  seed (`2 instances, 1 added`, volume doubled) and with a Shaft seed.
- `mirror` about YZ on a 4×90° circular pattern builds normally.

If you hit either on B32, the session's `catia_list_features` count and the exact
`UpdateObject` text are what would let this be pinned down.

## [0.3.13] — 2026-10-24 · the loft does have a tangency condition; we said it did not

A user asked whether "keep tangency / tangent factor" was still missing. It was
missing from *this fork*, and the reason given for that was wrong: since 0.3.2 the
README and the tool description said CATIA's GSD loft exposes no tangent
condition, "verified by enumerating its type information". The enumeration covered
*properties*; the condition is a **method**.

Measured on V5-6R2020 B30, 2026-10-24, on three circles r=10/20/10 at z=0/50/100:

| call | result |
|---|---|
| `loft.SetStartSectionTangent(<circle ref>)` | accepted, then `UpdateObject failed` - a sketch curve is not a support |
| `loft.SetStartSectionTangent(<cylinder surface>)` | updates, area **10701.639 → 10174.914 mm²** (−4.9 %) |
| `loft.SetEndSectionTangent(<the same cylinder>)` | `UpdateObject failed` - that surface does not touch the far section |
| `MaintainTangency`, `TangentFactor`, `*SectionTangentFactor` | absent (property *and* method form) |

So: the entry point exists (one geometry each), the **factor does not**, and the
support has to actually touch the section - CATIA accepts the setter before it
looks at the geometry.

### Added

- `catia_gsd_multi_section_surface` takes **`start_tangent` / `end_tangent`**: the
  element name of a surface (or face) that section lies on. The reply names which
  end is tangent to what.
- A failed update while a tangency support is set now says the support rule,
  instead of only listing guides and section directions.
- `ruled` + a tangency condition is refused with an explanation: the ruled path is
  one blend per section pair, so there is no single loft feature to carry it.

### Corrected

- The claim "no tangent / curvature condition on a loft, verified by enumerating
  its type information" (0.3.2) was **wrong for the condition and right for the
  factor**. Both the tool description and the older changelog entry now say which
  is which: `HybridShapeLoft` exposes `SetStartSectionTangent` /
  `SetEndSectionTangent`, `SectionCoupling`, `Relimitation` and
  `CanonicalDetection`; it does not expose a tangent factor, a curvature
  condition's factor, or a `MaintainTangency` switch.

### Also measured, not a fix

- `CanonicalDetection` (0..2) changes nothing on this geometry: area stayed
  10701.639 mm² for 0, 1 and 2. It is not the "straight sides" switch that
  `ruled` provides.
- `AddNewLoft` numbers its sections and a following GSD feature makes the next
  `catia_create_sketch` start again at `草图.1`, which collides with the sketch the
  loft already references. Build all section sketches before the first GSD feature,
  or rename them - found the hard way here.

## [0.3.12] — 2026-10-24 · a dialog can no longer take the session hostage

`catia_add_component` was the one call that could still kill a session: a CATIA
file prompt on the automation thread blocks the serial STA worker, and the thread
that would answer it is the blocked one (one reporter sat there for **2 h 14
min**). The dialog watchdog answers `#32770` message boxes but deliberately leaves
CATIA's own `CATDlgDialog` panels alone, because a human may have opened one on
purpose - so widening it was not an option.

### Changed

- **`catia_add_component` now runs in a separate process** (`catia_mcp.guard`).
  CATIA is an out-of-process COM server, so a second client attaches to the same
  running instance, makes the one call, writes its result to a file and exits. If
  it does not come back within `CATIA_MCP_GUARD_TIMEOUT` (default 60 s) it is
  killed - which releases the server - and the recovery sweep cancels the dialog
  it left behind (the only place that clicks `CATDlgDialog`): the reply then says
  how many components the assembly holds, so you can tell whether the insert
  happened anyway, and points at `catia_list_components` before retrying.
  Measured on B30 with a child that never returns: the tool answered in **4.6 s**
  (3 s timeout + 1.6 s sweep), reported `0 more than before`, and the next tool
  call worked - the same failure used to be indistinguishable from a dead server.

- The child attaches with `GetActiveObject` only - a `Dispatch` there would launch
  a second CATIA when none is running - and gets `stdin`/`stdout` on `DEVNULL`,
  because a chatty child would corrupt the JSON-RPC framing of a stdio transport.

- The in-process path is kept, and is used automatically when the child cannot
  start or cannot attach; the reply says which path ran, since that is the
  difference between "protected" and "not protected" for the next call.

- Cost, measured on B30: a guarded call takes **0.46-0.53 s** more than an
  in-process one (Python startup plus the COM attach), so a 24-instance assembly
  pays about 12 s in total. That is the price of not being able to lose the
  session to a dialog.

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `CATIA_MCP_GUARD` | `1` | `0` puts the insert back in-process, with no protection |
| `CATIA_MCP_GUARD_TIMEOUT` | `60` | seconds before the isolated process is killed |
| `CATIA_MCP_GUARD_CMD` | - | override the child command (used by the tests) |

### Still open

- Killing the child frees the server, not CATIA: if CATIA itself is wedged behind
  a native dialog that no button answers, a human still has to look at it. What is
  fixed is that the *server* survives and says what it found.
- Only the insert is isolated. Everything else stays in-process, because a COM
  attach per call would cost seconds on every measurement.

## [0.3.11] — 2026-10-24 · numbers that were quietly wrong, and a route that only worked if you already knew the rule

Three reports against 0.3.10, all reproduced on V5-6R2020 B30 before they were
touched. The first one matters most: `document=` was added in 0.3.9 for exactly
one scenario - measuring a part while its assembly is open - and in that scenario
it either could not find the part at all or exported nothing.

### Fixed

- **`document=` now reaches a part that only exists inside an open product.**
  Components' part documents are not in the `Documents` collection (B30, measured:
  a product referencing two parts leaves Documents holding just the product), so
  the argument answered "No open document matches" in the case it was written for.
  It now locates the component by instance name, part number or file name and
  opens its file, and the reply says the session gained a document ("it stays
  open").

- **STL export no longer fails silently when the part is edited in context.**
  CATIA refuses `ExportData` with "编辑上下文时，无法另存为 stl" while the part is
  loaded inside an assembly with no window of its own; depending on the build that
  arrives as a modal dialog, as a swallowed failure, or as
  `[WinError 2] ... part.stl` - an error that names no cause. The export result is
  now checked by file size and a part that cannot be exported in place is
  re-exported from a temporary copy opened as its own document. The reply says so,
  including the cost: a copy reads the SAVED file, so unsaved edits are not in the
  box. When even that fails, the error names the cause and the route
  (`catia_open_document`) instead of `WinError 2`.

- **The inertia tensor was zero on every real part.** `round(x, 4)` on kg·m² is a
  resolution of 1e-4, and a 72 cm³ plate's principal moments are 2.1e-5 and 5.6e-5,
  so both came back `0.0` and a 73 cm³ loft came back all zeros - a number a caller
  compares against CAD and reads as "0 % error" (reported 2026-10-24). Six
  significant digits now, plus `inertia_matrix_unit` and `inertia_matrix_about`
  (component axes through the centre of gravity). Measured after the change on a
  40×20×10 block: `[[3.33e-7, 0, 0], [0, 1.13e-6, 0], [0, 0, 1.33e-6]]`, which is
  m/12·(b²+c²) for the material mass - the tensor uses the MATERIAL density, not
  the `density` argument, and `mass_note` now says so with that exact arithmetic.

- **`activate_document` claimed success without switching.** A part that exists
  only as a component of the open product is reachable as a document object and
  accepts `Activate()`, but `ActiveDocument` stays on the product - so the next
  `get_inertia` returned the assembly's volume (16000 mm³ for an 8000 mm³ part)
  with no error at all (reported twice on B32, 2026-10-24). The call now reads
  `ActiveDocument` back and raises with the two routes that work
  (`get_inertia(document=...)`, or `open_document` first).

- **`catia_measure_topology` and `catia_list_edges` count edges differently.**
  Third release running: 109 edges from one tool and 101 from the other on the same
  part. The counter filtered on the dynamic type (`Selection_Wire*`) while the
  listings filtered on the NLS, and the two rules differ by exactly the datum
  planes' own borders. Reproduced on B30: a block with a boss reported **18** edges
  in `measure_topology` and **14** in `list_edges`, and the four extra were
  `Selection_BorderREdge` on `Brp:(GSMPlane.N;k)`. One definition now (the
  listings'), with `edges_excluded` split by reason
  (`sketch_wire` / `datum_plane_borders`) so nothing disappears silently;
  `list_edges` reports the same breakdown as `excluded`.

- **`draft` without `neutral_face` picked the largest face, which is usually the
  base** - the one face that cannot work, because its normal is parallel to the
  pulling direction. The reported plate failed every time on a 2400 mm² base for a
  `zx` pull, while an explicit side wall worked. It now tries the four largest
  candidates in turn and keeps the first that updates (B30: Face.1 rejected,
  Face.4 accepted), and when all four fail the error lists what was tried.

- **An assembly where nothing is measurable failed the whole call.** It now returns
  a partial result - `dimensions: null`, `components: []`, and `skipped` with each
  component's reason - because "which part could not be measured and why" is the
  answer, not an exception.

- **`sketch_delete_element` now reports the volume delta** (measured: 10681.4 →
  10053.0965 mm³ on the reporter's Ø40+Ø5 part), so the reply proves the rebuild
  instead of asking for a second `get_inertia`.

### Corrected claims

These were wrong in a way that cost a caller a working tool:

- **`diagnose` said the measurement tools return `UNSUPPORTED_CAPABILITY` when
  Measurable lacks `GetBoundingBox` / `GetInertia`.** Nothing here uses either
  method - volume/area/COG come from `Measurable.Volume`/`.Area`/`GetCOG`, boxes
  from vertices or an STL, the tensor from `SPAWorkbench.Inertias`. The note now
  says missing them changes nothing, and only warns about real gaps.
- **`get_bounding_box`'s schema still said `auto = vertices if the shape has any`**
  and "the mesh method cannot be applied to a non-active document". `auto` has
  routed to the mesh since 0.3.10, and `document=` + mesh has measured
  non-active parts since 0.3.9. Reading the old text led straight to passing
  `method='vertices'`, i.e. to the under-reporting route. Both sentences rewritten.
- **The assembly box note said "a revolved part's diameter is under-reported".**
  A camera bracket's ARCH was under-reported by 8.13 mm / 19.6 % (33.2685 reported
  against 41.3974 true) and it is not revolved. The rule is "any part whose
  extremum lies on a curved face".
- **The GSD loft warning said the tool "fails on V5-6R2022 (B32)".** That came
  from one B32/SP6 session (2026-10-23, 7/7 configurations). Two other B32/SP6
  sessions then built both the smooth and the ruled loft and matched B30 to
  0.02 mm³ (2026-10-24, independently). It is session-sensitive, not
  build-determined, and the description says so instead of talking B32 users out
  of the tool.
- **An empty part was called a "surface-only part".** A brand-new part and a part
  made of GSD surfaces both have an empty main body but need different advice; the
  message now distinguishes them.
- **`new_product(name=...)` looked like a no-op** because `Product.Name` is
  read-only on the root. `PartNumber` is writable, so that is tried first and the
  reply says which attribute took (B30: `PartNumber set to 'ASMV'`).

### Known, not fixed

- `add_component` on a part whose document is already open: reported once as
  putting up the "same identifier in session" dialog. The path normalisation and
  the component-count check are in place, but nobody has reproduced that state
  since, so it is listed here rather than claimed fixed.
- `draft` / `fillet` / `chamfer` / `hole` still report no volume delta.
- The per-component world box in an assembly is a vertex sweep by construction;
  only `document=` + `mesh` gives the true per-part box.

## [0.3.10] — 2026-10-24 · measurements that can be trusted, crashes that say why

### Fixed
- A surface-only part no longer produces a payload full of `"unavailable: ..."`
  strings from `catia_get_inertia`. Volume, area and centroid are undefined
  without a solid, so it now says exactly that and names `catia_gsd_close_surface`
  as the way to get one. `run_plan` records it as `inertia_error` and carries on.
- `run_plan` treated `center_of_gravity_mm` as a dict even when `get_inertia` had
  reported it as a string, which is the shape of the reported
  `'str' object has no attribute 'get'` crash on a pure-surface plan. Guarded.
- `catia_new_product` said it had created a document named after the argument,
  while CATIA only renames the ROOT PRODUCT - the file stays `Product1.CATProduct`
  until saved. The reply now separates the two and points at
  `catia_save_document(file_path=...)`.

### Fixed
- `catia_get_bounding_box` was wrong on curved solids, and the reason was not the
  routing but the export: `ExportData(path, "stl")` writes a **37-byte empty
  file** unless the part has been updated first - measured on B30 on both a block
  (37 bytes -> 3244 after `Update()`) and a cylinder (37 -> 28899). With the
  update in place, `auto` now takes the mesh, which is exact for planar-faced
  solids and a lower bound for curved ones:

  | solid | before (`auto`, vertices) | now (`auto`, mesh) | true |
  |---|---|---|---|
  | 40x20x10 block | 40 x 20 x 10 | 40 x 20 x 10 | same |
  | Ø60 x 50 cylinder | missed the diameter (up to -37.5 % on mixed bodies) | **60 x 60 x 50** | same |

  `method='vertices'` is still there for the cheap exact-on-planar route, and the
  reply says which one ran and what its error is (the mesh reads ~0.5-0.73 % low,
  stated as a lower bound rather than "a fraction of a millimetre").

### Added
- `catia_gsd_multi_section_surface` takes `ruled=true`: a straight-sided loft,
  built as one blend per section pair and joined. This closes the capability gap
  behind "the loft is bulged and the volume is +22.86 %".

  Measured on V5-6R2020 B30 (2026-10-24), three circles r=10/20/10 at z=0/50/100
  closed into a solid:

  | route | volume | vs analytic |
  |---|---|---|
  | GSM loft (NURBS through the sections) | 90 059.0 | +22.86 % |
  | `ruled=true` (blends joined) | 73 304.7 | ratio 1.0000 |
  | analytic, two frusta | 73 303.8 | — |

  `SectionCoupling` was measured first and is useless for this: 0, 1, 2 and 3 all
  give 90 059.0, because it changes the correspondence between sections, not the
  interpolation through them. The blend API is the ruled one.

Fourth round of 2026-10-24 reports. Three of the four named something this fork
got wrong in the previous release, and two of those were in the text a caller
reads to decide what to do.

### Fixed
- `catia_get_inertia` accepted `document=` since 0.3.9 but its schema never
  declared it, so a client that builds its form from `tools/list` could not pass
  it. Declared now, with a test.
- `catia_add_component` hung a whole session for 2 h 14 min on B32. Root cause
  measured by the reporter: `AddComponentsFromFiles` rejects **forward-slash**
  paths, then puts up a modal "打开" dialog that blocks the COM worker - and the
  old code reported success without checking. The path is normalised to Windows
  form for this call only (every other file tool is field-verified with forward
  slashes), file alerts are silenced around it, and success now requires the
  component count to have grown.
- `catia_sketch_delete_element` said the consuming features were rebuilt while
  only the sketch had been updated, so a pad kept its old volume. The part is
  rebuilt now.
- A `method='mesh'` measurement of a named document left the session on that
  document, because `ExportData` activates what it exports. The previously active
  document is restored before returning.

### Corrected claims
- Two messages said the opposite of what happens and steered users off the only
  working path: that activating a component's part "does not change
  ActiveDocument" (it does - measured three times on B32), and that a part
  "cannot be activated while its product is open" (it can). Both rewritten. The
  Product refusal for `component=` + `mesh` now gives the real reason - only
  vertices are reachable there - and names the two routes that work.

## [0.3.9] — 2026-10-24 · two regressions fixed, and a named document can be measured

Third round of 2026-10-24 reports (three at once). Two of them are regressions this
fork introduced, which is the honest headline.

### Fixed
- `catia_draft` without `neutral_face` crashed with "'str' object has no attribute
  'get'": the auto-pick iterated `catia_list_faces`'s reply as if it were still
  the bare array it was before 0.3.7 (it is `{count, raw_total, faces}` now). Four
  sessions, 100 % reproducible, and the failure was mislabelled
  `UNSUPPORTED_CAPABILITY`, which sends the user off to clear a gen_py cache.
- `catia_close_sketch` after `catia_sketch_edit` left the consuming feature stale:
  the part is rebuilt now, so an edited profile shows up without a separate
  `update_part` (the reporter measured 12000.0 instead of 11214.6 and concluded
  the edit had been ignored).
- The profile echo lost its counts and its bbox when the sketch was closed, and
  reported only the elements drawn after a reopen. The summary is now built from
  the sketch name captured before closing, counts circles too, and covers what
  this session drew (it says so, since pre-existing geometry's coordinates cannot
  be read back).
- `catia_pad` now reports the volume delta like pocket/hole/shaft.

### Added
- `catia_get_inertia` / `catia_get_bounding_box` take `document=` (alias
  `document_name`): measure a named open document instead of the active one. On
  this build activating a component's part does not change `ActiveDocument`, so
  with an assembly open the part-level measurement was unreachable - the reporter
  had to close the assembly (which unloads all nine parts) and reopen them one at
  a time. The reply carries `document`.
- `catia_sketch_get_geometry` takes `hide_construction` (default true): the two
  construction points every line creates collapse into a count instead of
  tripling the element list.

### Refused instead of wrong
- Product-mode `get_bounding_box(method="mesh")` now errors instead of silently
  returning vertex-sweep numbers: an STL export only works for the active
  document. The message names the per-part call that does give a true box. The
  per-component world boxes remain vertex-based (revolved parts under-report);
  that is stated in the reply, and `document=` is the way to get a correct one.

## [0.3.8] — 2026-10-24 · a wrong sketch can be repaired

The 2026-10-24 report rebuilt a 9-part hydraulic cylinder and named its top pain:
"a closed sketch can never be read or changed again, so one wrong profile means
rebuilding the part". Three of its items were P0.

### Added
- `catia_sketch_edit(sketch_name)` reopens a **closed** sketch: `OpenEdition`
  on a closed sketch works (measured on B30), existing elements stay, new ones
  are appended, and the consuming feature rebuilds on close.
- `catia_sketch_delete_element(index, sketch_name)` deletes ONE element - the
  wrong third line - and leaves the rest of the profile and the features built
  on it alone. Index 1 (the absolute axis) is refused.
- `catia_get_bounding_box` and `catia_get_inertia` now work on a **Product**:
  each component's local values are moved into world space by its placement and
  aggregated. Verified on B30 with two blocks at a known offset: volume 16000,
  COG (50, 0, 7.5) exactly. `component=` returns a single instance's world box.
  `catia_list_components` also publishes the rotation and reports broken links
  per component instead of aborting the listing.

### Fixed
- `catia_circ_pattern` failed 100 % of the time at `UpdateObject`, for two
  independent reasons: the rotation axis was minted in a throwaway document that
  was **closed before** the pattern was built (a Reference dies with its
  document), and the seed passed to `AddNewCircPattern` was the **body**, not
  the last feature. Now the axis lives in the part's own `PatternAxis` set and
  the seed is `body.Shapes.Item(last)`. Measured: 6 instances of a Ø6 hole in a
  Ø80 disc remove 1131.0 mm3, exactly 5 x pi*9*8. `user_pattern` had the same
  seed bug.
- `catia_close_document` no longer reports "closed" for a document CATIA kept:
  it counts the document before and after and, when it is still there, says
  `CLOSE NOT CONFIRMED` and points at the assembly that references it - that
  lock is what made the next `SaveAs` fail with a message about nothing.
- A `symmetric` pocket whose primary half is air now keeps the half that has
  material and says so, instead of rolling the whole feature back.
- `catia_sketch_get_geometry` works on any sketch by name, defaults to the last
  sketch created, and reports each element's type and construction flag.

### Diagnostics
- `catia_close_sketch` echoes the drawn profile: element counts by kind, the
  bounding box of its endpoints and the total outline length
  (`Profile: 4 line(s); bbox (-20.0000, -10.0000) .. (20.0000, 10.0000); outline 120.000 mm`).
  The coordinates come from the drawing calls because CATIA's Point2D cannot be
  read back, and the reply says that rather than promising more.
- `catia_create_sketch`'s description spells out the plane -> world axis table
  (zx is H = Z / V = X, not H = X) and the SolidWorks-vs-CATIA "Top plane" trap.

## [0.3.7] — 2026-10-24 · edges stop being indices

The 2026-10-23 topology report (a 11-part quadcopter rebuilt from a written spec)
named one thing above all: "`Edge.N` is not a stable id". That is now true in the
tools instead of only in the report.

### Added
- **Edge fingerprints.** `catia_list_edges` returns, per edge, the faces that
  bound it and a paste-back-able `fingerprint` (`L17.6112|Pad.6;2|Sketch.7;2`).
  `catia_fillet` and `catia_chamfer` accept it - also as
  `{"length_mm": 17.6112, "faces": ["Pad.6;2"]}` - and resolve it against the
  body *at call time*. That removes the "fillet one edge, re-list all 67 edges,
  fillet the next" loop: the reporter measured 7 full listings (~50 000
  characters each) and 34 calls for 17 fillets on one part. Matching is by
  bounding faces, with the length only breaking ties, because a neighbouring
  fillet legitimately shortens an edge (17.6112 -> 9.8429 mm in their case).
  Verified on B30: a fingerprint captured before a topology change still resolves
  and fillets the intended edge after it.
- `catia_list_edges` filters and pages: `min_length`, `max_length`, `faces`,
  `offset`, `limit`, `include_nls`. The reply also carries `count` / `matched` /
  `total` / `raw_total`, so a shortfall is visible instead of silent.
- `catia_list_faces` reports `count`, `raw_total` and - when they differ - how
  many searched cells were construction geometry. The report counted 14 faces on
  a solid and got 10 listed; on B30 a plain block lists 6 of 6 with
  `raw_total` 6, so the numbers now disagree out loud if they ever do.

### Fixed
- `through_all` + `direction="both"` cut one way only. Measured on B30,
  40 x 20 x 10 block, Ø10 from a mid-plane sketch: 392.7 mm3 instead of 785.4.
  It is built as two up-to-last cuts now, and the reply says
  "through all, both directions". (The reporter's Ø12.7 x 25.4 read 1608.8
  instead of 3217.6 - exactly the same factor of two.)
- `catia_delete_feature` could not delete a sketch: `_delete_feature` only
  walked `body.Shapes`, and sketches live in `body.Sketches`. A wrong profile
  was therefore permanent (reported 2026-10-23). It now finds sketches, and its
  reply says what it found: "Deleted sketch '草图.2'."
- Deleting a feature that takes its support sketch with it now says so:
  "CATIA also removed 1 sketch(es) that belonged to it: 草图.3". The cascade is
  conditional - a pad + pocket test on B30 kept the pocket's sketch - so the
  message is built from a before/after comparison rather than assumed.
- `catia_get_bounding_box` mixed sketch vertices into the vertex sweep: a wire
  vertex that lies outside the solid stretched the envelope (reported as
  unusable for acceptance). Construction cells are filtered with the same rule
  the edge/face listings use, and the count of ignored points is reported.
- A failed pad no longer dies formatting an unknown volume ("unsupported format
  string passed to NoneType"). The volume was measured *after* the factory call,
  where the measurable can fail because the new feature is not updated yet; it
  is measured before, and an empty body counts as 0 rather than "unknown".
  Pad, pocket and hole all report `UNVERIFIED:` when the volume really is
  unavailable, instead of claiming success.
- `catia_measure_distance` returning 0.0000 for "parallel" faces is explained
  instead of left ambiguous: two parallel non-adjacent faces of a 10 mm block do
  measure 10.0000 here, so 0 means the elements touch, overlap, or both names
  resolved to the same element - which is what a stale `Face.N` does.

### Changed
- `catia_fillet`'s `propagation` default is now `"none"`. With `"tangency"` a
  single picked edge fillets its whole tangent chain - reported as the cause of
  a non-target edge being rounded and the part losing its symmetry. Pass
  `"propagation": "tangency"` to get the old behaviour back.
- A batch fillet that cannot rebuild falls back to one edge at a time instead of
  losing the batch. The report's numbers: three edges of one face answered
  "0/3 done ... would not rebuild" as a batch and all three took one by one.
- `catia_create_sketch`'s reply names the sketch axes: `zx` is H = Z, V = X,
  normal = Y (measured), not the "H = X" a spec author assumes. A 90-degree
  wrong barrel came out of exactly that.

### Diagnostics
- `catia_close_sketch` warns when the profile it just closed has a near-miss
  endpoint pair, with both coordinates and the gap: "(10.2390, 5.0835) and
  (10.2390, 5.0800) are 0.0035 mm apart". The coordinates are the ones the
  sketch tools were given - CATIA's own `Point2D` cannot be read back through
  automation on this build (`GetCoordinates` needs a by-ref array it never
  fills), so this is computed on our side. A 3.5 um gap is enough to make Pad
  fail with "open polyline or an arc chain with a gap", which named no vertex.
- `catia_gsd_join` validates its argument instead of raising `KeyError`:
  `'surfaces'` is accepted as a synonym for `'elements'`, and a missing/too-short
  list is explained.

### Known limits (unchanged, honestly)
- There is no solid loft. GSD's multi-sections surface exists (B30 only, see
  0.3.6) and exposes no end-tangency condition through automation, so a part
  whose main feature is "three sections held tangent at both ends" cannot be
  rebuilt faithfully; blend and two-section lofts are the available approximations.
- `catia_run_plan` cannot interpolate one step's `list_edges` result into the
  next step's arguments. With fingerprinted edge references a plan can now carry
  the fillets directly, which covers the reported case, but there is no general
  `$ref` expression language.

## [0.3.6] — 2026-10-23 · the pocket gets its flip back

The 0.3.5 acceptance report found one real regression (the volume gate had made
0.3.3's pocket auto-flip unreachable) plus four smaller items; the second report
is about a launcher `.exe` being locked by a running client during `pip install`.

### Fixed
- `catia_pocket` flips to the side that has material again. 0.3.4 started
  judging every cut by the volume delta, and the new "removed nothing" branch
  **raised before** the old flip-and-retry block could run, which left that
  block unreachable dead code. Measured on V5-6R2022 (B32): a profile sketched
  on the top face, `pocket(depth=5)` → "removed no material, rolled back", the
  same call with `direction="reverse"` → 251.3 mm3. The flip now runs before the
  rollback, the retry is judged by the same volume gate, and the caller is only
  told it failed when *both* sides are air. An explicit `direction` is still
  never second-guessed. Pinned by `tests/test_reported_issues_2026_10_23_v035.py`
  (five stub-driven cases: flip, air-both-sides, explicit reverse, unverified,
  probe reason).
- An unmeasurable body is no longer reported as "volume verification unavailable
  on this installation". That wording blamed the installation for a cut the same
  session verified 754.0 mm3 thirty seconds later, and said nothing about what
  actually failed. `_volume_probe` now returns the failure reason — SPAWorkbench
  would not open / no reference to the body / `GetMeasurable.Volume` raised /
  measurable returned no volume — and `catia_pocket` and `catia_hole` print it
  under a leading `UNVERIFIED:` instead of burying it in a success message.
- `catia_activate_document` matches case-insensitively. `new_part(name="CaseTest")`
  + `save_document("casetest.CATPart")` leaves a document whose only name is the
  file's, so the string the caller still holds failed. Four tiers now: name,
  stem, then both again case-folded.

### Diagnostics
- A missing GSD element names the document that does hold it. Reported as
  intermittent after three `new_part`/`close_document` rounds in one session;
  the message was a flat "Element 'CA' not found", which pointed at nothing. The
  resolver now reports which document it searched, how many tree names that
  document has (previewed), and — if the name exists in another open document —
  which one, with the `catia_activate_document` call that fixes it. The
  remembered geometrical set is also invalidated when the active document
  changes, instead of being re-matched by a name CATIA reuses in every new part
  (`几何图形集.1`).

### Documented
- `catia_gsd_multi_section_surface` is marked build-sensitive: it works on
  V5-6R2020 (B30) and fails on V5-6R2022 (B32) with `UpdateObject failed` even
  for two coaxial equal-radius circles whose pair `catia_gsd_blend` accepts in
  the same session. Not reproducible here (no B32), so the tool description and
  the failure message now say so and point at blend for B32.

### Changed (docs only)
- README leads with `python -m catia_mcp` as the client entry point and keeps
  `catia-mcp.exe` as the equivalent alternative with its caveat: a running
  executable is locked on Windows, so `pip install -e .` under a live client
  fails at the launcher swap (`safe-delete` / `trash-failed` /
  `Device or resource busy`) and can leave a `~cp_catia_mechdog-*.dist-info`
  husk. Reported 2026-10-23 from a machine where exactly that happened.

## [0.3.5] — 2026-10-23 · the hole finally takes a depth

### Fixed
- `catia_hole`'s `depth` now does what it says. The value passed to
  `AddNewHoleFromSketch` is ignored by CATIA: measured on V5-6R2020 B30, a D4 hole
  asked for depth 4 in a 10 mm block removed **125.7 mm3 = pi*2^2*10**, i.e.
  straight through. The depth actually lives on the bottom limit, which defaults
  to the wall thickness. Setting `BottomLimit.LimitMode = 0` and
  `BottomLimit.Dimension.Value = depth` (with `BottomType = 0`, a flat bottom)
  makes it exact: D4 x 4 removes 50.3 mm3, D4 x 6 removes 75.4 mm3, both
  `pi*r^2*d` to the decimal. A V bottom adds the drill point (55.1 instead of
  50.3), so the flat bottom is part of the fix, not decoration.

  This also explains the reporter's "a second hole in the same body fails": with
  the depth ignored, the first hole went through the wall and the follow-up
  sketch no longer sat on material the way CATIA expected. Two holes in a row now
  both land (verified: 8000 -> 7949.7 -> 7899.5).

### Added
- `catia_activate_document(name)` — bring an open document to the front. With a
  Part and a Product open at once there was no way back to the Part except
  closing the Product. Matches the name exactly, then as a stem, so both
  `P05_stand.CATPart` and `P05_stand` work. 96 tools now.

### Changed
- `catia_sketch_get_geometry` accepts an optional `sketch_name` and reads that
  sketch's `GeometricElements` without opening its editor. Its schema used to be
  `{"properties": {}}` with `additionalProperties: false`, so the documented
  "inspect a sketch" could only ever mean "the one that is open" - the reporter's
  P2-9. Omitting the argument keeps the old behaviour.

### Investigated, not shipped: assembly constraints
Probed properly this time and the report is worth recording, because it narrows
the problem a lot. References into a component's geometry **can** be built: for a
file-backed component, `comp.ReferenceProduct.Parent` is its PartDocument, and
with that document activated, `HSO.Add(part.MainBody)` + `Search("Face")` +
`Item(n).Reference` yields a usable Reference. With those, `AddBiEltCst` really
does create constraints: `type 2 -> 相合`, `type 1 -> 偏移`, `type 6 -> 角度`
(thirteen face pairs succeeded in one sweep). What blocks shipping it is
stability: the same pair that builds in a fresh product fails in another
configuration with "运算不支持作为第参数给出的子元素 Face 的类型", and datum-plane
references (`CreateReferenceFromObject(OriginElements.PlaneXY)`) are rejected for
every type. `AddMonoEltCst` (Fix) never succeeds, whatever it is handed.

So 0.3.4's honest error stays, and the recipe above is what the next attempt
should start from. Anyone who needs a parameterised assembly today should place
parts with `catia_set_component_transform`.


## [0.3.4] — 2026-10-23 · conventions said out loud, failures that roll back

Three themes: an ambiguous parameter made explicit (rotation convention), every
feature judged by the volume it moves instead of by the COM exception, and two
tools fixed by measuring their arguments rather than reading the docs.

Two 3x3 spellings of the same placement are in circulation, and they are
transposes of each other:

- **matrix** — `P_asm = A · P_local + T`, `rotation_rows` is A row-major. The
  maths form, and what this server has meant since 0.3.0.
- **basis** — `P_asm = Rᵀ · P_local + T`, and `rows[i]` is *where local axis i
  points in global*. This is what CATIA itself prints, and what a
  reverse-engineered spec table lists when it says "R 的三行是局部 X/Y/Z 在全局中
  的方向余弦".

Both keep `det = +1` and both are orthonormal, so a wrong choice passes every
sanity check and is still wrong. Field case: a quadcopter's 24-component assembly
was placed from a spec table of the second kind; the server read it as the first,
so the two landing-gear stands that should have risen 189 mm (local Z → global
+Y, the highest points of the machine) lay flat, and the four motors tilted 60°
instead of pointing down. Neither the read-back deviation (5e-7) nor `det` said a
word — the read-back only proves CATIA stored what it was given.

### Added
- `catia_set_component_transform(rotation_convention="matrix" | "basis")` makes the
  choice explicit. Default stays `"matrix"`, so nothing that worked before changes
  meaning; a spec table of the second kind is now passed verbatim with
  `"basis"`.
- `catia_get_component_transform` reports both spellings — `basis_rows` (3x3, local
  axes in global) and `rotation_rows` / `matrix_a` (the maths form) — so a caller
  can copy the one its input format wants. `basis_rows` round-trips through
  `rotation_convention="basis"`.

### Fixed
- `catia_move_component` composed the incremental rotation on the wrong side
  (`A·Rᵀ` instead of `R·A`), so an incremental `rx/ry/rz` rotated about the
  assembly axes the wrong way round. It now post-multiplies per column, which is
  what CATIA's column layout calls for.

### Fixed — field report 2026-10-23 (B32): hole / loft / constraints / dirty state

A second user (V5-6R2022 B32) filed a full test report. Everything below was
re-measured on V5-6R2020 B30 before changing anything; where the two builds
disagree, the note says so.

**A failed feature no longer poisons the document.** The one that mattered most:
`pad` called `part.UpdateObject` unguarded, so a pad on an open profile raised
and left `凸台.N` in the tree, after which *every* later update failed - the
whole part was lost. `pad`, `pocket`, `hole`, `chamfer` and `draft` now go
through one rule: catch the update, then **decide by measuring the volume**
(`_settle`) instead of trusting the COM result. If nothing changed, the dead
feature is deleted and the error says so; if the geometry did change, the
feature is kept and the reply says CATIA raised anyway. Verified: after a failed
hole the tree still reads `凸台.1 / 孔.1` and the next hole can be built.

This also settles the report's "reported an error, but the cut was there": the
exception and the geometry disagree in both directions, and only the volume is
honest.

**chamfer: the mode argument was wrong.** `AddNewChamfer(..., iMode, ...)` was
called with 0 (catLengthLength), so the 45 that the caller passed as an angle was
read as a *second length* - CATIA was asked for a 2 x 45 mm bevel, which cannot
build, hence "UpdateObject failed" on every chamfer. Mode 1 (catLengthAngle)
works: 2 mm / 45 deg on a 10 mm edge removes exactly 20.00 mm3.

**draft: the neutral element must be a face.** It passed a datum plane and an
empty `CreateReferenceFromName("")` parting. Four variants measured; the one that
builds is `(face, neutral_face, 0, None, dx, dy, dz, 0, angle, 0)` with the
angle in degrees (3 deg gave a 52.41 mm3 wedge; 3 *radians* gave 0.91). The tool
gained `neutral_face` and, when it is omitted, picks the largest remaining face
and says which one in the reply.

**hole: two measured limits, documented instead of guessed.** `depth` is not
honoured - AddNewHoleFromSketch accepts it and the bore runs through the wall
anyway (D4 depth 4 in a 10 mm block removed 125.7 mm3 = pi*2^2*10), so the
description now says every hole behaves as through-all and blind holes belong to
`catia_pocket`. The feature is also state-dependent: a second hole in the same
body failed at update with a perfectly valid sketch. The tool now reports the
volume it actually removed instead of claiming success. The old schema note
("through_all is the only depth mode that works") was wrong and is gone.

**Constraints: one honest answer instead of four bare COM errors.** All four
tools were re-probed: `AddMonoEltCst` fails in five argument forms (component,
ReferenceProduct, root product, selection value, `CreateReferenceFromName("")`),
and `AddBiEltCst` fails for every operand pair - an assembly constraint needs a
Reference into each component's geometry and the late-bound Product exposes
neither one nor a Part document to build one from (parts created by
`add_new_part` have no PartDocument at all). They now all raise the same
explanation with the recommended pattern: absolute transforms.

**Saving a never-saved document.** `catia_save_document()` without a path used to
call `doc.Save()`, fail, and retry three times before saying "Save failed after 3
attempts". It now detects that the document has no file, explains that a part
with geometry cannot be SaveAs'd, and tells you to pass `file_path` in the same
call. `catia_new_part` also ends with "save it now", and its `name` argument now
sets 零件编号 (which works) instead of attempting `Part.Name` (read-only on both
builds) and reporting a half-success.

**Bounding box: unbounded wireframe points are dropped.** A body that carries a
GSD line or a shaft's axis exposed vertices at +-1e7 mm, so the box came back as
20 000 km wide. Points at or beyond 1e6 mm (and NaNs) are now filtered, and the
`method` text reports how many were ignored.

**Smaller ones from the same report.** `catia_list_features` reported `"unknown"`
for pads and `0` for holes because `Shape.Type` is not usable on this API; the
type now comes from the NLS name prefix (`凸台.1` -> `pad`) with the raw value
kept as `catia_type`. `catia_screenshot` said nothing when it wrote a `.jpg` for a
`.png` request; it now says so (V5 can only capture TIFF/BMP/JPEG). `pocket`
already compared volumes but reported the exception ahead of the measurement; it
now reports what the volume says and keeps a cut that landed.

Not reproduced on B30: `catia_gsd_multi_section_surface` worked in both
configurations tried (coaxial equal-radius and coaxial unequal-radius circles, 2
sections each), so the report's 7/7 failures look build- or curve-specific. The
tool is unchanged; the report's `spline.closed` duplicate-point note is left open.

### Fixed — field report 2026-10-23: dot-files vanish on a zipball update

Updating by extracting the GitHub zipball over a checkout loses every
dot-prefixed path, because `cp -r src/* dst/` and Explorer both skip them: no
`.gitattributes` (so `setup.sh` arrives CRLF and dies on line 1), no
`.github/workflows/ci.yml` (the only CI), no `.claude/skills/**`. Nothing fails
at import time, which is what makes it dangerous.

- `scripts/package_release.py` builds `dist/MCP_CATIA_MechDog-<ver>.zip` from an
  `os.walk` that sees dot-files, writes a `.sha256` next to it, and refuses to
  package if any required dot-path is missing.
- `tests/test_release_archive.py` (5 tests) pins that: the collector sees
  `.gitattributes`, `.github/workflows/ci.yml` and `.claude/skills/**`, skips
  `.git/`, `.venv/` and `__pycache__`, and the built zip really contains them.
- README "Updating an existing checkout": `git pull`, or `cp -r src/. dst/`
  (the `/.` is the whole point), or use the packaged release.

### Added (tree hygiene)
- `catia_set_visibility(kind=...)` hides a whole class of tree bookkeeping in one
  call: `sketch` (every sketch in every body, including those inside geometrical
  sets), `datum_plane`, or `construction` (both). Hiding them one name at a time
  is not usable - a part carries a dozen or more, and the HSO cannot resolve a
  sketch by name. Field case: a drone assembly looked like it had comb-shaped
  surface artefacts at each motor; they were sketch profiles and reference-plane
  borders drawn over the solids.

  Note two things measured while doing it: hiding a geometrical set does NOT hide
  the elements inside it (each keeps its own visibility), and
  `part.OriginElements.PlaneXY` is accepted by `Selection.Add` + `SetShow(1)` and
  then does nothing, so the datum planes still have to be hidden from the tree.

### Fixed (diagnostics)
- `catia_fix_constraint` now explains itself instead of failing with a bare
  "方法 AddMonoEltCst 失败". Measured on V5-6R2020 B30: the call returns E_FAIL for
  a component inserted with `AddComponentsFromFiles`, whether or not the component
  is put in the selection first, and the late-bound `Product` exposes no
  `.Reference` to pass instead. A placed assembly therefore has no constraints -
  which moves nothing, because `catia_set_component_transform` writes absolute
  positions; only the tree shows the root as not fixed. Field case: a 24-instance
  quadcopter whose 24 transforms all applied to 5e-7 and whose final Fix then took
  the script down.

## [0.3.3] — 2026-10-23 · the documentation matches the toolset

A user installed 0.3.2 on V5-6R2022 (B32) and reported three numbers for one
fact: the README header said 87 tools, its group table added up to 86, and the
server registered 94. Two of the three were stale documentation and one was a
real bug in what the server reports about itself.

The history, measured at each tag: v0.3.0 shipped 87 tools (the header was right;
the table's Assembly row said 11 when it was 12, so it had summed to 86 from the
day the fork was cut), v0.3.1 shipped 90, v0.3.2 94. Upstream 98 − 16 dropped
+ 12 added = 94. No tool was added or removed here — only the numbers describing
them, and one of those numbers was the server's own version.

### Added
- `tests/test_readme_tool_counts.py` compares the documentation with the code:
  the header count, every row of the group table, the "Added" table, the
  `serverInfo` version and `setup.sh`'s clone target. A user installing 0.3.2
  found the README claiming 87 tools, its group table adding up to 86, and the
  server registering 94 - three numbers for one fact, in the one project whose
  selling point is verification.

### Fixed
- `serverInfo.version` reported the **mcp library's** version (`1.30.0`) for a
  0.3.2 server: `Server("catia-v5-mcp")` was constructed without a version and
  the library fills in its own. A client reading `initialize` had no way to tell
  which build it was talking to. Now `Server("catia-v5-mcp", version=__version__)`.
- `setup.sh` cloned **upstream** (`daiemon12/catia-v5-mcp-server`) into
  `$HOME/catia-v5-mcp-server` - the 98-tool server with the defects this fork
  fixes, installed by this fork's own script. It now clones this fork and uses its
  own directory, so an existing upstream checkout is left alone.
- The tool count in `README.md` (87 → 94, and 86 → 94 in the group table, whose
  Assembly row had said 11 when it was 12), in `FORK.md` and in `PUBLISH.md`.
  The count had been wrong in the table since the fork was cut; the header went
  stale as tools were added in 0.3.1 and 0.3.2.
- `setup.sh` lost its line endings on the way to a Windows user: with the default
  `core.autocrlf=true` a clone turns it into CRLF and `bash setup.sh` dies on the
  first line with `$'\r': command not found`. Added `.gitattributes` pinning
  `*.sh` to LF.

## [0.3.2] — 2026-10-22 · edge identity, batched fillets, first release

Everything here came out of building two real parts from a written spec - a
two-blade propeller (P03) and a nine-solid drone body (P01). Each entry names the
measurement that forced it.

### Added
- `catia_list_edges` / `catia_list_faces` report `nls` (CATIA's topology path)
  and `created_by` (the features that produced the element). This is the only
  handle that survives when several edges share a length: the four corners of a
  square, the two circles on a disc and the tangent edge a fillet just created
  can all measure the same, but their paths differ - `(Brp:(Pad.5;0:(Brp:(Sketch.23;3)))`
  says "made by pad 5", and a spec that says "fillet the four vertical corner
  edges" becomes a lookup instead of a guess.
- `catia_pocket` takes `symmetric` / `direction: 'both'` for a mid-plane cut, and
  `catia_fillet` takes `propagation` (`tangency` = CATIA's default, `none` = only
  the edges you name). Propagation matters more than it sounds: on a smooth
  chain, `tangency` runs the fillet along the entire boundary, so "fillet these
  4 edges" silently becomes "fillet the whole outline".
- `catia_set_visibility`: show or hide a body, a geometrical set (and everything
  inside it), a single element, a feature or a sketch. A GSD surface stays
  visible after `catia_gsd_close_surface` turns it into a solid, and it overlays
  that solid - so the picture, `catia_get_bounding_box(method='mesh')` and every
  STL export describe a part that does not exist. Field case: a two-blade
  propeller looked like one blade had an extra half attached, and the STL
  envelope read 45.6 mm wide instead of 30.1, with the solidified geometry
  perfectly correct all along. Note the measured enum: `SetShow(0)` shows,
  `SetShow(1)` hides, `SetShow(2)` is accepted and does nothing.
- `catia_fillet` and `catia_chamfer` take `edge_names` and apply several edges in
  one call. Each edge becomes its own feature, so one refusal no longer throws the
  whole batch away - the reply says "R3.81: 3/4 edge(s) done" and names what was
  rejected and why.
- `catia_save_as_copy`: save the document, then copy the file to another path.
  This is the only way to snapshot a model that already has geometry, because
  Save As is refused from that point on; the open document keeps its own path.
- `catia_delete_feature` accepts `index`, and with no argument at all deletes the
  last feature - undoing the feature you have just created should not require
  knowing CATIA's localized names.
- `catia_list_edges` / `catia_list_faces` report CATIA's element `type`
  (`RectilinearTriDimFeatEdge`, `PlanarFace`, ...). With lengths unavailable on
  some topology, the type is often the only handle left for picking an element.
- `catia_gsd_extract`: extract a curve or surface from existing geometry into the
  active geometrical set, with a propagation setting (none / point / tangent /
  curvature). `catia_gsd_fill` needs a boundary *curve* - a sketch reference is
  rejected - so without this there was no way to cap a lofted surface and turn it
  into a solid. It was simply missing from the 24 GSD tools.

### Fixed
- `catia_mcp.__version__` said `0.2.2` while `pyproject.toml` said `0.3.1` - it had
  been stale for two releases, so anything that asked the package its version got
  an answer two versions wrong. Both now read `0.3.2`, and a test compares them so
  the next bump cannot leave them apart.
- A topology search returns construction geometry alongside the solid, and it
  comes first. On the drone body the search reported 30 "faces" for a shape with
  25 real ones: the datum planes and the sketch wires were mixed in, so `Edge.1`
  to `Edge.8` were plane borders with no length and every length-based edge pick
  was reading geometry that cannot be filleted. Both the listings and the
  `Edge.N` / `Face.N` resolution now share one filtered enumeration, so the index
  the user sees is the index the fillet resolves.
- A multi-edge fillet updated each feature as it was created, which invalidated
  the references still queued behind it. Measured: 12 edges at R5.08 on the drone
  body gave "1/12 done" and then every remaining factory call failed with a bare
  "method failed". The batch is now built first and rebuilt once, and if that
  rebuild fails the features are removed instead of left half-built.
- `catia_pocket(symmetric=true)` cut one side only. `Pocket.IsSymmetric` is
  accepted by CATIA and then ignored - measured: "mid-plane cut 38.1" passed as
  19.05 removed 5 609.6 mm3, exactly the single-sided figure, not the 11 150.9 a
  38.1 cut gives. The tool now builds the second side as its own cut, and drops
  that cut when the other side is air, so the tree stays honest.
- A multi-edge fillet resolved every edge in the batch *lazily*, one at a time,
  between factory calls. Each fillet renumbers the body's edges, so the second
  lookup landed on the tangent edge the first fillet had just created - no
  longer sharp, and CATIA answers that with an update diagnostic
  ("某些选定的边线不是锐边") rather than an error, so the batch looked like it
  half-worked. Measured on the drone motor disc: the two Ø69.85 circle edges and
  the R12.7 tangent edge are all 219.440 mm long, so neither length nor type can
  separate them after the fact. All references are now resolved before the first
  feature is created, and a rejected edge has its half-built feature removed so
  no update error is left behind.
- `catia_list_faces(body_name=...)` validated the name and then dropped it,
  listing the active body anyway. On a nine-body part that is silently wrong
  every time. It now searches the body it was asked about.
- `catia_pad(..., symmetric=true)` came out twice as thick as the schema
  promised. CATIA's `IsSymmetric` is a *mirrored extent*: each side gets the
  full dimension, not half of it (measured: r=10, height=10 -> y -10..+10,
  6283.19 mm3). The tool now hands CATIA `height / 2`, says so in the schema, and
  reports the resulting span. This turned a 31.75 mm motor disc into a 63.5 mm
  one and pushed its Ø45.72 blind hole entirely inside the material, where CATIA
  refused it as an enclosed void.
- `catia_pad` accepts `direction='both'`, which the schema advertised and the
  code silently treated as plain `normal`.
- Unmeasurable topology was published as a number. SPA does not raise for what it
  cannot resolve - a `Length` of 2e7 mm or an `Area` of 0.0 mm2 is a placeholder,
  not a measurement - and those values silently poisoned every length-based edge
  selection. They are now reported as `length_unknown` / `area_unknown`, and the
  limit is documented in the code.
- `catia_list_edges` / `catia_list_faces` enumerated `Shapes.Item(last)` while
  `Edge.N` / `Face.N` everywhere else resolve against the body's final shape. On
  any part with more than one feature the indices they handed out pointed at a
  different element by the time a fillet consumed them. Both now search the body
  through one shared helper.
- Automation failures now carry the session state: document, in-work object, body
  and feature count, selection size, geometrical-set count. CATIA reports almost
  everything as a bare "method failed", and the three bugs found in one session
  were all state problems invisible in that message.
- `catia_measure_distance` accepts `elem1_name` / `element1_name` / `elem1` (and
  the `2` variants) instead of failing validation, and its missing-argument error
  names every spelling it accepts.
- The `catia_circ_pattern` refusal now suggests what to do instead of only saying
  no: two `catia_gsd_symmetry` calls are exactly a 180 deg rotation.
- Topology references were invalidated before they were used. `topology_reference`
  resolved `Edge.N` / `Face.N` through `Selection.Item(i).Reference` and then
  cleared the selection in a `finally` block - and a reference obtained that way
  belongs to the selection and dies with it. Every factory call that consumed it
  failed with a bare "method failed" and no explanation, which made fillet,
  chamfer, shell and draft look like bad edges. Measured directly on
  V5-6R2020 B30: identical `AddNewSolidEdgeFilletWithConstantRadius` call
  succeeds with the selection alive and fails immediately after `sel.Clear()`.
  The selection is now left holding the element (`keep=True`), multi-element
  callers use the new `topology_references()` helper so one `Clear()` cannot
  pull the rug from the previous reference, and each feature clears afterwards.
- Part Design features now put the solid body back in work, and rebuild it,
  before calling the factory. GSD calls leave `Part.InWorkObject` pointing at the
  geometrical set (`GSD_Set`), and `AddNewPocket` / `AddNewFillet` /
  `AddNewChamfer` then fail with the same uninformative COM error. After
  `catia_gsd_close_surface` a pocket was rejected until `InWorkObject` was set to
  the body by hand; with the fix it cuts the expected 402.2 mm3 on the first
  try. `_prepare_body` also runs `part.Update()`, because a body whose last
  feature was added in the same call hands out stale edge references.
- `catia_list_faces` reported `"area_mm2": 0.0` for every face of a solid built by
  `catia_gsd_close_surface`. SPA resolves sub-element references of GSD-derived
  topology to nothing and returns `Area = 0` instead of raising, so the guard
  never fired. The key is now omitted when the measurement comes back as zero,
  rather than publishing a 0 that reads like a real measurement. Verified correct
  on ordinary Part Design solids (100x100x10 pad: 2 x 10000 + 4 x 1000 mm2).
- `catia_sketch_spline` with `closed: true` built **two** entities: the spline,
  plus a straight line from the last point back to the first. Anything that
  consumes an outline as a single curve then fails - a loft section, for
  instance, is accepted by `AddSectionToLoft` and rejected at update. A closed
  spline now repeats its first point so the result is one continuous curve, and
  a closed spline (unlike a four-line outline) can be used as a loft section -
  verified by lofting two closed splines and getting a surface.

### Known limitation
- A loft section must be a **single curve**. A closed outline made of several
  lines is accepted by `AddSectionToLoft` and then fails at `UpdateObject` - even
  two identical rectangles fail, so this is not a coupling or start-point problem.
  A closed spline works around it, except on a long narrow cross-section where
  the spline overshoots at the sharp corners and self-intersects, which then
  breaks `catia_gsd_fill`.
- A closed spline through the corners of a polygon **inflates its area by about
  2%** (measured on V5-6R2020 B30: a 106.40 mm2 parallelogram came back as
  108.61 mm2, ratio 1.0208; the same outline pre-shrunk 2% still came back at
  1.0204, so it is a systematic bias of the B-spline, not noise). If the section
  area matters, pre-shrink the outline by ~1/1.0206 - measured with a 1 mm pad on
  the section and read back through `catia_get_inertia`.
- **A solid that came out of `catia_gsd_close_surface` is a dead end for
  edge-based Part Design work, and for all sub-element measurement.** Once such a
  solid is in the body:
  - `catia_circ_pattern` is refused at `UpdateObject` (the factory builds the
    feature, then CATIA rejects it) - the same 0x80020009 class the tool already
    guards against.
  - `catia_fillet` / `catia_chamfer` are refused for edges that came out of the
    GSD surface - 55 of 56 edges on a two-blade part, the one that works being
    the hub's own pad edge. Native pad edges are fine, so this is the GSD
    topology, not the tool. Workaround for a second instance: two
    `catia_gsd_symmetry` calls (about XZ then about YZ) are exactly a 180 deg
    rotation about Y, and `catia_gsd_close_surface` on the result gives a solid
    identical to what the pattern would have produced - verified to 0.6 mm3
    against the analytic volume, with the centroid landing exactly on x = z = 0.
  - `catia_list_edges` reports `length_mm` as a constant garbage value (2e7, or
    8e7 on an extracted curve), `catia_list_faces` cannot give areas, and
    `catia_measure_distance` throws from `GetMinimumDistance`. Circles still
    measure correctly, so this hits B-spline and GSD-derived topology only.
  - Profile-based features (pad, pocket) are **not** affected - a Ø6.35 pocket
    through such a body cuts exactly as expected.

  To keep the tip fillets and the array, the blade has to be a Part Design
  multi-sections solid (`ShapeFactory.AddNewLoft`) rather than a GSD
  loft+CloseSurface. That object can be created, but its specific interface is
  not reachable through late-bound dispatch - the type info only exposes
  `CATIABase` (23 members: Name, Parent, QueryInterface, Invoke, ...), and every
  Loft-specific name (`AddSectionToLoft`, `SectionCoupling`, `Relimitation`)
  resolves to nothing. Reaching it needs the `CATIALoft` IID and an explicit
  `QueryInterface`.

## [0.3.1] — 2026-10-22 · multi-body parts, loft sections from topology, curved bounding boxes

Three gaps that a written specification hits as soon as it stops being a single
solid. All measured on a live V5-6R2020 (B30) session. **90 tools** (0.3.0 had 87).

### Added
- `catia_new_body` / `catia_list_bodies` / `catia_boolean`: multi-body parts.
  A spec that declares "Merge = false" (several solids in one part, possibly
  interpenetrating) could not be expressed before - everything went into
  MainBody and overlapping solids fused, losing the overlap from the volume.
  `catia_list_bodies` reports each body's volume and face count plus the totals,
  because a part's volume is the sum of its bodies. `catia_boolean` covers
  add / remove / intersect / assemble.
- A loft section may now be a **solid's own topology**: `"Edge.3"` is extracted
  from the finished body and used as a section, so "loft from the Ø38.1 edge at
  x=254" no longer needs that circle redrawn as a sketch. It has to be
  extracted first - a raw topological edge is rejected by `AddSectionToLoft`
  ("invalid number of arguments", which is CATIA's misleading way of saying the
  type is wrong).
- `catia_get_bounding_box` takes `method` = `auto` | `vertices` | `mesh`. A
  fully curved solid (a cylinder is one face, zero vertices) now gets a box from
  an exported STL instead of failing outright. The mesh chords the surface, so
  the true face lies a fraction of a millimetre outside the reported bounds -
  stated in the result.

### Not fixed, because CATIA does not offer it
- **No tangent / curvature condition on a loft.** `HybridShapeLoft` exposes only
  `SectionCoupling`, `Relimitation`, `AddSectionToLoft` and `AddGuide` - verified
  by enumerating its type information, not by guessing. Part Design's
  `ShapeFactory.AddNewLoft()` is not automatable at all on V5-6R2020 (every
  member lookup fails). A spec that relies on "maintain tangency, tangent
  factor 1.0" has to be approximated with extra intermediate sections instead.

  > **Corrected in 0.3.13.** The condition DOES exist: it is a method
  > (`SetStartSectionTangent` / `SetEndSectionTangent`, one support geometry
  > each), which a property enumeration cannot see. Only the **factor** and the
  > `MaintainTangency` switch are absent. Measured on B30: a cylindrical support
  > through the first section changes the area 10701.639 → 10174.914 mm². The
  > parameters are now `start_tangent` / `end_tangent`.

## [0.3.0] — 2026-10-20 · lite fork

First public state of the fork. Based on upstream `0.2.2` plus the unreleased
98-tool work and a zh-CN CATIA compatibility patch. **87 tools** (98 − 16 + 5).
See `README.md` for the diff table and `FORK.md` for measurements.

### Removed
- `tools/drawing.py` (11 tools): requires a Drafting licence, emits 2D views.
- `tools/knowledge.py` (5 tools): parameters, formulas, design tables.
- Upstream repository-traffic plumbing (`traffic/`, its workflow and collector)
  and `.github/FUNDING.yml`: they belong to the upstream repository, not a fork.

### Added
- `catia_run_plan`: executes an ordered `{tool, args}` recipe in one call, then
  asserts volume, area, face/edge/vertex counts and centre of gravity.
  Counts compare exactly; volume and area use a percentage tolerance.
- `catia_measure_topology`: face/edge/vertex counts, excluding `Selection_Wire*`
  elements (a topology search also returns the consumed sketch's lines).
- `catia_set_component_transform` / `catia_get_component_transform`: absolute
  placement from a row-major 3x3 or CATIA's native 12 numbers, with read-back,
  deviation, det and orthogonality.
- `catia_create_sketch` takes `offset` (mm along the plane normal, negative
  allowed), or `plane` as an object: `{"type": "offset", "base", "distance"}`
  and `{"type": "face", "index"}`. The datum plane is inserted into the
  PartBody, because `AddNewPad` rejects a sketch whose support lives in a
  geometrical set. A sketch on a solid face uses that face's own coordinate
  frame, which automation cannot read back (measuring the 2D axis origin fails,
  and `Measurable.GetPlane` fails on a solid face), so the reply says so - a
  wrong guess removes no material rather than raising.
- `catia_sketch_line` takes `construction`: a revolution axis or reference
  geometry that must not join the profile.
- `catia_pocket` / `catia_hole` take `through_all` (CATIA "up to last"), so a
  hole no longer depends on guessing a depth taller than the part.
- `catia_shaft` / `catia_groove` take `axis` (`horizontal` | `vertical`). Only
  the sketch's own axes work; a construction-line reference is accepted by the
  property setter and then rejected at update time.
- `catia_rename_component`: a readable assembly tree. `Part.Name` is read-only on
  V5-6R2020 (`E_NOTIMPL`), so every part added from file shows up as `Part1.1`,
  `Part2.1`, … no matter what the file is called - nine parts of a cylinder all
  collapse to `Part1.1 / Part2.1 / Part2.2 / Part3.1 …` and cannot be told apart.
  The instance name is writable, so this is the only way to get `P01_CylinderBlock`
  into the tree. The reply reports whether CATIA actually kept the new name.

### Fixed
- `catia_shaft` / `catia_groove` never produced a solid: they called
  `AddNewShaft(sketch)` and assigned `FirstAngle = angle`. The feature object it
  returns cannot be updated (E_FAIL), `FirstAngle` is an object with a `.Value`
  rather than a number, and the profile and axis must be set explicitly. Now
  uses `AddNewShaftFromRef` + `SetProfileElement` + `RevoluteAxis`; verified on
  V5-6R2020 B30 at 0.000% volume deviation on a six-segment profile.
  This is what blocked every turned part in the cylinder spec - piston,
  cylinder-head cover and front cover had no other route.
- `catia_hole` with a finite depth cut nothing on V5-6R2020 B30: the depth is
  stored on `BottomLimit` but not applied. It used to report success with an
  unchanged volume. The call now measures the result, rolls the feature back and
  explains, instead of leaving a dead feature in the tree.
- `catia_pocket` returned a raw E_FAIL from `UpdateObject` when a through-all cut
  was attempted from a sketch on a face CATIA will not cut from (measured: the
  bottom face of a plain box). The feature is now rolled back and the error says
  to use a datum plane with an offset.
- `Topology` index resolution moved to `topo_search.topology_reference` so the
  sketcher and every face/edge tool share one rule; `catia_list_faces` and the
  fillet path are unchanged.
- `catia_run_plan` silently ignored misspelled keys: `assertions` instead of
  `expect`, `volume` instead of `volume_mm3`, `arg` instead of `args` all
  validated fine and were dropped, so the plan answered `PLAN_OK` with an empty
  assertion list. `additionalProperties: false` on the plan, its steps and its
  `expect` object turns those into `INVALID_ARGUMENT`.
- **`pad` / `pocket` could use the wrong sketch.** `body.Sketches` is ordered by
  **tree position, not creation order** - a cylinder cap with three sketches
  enumerated as 草图.1 / 草图.3 / 草图.2 - so `Item(Count)`, the previous "last
  sketch", returned the boss profile and a bolt-hole pocket cut the boss off
  instead (the removed volume landed exactly on the boss volume, 18 142 mm³).
  The sketch created last is now remembered on the connection and preferred; a
  stale handle falls back to the collection, an explicit `sketch_name` still
  wins.
- `catia_list_edges` / `catia_list_faces` returned only `Edge.N` / `Face.N`
  names. That is enough to fillet an edge whose index you already know, and
  useless for the case that actually comes up: "the outline arc" has no stable
  index, only a length (281.301 mm on the rear lug). They now report
  `length_mm` and `area_mm2`, so an edge can be selected by geometry.
- `catia_save_document` now states its ordering constraint: Save As only works
  while the document has no geometry, so a model is kept on disk by saving the
  empty part to its final path right after `catia_new_part`, then calling the
  tool with no path once the model is built.
- `Position.GetComponents` returned twelve zeros (SAFEARRAY out-param does not
  marshal through late-bound IDispatch): `catia_move_component` erased the
  component's rotation and `catia_list_components` reported `(0,0,0)` for every
  component. Reads now go through `SystemService.Evaluate`.
- `doc.Part` / `doc.Product` raised `AttributeError` on a gen_py-typed document:
  added `connection.part_of()` / `product_of()` with a dynamic re-wrap.
- `catia_save_document` now retries around CATIA modal dialogs and runs a
  watchdog thread that answers `#32770` message boxes while the COM call is in
  flight, so a blocked SaveAs no longer freezes the STA worker.
- `catia_new_part` reports a rename refusal instead of failing the whole call.

### Tests
- `tests/test_planner_assertions.py`: assertions, plan validation, matrix
  reporting, wireframe filtering, registration.
- `tests/test_modelling_gaps.py`: 26 tests locking the arguments that a written
  spec needs (`offset`, both `plane` object forms, `construction`, `through_all`,
  `axis`), the absolute-axis lookup by index rather than the localized name, and
  the sketch-support resolver. Subtracting `depth` from `required` is asserted
  too, since a schema that still demands it makes `through_all` unreachable.
- `tests/test_http_transport.py`: HTTP clients now pass `trust_env=False`. With a
  system `HTTP_PROXY` set, httpx sent an absolute-form request line, uvicorn put
  the whole URI into `scope["path"]`, and the server 404'd a correct request.
  The test failed on any machine with a proxy (upstream included); the suite is
  now independent of the environment. No server code changed.
- **78 offline tests** in total, none of which start CATIA.

## [Unreleased] (upstream, pre-0.2.2 — kept as history, never dated)

### Changed
- CATIA calls and connection cleanup run serially on one STA worker. Ordinary
  errors and client cancellations do not lock the server; queued calls run after
  the current operation completes. Cancellation does not cancel a COM call.
- Server-boundary errors for all 98 existing tools now return a structured envelope
  and MCP `isError=true`; successful text outputs and tool schemas are unchanged.
  `UNSUPPORTED_CAPABILITY` retains cache, release and workbench guidance.
- Require `mcp>=1.27.0,<2` for structured handler results and transport-close
  cancellation support; declare the directly imported `jsonschema>=4.20,<5`.
- Windows CI installs development dependencies and runs pytest regression tests.

### Runtime limits
- A CATIA modal dialog can block the worker and shutdown. Client cancellation
  does not prove model rollback or stop an in-flight COM call. Close the blocking
  dialog; if CATIA cannot recover, terminate CNEXT and restart the MCP process.

### Added
- **Remote access over Streamable HTTP**: `catia-mcp --http` serves the tools
  at `/mcp` so the agent can run on a Mac or another machine while CATIA runs
  on a Windows PC or a cloud workstation. Loopback-only by default; binding
  any other address requires a bearer token (`--token` or `CATIA_MCP_TOKEN`,
  `--new-token` generates one), compared in constant time, with DNS-rebinding
  protection on loopback. stdio stays the default and is unchanged. Setup for
  Claude Code, Cursor, VS Code and Claude Desktop in docs/remote-access.md.
- **Knowledgeware module (98 tools total)**: `catia_create_parameter`
  (lengths and angles valuated with explicit units), `catia_set_formula`
  (create or modify in place), `catia_list_relations`,
  `catia_delete_relation` and `catia_create_design_table` with column
  associations, through the documented Parameters/Relations interfaces.
  Derived from the knowledge module proposed in PR #3.
- **Drafting views and annotations (93 tools total)**:
  `catia_drawing_projection_view` (right/left/top/bottom/rear via
  DefineProjectionView with the documented CatProjViewType values),
  `catia_drawing_section_view` (section view or cut along a polyline
  profile via DefineSectionView), `catia_drawing_detail_view`
  (DefineCircularDetailView), `catia_drawing_add_text` (DrawingTexts.Add)
  and `catia_drawing_add_table` (DrawingTables.Add with cell filling and
  column widths, the building block for title blocks and BOMs). Signatures
  taken from the V5 automation reference; derived from the drafting work
  proposed in PR #3, rewritten to the project's conventions. Awaiting live
  validation.
- `catia_delete_feature`: delete a feature by name through the selection
  (from PR #2's proposal).
- **Dimensioning generative views the way CATIA actually allows it** (87
  tools total). A V5R20 live lab established that generated projection
  curves are never exposed to Automation (GeometricElements shows only
  the axis and manual 2D items), so `catia_drawing_generate_dimensions`
  implements the proven route: one associative dimension per supported 3D
  sketch constraint via DrawingSheet.GenerateDimensions, with the drawing
  activated first (otherwise CATIA silently does nothing) and a dimension
  count postcondition. `catia_drawing_list_dimensions` reports values and
  status (basic_2d vs 3d_driven). The manual tools are rescoped to
  Factory2D geometry and CatDimType codes corrected to the 0-based enum
  (radius = 5 verified live).
- `catia_drawing_add_view` gains face-driven projection (`face`: the view
  is projected on a planar face's own plane via Measurable.GetPlane and
  SetProjectionPlane with the two in-plane vectors, orientation-independent)
  and `angle` for in-plane rotation. Field-proven on a real industrial part.
- Shared `read_measurable_array` helper: array-filling Measurable methods
  (GetCOG, GetPoint, GetPlane) run inside CATIA via SystemService.Evaluate
  and return the array directly; coordinates come back in the document's
  length unit (mm), so center of gravity and bounding-box vertices are no
  longer scaled.
- **`catia_user_pattern`** (85 tools total): copies of a feature placed on
  the points of a sketch, via AddNewUserPattern + AddFeatureToLocatePositions.
  Field-validated on V5R20 (4 copies measured on their sketch points plus the seed).
- `catia_circ_pattern` takes `axis` (x/y/z) and `center`; the rotation axis
  Reference is minted from a GSD line in a throwaway donor document, the
  only route accepted on V5R20 (an in-document GSD line makes the call
  fail with 0x80020009). Validated: 4 bosses at radius 40 mm, 0/90/180/270.
- `catia_rect_pattern` defaults its directions to the origin planes
  (PlaneYZ -> X, PlaneZX -> Y), validated on a measured 2x2 grid; explicit
  edges remain available.
- `catia_drawing_add_view` takes `body_name` to draw a single body
  (validated with a control view on V5R20).
- `catia_close_sketch` reports the closed sketch's name so later tools can
  address it reliably.
- `catia_rect_pattern` accepts optional `dir1_edge`/`dir2_edge` ('Edge.N')
  to pin the pattern directions on real topology edges. Field-proven on
  V5R20: edge references from the selection are accepted as directions,
  and CATIA rejects two parallel directions, so two adjacent edges
  sharing a corner are required.
- **Drafting module (experimental, 84 tools total)**: `catia_new_drawing`
  creates a CATDrawing and `catia_drawing_add_view` projects an open Part
  as a generative front view (xy/yz/zx) on the active sheet, built from
  automation probes field-validated on CATIA V5R20 by contributor
  ESE3X. `catia_drawing_list_view_geometry` lists a view's manually drawn
  2D geometry and `catia_drawing_add_dimension` places dimensions between
  such elements via DrawingDimensions.Add (generated curves are not
  addressable, see the generate_dimensions entry above). Section views,
  text and tables followed (see the entry above).
- README repositioned as agent-agnostic: per-client MCP setup for Claude
  Desktop/Code, Cursor, Windsurf, Cline, VS Code and generic stdio hosts,
  plus release/CI/license badges.

### Fixed
- **Center of gravity and bounding-box coordinates were scaled by 1000**:
  GetCOG/GetPoint/GetPlane return coordinates in the document's length
  unit (mm, field-observed on V5R20 via GetPlane on a real part), unlike
  Area/Volume which are MKS. The 0.2.2 conversion multiplied them by
  1000; removed.

## [0.2.2] — 2026-10-04

### Added
- **`catia_diagnose` tool** (79 tools total): reports the exact CATIA
  version/release/service pack, the Python/pywin32 environment, and probes
  which automation APIs the installation resolves (ShapeFactory and
  HybridShapeFactory methods matching exactly what the real tools call,
  SPAWorkbench availability), with guidance notes. Motivated by a V5R20
  field report where Part Design feature creation was intermittently
  unavailable (root cause later identified: stale pywin32 cache).
- Compatibility notes section in the README (V5R20 and V5-6 2020 field
  reports).

- **`catia_list_faces` tool** (80 tools total) and canonical indexed names
  (`Edge.N` / `Face.N`) from `catia_list_edges`, feeding the new topology
  path of `catia_measure_distance`.

### Fixed
- **Part Design overhaul after an adversarial API audit (30 confirmed
  findings)**: fillet, chamfer, draft and thickness now target real
  Face.N/Edge.N references and honor their schema arguments (previously
  silently ignored); shell anchors on the face to remove per the
  documented 3-parameter signature; rectangular and circular patterns use
  the full 12-parameter signatures (they failed with
  DISP_E_BADPARAMCOUNT on every call, and circular counts now go in the
  angular slot); holes use AddNewHoleFromSketch, set Diameter.Value
  correctly and honor the type argument; mirror drops its dead
  feature_name argument. Center of gravity and the inertia matrix are
  now computed through SystemService.Evaluate because in/out safearrays
  do not marshal through late-bound COM (previous COG output was the
  caller's unmodified zeros), with inertia data from the SPAWorkbench
  Inertia object (Measurable.GetInertia does not exist); mass from the
  CATIA material is reported. The bounding box is computed from a vertex
  sweep (Measurable.GetBoundingBox does not exist in any V5 release) and
  states its exactness. Pocket honors an explicitly requested direction
  instead of silently flipping it. Arc sweeps crossing 0 degrees are
  normalized. HSO selection and sketch state are cleaned up on all error
  paths.
- **`catia_measure_distance` can now target faces and edges**: topology
  resolves via the final shape's HSO enumeration and the selection's
  Reference property (`CreateReferenceFromObject` rejects HSO topology
  cells, field-verified E_INVALIDARG). Awaiting live field confirmation.
- **`catia_sketch_constraint` never worked**: it passed raw geometry elements
  where the API requires Reference objects (DISP_E_TYPEMISMATCH on every
  call), and most CatConstraintType enum codes were wrong (only tangent was
  correct). Both fixed; constraint names are now returned for verification.
  Root-caused and validated on live CATIA by a V5R20 field test campaign.
- **`catia_sketch_arc` called a method that does not exist**: Factory2D has
  no CreateArc in any V5 release. Arcs are now created as open circles via
  CreateCircle with start/end parameters (field-validated fix).
- **`catia_pocket` could report success while removing no material**: the cut
  side was never established. Orientation is now set explicitly, the body
  volume is measured before/after, the direction is flipped automatically
  when nothing was removed, and the result message states the measured
  effect (or FEATURE_NO_EFFECT honestly). Field-validated: 10x10x5 pocket
  removes exactly 500 mm3.
- **`catia_close_sketch` lost track of open sketches across server
  restarts**: it now re-adopts the document's in-work sketch instead of
  failing while CATIA visibly holds a sketch open.
- Missing COM APIs now return a clear `UNSUPPORTED_CAPABILITY` message
  naming the likely causes instead of a raw AttributeError. Field testing
  on V5R20 identified a stale pywin32 `gen_py` cache as the most common
  cause (methods that exist stop resolving); the error message, the
  diagnostics notes and a new Troubleshooting entry now point to clearing
  it first. V5R20 is confirmed running the full core workflow (part,
  sketch, pad) once the cache is cleared.
- Measurement tools obtain SPAWorkbench from the active document first:
  `GetWorkbench` is a Document method in the V5 automation model, not an
  Application method.

## [0.2.1] — 2026-10-02

### Fixed
- **All measurement tools returned MKS values mislabeled as mm**: CATIA V5's
  SPAWorkbench Measurable API returns meters/m2/m3 regardless of display
  units, so `catia_get_inertia`, `catia_get_bounding_box` and
  `catia_measure_distance` were off by factors of 1 000 to 1 000 000 000
  (volume), and the derived mass was wrong by 1e9. All measurement results
  are now converted to mm-based units at the server boundary; the inertia
  matrix is explicitly labeled `inertia_matrix_kg_m2`. Feature creation
  (pads, sketches, holes) was always genuinely in mm and is unchanged.
  Reported by a user via LinkedIn after real-model testing.

## [0.2.0] — 2026-08-20

### Added
- **Generative Shape Design (GSD) module** — 24 new wireframe/surface tools
  (geometrical sets, 3D points/lines/planes/splines/circles, multi-sections
  surface, sweep, extrude, revolve, fill, blend, offset, join, split, trim,
  symmetry, ThickSurface/CloseSurface), bringing the server to **78 tools**.
  Contributed by @gaoflow in #4, runtime-tested against a live CATIA V5
  instance (30/30 smoke tests).
- GSD smoke test script (`scripts/gsd_smoke_test.py`).
- CI workflow running the offline test suite on Windows (Python 3.10/3.12).

### Fixed
- **All 14 Part Design tools raised `AttributeError`**: `Body` has no
  `ShapeFactory` in the CATIA V5 automation model — now uses
  `part.ShapeFactory`. Reported in #1 by @wuqing8577-netizen, fixed via #4
  (also proposed in #2 by @amirhossein199741).
- `Application.ActiveEditor` does not exist in CATIA V5 — view refresh,
  screenshot, set-view and fit-all now go through `ActiveWindow.ActiveViewer`
  (#4).
- Screenshots: CATIA V5 cannot capture PNG; the format is now chosen from the
  file extension (JPEG/BMP/TIFF) with a JPEG fallback for `.png` paths (#4).
- `pip install -e .` failed: invalid `build-backend` replaced with
  `setuptools.build_meta` (#4, also proposed in #2 and #5).
- Log file is written next to the package instead of the process working
  directory (which is `System32` when launched by Claude Desktop) (#4).
- `catia_new_part` / `catia_new_product` no longer crash when CATIA rejects
  the requested name (read-only `Part.Name` on some versions); the actual
  outcome is reported honestly. Contributed by @ewhenbula-svg in #5.
- **mcp SDK pinned to `<2`**: mcp 2.0.0 removed the low-level
  `Server.list_tools`/`call_tool` decorator API, breaking the server at
  startup on fresh installs.

## [0.1.0] — 2026-02-25

Initial release: 54 tools covering documents, 2D sketching, Part Design,
assembly, measurement, export and view control over CATIA V5 COM automation.
