# MCP_CATIA_MechDog 1.22.0

![version](https://img.shields.io/badge/version-1.22.0-blue) ![license](https://img.shields.io/badge/license-MIT-green) ![platform](https://img.shields.io/badge/platform-Windows%20x64-lightgrey) ![python](https://img.shields.io/badge/python-3.10%2B-blue) ![CATIA](https://img.shields.io/badge/CATIA-V5%20R30%20(B30)-orange) ![MCP](https://img.shields.io/badge/MCP-stdio%20%7C%20http-purple)

当前正式版 **1.22.0**（2027-01-01 MINOR，公开工具 **177** / 14 组，`core`: **84**，全仓 **0 bare tools**、**全仓零 ≥2,900 行单文件**，最长 `planner.py` **2,869** 行）：升锁 **`crosscad-ir @ v1.4.3`**，落地 **Phase 8 Step 8.3 草图设计意图层**（消费端应用与漂移护栏 + 逆向约束/尺寸提取 + `verify_export(strict_intent=True)` 门禁，实机 `8Bar_Elevator_joint_arm_big` 原位改参 `D_hole_pitch: 120 → 150 mm` 精确 `ΔV = +9,000.0 mm³`）；同步修复 `8Bar_Elevator` R32 SP6 与 `v1.21.0` 验收两份反馈（`fillet` 切线传播双向透传、装配 `component.fixed=true` stage-0 `fix`、`coincident(circle, circle)` 升级 `concentric` + 圆柱轴向径向匹配、保守网格包围盒诚实返回 `UNKNOWN`、`HybridShapeExtrude` B30 实测有符号跨度、`"iso"` 视角别名与 `_crosscad_paths.py` 统一跳过）。[变更日志](CHANGELOG.md) · [GitHub Release](https://github.com/wudahua/MCP_CATIA_MechDog/releases/tag/v1.22.0)

> **3 分钟开箱**：`catia-mcp init --client workbuddy --profile solid`（或 `cursor` / `claude`，可先加 `--dry-run` 预览）；外部 STEP 一键体检：`catia-mcp audit-step model.stp --output-dir audit_out`；示例运行：`python scripts/run_example.py --list`；评测集：`python benchmarks/run_benchmark.py --list`。

> 让 AI 客户端通过 MCP，直接在 CATIA V5 里建**原生可编辑的实体特征**——不是导出死网格，也不是脚本录屏；每一个切断都量过体积，量不到就明说 `UNVERIFIED`。

**MCP_CATIA_MechDog** 是由 **[机械狗社区](https://mechdog.cn/about.html)** 发起并开源的本地 MCP 服务（stdio，可选 HTTP）。它把 CATIA V5 官方 **COM Automation** 封装成标准工具（当前 **177 个工具**，14 组），让 **WorkBuddy、Claude Desktop、Cursor** 等 AI 客户端直接听懂你的自然语言，在本机 CATIA V5 中生成带草图、尺寸、约束与特征树的 `.CATPart` / `.CATProduct`，保存到磁盘，并把体积、面积、重心、面/边/顶点数读回来核对。

本仓库是 [daiemon12/catia-v5-mcp-server](https://github.com/daiemon12/catia-v5-mcp-server)（MIT，Adam M'HAMDI）的 **lite fork**：只保留「按书面规格把实体建出来、并且自己验证」这一条主线，只做加法与修补，不重写 COM 层；上游注释里那些实机验证过的坑，是本项目最大的资产。当前 177 个工具 = 上游 98 + 本 fork 增补 79（知识工程、工程图与蓝图、诊断与计划、纯数学位姿对齐求解、纯数学渐开线齿轮生成、B30/B32 实测可用的 9 类装配约束、变半径圆角 `catia_var_fillet`、筋特征 `catia_stiffener`、CrossCAD-IR Profile 1.4.0（包 v1.4.2，官方 L0–L4 ✅）双向闭环 `catia_execute_ir`/`catia_export_ir`（含草图曲线、抽壳、扫掠、切割、多截面、筋与多体布尔）、跨重建面/边指纹解析、二阶段装配干涉体检与红蓝视觉诊断、6-DOF 探针 `catia_probe_assembly_dofs`、L4 只读发现 `catia_inspect_editable_parameters` 与守卫改参 `catia_l4_edit_parameter` 等）。

- **适合**：重复性参数化建模、按图纸/规格批量出零件、AI 驱动的「草图 → 实体/曲面 → 孔/圆角 → 装配 → 工程图」工作流、接管已有模型继续改、需要数值验收的自动化建模。
- **不适合**：高度依赖手工交互的复杂自由曲面造型、需要 CATIA 专业模块完整封装的工作、没有真实 CATIA V5 与许可的「纯云端建模」。

---

## 核心亮点

- **原生可编辑特征树**：直接调用 CATIA V5 官方 COM Automation 创建草图、凸台、凹槽、旋转体/旋转槽、孔、圆角、倒角、阵列、镜像、抽壳、多截面实体，以及 GSD 线框与曲面、`catia_helix` 螺旋线、`catia_sweep_cut` 扫掠切除、装配与工程图；生成的是带特征树的原生模型，在 CATIA 里可随时二次编辑。
- **建模即校验**：`pad` / `pocket` / `hole` / `shaft` / `groove` / `circ_pattern` 每次都在回执里报运行前后的体积，静默失效的特征当场可见；装配的 `catia_get_inertia` 递归聚合子件体积、面积与世界重心（9 件装配实测 0.009 mm），并展开子装配给出 `complete` / `incomplete_because`。
- **边有指纹，不是索引**：`catia_list_edges` 返回 `L17.6112|Pad.6;2|Sketch.7;2`，`fillet` / `chamfer` 在调用时解析它，多圆角脚本扛得住自己后续的编辑；圆角/倒角漏掉具名边时返回 `PARTIAL_EDGES_FAILED` 并列出成功与拒绝两组。
- **切多了会自己退回来**：圆角/倒角建完立刻读体积，与边长能支撑的解析预算比对，超过 3 倍就回滚、逐条点名并回 `FILLET_OVERCUT`；确实要切整条链才传 `allow_overcut=true`，回执里的 `chain_mm` 会说明它走了多长。
- **草图可回改，删特征不丢草图**：`catia_sketch_edit` 重开已关闭的草图，`catia_sketch_delete_element` 删掉画错的一条，零件随之重建；`catia_delete_feature` 快照并重建被级联删除的草图；`catia_sketch_copy` 把轮廓复述到另一个平面，`catia_sketch_strokes` 一次画完整个字形轮廓。
- **量不到就说量不到**：超范围、超能力或读数失败时，回执以 `UNVERIFIED:` 开头并说明哪一项测量失败，不会把失败写成成功；**装配约束已于 B30 SP0 / B32 SP6 实测彻底打通**（`CreateReferenceFromName` + 正确类型码），`catia_add_assembly_constraint` 支持 9 类约束与嵌套子装配，`catia_probe_assembly_constraints` 一次调用给出本机判定。
- **纯本地可控、离线可测**：所有几何计算均在本机 CATIA 进程内完成，不上传模型文件、不改动 CATIA 安装目录；**3,300+ 个离线测试**不需要 CATIA，缺失可选外部夹具时显式 `skip` 而不静默空过。

---

## 实机建模展示

以下截图均由本服务在本机 **CATIA V5-6R2020 (B30)** 上从自然语言规格自动重建、按零件着色并实机采集（完整复现脚本见 [`examples/`](examples/)）：

<p align="center">
  <img src="docs/images/mechdog_77inst_iso.jpg" width="840" alt="小小机器狗 21 种零件 77 实例原生 CATIA V5 总装">
  <br>
  <em><b>《小小机器狗》MechDog（21 种零件 / 77 叶实例 / 嵌套 HC-SR04 超声波子装配）</b> — 原生 CATIA V5-6R2020 (B30) 构建与无树渲染；<code>V=593,060.35 mm³ (+0.5805%)</code> · <code>A=+0.0849%</code> · <code>COG err=0.4245 mm</code> · 2,926 对 BVH 消除 136 处假阳性</em>
</p>

<p align="center">
  <img src="docs/images/stewart_platform_170inst_iso.jpg" width="840" alt="斯图尔特六自由度并联机器人平台 11 种零件 170 叶实例原生 CATIA V5 总装">
  <br>
  <em><b>《斯图尔特六自由度并联机器人平台》H-845（11 种零件 / 嵌套 Pin Assembly / 170 叶实例）</b> — 769 面底板 <code>ΔV=+0.005%</code> · 嵌套子装配 <code>ΔV=+0.000%</code> · 整机 <code>V=40,174,265.5 mm³ (-1.7755%)</code> · 14,365 对 BVH 消除 408 处 AABB 假阳性、检出 139 处名义配合（<code>444.21s</code>）</em>
</p>

| 《直列四缸发动机》（6 件 29 实例） | 《十字接头万向节》（6 件 19 实例） | 《5花开合机构》（5 件 13 实例） |
| :---: | :---: | :---: |
| <img src="docs/images/inline4_engine_29inst_iso.jpg" width="280" alt="直列四缸发动机 29 实例总装"> | <img src="docs/images/universal_joint_19inst_iso.jpg" width="280" alt="十字接头万向节 19 实例总装"> | <img src="docs/images/five_flower_13inst_iso.jpg" width="280" alt="5花开合机构 13 实例总装"> |
| 589 mm 曲轴（`+0.0001%`）+ 4 活塞/12 环/4 连杆；`V=5,162,877.54 mm³`（`ΔV=-0.2701%`）；冷启动审计 **`11.01s`**（缓存 `6/6`） | 含 `7.248°` 工作摆角；`V=279,131.14 mm³`（`ΔV=-0.0111%`），质心误差 **`0.0000 mm`**；冷启动审计 **`6.81s`** | `V=1,520.5726 mm³`（`ΔV=-0.0000%`），质心误差 **`0.00534 mm`**；BVH 窄相 **`1.63s`**，消除 `30` 处 AABB 假阳性、`15` 配合 / `6` 真干涉 |

| 渐开线直齿轮副（`catia_sketch_gear`） | 干涉对红蓝视觉诊断（`interference_closeup_dir`） |
| :---: | :---: |
| <img src="docs/images/involute_gear_pair_iso.jpg" width="420" alt="渐开线直齿轮副 5 实例啮合总装"> | <img src="docs/images/interference_closeup_crossjoint.jpg" width="420" alt="十字接头万向节 P03 干涉对红蓝隔离特写"> |
| `m=2.5, z=14, α=20°, a=35.000 mm` + `4×1.8` 键槽；齿间**零干涉**、间隙 **`0.0819 mm`**（精准匹配 `0.08 mm` 设计侧隙）；审计 **`1.16s`**（缓存 `3/3`） | 自动隔离 Top-K 真干涉对（`UJ_P03_Shaft.2` 红 `#E53935` vs `UJ_P03_Shaft.4` 蓝 `#1E88E5`，穿透 `4.5764 mm`），截图后 `finally` 完整恢复显隐与颜色 |

| 《简易单级齿轮泵 v6》（11 件 18 实例 + L4 行程） | 《Def Gearbox 差速器 v1.3》（8 件 7 实例 + L4 行程） |
| :---: | :---: |
| <img src="docs/images/gear_pump_18inst_iso.jpg" width="420" alt="简易单级齿轮泵 v6 18 实例总装"> | <img src="docs/images/def_gearbox_7inst_iso.jpg" width="420" alt="Def Gearbox 差速器 v1.3 7 实例总装"> |
| `P01` `192,408.20 mm³`（`ΔV=+0.448%`），`P03`/`P08`/`P09` 解析误差 **`0.00 mm³`**；BVH 消除 `25` 假阳性、`11` 配合 / `9` 真干涉；`0°/9°/18°` 啮合扫查 + `v1.15.0` 压盖 L4 行程 **`-83.236 → -81.236 → -85.236 mm`**（`translation_z`，复位误差 **`0.0 mm`**） | 附录 I 零手抄直解：`Part1`–`Part7` 全部 **`ΔV ≤ 0.77%`**（`Part7` **`0.00%`**），`gear1`–`gear3` 13 齿锥齿轮放样切除 + 22 瓣孔 + 15 槽；整机 `V=288,159.04 mm³`（`ΔV=+2.89%`）；`0°/10°/20°` 扫查 + `MATE08` L4 **`1.0 → 2.0 → 0.5 mm`**（`translation_x`，复位误差 **`0.0 mm`**） |

---

## 能力一览

| 模块 | 工具数 | 支持能力与代表工具 |
| --- | ---: | --- |
| Document | 12 | 新建 / 打开 / 保存 / 关闭 / 激活 / 列举、`catia_save_as_copy`；保存遇模态框自动重试 |
| Sketcher | 20 | 线、矩形、圆、椭圆、圆弧、轮廓、样条（含控制点 B 样条）、约束与尺寸；`catia_sketch_edit` 重开草图、`catia_sketch_delete_element` 删单元素、`catia_sketch_copy` 轮廓复述、`catia_sketch_strokes` 整字绘制、**`catia_sketch_gear`** 纯数学渐开线直齿轮 |
| Part Design | 34 | 凸台、凹槽、旋转槽、旋转体、孔、圆角、变半径圆角、倒角、阵列、镜像、抽壳、多截面实体、**筋特征（`catia_stiffener`）**、多体；`catia_resolve_face` / `catia_resolve_edge` 跨重建指纹解析；漏边返回 `PARTIAL_EDGES_FAILED` |
| Generative Shape Design | 43 | 线框与曲面、提取、边界、缝合、曲面圆角、脊线、旋转/平移/环形阵列、法向与角度平面、旋转曲面与封闭、`catia_surface_engrave`、`catia_solid_tube`、`catia_gsd_splines`、`catia_solid_sweep_variable`、`catia_measure_deviation`、`catia_surface_probe`、**`catia_helix`**（螺旋线）、**`catia_sweep_cut`**（闭合轮廓沿导引线扫掠并布尔切除） |
| Assembly | 20 | 新建、加件、列举、组件位姿读写（两种矩阵约定互报偏差与正交性）、**`catia_add_assembly_constraint`**（B30/B32 实测 9 类约束 + 嵌套子装配 + 角度反向告警）、**`catia_probe_assembly_dofs`**（6-DOF 实机扰动探针，支持嵌套子装配与无损还原）、`catia_relative_placement` 跨实例坐标换算、`catia_solve_alignment` 声明式几何对齐位姿求解、`catia_assembly_audit` BOM/总质量/重心/BVH 间隙体检与红蓝干涉特写、`catia_freeze_assembly` 位姿快照/回填、重命名/复制/替换；`catia_replace_component(file_path_map=...)` 一键修复断链 |
| Appearance | 3 | 装配按实例/按零件上色、零件按节点上色；写颜色会 flush 零件（不 `Update()` 不上屏） |
| Measurement | 11 | 惯性、距离、包围盒、`catia_get_extreme_point` 精确极值、参数、**`catia_inspect_editable_parameters`**（L4 冷启动只读发现、公式关系/未绑定偏移面风险与嵌套装配约束枚举）、**`catia_l4_edit_parameter`**（L4 守卫原位改参/改约束、嵌套子装配、原子批量 `edits` 与重载核验）、曲面检查、形状审计 |
| Export | 4 | STEP / STL / IGES 交付 |
| Knowledge | 6 | 参数、公式、关系、设计表 |
| Drawing | 13 | 新建图纸、生成视图（平面/面/实体）、投影、剖视、局部放大、文字、表格、自动与手动标注、图幅、图框与标题栏 |
| Planner | 4 | `catia_run_plan`（预检 → 逐步执行 → 断言 → 回滚）、`catia_measure_topology`（面/棱/顶点计数 + 按面型与半径分组）、**`catia_execute_ir`**（CrossCAD-IR 离线校验编译、`auto_flip=False`、S0/S1 回滚硬断言、`final_reload` 重开测量与基线比对）、**`catia_export_ir`**（`.CATPart` PartBody + `.CATProduct` 装配组件/`row_major` 位姿/`mate.sides[]` → Layer 1 IR / `crosscad-package/1` 反向导出与自校验） |
| Diagnostics | 3 | `catia_diagnose`（工厂、类型库、能力边界全探针）、`catia_server_info`（版本、工具数、CATIA 版本，不连接）、`catia_probe_assembly_constraints`（判定本机能否建装配约束，临时文档即用即关） |
| Blueprint | 2 | `catia_read_drawing`（DXF/SVG/矢量 PDF → 轮廓，离线）、`catia_import_drawing`（1:1 画进草图） |
| Sheet Metal | 2 | 钣金参数读写（厚度、折弯半径、K 因子、止裂槽）与新建带参数的零件；**几何不在其中**：没有壁、翻边、折弯、展开 |

> 完整工具清单与支持边界以运行时的 `catia_server_info` / `catia_diagnose`、[README.en.md](README.en.md) 及 [CHANGELOG.md](CHANGELOG.md) 为准。表中计数由 `tests/test_readme_tool_counts.py` 逐个模块核对，改代码不改表就会红。

---

## 3 步快速上手

### 1. 环境准备

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows x64（COM Automation，`pywin32` 为硬依赖） |
| Python | 3.10+ x64 |
| CAD | CATIA V5，已安装且许可可用；本机实测基线 **V5-6R2020（B30）简体中文版** |
| 传输 | stdio（默认）；`catia-mcp --http` 在 `/mcp` 提供 Streamable HTTP |

> CATIA 软件与许可需自行取得；MIT 许可证只覆盖本项目原创代码、文档与测试。
>
> **两个已知的版本差异**（B32 实测，B30 正常）：`catia_gsd_multi_section_surface` 在 **V5-6R2022（B32）** 上任何配置都失败，而同一组曲线上的 `catia_gsd_blend` 正常；`catia_hole(threaded=true)` 在 B32 上无法切出螺纹孔，返回 `FEATURE_INCOMPLETE` 并回滚。

### 2. 安装

从 [GitHub Releases](https://github.com/wudahua/MCP_CATIA_MechDog/releases) 下载发布包或 `git clone` 仓库，解压到较短的可写目录（例如 `C:\MCP_CATIA_MechDog`），在 PowerShell 中执行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .

# 离线测试：不需要 CATIA
.\.venv\Scripts\python.exe -m pytest tests -q
```

> **不要和上游装进同一个虚拟环境**：两边都提供 `catia_mcp` 导入包，会互相遮蔽。
>
> **服务器起不来（客户端里一个工具都没有）？** 先跑自检：`.venv\Scripts\python.exe -m catia_mcp --doctor`。若只输出一行 `did not find executable at '<path>'`（退出码 103），是 `.venv\pyvenv.cfg` 的 `home` 指向了已不存在的 Python（例如 WorkBuddy 升级搬走了自带解释器）——把 `home` / `executable` 改成当前基础解释器，或删掉 `.venv` 重建；`--doctor` 报 `MISMATCH` 同理。报 `OK` 而客户端仍没有工具，则是客户端配置指向了另一个解释器。
>
> 升级已有工作副本用 `git pull`。若用压缩包覆盖，不要 `cp -r src/* dst/`（通配符会跳过 `.gitattributes`、`.github/`、`.claude/skills/` 等点开头的条目），用 `cp -r src/. dst/` 或直接使用发布包。

### 3. 接入 AI 客户端并开始画图

将下面的配置填入你的 AI 客户端（WorkBuddy / Claude Desktop / Cursor 等）：

```json
{
  "mcpServers": {
    "MCP_CATIA_MechDog": {
      "command": "C:\\MCP_CATIA_MechDog\\.venv\\Scripts\\python.exe",
      "args": ["-m", "catia_mcp"]
    }
  }
}
```

> 推荐入口是 `python -m catia_mcp`，它不经过启动器 `.exe`：已安装的 `catia-mcp.exe` 等价可用，但 Windows 会锁住运行中的可执行文件，客户端开着服务时 `pip` 升级会失败——要么走上面的 `python -m` 形式，要么升级前先关客户端。远端 Agent 用 `catia-mcp --http`（需 token，见 [docs/remote-access.md](docs/remote-access.md)）。

连接成功后，直接用自然语言对 AI 说：

> **示例提示词**：「帮我新建一个 CATIA 零件：在 xy 平面画一个 40×20 的矩形并凸台 10 mm，保存后把体积和重心量回来。」

<details>
<summary>查看 AI 实际调用的等价 JSON 计划示例（点击展开）</summary>

计划是数据，不是对话。把这份计划交给 `catia_run_plan` 执行：预检 → 逐步执行 → 一次终态判定；断言不过时 `summary=true` 仍保留每一步的记录，`rollback: true` 会按逆序删掉本次建的特征，并把树读回来告诉你是谁没了。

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

长度单位毫米、角度单位度；`plane` 的 H/V/法向不是直觉那一组（`xy` = H:X / V:Y / 法向:Z），回执每次都写明。完整参数与引用格式见 [README.en.md](README.en.md)。

</details>

---

## v0.4+ 实战工作流速览

### 1. 按需裁剪工具集（`--profile` / `CATIA_MCP_PROFILE`）
大模型一次注入全部 166 个工具会消耗较多 schema token；按任务切换 profile 可显著降低上下文开销与选错概率（默认 `full`）：
```powershell
# 可选: full（默认，166 工具）/ core / solid / surface / assembly / drawing
python -m catia_mcp --profile solid
# 或使用环境变量
$env:CATIA_MCP_PROFILE = "assembly"; python -m catia_mcp
```
`catia_server_info` 会在 `data.catia` 中回显 `connection_attempted: false` 与当前生效的 `profile`。

### 2. `catia_run_plan` 步骤输出引用 + 统一成功信封
全仓 **166/166** 个公开工具现已全部返回统一的 `success_result` 操作信封（`ok` / `code` / `message` / `data` / `effects`；遗留 `bare_tools` 基线从 **111 → 0**，并由永久零基线 AST 门禁锁定）。计划步骤可直接通过 `$<step_id>.data.<path>`、 `$<step_id>.created.0`、 `$<step_id>.result` 引用上游产出，告别中英文特征名硬编码：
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
`dry_run: true` 会静态拦截重复 ID、前向引用与非法根段；运行期缺失路径抛出 `UNRESOLVED_STEP_REFERENCE` 且不调用下游工具。

### 3. 纯数学几何对齐求解（`catia_solve_alignment`）
使用纯数学刚体求解器快速计算 3×3 旋转矩阵（支持 `mate` / `align` / `coaxial`、`offset_mm`、`spin_deg`、`flip`、`target_pose` 链式合成与可选 `apply_to_component` 直写），既适合离线绝对摆位，也适合在用 `catia_add_assembly_constraint` 添加参数化配合前完成预定位：
```jsonc
{
  "source_origin": [0, 0, 0],   "source_axis": [0, 0, 1],
  "target_origin": [0, 0, 10],  "target_axis": [0, 0, 1],
  "mode": "mate", "offset_mm": 5.0,
  "target_component": "Base.1", "apply_to_component": "Pin.1"
}
```
不传 `target_component` 与 `apply_to_component` 时无需连接 CATIA（已注册 `NO_SESSION`）。

### 4. 可选 Sidecar 持久化与黄金真机回归套件
- **跨会话元数据（默认关闭）**：设置 `CATIA_MCP_SIDECAR=1` 后，保存文档时会在同目录原子写入 `<doc_path>.catia_mcp.meta.json`（含 `size_bytes` + `mtime_ns` 过期校验）；`SaveAs` 改名时自动迁移会话键前缀。
- **一键真机黄金回归（15 场景）**：
  ```powershell
  .\.venv\Scripts\python.exe -u scripts\golden_suite.py --json golden.json --md golden.md
  ```
  每个场景创建独立临时文档并在 `finally` 中无损关闭（断言 `documents_before == documents_after`），覆盖中文目录保存、步骤引用、末特征极值防污染、多体 mesh 包围盒隔离、圆角过切回滚、工程图投影导 DXF 与 PDF 落盘守卫、`file_path_map` 断链修复、GSD 螺旋线扫掠切除、对齐求解与 Sidecar 往返。

---

## 关于我们 · 机械狗社区

本项目由 **[机械狗社区](https://mechdog.cn/about.html)** 发起人 **David（[@wudahua](https://github.com/wudahua)）** 发起维护。

**机械狗社区** 是一个专注于机械领域的互联网社群，通过分享「AI + 机械」工具与实践、设计图纸、技术文档、机械视频、招聘信息与采购/设计需求，已汇聚 **40 万+** 机械行业从业者。

### 社区平台矩阵（扫码入口见 [mechdog.cn/about.html](https://mechdog.cn/about.html)）

| 平台 | 名称 | 主要内容 |
| --- | --- | --- |
| **官网** | [机械狗社区（mechdog.cn）](https://mechdog.cn/) | 社区导航、AI+机械专题与官方扫码入口 |
| **微信公众号** | `机械图纸狗` / `机械视频狗` | 每日免费分享机械设计图纸、精选机械视频 |
| **微信小程序** | `极客共享` | 机械图纸搜索下载、视频学习、机械知识库 |
| **视频号 / 抖音 / B 站** | `机械狗社区` | 机械设计图纸与 AI+CAD 实战演示视频 |
| **微信交流群** | 社区微信群 | 每日图纸/视频分享与 AI 建模交流答疑 |
| **知识星球** | `机械狗 VIP 社区` | 机械加工、设备采购、委托设计等需求对接与深度资源 |

### 机械狗社区「AI + 机械」开源矩阵

| 方向 | 项目仓库 | 简介 |
| --- | --- | --- |
| **Creo 建模** | [MCP_CREO_MechDog](https://github.com/wudahua/MCP_CREO_MechDog) | 一句话生成可编辑原生特征树（草图/实体/钣金/装配/工程图/曲面），官方 Toolkit 驱动 |
| **SOLIDWORKS 建模** | [MCP_Solidworks_Mechdog](https://github.com/wudahua/MCP_Solidworks_Mechdog) | 逆向重建与三维建模：特征级 IR、确定性编译、装配与回环验证 |
| **SOLIDWORKS 仿真** | [Solidworks_ClashMate_MechDog](https://github.com/wudahua/Solidworks_ClashMate_MechDog) | 本机自动运行 Motion Analysis 运动仿真与姿态核验 |
| **SOLIDWORKS 工程图** | [Solidworks_AssetMate_MechDog](https://github.com/wudahua/Solidworks_AssetMate_MechDog) | 一条命令出工程图，覆盖出图、标注、自检与原生 BOM 明细表 |
| **CATIA V5 建模** | [MCP_CATIA_MechDog](https://github.com/wudahua/MCP_CATIA_MechDog)（本项目） | 一句话生成可编辑原生特征树，COM Automation 驱动 |

---

## 文档导航

| 我想… | 查看文档 |
| --- | --- |
| 看每个工具的参数、实测依据与坑 | [README.en.md](README.en.md)（英文完整参考，含全部工具逐条说明） |
| 查版本变更 | [CHANGELOG.md](CHANGELOG.md)、[GitHub Releases](https://github.com/wudahua/MCP_CATIA_MechDog/releases) |
| 了解与上游的差异 | [FORK.md](FORK.md)、[docs/upstream-diff.md](docs/upstream-diff.md) |
| 远程 Agent 接入（Mac 上的 AI 驱动 Windows 上的 CATIA） | [docs/remote-access.md](docs/remote-access.md) |
| 服务端运行时与并发 | [docs/server-runtime.md](docs/server-runtime.md) |
| 参与开发 / 发版流程 | [CONTRIBUTING.md](CONTRIBUTING.md)、[PUBLISH.md](PUBLISH.md) |

---

## 已知边界

- 并非所有参数组合与复杂几何都已实机覆盖；无效轮廓、基准或特征顺序由 CATIA 内核返回诊断，由 AI 规划修正。
- 本机实机验收基线为 **V5-6R2020（B30 简体中文版）**；B32 有两条已知版本差异（见上）。
- **装配约束已实测打通（B30 SP0 & B32 SP6）**：通过 `Product.CreateReferenceFromName` + 修正后的 `CatConstraintType` 码 + `owner.ReferenceProduct.Connections("CATIAConstraints")`，`catia_add_assembly_constraint` 支持 **9 类装配约束**与嵌套子装配（`catia_probe_assembly_constraints` 可在任意新环境一次实机判定；设置 `CATIA_MCP_ASSEMBLY_CONSTRAINTS=off` 可强制禁用）。仅当直接传递裸 `Product` 对象或旧错误类型码时才会返回 `E_FAIL`；B30/B32 在 `angle` 约束正负号上存在版本差异。需要纯位姿快速摆件时，仍可使用 `catia_set_component_transform` / `catia_solve_alignment` / `catia_freeze_assembly`。
- **其他本机做不到的事**：特征方向不可改（`catia_edit_pad` 只改深度）、特征不可重排（`catia_reorder_feature` 拒绝并给替代方案）、包围盒没有精确解（网格是下界，精确极值用 `catia_get_extreme_point`）；实测依据见 [README.en.md 的 Known limits](README.en.md#known-limits)。
- **钣金只有参数、没有几何**：没有壁、翻边、折弯、展开——Automation 层的 `SheetMetalFactory` 只提供参数创建接口。
- **V5 草图里没有文字对象**：字形要转成轮廓（内置单线字体 `catia_text_strokes`，或 `catia_import_drawing` 导入 DXF/SVG 轮廓）。
- 量不到时回执以 `UNVERIFIED:` 开头，请按回执指出的失败项处理，不要当成成功。

---

## 参与开发与许可证

- **开发者入口**：请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)；离线测试用 `.\.venv\Scripts\python.exe -m pytest tests -q --basetemp=<全新临时目录>`（**3,300+ 个测试**，不需要 CATIA；缺失可选外部 `CrossCAD-IR` 或未打包 TXT 规格时显式 `skip`）；工具定义数与路由数是否相等：`.\.venv\Scripts\python.exe tests\test_server.py`。原地 `git pull` 升级后请先关闭 MCP 客户端再执行 `pip install -e . --no-deps`（避免运行中的 `catia-mcp.exe` 被占用导致半升级），或直接用 `python -m catia_mcp.cli` 作为客户端启动命令。仓库内 `.claude/skills/` 附维护者与调用端操作契约 skill 包；真机验收脚本在 `scripts/b30_*`，发版流程见 [PUBLISH.md](PUBLISH.md)。
- **问题反馈**：欢迎在 [GitHub Issues](https://github.com/wudahua/MCP_CATIA_MechDog/issues) 提交使用反馈、环境适配日志或功能建议。
- **许可证**：[MIT](LICENSE)。上游版权（Adam M'HAMDI、Ondřej Schiller、Chong Zhu）保留在 `LICENSE` 中；本 fork 的改动范围见 [FORK.md](FORK.md) 与 [CHANGELOG.md](CHANGELOG.md)。CATIA 软件与许可不包含在本项目中。
