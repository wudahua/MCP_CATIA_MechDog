# Industrial E2E Plan Examples

Ready-to-run, locale-independent `catia_run_plan` templates using `$<step_id>.data.*`
references (no hardcoded `Pad.1` / `凸台.1` / `Sketch.1` / `草图.1` names). Every
example validates measured geometry (volume, and COG/topology where pinned) right
inside the plan.

## Catalog

| File | Part | Analytic Volume (mm³) | Key Features |
| --- | --- | ---: | --- |
| [`01_motor_flange.json`](01_motor_flange.json) | NEMA-17 Motor Flange | `8,110.184` | `42×42×6 mm` base plate, `Ø22 mm` central bore, 4× `Ø3.2 mm` mounting holes at `(±15.5, ±15.5)` |
| [`02_l_bracket_with_mount_holes.json`](02_l_bracket_with_mount_holes.json) | L-Bracket with Corner Boss & Mount Holes | `31,402.690` | `60×60×10 mm` L-profile, `26×26×18 mm` corner boss, 2× `Ø8 mm` through holes at `(45,15)` & `(15,45)` |
| [`03_stepped_bearing_housing.json`](03_stepped_bearing_housing.json) | Stepped Bearing Housing | `30,336.224` | `Ø60×8 mm` flange, `Ø36×24 mm` stepped sleeve, `Ø20 mm` central bore, 4× `Ø6.4 mm` bolt holes at `R24 mm` |

## Run via MCP client

Open a new CATIA part, then call `catia_run_plan`:

```json
{
  "plan_file": "<path-to-repo>/examples/01_motor_flange.json",
  "auto_save": false
}
```

## Run via CLI helper (`scripts/run_example.py`)

```powershell
# List available examples (offline)
python scripts/run_example.py --list

# Build and verify an example on a running CATIA V5 instance
python scripts/run_example.py examples/01_motor_flange.json

# Optional: save .CATPart and capture a clean screenshot
python scripts/run_example.py examples/01_motor_flange.json --save out/flange.CATPart --screenshot out/flange.png
```

## Multi-part assembly E2E example

