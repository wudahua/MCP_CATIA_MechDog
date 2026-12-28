# CrossCAD-IR L3 Evidence Provenance (`benchmarks/crosscad_evidence/`)

This directory holds **frozen Phase 4 historical artifacts** captured live on
CATIA V5-6R2020 (B30 SP0) before `crosscad-ir@v1.2.1` was released:

- `evidence/*.json` (**13 files**): `crosscad-evidence/1` records generated
  during Phase 4 / BR-03 verification with `MCP_CATIA_MechDog 1.1.0` / `1.3.0`
  and **`crosscad_ir 1.2.0`** (`target.crosscad_ir_package == "1.2.0"`). All 13
  records remain valid `PASS_CORE_STRICT` historical records and are verified
  unconditionally against the bundled `crosscad-evidence.schema.json` and
  `DEFAULT_CORE_TOLERANCES` in offline tests; when an external `CrossCAD-IR`
  checkout is available, `verify_dir()` also re-checks every `fixture_sha256`.
- `catia_b30_noise_calibration.json`: Empirical 3-sigma repeatability noise
  floors measured on CATIA B30 SP0 with `crosscad_ir 1.2.0`.

## Where newer `crosscad-ir >= 1.2.1` L3 evidence lives

All subsequent live `final_reload` L3 evidence (SolidWorks and Creo part and
assembly handoff replays, including PR #38 `assembly_metrics` records) is
archived directly in the upstream contract repository:

- <https://github.com/wudahua/CrossCAD-IR/tree/main/evidence/catia>
