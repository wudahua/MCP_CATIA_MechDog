# 32 份跨软件三维建模 TXT 规范语料分析报告

> 扫描目录：`f:\WorkBuddy Space\2026-10-20-13-31-14\测试用例\建模文本汇总（20261227）`
> 语料规模：**32** 个 TXT 规范文件，合计 **5422.5 KB** / **39,258** 行（全部 UTF-8）。

## 1. 真值完整性与难度分层统计

| 指标 | 数量 | 占比 | 说明 |
|---|---:|---:|---|
| 包含体积真值 (`volume`) | 32/32 | 100.0% | 全部可用于 `catia_get_inertia` 体积精度核对 |
| 包含表面积真值 (`area`) | 32/32 | 100.0% | 可用于几何完备性双重指纹核对 |
| 包含质心真值 (`COG`) | 28/32 | 87.5% | 可识别特征方向反转、偏置错误与矩阵转置错误 |
| 包含拓扑真值 (`faces/edges/vertices`) | 31/32 | 96.9% | 可识别“体积盲区”（如漏倒角/错误圆角顺序） |
| 包含装配变换 (`O/X/Y/Z` 或 `Transform`) | 31/32 | 96.9% | 支持 L4 多件装配定位与窄相干涉审计 |

### 难度分层分布

- **L2–L3（单件/钣金/机箱类）**: 1 份
- **L4（常规多件机构/液压/传动装配，P≤20 或 I<30）**: 20 份
- **L4+（大型复杂装配 I≥30 或重曲面放样/扫掠件）**: 11 份

## 2. 特征族覆盖分布与 MCP 能力差距分析

| 特征族 | 出现文档数 | 占比 | `MCP_CATIA_MechDog` v0.6.1 覆盖状态 |
|---|---:|---:|---|
| `Pad` | 32/32 | 100.0% | 完全覆盖（`catia_pad` + 草图全套几何） |
| `Revolve` | 32/32 | 100.0% | 完全覆盖（`catia_shaft` / `catia_groove`） |
| `Cut/Hole` | 32/32 | 100.0% | 完全覆盖（`catia_pocket` / `catia_hole`） |
| `Fillet` | 32/32 | 100.0% | 完全覆盖（`catia_fillet` + `edge_anchors` + `catia_resolve_edge`） |
| `Mirror` | 32/32 | 100.0% | 完全覆盖（`catia_mirror`） |
| `Pattern` | 31/32 | 96.9% | 完全覆盖（`catia_circ_pattern` / `catia_rect_pattern`） |
| `Chamfer` | 29/32 | 90.6% | 完全覆盖（`catia_chamfer` + `edge_anchors`） |
| `Surface/Shell` | 29/32 | 90.6% | 部分覆盖（GSD 曲面与 `catia_shell`/`catia_thickness`；复杂 B 样条自由曲面仍需人工/近似） |
| `Sweep` | 20/32 | 62.5% | 基础覆盖（`catia_rib` / `catia_slot` / GSD sweep） |
| `Loft` | 16/32 | 50.0% | 基础覆盖（GSD loft / multi-section solid） |
| `SheetMetal` | 16/32 | 50.0% | 基础覆盖（`sheetmetal_tools`，不在 `core`/`solid` profile） |

> [!NOTE]
> 这里的关键词统计反映文本中**提及**的特征族（包括“无薄壁/无钣金/无样条”等否定声明），用于宏观分层；具体选中题目的几何与真值均已逐行回读原 TXT 确认。

## 3. 全部 32 份 TXT 规范清单