| File | Scenario | Checks |
| --- | --- | --- |
| [`04_assembly_align_and_audit.py`](04_assembly_align_and_audit.py) | L-bracket + cylindrical pin in `.CATProduct` | Eliminates AABB false positive in notch (`CLEAR`), detects `TRUE_INTERFERENCE` in wall using cached STL meshes (`mesh_cache.hits >= 2`), writes Markdown audit report |
| [`05_universal_joint_full_assembly.py`](05_universal_joint_full_assembly.py) | Full 6-part, 19-instance Cross Joint (`十字接头万向节`) | Rebuilds `P01`–`P06` + places `I001`–`I019` (7.248° working angle), verifies SW volume `279,162.0 mm³`, area `78,682.7 mm²`, COG `(6.798, 53.155, 39.394) mm`, and exports two-stage narrow-phase audit report |
| [`06_five_flower_mechanism_assembly.py`](06_five_flower_mechanism_assembly.py) | Full 5-part, 13-instance Five-Flower Mechanism (`5花开合机构`) | Rebuilds `P01`–`P05` + places `I001`–`I013`, verifies SW volume `1,520.573 mm³`, COG `(-0.0092, -0.1021, 0.4132) mm`, and exports Sweep-and-Prune + BVH + `NOMINAL_FIT` narrow-phase audit report & BOM CSV |
| [`07_inline4_engine_assembly.py`](07_inline4_engine_assembly.py) | Full 6-part, 29-instance Inline-4 Engine (`直列四缸发动机曲柄活塞机构`) | Rebuilds `P01`–`P06` + places `c1`–`c29` via column-major `transform_13` (`translation_unit="m"`), verifies SW total volume `5,176,860.96 mm³`, runs BVH-accelerated narrow-phase audit across 406 pairs, exports Markdown/BOM CSV/JSON, and captures tree-free render |
| [`08_mechdog_assembly.py`](08_mechdog_assembly.py) + [`mechdog_ir_replayer.py`](mechdog_ir_replayer.py) | Namesake 21-part, 77-instance MechDog (`小小机器狗`) | Compiles Appendix R Feature Graph IR (`mechdog-txt-exact-ir/1.0`) for `P01`–`P21`, composes nested `A01` (`HC-SR04`, 14 inst) + `A02` (`AssemX`, 63 inst) row-major transforms into 77 leaves, verifies `V=589,637.217 mm³` & `COG=(-8.3702, -27.8193, 43.9873) mm`, runs 2,926-pair BVH audit, colorizes, and captures tree-free hero render |
| [`09_involute_gear_pair_and_pump.py`](09_involute_gear_pair_and_pump.py) | Meshing involute spur gear pair (`catia_sketch_gear`) | Builds P07-spec gears (`m=2.5, z=14, α=20°, backlash=0.08 mm, Ø12 bore + 4×1.8 keyway`), 2× `Ø12×44` shafts, and baseplate at exact `a=35.000 mm`, runs BVH audit (`0` gear-to-gear interference, `0.0819 mm` clearance), colorizes, and captures tree-free render |
| [`10_stewart_platform_assembly.py`](10_stewart_platform_assembly.py) + [`stewart_ir_replayer.py`](stewart_ir_replayer.py) | Flagship 11-part, 170-leaf-instance H-845 Stewart Platform (`斯图尔特机器人平台`) | Parses Appendix Z (`STEWART-TXT-REBUILD-LEDGER/1.0`) for `P01`–`P11` (incl. `P04` splines, `P07` 769-face/188-hole baseplate at `ΔV=+0.005%`), builds nested `SW_A01_PinAssembly` (5 inst, `ΔV=+0.000%`) + root `SW_A02_StewartPlatform` (74 top-level = 170 leaves, `ΔV=-1.7755%`), runs 14,365-pair BVH audit (`408` AABB FPs eliminated, `139` nominal fits), colorizes recursively, and captures tree-free hero render |
| [`11_gear_pump_assembly.py`](11_gear_pump_assembly.py) | Full 11-part, 18-instance Single-Stage Gear Pump (`简易单级齿轮泵 v6`) | Rebuilds `P01`–`P11` (`P01` `192,408.20 mm³`, `ΔV=+0.448%`; `P03`/`P08`/`P09` `0.00 mm³` analytic match; `P07` 14-tooth gear), places `I001`–`I018`, runs BVH audit (`9` true / `11` nominal / `25` AABB FPs eliminated), `0°/9°/18°` meshing sweep, `v1.15.0` L4 gland-compression offset edit (`-83.236 → -81.236 → -85.236 mm`, `['translation_z']`, `reset_err=0.0 mm`), and captures isometric render |
| [`12_def_gearbox_differential.py`](12_def_gearbox_differential.py) + [`def_gearbox_replayer.py`](def_gearbox_replayer.py) | Full 8-part, 7-instance Def Gearbox Differential (`Def Gearbox差速器 v1.3`) | Parses Appendix I JSON (zero hand-transcribed geometry), rebuilds `Part1`–`Part7` (`ΔV`: `0.00%` to `+0.77%`) + lofted 13-tooth bevel gears `gear1`–`gear3` (incl. 22-lobe bore & 15 hub slots), places `I001`–`I007` (`V=288,159.04 mm³`, `ΔV=+2.89%`), runs BVH audit, `0°/10°/20°` bevel-gear sweep, `v1.15.0` L4 `MATE08` edit (`1.0 → 2.0 → 0.5 mm`, `['translation_x']`, `reset_err=0.0 mm`), and captures isometric render |
| [`13_strandbeest_mechanism_assembly.py`](13_strandbeest_mechanism_assembly.py) | Full 12-part, 80-instance Strandbeest Mechanism (`风力仿生兽机构 v1.2`, modeling-only) | Rebuilds `P01`–`P12` natively on B30 SP0 (9/12 rigid parts `ΔV=-0.0000%`, incl. `M Rotor` `4,015,287.43 mm³`, `EBD` `4,464,429.43 mm³`, `IGH` `+0.0001%`, `Fixed Linkage AL` `-0.1845%` with `R5` fallback, twisted v1.2 `Fan` untrimmed loft `138,628.67 mm²` vs `138,629.77 mm²`), places 80 right-handed instances (`V=160,978,943.41 mm³`, `ΔV=+0.0354%`, `COG=[314.6626, -212.5467, -5.46] mm`); no audit/kinematics/L4/screenshots |
| [`14_hydraulic_cylinder_assembly.py`](14_hydraulic_cylinder_assembly.py) | Full 9-part Hydraulic Cylinder (`液压缸 v2.5`, modeling-only) | Rebuilds `P01`–`P09` via explicit `Plane3Points` + midpoint symmetric pads/pockets (`P01`–`P05` `\|ΔV\|≤0.0001%`, `P06` `+0.2661%`, `P07` `+0.0019%`, `P08` `-0.4164%`, `P09` `+0.0119%`), assembles `.CATProduct` via column-major `SetComponents` (`V=5,780,022.52 mm³`, `ΔV=-0.0082%`, `COG=[-0.379, 0.0319, 324.7278] mm`, `dCG=0.2608 mm`, 12-bolt-hole coaxial err `0.00938°`); no audit/kinematics/L4/screenshots |
| [`15_curved_sunglasses_assembly.py`](15_curved_sunglasses_assembly.py) | Full 3-body Sport Glasses (`贴合式镜框太阳眼镜 v1.4`, modeling-only) | Evaluates exact De Boor cubic B-splines (`B03`/`B04`/`B06`/`B08`/`B10`) for GSD sweep (`F01=5,351.16 mm²`), trim (`orient=-1/+1`), symmetric thick surfaces, temple extrude (`F08=14,168.09 mm²`), intersect/add & mirror into 3 bodies (`P01_Frame=23,774.50 mm³` `-0.1888%`, `P02_Right_Lens=3,498.62 mm³` `-0.0211%`, `P03_Left_Lens=3,498.62 mm³` `+0.0054%`; total `30,771.73 mm³`, `ΔV=-0.1477%`, `18.61 s`); no audit/kinematics/L4/screenshots |

