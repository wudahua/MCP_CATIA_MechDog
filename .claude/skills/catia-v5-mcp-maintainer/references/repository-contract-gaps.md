# Repository Contract Gaps

> **Status update (2026-12-27, v0.10.0)**: This document originally recorded upstream baseline gaps before the fork hardening series. Current baseline: **169 public tools across 14 modules**, **0 bare tools** (`BASELINE = frozenset()`), **5 split tool subpackages** (`part_design/`, `gsd/`, `measurement/`, `sketcher/`, `assembly/` — zero files >3,500 lines), canonical **face/edge fingerprints & `@alias` reuse** (`catia_resolve_face`, `catia_resolve_edge`), explicit **session-health state machine**, enhanced `catia-mcp doctor` / `init`, two-stage exact **assembly interference audit** with session STL mesh cache & visual closeup diagnosis (`catia_assembly_audit`), pure-math involute gear generator (`catia_sketch_gear`), and **industrial E2E examples** (`examples/`). Entries below are annotated as **Closed** (implemented and tested) or **Remaining** (still open).

This file records baseline schema/implementation gaps that materially affect the production contract. Revalidate the relevant entry against source and tests before changing the associated tool. These entries describe this MCP implementation baseline, not CATIA V5 as a product.

## Session execution

### Shared synchronous COM path — **Closed** (STA worker + Dialog Guard + Session Health)

- Dedicated single STA worker thread (`ThreadPoolExecutor(max_workers=1, thread_name_prefix="catia-sta")`) owns COM initialization, tool execution, and cleanup.
- PID-scoped `#32770` dialog watchdog (`catia_mcp/dialogs.py`) and subprocess isolation for high-risk file-prompt calls (`catia_mcp/guard.py`).
- Explicit session-health state machine (`disconnected` / `healthy` / `degraded` / `reconnecting`) in `catia_mcp/connection.py` with automatic COM disconnect detection (`COM_DISCONNECTED`), stale handle clearing, recovery counters, and read-only exposure in `catia_server_info` / `catia_diagnose`.
- **Remaining**: native in-process COM-call cancellation for non-allowlisted `CATDlgDialog` panels.

### Text-oriented result surface — **Closed**

- **Closed**: All **169/169** public tools return the unified `operation_result` / `success_result` envelope (`ok/code/operation_id/tool/message/data/effects/diagnostics/warnings/recovery`), enforced by two permanent zero-baseline AST guards (`tests/test_argument_envelopes.py` and `tests/test_server_gate_offline_tools_2026_12_12.py` with `BASELINE = frozenset()`).
- Internal chained callers unwrap via `catia_mcp.results.envelope_message(...)`. High-frequency mutating and export tools populate additive structured `data` fields (`feature_name`, `sketch_name`, `volume_before_mm3`, `volume_after_mm3`, `delta_volume_mm3`, `size_bytes`/`bytes`, `width_px`/`height_px`, camera readback angles, `instances`/`component`).
- Hidden bare-string branches on `catia_chamfer` (anchor path) and `catia_set_visibility` (component path) are wrapped in `success_result`.

## Part Design schema/implementation gaps

### `catia_hole` — **Closed (B30)**

Threading mode (`CatHoleThreadingMode` 0=threaded / 1=smooth) is verified from the COM type library and set explicitly. Note: on B32 (V5-6R2022), `threaded=true` returns `FEATURE_INCOMPLETE` and rolls back.

### `catia_fillet` / `catia_chamfer` — **Closed (fingerprint + overcut rollback)**

Edges use geometry fingerprints (`L<len>|<parent faces>`, `1e-4 mm` length tolerance since v0.3.203), report `PARTIAL_EDGES_FAILED` on missing edges, and roll back overcuts >3x analytic budget (`FILLET_OVERCUT`).

### `catia_shell` / `catia_draft` / `catia_thickness` / `catia_mirror` — **Partially Closed**

Volume verification and body-mirror guards (`allow_body_mirror`) are enforced; exact cross-session BRep tokens remain **Remaining**.

### Patterns — **Closed**

Direction slot tables and sign conventions for `AddNewRectPattern` were verified by endpoint measurements on B30 (not just delta length).

## Topology query surface — **Closed**

- `catia_list_edges`, `catia_list_faces`, `catia_measure_topology` (stripping `Selection_Wire*` wireframe cells via localized `topo_search.py`), `catia_face_loops`, and `catia_get_extreme_point` (tip-feature reference + STL mesh cross-check).
- **Remaining**: cross-session persistent edge/face handles (CATIA V5 regenerates `Face.N`/`Edge.N` ordering across rebuilds).

## Sketch support — **Closed (session-scoped)**

Supports origin planes, offset planes, datum planes by name, and frame planes with recorded H/V/normal vectors and world origin echo.

## Assembly constraint references — **Verified Environment Limit (Refused upfront)**

On B30 and B32, `AddMonoEltCst` and `AddBiEltCst` fail with `E_FAIL` and `Product.Connections('CATIAConstraints')` raises. The four constraint tools refuse upfront and `catia_probe_assembly_constraints` reports `ENVIRONMENT_LIMITED`; placement uses `catia_set_component_transform`, `catia_relative_placement`, and `catia_freeze_assembly` (including `file_path_map` broken-link repair).

## View/screenshot — **Partially Closed**

`catia_set_view` enforces parallel projection by default, validates readback by angle (with one automatic retry on mismatch), and `catia_screenshot(clean=true)` hides sketches/sets temporarily. **Remaining**: hiding spec tree/axes/grid via automation has no known working COM API.

## Reliability primitives status

- **Closed**: structured success and failure envelopes (169/169 tools, `bare_tools = 0`, permanent zero-baseline AST guards) and typed errors; dedicated serialized STA worker; explicit session-health state machine (`COM_DISCONNECTED`); modal-dialog watchdog + high-risk subprocess guard; per-mutation volume/area verification & fillet overcut rollback; localized topology search; canonical face/edge fingerprints (`catia_resolve_face`, `catia_resolve_edge`); two-stage AABB + triangle-mesh assembly interference audit (`catia_assembly_audit`); `catia_run_plan` `$<step_id>.data.*` step output references; `catia_solve_alignment` pure-math rigid alignment solver (offline & live); `--profile` toolset trimming; 18-scenario live B30 `scripts/golden_suite.py`; `catia-mcp init` / `doctor --write-config`.
- **Remaining**: optional native CAA/BRep bridge (persistent cross-session topological entity IDs without geometric matching). (Optional session sidecar persistence including `face_aliases` is implemented behind `CATIA_MCP_SIDECAR=1`.)