| # | 文件名 | 大小 | 行数 | 识别零件 (`Pxx`) | 识别实例 (`Ixxx`) | 分层 | 真值 (`V/A/C/T/M`) | 特征关键词 |
|---:|---|---:|---:|---:|---:|---|---|---|
| 1 | `5花开合机构_跨软件三维建模自然语言说明 v1.2.txt` | 37.9 KB | 316 | 5 | 13 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Surface/Shell |
| 2 | `Def Gearbox差速器_跨软件三维建模自然语言说明_v1.3.txt` | 331.5 KB | 1084 | 9 | 7 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Loft,Surface/Shell |
| 3 | `M113装甲车履带_跨软件三维建模自然语言说明_v1.3.txt` | 125.5 KB | 1411 | 9 | 94 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell |
| 4 | `gripper 机械爪_跨软件三维建模自然语言说明 v1.8.txt` | 200.9 KB | 2207 | 16 | 44 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Surface/Shell,SheetMetal |
| 5 | `二爪夹持机械臂_跨软件三维建模自然语言说明_v1.6.txt` | 196.1 KB | 1248 | 12 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell,SheetMetal |
| 6 | `全地形履带滑板车_跨软件三维建模自然语言说明_v1.6.txt` | 534.4 KB | 2163 | 34 | 89 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Surface/Shell,SheetMetal |
| 7 | `六足蜘蛛爬行机器人_跨软件三维建模自然语言说明_v1.6.txt` | 280.2 KB | 4411 | 19 | 16 | L4 | `V/A/C/-/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Surface/Shell,SheetMetal |
| 8 | `六足行走机构_跨软件三维建模自然语言说明_v1.5.txt` | 128.4 KB | 990 | 7 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Surface/Shell |
| 9 | `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt` | 99.6 KB | 1174 | 6 | 19 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell,SheetMetal |
| 10 | `四旋翼无人机_跨软件三维建模自然语言说明 v1.4.txt` | 148.8 KB | 1094 | 11 | 24 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell |
| 11 | `四足行走机构Spider_Bot_v1_跨软件三维建模自然语言说明_v2.0.txt` | 91.2 KB | 1206 | 11 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Surface/Shell |
| 12 | `娃娃机抓取机械爪_跨软件三维建模自然语言说明_v1.3.txt` | 85.7 KB | 963 | 16 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell,SheetMetal |
| 13 | `小小机器狗_跨软件三维建模自然语言说明_v1.5.txt` | 592.3 KB | 1171 | 21 | 77 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Loft,Surface/Shell,SheetMetal |
| 14 | `履带(节距86mm，63 节，总长213.3)_跨软件三维建模自然语言说明_rev2.txt` | 40.2 KB | 342 | 6 | 0 | L4 | `V/A/C/T/-` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep |
| 15 | `履带车底盘_跨软件三维建模自然语言说明_v1.4.txt` | 346.6 KB | 3093 | 31 | 70 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Pattern,Mirror,Loft,Surface/Shell,SheetMetal |
| 16 | `手动伸缩梯_跨软件三维建模自然语言说明_v2.txt` | 77.6 KB | 694 | 14 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Surface/Shell,SheetMetal |
| 17 | `指甲刀_跨软件三维建模自然语言说明_v3.0.txt` | 126.1 KB | 1163 | 6 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell,SheetMetal |
| 18 | `斜坡升降输送机简易机构_跨软件三维建模自然语言说明 v1.9.txt` | 126.0 KB | 875 | 5 | 4 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Surface/Shell |
| 19 | `斯图尔特机器人平台_跨软件三维建模自然语言说明_v1.2.txt` | 326.4 KB | 777 | 11 | 74 | L4+ | `V/A/-/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Mirror,Surface/Shell |
| 20 | `液压缸_跨软件三维建模自然语言说明_v2.5.txt` | 185.3 KB | 1971 | 9 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror |
| 21 | `火星车结构原型_跨软件三维建模自然语言说明_v1.5.txt` | 117.8 KB | 828 | 17 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Pattern,Mirror,Sweep,Surface/Shell,SheetMetal |
| 22 | `监视器显示器固定支架_跨软件三维建模自然语言说明_v1.7.txt` | 189.4 KB | 1762 | 20 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Surface/Shell,SheetMetal |
| 23 | `直列四缸发动机曲柄活塞机构_跨软件三维建模自然语言说明_v1.7.txt` | 138.1 KB | 1513 | 7 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell,SheetMetal |
| 24 | `简易单级齿轮泵_跨软件三维建模自然语言说明 v6.txt` | 60.0 KB | 404 | 11 | 14 | L4 | `V/A/-/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep |
| 25 | `简易护卫舰_跨软件三维建模自然语言说明_v2.txt` | 142.0 KB | 1617 | 0 | 0 | L4+ | `V/A/-/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell |
| 26 | `简易机械爪夹具结构_跨软件三维建模自然语言说明v1.2.txt` | 60.3 KB | 561 | 11 | 25 | L4 | `V/A/-/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell |
| 27 | `蜂鸟翅膀扑动机_跨软件三维建模自然语言说明_v1.5.txt` | 248.7 KB | 1170 | 9 | 23 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell,SheetMetal |
| 28 | `贴合式镜框太阳眼镜_跨软件三维建模自然语言说明_v1.4.txt` | 59.6 KB | 389 | 4 | 0 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell |
| 29 | `越野车车轮轮胎_跨软件三维建模自然语言说明_v1.8.txt` | 60.8 KB | 514 | 5 | 2 | L4+ | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell,SheetMetal |
| 30 | `配电箱_跨软件自然语言建模说明.txt` | 34.9 KB | 398 | 0 | 0 | L2-L3 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Pattern,Mirror,Surface/Shell,SheetMetal |
| 31 | `风力仿生兽机构_跨软件三维建模自然语言说明_v1.2.txt` | 165.1 KB | 1156 | 12 | 0 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Sweep,Loft,Surface/Shell |
| 32 | `齿轮传动圆形伸缩机构_跨软件三维建模自然语言说明_V1.3.txt` | 65.1 KB | 593 | 7 | 8 | L4 | `V/A/C/T/M` | Pad,Revolve,Cut/Hole,Fillet,Chamfer,Pattern,Mirror,Surface/Shell |

## 4. Benchmark 10 题精选依据（从真实 TXT 抽取）

为了同时兼顾 **阶梯难度覆盖（L1 → L4）**、**实测 SolidWorks 真值闭合度**、**常见跨 CAD 陷阱** 以及 **`--profile` 差异化区分度**，从语料中选取 3 份高成熟度、经多轮 TXT-only 实建闭环验证的规范抽取 10 个任务：

| 编号 | 难度 | 来源 TXT | 抽取对象 | 核心考察能力 | 适用 `--profile` |
|---|---|---|---|---|---|
| `T01` | L1 | `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt` | `P05` 台阶销 | 阶梯圆柱/回转体建模、体积与面积核对 | `core`+ |
| `T02` | L1 | `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt` | `P04` 衬套 | 空心环形对称拉伸 + 双端外圆 R1 圆角（无硬编码边号） | `core`+ |
| `T03` | L1 | `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt` | `P03` 阶梯实心轴 | 两级轴身 + 单端 R1 精确选边圆角（区分 X=0 与 X=-33） | `core`+ |
| `T04` | L2 | `5花开合机构_跨软件三维建模自然语言说明 v1.2.txt` | `P02` 基座圆盘 | 圆周阵列（5×Ø1 销）+ 中心 Ø12 通孔 + COG Z 校验 | `core`+ |
| `T05` | L2 | `5花开合机构_跨软件三维建模自然语言说明 v1.2.txt` | `P05` 驱动片 | 直线+圆弧复合腰形轮廓、双销、内腰形通槽 | `core`+ |
| `T06` | L2 | `指甲刀_跨软件三维建模自然语言说明_v3.0.txt` | `P05` 指甲锉双凸缘扁圆环 | 典型建模顺序陷阱（双凸缘+R1.2 圆角与 Ø6.1 通孔次序） | `core`+ |
| `T07` | L3 | `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt` | `P02` 十字块 | 4× 5×5×45° 倒角 + 三向正交 Ø12 通孔（经典盲孔陷阱） | `core`+ |
| `T08` | L3 | `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt` | `P06` 大轴体 + 改模 + 导出 | 三段轴 + 环形槽 + 扁平槽口 + `@alias` 语义面增厚改模 + STEP 导出 | `solid`+ |
| `T09` | L4 | `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt` | `P06-1` + `4× P05` 子装配 | §8 真实 3×3 变换位姿导入 + 两阶段窄相审计消除 4 处 AABB 假阳性 | `full` / `assembly`* |
| `T10` | L4 | `十字接头万向节_跨软件三维建模自然语言说明_v1.3.txt` | `P02` + `P03` 对齐改模与审计 | `catia_solve_alignment` 对齐 → 移入干涉 → 会话 STL 缓存复判与 MD 报告 | `full` / `assembly`* |

*注：`assembly` profile 不包含草图/拉伸工具，需通过 `--prebuilt-parts-dir` 传入预建好的 `.CATPart` 执行 `T09`/`T10`。

### 暂不纳入首批 10 题的类别（后续可扩展为 v2 Benchmark）
- 重自由曲面 / 样条放样件（`贴合式镜框太阳眼镜`、`简易护卫舰`、`蜂鸟翅膀扑动机`、`越野车车轮轮胎`）：依赖未导出的 NURBS 节点矢量，原 TXT 自身标记为 L2 近似。
- 超大实例装配（`M113装甲车履带` 94 实例、`全地形履带滑板车` 89 实例、`小小机器狗` 77 实例、`斯图尔特机器人平台` 74 实例）：适合作为后续性能与压力评测集（Stress Benchmark），不适合作为默认每次回归的快速 AI 对比集。
- 工程图与出图交付类：当前按项目范围规划明确跳过。