```powershell
python examples/04_assembly_align_and_audit.py --info
python examples/04_assembly_align_and_audit.py --report out/assembly_audit.md
python examples/05_universal_joint_full_assembly.py --info
python examples/05_universal_joint_full_assembly.py --report out/uj_audit.md --bom-csv out/uj_bom.csv --json out/uj_summary.json
python examples/06_five_flower_mechanism_assembly.py --info
python examples/06_five_flower_mechanism_assembly.py --colorize --screenshot docs/images/five_flower_13inst_iso.jpg --report out/ff_audit.md --bom-csv out/ff_bom.csv --json out/ff_summary.json
python examples/07_inline4_engine_assembly.py --info
python examples/07_inline4_engine_assembly.py --colorize --screenshot docs/images/inline4_engine_29inst_iso.jpg --report out/i4_audit.md --bom-csv out/i4_bom.csv --json out/i4_summary.json
python examples/08_mechdog_assembly.py --info
python examples/08_mechdog_assembly.py --save-dir out/mechdog_parts --reuse-parts --colorize --screenshot docs/images/mechdog_77inst_iso.jpg --report out/md_audit.md --bom-csv out/md_bom.csv --json out/md_summary.json
python examples/09_involute_gear_pair_and_pump.py --info
python examples/09_involute_gear_pair_and_pump.py --screenshot docs/images/involute_gear_pair_iso.jpg --report out/gp_audit.md --bom-csv out/gp_bom.csv --json out/gp_summary.json
python examples/10_stewart_platform_assembly.py --info
python examples/10_stewart_platform_assembly.py --save-dir out/stewart_parts --reuse-parts --colorize --screenshot docs/images/stewart_platform_170inst_iso.jpg --report out/stewart_audit.md --json out/stewart_summary.json
python examples/11_gear_pump_assembly.py --info
python examples/11_gear_pump_assembly.py --save-dir out/gp6_parts --colorize --stroke-check --screenshot docs/images/gear_pump_18inst_iso.jpg --report out/gp6_audit.md --bom-csv out/gp6_bom.csv --json out/gp6_summary.json
python examples/12_def_gearbox_differential.py --info
python examples/12_def_gearbox_differential.py --save-dir out/dg_parts --colorize --stroke-check --screenshot docs/images/def_gearbox_7inst_iso.jpg --report out/dg_audit.md --bom-csv out/dg_bom.csv --json out/dg_summary.json
python examples/13_strandbeest_mechanism_assembly.py --out-dir out/strandbeest
python examples/14_hydraulic_cylinder_assembly.py --out-dir out/hydraulic_cylinder
python examples/15_curved_sunglasses_assembly.py --out-dir out/sunglasses
```
