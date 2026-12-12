# MCP_CATIA_MechDog 0.3.188

![version](https://img.shields.io/badge/version-0.3.188-blue) ![license](https://img.shields.io/badge/license-MIT-green) ![platform](https://img.shields.io/badge/platform-Windows%20x64-lightgrey) ![python](https://img.shields.io/badge/python-3.10%2B-blue) ![CATIA](https://img.shields.io/badge/CATIA-V5%20R30%20(B30)-orange) ![MCP](https://img.shields.io/badge/MCP-stdio%20%7C%20http-purple)

当前正式版 **0.3.188**——指甲刀的 P05（Ø8×5、Ø6.1 内孔）上一版被建错了轴向：轮廓画在 `zx` 上、绕“垂直轴”回转，而 `zx` 的 V 轴是 **+X**，于是内孔落在 X 上——体积 60.6507、面积 252.8765、质心 (0,0,0) 与源件逐位相同，装配位姿也是表里给的，**在整机里它却是一个横躺的圆盘**，孔轴指向板宽方向。凡是“拿位姿比方向”的检查都看不见它，因为位姿正是它被要求的方向；只有实体自己知道它朝哪边长，而实体是通过惯量张量说话的。本版：`catia_get_inertia` 直接给 `principal_moments_kg_m2`、**`axis_of_revolution`** 与一句话说明——两个主惯量相等就是回转体，第三个主轴就是轴（B30 实测 P05 报 (0,1,0)、差 0.000 %；P01 铆钉报 (0,0,1)、差 0.276 %，那是月牙缺口；两片夹板报 null、差 3.99 %；`null` 是答案，说明里分清“三个都相等”与“三个不成对”）。`catia_shaft`/`catia_groove` 的回执同时点名**全局轴向**，由草图自身绝对轴系实时读出（“草图.1 的垂直轴，在零件坐标里是过 (0,0,0) 沿 (+0, +1, +0)”），读不到就不写方向、不按平面名猜。同一件还暴露了文本 I05 自身的错误：它把圆盘该贴合的那一面放到 I03 斜面的**下方 3.778 mm**（盘体整段穿过 1.607 mm 的板，约 15 mm³、24 % 埋在板料里），与 Ø6.054 孔轴差 6.016°、与铆钉轴差 3.008°，而它写的“同轴 0.0004 mm”是两条**无限长直线**的最近距离（夹角 3° 的两轴在 1.2 m 外相交，这个数对几乎任何一对都≈0）；本版沿面法向外移 **3.7795 mm** 落到文本自己要求的 0.001 mm（旋转不动），装配体积/面积/包络一位不变，质心因此离源件 0.068 mm——那正是源件数字里带着的同一个位移。新模块 `catia_mcp/tensor.py`（Jacobi 特征分解 + 回转轴判定）；`tests` **2903**。 · [变更日志](CHANGELOG.md) · [Releases](https://github.com/wudahua/MCP_CATIA_MechDog/releases)

> 让 AI 客户端通过 MCP，在 CATIA V5 里建**原生可编辑的实体特征**——并且每一步都能量回来。

MCP_CATIA_MechDog 是运行在你自己 Windows 电脑上的本地 MCP 服务（stdio，可选 HTTP）。它把 CATIA V5 的 **COM Automation** 封装成 **161 个工具**（14 组），供 WorkBuddy、Claude Desktop、Cursor 等支持 MCP 的客户端调用：从一句需求出发，生成带草图、拉伸、切除、圆角、曲面与装配关系的 `.CATPart` / `.CATProduct`，保存到磁盘，再把体积、面积、面/边/顶点数读回来核对。

本仓库是 [daiemon12/catia-v5-mcp-server](https://github.com/daiemon12/catia-v5-mcp-server)（MIT，Adam M'HAMDI）的 **lite fork**：只保留「按书面规格把实体建出来、并且自己验证」这一条主线，只做加法与修补，不重写 COM 层。上游注释里那些实机验证过的坑，是本项目最大的资产。

**适合**：重复性参数化建模、按图纸/规格批量出零件、AI 驱动的草图→实体→装配流程、接管已有模型继续改。
**不适合**：任意复杂自由曲面的造型、需要 CATIA 专业模块完整封装的工作、没有真实 CATIA 与许可的「云端建模」。

## 特性

- **建模即校验**：`pad` / `pocket` / `hole` / `shaft` / `groove` / `circ_pattern` 每次都在回执里报移动前后的体积，静默失效的特征当场可见；装配的 `catia_get_inertia` 递归聚合子件体积、面积与世界重心（9 件装配实测 0.009 mm），并展开子装配、给出 `complete` / `incomplete_because`。
- **边有指纹，不是索引**：`catia_list_edges` 返回 `L17.6112|Pad.6;2|Sketch.7;2`，`fillet` / `chamfer` 在调用时解析它，所以多圆角脚本扛得住自己后续的编辑。
- **草图可回改**：`catia_sketch_edit` 重开已关闭的草图，`catia_sketch_delete_element` 删掉画错的一条，零件随之重建——错一条线不必整件重做。
- **切多了会自己退回来**：圆角/倒角建完立刻读体积，与其边长能支撑的解析值比对；超过 3 倍就回滚、逐条点名并回 `FILLET_OVERCUT`，不会把「切掉 8.6 倍」写成成功（2026-12-02 报告的 P01：165.5690 对 19.3142）。
- **顺序能救，但必须反过来（2026-12-02 实测，B30）**：58×34×39 的板、38 宽 25 深的槽（天花板在 25，R15 在 z=10 与壁相切，棱正好 10.0000 mm）。先 R15 再 R3：**149.1615 mm3 对解析 19.3142，7.72x，回滚**。先 R3（那时棱是 25.0000 mm，1.00x）再 R15：两个 R15 都建成，R3 面被截到 **47.124 mm2**（= 4.712 × 10，正好 10 mm 弧长），R15 面 **659.734 mm2**（= 23.562 × 28，正好停在两条 R3 之间）。所以 P01 那 4 条 10 mm 棱不是建不出来，是**建得太晚**：R3 要在 R15（`倒圆角.6-9`）之前建；已经建成的零件不能重排，只能按这个顺序重建。
- **被拒的棱不是终点**：`UpdateObject` 失败是**拓扑**问题，不是几何问题——后续特征把这条棱裁短或移动后，同一次调用就能成立。2026-12-02 报告实测：4 条顶面棱在一批里 2 条被拒（31.0000 mm），R15 把它们裁到 19.0000 mm 后同样两条 **2/2、0.99x**。回执现在在被拒边后面给出「NOT FINAL」+ 指纹，不必重扫。
- **混合凹凸的一组没有比值**：凸圆角削料、凹圆角补料，一组里两种都有时，净值不能当圆角大小看。B30 实测 4 条（2 凸 2 凹）：`net removed 7.7257 mm3 (2 edge(s) removed 73.3938, 1 edge(s) added 65.6682); per edge: Edge.13 removed 73.3938 (1.00x), Edge.18 added 65.6682 (0.89x); no ratio`，过切判定仍逐条做。
  这条只在**回退路径**（批量重建失败、逐条重试）上有逐条读数；一次重建就成功时没有逐条数，回执会说 `MIXED SIGNS` 并提示「一条一调用才有逐条数」。
- **预算按建成的棱算，不按请求的棱算**：一批里有的棱根本没建时，拿净值去除**全部**请求棱的余量会得到一个假的小比值。B30 实测（板 58×34×39、槽 38×26 深 14，一次 R5 选 2 条顶棱 + 1 条槽底棱，只有槽底那条建成）：修前 `added 203.8717 … 611.6152 - 0.33x`，修后 `added 203.8717 … 203.8717 - 1.00x`。
- **面普查一次调用**：`catia_list_faces(group_by='radius')` 给「平面 / 圆柱按半径 / 环面 / 球面 / 锥面 / 其他」，每桶带面数与面积。跨内核比**桶**不比总数：CATIA 会合并相切面（同一零件 50 面 vs 源件 62 面，平面 11=11、圆柱 30=30）。
- **量不到就说量不到**：超范围、超能力或读数失败时，回执以 `UNVERIFIED:` 开头并说明哪一个测量失败，不会把失败写成成功。
- **能力可发现**：诊断文字旁边给一行能直接粘贴的调用；「有工具但没人知道怎么调」和「没有这个工具」一样是缺陷。
- **离线可测**：**2880** 个测试不需要 CATIA，`pytest` 在本机就能跑全绿；真机验收脚本在 `scripts/b30_*`。

## 环境要求

| 项目 | 要求 |
| --- | --- |
| 系统 | Windows x64（COM Automation，`pywin32` 是硬依赖） |
| Python | 3.10+ x64 |
| CAD | CATIA V5，已安装并可用许可；实测基线 **V5-6R2020（B30）简体中文版** |
| 传输 | stdio（默认）；`catia-mcp --http` 提供 Streamable HTTP |

CATIA 软件与许需自行取得；MIT 只覆盖本项目原创代码与文档。

**两个已知的版本差异**（都在 B32 上复现，B30 正常）：`catia_gsd_multi_section_surface` 在 **V5-6R2022（B32）** 上任何配置都失败，而同一组曲线上的 `catia_gsd_blend` 正常；`catia_hole(threaded=true)` 在 B32 上无法切出螺纹孔（B30 正常），B32 返回 `FEATURE_INCOMPLETE` 并回滚。

## 安装

```bash
git clone https://github.com/wudahua/MCP_CATIA_MechDog.git
cd MCP_CATIA_MechDog
python -m venv .venv
.venv/Scripts/pip install -e .

# 离线测试：不需要 CATIA
.venv/Scripts/python -m pytest tests -q
```

> **不要和上游装进同一个虚拟环境。** 两边都提供 `catia_mcp` 导入包，会互相遮蔽。

升级已有工作副本用 `git pull`。若改用下载的压缩包更新，**不要** `cp -r src/* dst/`——shell 通配符和资源管理器都会跳过点开头的条目（`.gitattributes`、`.github/workflows/ci.yml`、`.claude/skills/**`、`.gitignore`），丢掉它们不会有任何提示。用 `cp -r src/. dst/`（那个 `/.` 才是保留点文件的关键），或直接用发布包（含点文件与 `.sha256`）。

## 连接 MCP 客户端

推荐入口是 `python -m catia_mcp`，它不经过启动器 `.exe`：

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

已安装的 `catia-mcp.exe` 等价可用，但 Windows 会锁住运行中的可执行文件：**客户端开着服务时升级包会失败**（`pip` 先删旧 `.exe`，删除被拒绝，整个事务中止）。要么让客户端走上面的 `python -m` 形式（`.py` 在导入时读进内存，替换掉没问题），要么升级前先关客户端：

```json
{
  "mcpServers": {
    "MCP_CATIA_MechDog": {
      "command": "C:\\path\\to\\MCP_CATIA_MechDog\\.venv\\Scripts\\catia-mcp.exe"
    }
  }
}
```

远端 Agent 用 `catia-mcp --http`，在 `/mcp` 提供 Streamable HTTP，见 [docs/remote-access.md](docs/remote-access.md)。

## 如果服务器起不来

2026-12-02 的报告里，MCP 客户端**一个工具都没有**（158 个全不见），服务器日志从四天前就没有新行，而没有任何提示指向真正的原因：`.venv\pyvenv.cfg` 的 `home` 指向一个**已经不存在的** Python——WorkBuddy 升级把自带的解释器搬走了，而 `.venv\Scripts\catia-mcp.exe` 只是个重定向器，它按 `home` 去找 `<home>\python.exe`，找不到就**在 Python 启动之前**退出：整个进程只留一行 `did not find executable at '<path>'`、退出码 103，任何 Python 代码——包括下面那条自检——都一行不会执行。

先跑这一条，它不需要任何 MCP 客户端：

```bash
.venv\Scripts\python.exe -m catia_mcp --doctor
```

**它有两种失败，指向两个不同的根因：**

- **只有一行、Python 根本没跑起来**：`did not find executable at '<path>'`，退出码 103。那个 `<path>` 就是 `pyvenv.cfg` 里失效的 `home`——这也解释了为什么日志里一行都没有（自检代码压根没机会执行）。直接跳到下面改 `pyvenv.cfg`。
- **跑起来了**：它打印版本、python、`executable`、`prefix`、`base_prefix`、venv 状态，并逐个 import `mcp` / `jsonschema` / `win32com.client`；**`venv` 那一行报 `MISMATCH` 就是根因**：`pyvenv.cfg` 的 `home` 与真正在跑的 `sys.base_prefix` 不是同一个目录。修法是把它改成当前的基础解释器（`home` 与 `executable` 两行都要）：

```ini
home = <当前基础解释器的目录，里面有 python.exe>
executable = <同一个目录>\python.exe
```

或者更干净：删掉 `.venv` 重建（`python -m venv .venv` 再 `pip install -e .`）。

每次启动也会把同样一行写进 `catia_mcp.log`（先于任何重依赖的 import）。于是「日志里今天一行都没有」从此是个诊断——**进程根本没起来**——而不是沉默：这正是当初必须靠人推才能得出的那个结论。

如果 `--doctor` 说 `OK` 而客户端仍然没有工具，那就是客户端启动了**另一个**解释器：检查它配置里的 `command`。

## 快速开始

计划是数据，不是对话。下面这份计划建一个 40×20×10 的方块，并把它量回来：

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

交给 `catia_run_plan` 执行：预检 → 逐步执行 → 一次终态判定。断言不过时 `summary=true` 仍保留每一步的记录，不必为了定位偏差把计划跑两遍；`rollback: true` 会按逆序删掉本次建的特征，并把树读回来告诉你是谁没了。

长度单位毫米、角度单位度，`plane` 的 H/V/法向不是直觉那一组（`xy` = H:X / V:Y / 法向:Z），回执每次都写明。坐标与引用格式见[英文完整文档](README.en.md)。

## 功能一览

| Group | Tools | 能力 |
| --- | ---: | --- |
| Document | 12 | 新建 / 打开 / 保存 / 关闭 / 列举，`catia_save_as_copy`；保存遇模态框会重试 |
| Sketcher | 19 | 线、矩形、圆、椭圆、圆弧、轮廓、样条（含控制点 B 样条）、约束与尺寸；重开已关闭的草图、删单个元素；`catia_sketch_copy` 把轮廓复述到另一个平面；`catia_sketch_strokes` 一次画完整个字形轮廓 |
| Part Design | 30 | 凸台、凹槽、旋转槽、旋转体、孔、圆角、倒角、阵列、镜像、抽壳、多截面实体、多体；圆角/倒角漏掉具名边时返回 `PARTIAL_EDGES_FAILED` 并列出成功与拒绝两组 |
| Generative Shape Design | 41 | 线框与曲面、提取、边界、缝合、曲面圆角、脊线、旋转/平移/环形阵列、法向平面、角度平面、旋转曲面与封闭、`catia_surface_engrave`、`catia_solid_tube`、`catia_gsd_splines`、`catia_solid_sweep_variable`（半径表扫掠，站点可为椭圆）、`catia_measure_deviation`、`catia_surface_probe`（沿给定方向求曲面高度，先自校准再出数） |
| Assembly | 15 | 新建、加件、列举、约束（本机不可用，见下）、组件位姿读写（两种矩阵约定互报偏差与正交性）、**位姿快照/回填**（`catia_freeze_assembly`，Fix 约束做不到时的「冻结」）、重命名、复制、替换 |
| Appearance | 3 | 装配按实例、零件按节点上色；写颜色会 flush 零件（不 `Update()` 不上屏） |
| Measurement | 9 | 惯性、距离、包围盒（顶点盒装不下实体时改走网格并说明）、**精确极值**（`catia_get_extreme_point`，平面间隙相减，不靠网格）、参数、曲面检查、形状审计 |
| Export | 4 | STEP / STL / IGES 交付 |
| Knowledge | 6 | 参数、公式、关系、设计表；长度列不带单位会按**米**读，回执会说明 |
| Drawing | 13 | 新建图纸、生成视图（平面/面/实体）、投影、剖视、局部放大、文字、表格、自动与手动标注、图幅、图框与标题栏 |
| Planner | 2 | `catia_run_plan`（含断言与回滚）、`catia_measure_topology`（面/棱/顶点计数 + 按解析面类型与半径分组的 `faces_by_type`，跨内核可比） |
| Diagnostics | 3 | `catia_diagnose`（工厂、类型库、能力边界全探针）、`catia_server_info`（版本、工具数、CATIA 版本，不连接）、`catia_probe_assembly_constraints`（一次性判定这台机器能不能建装配约束，临时文档即用即关、不碰你的模型） |
| Blueprint | 2 | `catia_read_drawing`（DXF/SVG/矢量 PDF → 轮廓，离线）、`catia_import_drawing`（1:1 画进草图，支持多视图与样条模式） |
| Sheet Metal | 2 | 钣金参数读写（厚度、折弯半径、K 因子、止裂槽）、新建带参数的零件；**几何不在其中**：没有壁、翻边、折弯、展开，因为 `SheetMetalFactory` 不提供 `AddNew*` |

工具数由 `tests/test_readme_tool_counts.py` 逐个模块核对，改代码不改表就会红。

## 文档

| 我想… | 看这里 |
| --- | --- |
| 看每个工具的参数、实测依据与坑 | [README.en.md](README.en.md)（英文完整版，含全部工具逐条说明） |
| 查版本变更 | [CHANGELOG.md](CHANGELOG.md)、[Releases](https://github.com/wudahua/MCP_CATIA_MechDog/releases) |
| 了解与上游的差异 | [FORK.md](FORK.md)、[docs/upstream-diff.md](docs/upstream-diff.md) |
| 远程 Agent 接入 | [docs/remote-access.md](docs/remote-access.md) |
| 服务端运行时与并发 | [docs/server-runtime.md](docs/server-runtime.md) |
| 参与开发 | [CONTRIBUTING.md](CONTRIBUTING.md) |

## 已知限制

### 本机做不到的四件事（每一条都测过，不要再试）

2026-11-23 的报告说这四项「分散在 5 个工具的正文里，调用方要踩 5 次才知道」，所以在这里并成一节。四项都是 **CATIA V5 这层 API 的限制**，不是本项目缺功能；每一条都给出实测日期与判据。

1. **装配约束 / 固定件** —— `AddMonoEltCst` 对 14 个类型码一律 E_FAIL，而同一个调用在**草图**上成功（`catia_probe_assembly_constraints` 的对照实验，verdict `ENVIRONMENT_LIMITED`）。`Product.IsFixed` / `Move.IsFixed` / `IsInactive` / `IsRoot` / `IsReference` 全部 raise，所以 `catia_list_components` 的 `fixed` 字段是 `null`（读不到，不是没返回）。唯一可行的是装配自己的默认：**第一个插入的组件被固定**。想固定某件，就让它第一个进去。
2. **特征方向不可改** —— `catia_edit_pad` 只改深度；`Pad.Direction` / `Reversed` / `Symmetric` / `FirstLimit.Type` 在本机全部 raise。方向错了只能删了重建（`insert_after` 可以把新特征插回原位）。
3. **特征不可重排** —— `catia_reorder_feature` 拒绝，并给出位置与替代方案：改深度用 `edit_pad`；位置错且下游还有特征 → 删了重画 + `insert_after`；位置错且没有下游 → `catia_move_body`（代价是**死实体**）。`insert_after` 只管**新建**特征的位置。
4. **包围盒没有精确解** —— `Measurable.GetBox` / `GetBoundingBox` / `CenterOfGravity` / `MomentsOfInertia` / `GetPlane` / `GetAxisSystem` 在整体与单个面上**全部 raise**，`Part`/`Body`/`SPAWorkbench` 也没有 bbox 成员。曲面极值只能来自 STL 网格（0.5–0.7 % 下界），`method='exact'` 不是这套 API 能给的东西。

- **锚点优先用 `point_at_mid`（0.3.171）**：`coords=true` 每行除了 `point_on_edge`（离本体重心最近的落点，短棱上会落到端点、被判歧义）还有 `point_at_mid`（这条棱自己的中点，实测 12/12；16 mm 凸台棱是 x=88.000 而不是端点 x=80.000）。闭合环（孔的边）没有中点，带 `point_at_mid_unknown` 并附 CATIA 原话。- **pad 的面积算术（0.3.171）**：回执给「轮廓面积 × 行程 = 最多能加多少」与实际增量；100% 就是整块棱柱都是新料（悬在外面），不到 100% 的部分是与已有料重叠。pad **不可能**加出比棱柱更多的材积，超过就是轮廓记录与实测不一致（回执写 UNVERIFIED）。
- **建完就存，否则盘上是空件（0.3.175）**：`catia_new_part` 只把**空件**落盘；特征在内存里。`catia_run_plan` 现在默认 `auto_save=true`，成功后保存它碰过的文档；手写调用序列时要自己 `catia_save_document`。判据是 `Document.Saved`：建完特征它变 False，不存就关闭再打开是「holds no solid」。
- **反算半径的容差要跟自己的接缝容差对齐（0.3.176）**：`center+p1+p2` 不给 `radius` 时，两端半径差曾按 1e-6 相对判（R16.36 上 1.6e-5 mm），比接缝 0.001 mm 紧 50 倍；现在限值是 0.5%·R（不低于 0.002 mm），限值内照画、半径取两端均值、圆心按劈叉微移，回执报劈叉值。实测 0.0006 mm 劈叉的半圆盘 pad = 1570.8906，与解析值同数。
- **枚举出来的对象不一定是工厂要的对象（0.3.178）**：`topology_cells` 给的是 HSO cell，`AddNewPointOnCurveFromPercent` 收 `cell` 一律「类型不匹配」（同一块板 14 条棱全拒），收 `cell.Value` 才行。所以那行 `getattr(cell, "Value", None) or cell` 是必需的——**但它必须在 try 里**：B32 上对闭合棱（孔的边界）读 `.Value` 会抛「Python instance can not be converted to a COM object」，放在 try 外就整条调用崩，症状表现为「有内环的面必崩」。读不出的棱只算一条棱，记进 `unreadable_edges`。
- **`direction` 和 `major` 是两个自由度（0.3.178）**：从 p1 到 p2 的 `cw` 若超过半圈，规则会取短弧，而那个方向的短弧就是反方向的短弧——于是 `cw` 与 `ccw` 画出同一条弧。要长弧必须 `major=true`（实测 285.6194 对 28.5398）。回执要逐弧报扫掠角与凸向 apex，否则调用者只能看出「两个方向结果相同」，看不出是规则替他选了另一条。
- **一个参数能不能用，要在产品自己的路径上测**（0.3.178）：`FirstLimit.LimitMode=2` 让 pocket 的 through_all 工作，pad 上照抄则**建不出材料**；直接调 COM 的对照（mode 0 + 尺寸 3）也建不出，说明那组探针无效——无效探针不能用来证明「模式不生效」。产品路径上同草图 `height=10` 给满 +1000.0000 才是有效对照。
- **高度取的就是极值，那「建后极值校验」是空的（0.3.179）**：给 pad 的 through_all 做安全闸时，先想的是「建完再读极值，若变大就是插进空气了」。这条闸永远不会响——高度若等于「到极值」的距离，pad 的端点就落在极值上，极值不可能再变大。它能抓的只有「测量本身错了」（那次 500 mm 偏移的读数），抓不到台阶体（轮廓下 5 mm 面、别处 15 mm）。要抓局部面得量轮廓下的那一面，本机没有这个接口，于是决定不建、只报数。
- **回执里写了的规则，排在第 6 句等于没写（0.3.179）**：0.3.178 逐弧报了「你要的方向被反了」并点名 `major=true`，报告方手里就有这份回执，照样交出 −34% 的件。同一份信息放在默认拒绝里，就只错一次。判断「说了没有」的标准是**调用者会不会因此停下**，不是字在不在回执里。
- **「拒绝」也要有控制组，而且控制组要对着料（0.3.180）**：0.3.178/0.3.179 判 pad 没有 up-to-last，依据是一次「10 mm 板底面 height=10 给 +1000、`LimitMode=2` 给 0」。那次的 pad 是朝**没有料的方向**建的——任何模式都建不出东西。换个格子（pad 在空气里、正对圆柱面），`LimitMode=1/2/5` 全部给出 2021.0331。**「某模式不出料」只有在料在该方向上时才说明模式坏了**。
- **类型名不是唯一的类型证据（0.3.180）**：`Face.Type` 对锥面/环面/球面一律回 "Face"；`Measurable.Radius/ Angle` 才是可判的（锥面 Angle=360、球面 Radius=20、环面两个都 raise）。这三桶因此是 `inferred`，回执带 `evidence`，不假装是 CATIA 断言的。
- **成员名要从类型库读，不是从记忆（0.3.180）**：`Limit` 的限位对象成员是 `LimitingElement`，`Support` 不存在（`PartTypeLib.tlb` 里 Limit 只有 LimitMode/Dimension/LimitingElement）。猜 `Support` 会得到「这个 build 不支持至平面」的错误结论——而它其实支持，实测 +3000.0000。
- **相切链的壁板面积就是 2tL，一个乘法验全链（0.3.181）**：偏移、斜接、圆角、两个端盖加起来的面积，在相切连续时恰好等于 2·t·L（曲率项两侧相消）。所以「3 mm 壁 + 10/17 + 半圈 R3」的壁板面积必然是 190.2743，L 截面必然是 2·3·20 − 3²(1−π/4) = 118.0686——一个数就把整条链路验完，不用建特征。
- **自交检查看不见「一侧自己穿出轮廓」（0.3.181）**：2 mm 窄槽配 3 mm 壁，两个内侧偏移互相穿过对方，但拼接回来的闭合轮廓仍是个简单多边形，`crossings` 判它不自交。要判的是**偏移曲线与原轮廓求交**（实测在 (17.7639, 0.0000) 命中）。
- **草图在顶面时 pocket 的默认方向就是进料（0.3.181）**：z=0..10 的板、草图在 z=10，`{"depth": 10}` 切掉 785.398，而 `direction:"reverse"` 一点不切（报 NO_MATERIAL）。这不是工具错，是探针把方向写反了——「没料」先怀疑自己的构造。
- **面环数只能重建（0.3.177）**：`catia_face_loops(axis='z', side='max')` 数外环/内环；闭合圆棱用 measurable 的 Radius/GetCenter 精确给 πR²，开放曲线按 0.5 mm 采样（面积约低 0.2%）；平面不在实体上时 `NO_PLANAR_FACE` 拒答，而不是回 0 环。
- **闭合校验要看整张草图（0.3.176）**：`catia_sketch_profile` 现在与草图中已有的线/弧/样条配对；曲线后画时传 `pending_curves=n`（n 条最多补 2n 个端点），否则"这里画线与弧、下一步画样条"会收到假的 NOT CLOSED（报告三件 8 of 168 之类，随后都闭合成功）。
- **重建零件会让引用它的装配断链（0.3.175）**：`.CATProduct` 记的是文档内部 id，不是路径，所以 `new_part(overwrite=true)` 之后实例回「part not loaded」。回执会点名同目录里引用了它的已保存装配；修法是开装配后一次 `catia_replace_component(component_name=[...], file_path=..., keep_name=true)`。
- **要「装得下」就得用精确极值（0.3.174）**：`catia_get_bounding_box` 走网格，曲面是**下界**（旋转椭圆实测短 0.0464 mm、0.176%），下界证不了「装得下」。`catia_get_extreme_point(axis='all')` 用平面间隙相减，六面精确到 0.000000、默认证明到 0.001 mm。材料整体离开基准面时它**拒答**（`DISTANCE_UNAVAILABLE`）——那时那个距离算子实测会给 0.0。
- **两个读数一致，只证明算子自洽，不证明它对（0.3.182）**：平面间隙相减一直用「两个平面位置减出来同一个数」当证明。轮子实测把这个证明打穿了——x=330 的平面（离实体 8 mm）报 0.0 间隙、x=400 报 0.0、x=401 报 1.0，(600,0,0) 的点报 200.0：算子把表面当在 x=400，斜率 1，所以两个读数**完全一致地错**，`+x = 400.000000` 就这么被当成精确值发出去（网格止于 322.125，图纸 322.32，大 77.9 mm）。一条距离算子错的时候是「整体平移」，一致性检验对它天生无效；能抓它的只有**另一个来源**——网格只差弦高，超出允差就是错的。顺带一条：同一个算子在这个件上 `-x` 是**对的**（−322.320000），所以「一路拒答」也不对，逐轴各自判。
- **算子不是坏的，是「远场」坏的（0.3.183）**：同一件上，1 mm 内的点距离精确到 0.0003 mm、斜率 1.000457，8 mm 外报「间隙 0」、600 mm 外报 200 而不是 277.7。所以「远场读不到精确值」不等于「读不到」——把探针挪到面外 0.4 mm、沿表面游走取峰，322.32 就出来了（网格 322.125，差 0.195 正是弦高）。教训：证伪一条路线要测它**在哪个距离区间失效**，不能只测一个距离就下「整条不可用」的结论；也不能因为一处读数看起来合理（322.4 处读 0.0901）就把它当噪音跳过。
- **一个引用被拒，不等于整个特征被拒（0.3.185）**：`AddObjectToFillet` 在相切缝边上是**会**失败的正常结果——弧上的圆角沿链走过去已经覆盖了那条缝，没东西可加了。顺着循环一遇异常就把整个特征丢掉，0/12 就变成了唯一答案；逐条加、跳过被拒的，同一份几何是 8/12、`UpdateObject` 成功。判「能不能建」之前先问一句：这条边是真建不出，还是**已经建好了**（只是不在这个特征里）。
- **单位不一致是全局缩放，几何上看不出来（0.3.186）**：`Position` 用**会话的长度单位**，`m` 与 `mm` 之差会让每实例平移差 1000 倍，而质心、盒、聚合**全都自洽**——因为所有位姿都被同一个因子缩放了。能看出来的只有“形状”：全部实例挤在原点附近（小于零件尺寸的 5%）却又有不同的平移。**自洽性检验对它天生无效，必须有一个不经过这条路径的参照。**
- **验证用的样本必须能区分对错（0.3.186）**：0.3.184 用恒等旋转复核“质心/盒是否丢旋转”，而恒等旋转下 `R·g+O`、`R·g`、`g+O` 是同一个数——测了等于没测。这与 0.3.184 用长边否证圆角是同一类错误：**样本不包含被测特征，就等于没测**。
- **「总和预算」和「逐边预算」不是一回事（0.3.185）**：一个特征装 N 条边时，去除量要跟 **N 条边的估算之和** 比（实测 0.99x）；回退成逐边之后，同一个去除量跟**一条边**的预算比就成了 3.29x/17.06x 的「过切」。报告里的 17 倍不是几何在喊「你超了」，是分母被换掉了。
- **不规则孔位用 `catia_user_pattern`（0.3.174）**：一个孔 + 一张点草图，种子**保留**，N 个点 = **N+1** 个孔（实测 4 孔、2269.8007 mm³、4 个 r=4.25 面、3 个树元素）；规则栅格仍用 `catia_rect_pattern`。
- **一圈圆角要一次选完（0.3.170）**：4 条棱各自成特征时只成 2 条，因为第二条要在第一条的圆角面上收口；一次调用选全部棱则是一个特征、CATIA 自己收口（实测 4/4、10 面、0.96x）。**`tangency` 现在也会回滚**（`CHAIN_PROPAGATED`），因为它可能顺着既有的圆角面继续走——7.44x 回 `ok: true` 就是这么把零件改坏的；要整条链请显式 `allow_overcut=true`。
- **非 90° 拐角按二面角算预算（0.3.170）**：37° 尖端的 R4 实际切 1114.0957 mm³，而 90° 公式只给 137.3（8.11x）。现在报警时才去量二面角（`R²(cot(θ/2) − (π−θ)/2)·L`），量不到（两个面里有曲面）就仍是 90° 并在回执里说明；调用方也可以用 `overcut_budget_mm3=` 给准确预算。
5. **圆角没有「只这条棱」这个模式** —— CATIA 的 `CatFilletEdgePropagation` 只有两个值（`catMinimalFilletEdgePropagation = 0`、`catTangencyFilletEdgePropagation = 1`，从 `PartTypeLib.tlb` 读出），传 2 直接被工厂拒绝（E_INVALIDARG）。0 叫「最小」不是「不用传播」：棱的端点落在切向接缝上时，CATIA 找不到收尾依据就继续走——实测 10 mm 棱、R3 切掉 165.5690 mm³（85.7 mm 的棱），而 `tangency` 在同一条棱上是 496.4937 mm³。所以工具改成**建完就量**：超过解析值 3 倍即回滚并回 `FILLET_OVERCUT`；确实要整条链就传 `allow_overcut=true`，回执里的 `chain_mm` 会告诉你它到底走了多长。接缝收尾的根治办法是在草图里把圆角画出来，或者把整条链一次选进来。

### 装配约束不可用时，怎么验证纯位姿装配

B30 上装配约束建不起来（见上面第 1 条），但**纯位姿装配完全够用**，而且能回读：2026-12-02 的报告用 `catia_set_component_transform` 的 `placements` 一次摆完 19 个实例，回读最大偏差 **6.18×10⁻⁷ mm**。可复用的四步：

1. **摆**：`placements=[{"component_name": "<1-based index>", "rotation_rows": [[...]]x3, "translation": [x,y,z]}]`。`component_name` 接受名字、**1-based 序号字符串**，或 `{"part_number": ..., "occurrence": n}`；序号就是 `catia_list_components` 回执里的 `index`。
2. **回读**：`catia_get_component_transform` 拿回 13 元组，`rotation_rows` 与 `translation` 逐项比对——这一步比"图看起来对"值钱，因为它能抓到手算矩阵时的转置错误。
3. **验形状**：`catia_get_bounding_box(method='auto')` 在装配上按**每个不同零件**走网格（不是每个实例），配合 `catia_get_inertia` 的世界体积/重心；位姿错一件，重心就会挪。
4. **记账**：把每步的偏差写进 `catia_run_plan` 的 `expect`，下一次回归就不用靠眼睛。

> 注意 §5 那条旧坑已经修了：装配里每件的 `local_dimensions` 现在不会再把"顶点盒装不下实体"当成尺寸发给你（那种情况会改走网格并标 `bounds_code: mesh_vertex_box_short`）。


- **平面不等于 datum，就像「南边」不等于一个门牌号。** `frame` 平面是无限的，两个草图落在同一平面上不代表它们踩在同一个基准上：实测 z=0 上相距 50 mm 的两个 datum 报出相同 H/V、不同原点，删其一的基准对面另一个毫无影响。判「谁还站在这个 datum 上」要比完原点与两个方向；退化成比平面会把 P06 这类多轮位零件全部误拒。另记一条同源的坑：**`getattr` 成功不代表成员存在**——`Sketch.Reference` / `.Support` / `.Plane` 都会返回一个占位对象，真去用就报 `'NoneType' object has no attribute 'Name'`，所以「能不能读」必须靠用一次来判断。
- **由输入算出来的量，不是观测。** 上一版用「过两端点和弧中点的圆」去闭合轮廓，而那个中点是**由半径算出来的**——把它当第三个约束喂回去，等于把全部残差挤进半径，浅弧上放大 `1/(1−cos(θ/2))`（28° 弧 34 倍、90° 弧 3.4 倍）。判据就是**放大倍数**本身：端点偏 0.0027 mm 却挪了 0.09 mm，这个倍数在说「哪个自由度被冻结了」。正解是保住那个有物理含义的量（半径/同轴），只移动派生不出来的那个（圆心）——两点 + 半径只剩一个自由度，选离调用方最近的那一支。
- **贵的那一次调用往往不是你以为的那次。** 「选边 10 s」查下来是 `GetMeasurable` 每条边 91 ms（288 条 26.2 s），而读 `Length` 只要 312 ms——全表建 Measurable 只是为了让指纹有个长度。于是「按名字选边」根本不需要它：34.1 s → 4.5 s。**缓存整张边表被拒绝**：省下的只是枚举（5.6 s），代价是可能把重建前的引用交给调用方——过期引用不会响亮地失败，而是圆角落在现在占了那个下标的边上。
- **「做不到」要写清是在什么状态下测的。** 0.3.103 说「窗口大小改不了截图分辨率」，那是在**最大化窗口**上测的——最大化时 setter 本来就是空操作。普通窗口下请求 600/1100/1600 就是 600/1100/1600。于是「做不到」变成「做得到，附一句：最大化时无效」。
- **改完窗口，视图还没改。** 同一个自动化调用里新建的文档，设完 1200×800、等 250 ms 再拍，写出的是 808×744：视图布局在 CATIA 自己的消息循环里，而那个循环正在跑你的调用。`Reframe()`/`Activate()` 都没用，**等 1 秒**才有用——所以拍完要**回读文件尺寸校验并重拍**。
- **「慢」多半是自己的记账，不是 CATIA。** 单边倒角 25–56 s，实测拆开是「选边 17 501 ms / 建特征 16 ms / 重建 16 ms」：真正贵的是把整张边表**又枚举了一遍**（以为引用会随选择集失效，实测不会），以及给每个锚点都做一次**全文档** `part.Update()`。把耗时打进回执，比猜十次都有用。
- **报告提的判据也要测。** 报告说「两个 R 之和大于棱间距就一定失败」，而实测 0.9 mm 间距 + R3 两条都建成了。于是把这条从「预言」降级为「flag」，两种实测结论一起写进同一句话——预报错了会和算错一样伤信任。
- **设了参数还要 update 才算测过。** `Pad.SecondLimit.Dimension.Value` 写进去、不 update 就量体积，得到的永远是旧值：第一版探针就这样「证明」了双限不可用。
- **方向向量的长度没有含义，但曾经有后果。** `frame` 平面按 `origin + u + v` 定义，`u=[1000,0,0]` 与 `u=[1,0,0]` 是同一个平面；0.3.148 之前本地把 `u` 当位移用，于是「草图坐标 → 世界坐标」被放大 |u| 倍，样条的实测偏差变成 999 × 半径。已修，并且读数一旦大于探针自身跨度就不再作为偏差发布。
- **草图样条不能用控制点定义，只能采样逼近。** `Spline2D` 不暴露次数、节点矢量与控制点，`Factory2D.CreateSpline` 只吃「通过点」，所以 `catia_sketch_spline(control_points=…)` 在本地求值后采样绘制，回执同时给出采样偏差与**实测**的曲线偏差；采样点会作为点元素留在草图里（`GeometricElements` 没有 Remove），所以默认预算收到 0.03 mm、每段最多 32 点（0.3.147：二次 17 点、三次 33 点），需要更密就传 `tolerance` 或 `samples`，回执会说明代价。草图样条也无法做成周期曲线（`IsPeriodic` 只读），需要真正闭合请用 `catia_gsd_spline(closed=true)`。
- **草图的坐标读不回来。** 草图对测量接口什么都不答，所以「多视图是否对齐」只能由 pad 后读实体包围盒来证明，不能直接读草图位置。
- **投影到曲面的曲线不能分割或填充该曲面，但可以刻槽。** 实测：`gsd_split` / `gsd_fill` / `thick_surface` 在曲面上都失败，而同一闭合曲线在平面上分割正常；可行路线是 `catia_surface_engrave`（等深刻槽）。
- **在混合曲面上取的 measurable 量的是包住它的实体。** 面的面积、重心要用拓扑引用（`Face.N`），用 hybrid 引用会得到整体。
- **钣金只有参数，没有几何。** 没有 wall / flange / bend / unfold / flat-pattern：Automation 层的 `SheetMetalFactory` 不提供 `AddNew*`，只有 `CreateSheetMetalParameters` 与 `GetThickness()`。
- **V5 草图里没有文字。** 不是本项目缺功能：草图没有文字对象，字形要转成轮廓（内置单线字体 `catia_text_strokes`，或导入 DXF/SVG 轮廓）。
- **量不到时回执以 `UNVERIFIED:` 开头。** 遇到它请按回执指出的失败项处理，不要当成成功。

完整清单（三十余条，每条都带实测日期与格数）见 [README.en.md 的 Known limits](README.en.md#known-limits)。

## 开发

```bash
# 全部离线单测（不需要 CATIA）
.venv/Scripts/python -m pytest tests -q --basetemp=<全新临时目录>

# 工具定义数与路由数是否相等
.venv/Scripts/python tests/test_server.py
```

两条命令从 0.3.67 起跑同一个相等断言：曾经 smoke 脚本自带一份九个模块的清单，报出「108 个工具定义 vs 127 条路由」而 pytest 全绿——最强的检查恰好是 CI 没跑的那个。

真机验收脚本在 `scripts/b30_*_acceptance*.py`，每版发布前在装有 CATIA 的机器上跑一遍，结果写进 CHANGELOG。发版流程（打包、`.sha256`、GitHub release、元数据与字节双回校验）见 [PUBLISH.md](PUBLISH.md)。

## 许可证与来源

[MIT](LICENSE)。上游版权保留在 `LICENSE` 中（Adam M'HAMDI、Ondřej Schiller、Chong Zhu）；本 fork 的改动是在其之上的增补与修补，具体范围见 [FORK.md](FORK.md) 与 [CHANGELOG.md](CHANGELOG.md)。

不针对本 fork 的改进，欢迎回上游——它接受贡献。
