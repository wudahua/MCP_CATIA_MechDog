# CATIA AI Modeling Benchmark Suite (`benchmarks/`)

基于真实 32 份跨软件三维建模自然语言规范（TXT）提炼的 **10 题阶梯难度 CATIA AI 建模实战评测集**，用于统一衡量不同模型 / Agent 与不同 MCP `--profile`（`core` / `solid` / `surface` / `assembly` / `full`）的真实表现：

- **一次通过率（First-Pass Rate %）**
- **体积 / 表面积 / 质心精度（`volume_delta_pct` / `area_delta_pct` / `cog_distance_mm`）**
- **拓扑精度（Face Exact Match %，同时记录 SolidWorks 源拓扑与 CATIA 实测拓扑）**
- **平均工具调用轮次（Avg Tool Calls）与耗时（Elapsed Time）**
- **文档零泄漏校验（`docs_before == docs_after`）**
- **工具 Schema 开销（`tool_count` / `schema_kb`）**

## 目录结构

- [corpus_analysis.md](corpus_analysis.md)：全部 32 份 TXT 规范的盘点、特征族分布与选型依据。
- `tasks/T01_*.json` … `tasks/T10_*.json`：10 道标准化评测题定义（含中文自然语言 Prompt、来源追溯、工具需求、SolidWorks 真值与容差）。
- [run_benchmark.py](run_benchmark.py)：统一运行器、离线评分器与多运行排行榜对比工具。

## 题目总览（L1 → L4）

| ID | Tier | 名称 | 来源 TXT / 零件 | 核心考点 | 端到端可用 Profile |
|---|---|---|---|---|---|
| `T01` | L1 | 台阶销 | 十字接头万向节 / P05 | 基础台阶圆柱回转/拉伸 | `core`, `solid`, `surface`, `full` |
| `T02` | L1 | 衬套 | 十字接头万向节 / P04 | 空心环对称拉伸 + 双端 R1 精确选边圆角 | `core`, `solid`, `surface`, `full` |
| `T03` | L1 | 阶梯实心轴 | 十字接头万向节 / P03 | 两级轴身 + 单端 R1 圆角（坐标区分） | `core`, `solid`, `surface`, `full` |
| `T04` | L2 | 基座圆盘 | 5花开合机构 / P02 | 5×圆周阵列销 + 中心通孔 + COG 校验 | `core`, `solid`, `surface`, `full` |
| `T05` | L2 | 驱动片 | 5花开合机构 / P05 | 复合腰形轮廓 + 双销 + 内腰形通槽 | `core`, `solid`, `surface`, `full` |
| `T06` | L2 | 双凸缘扁圆环 | 指甲刀 / P05 | 建模顺序陷阱（凸缘+R1.2 圆角 vs Ø6.1 孔） | `core`, `solid`, `surface`, `full` |
| `T07` | L3 | 十字块 | 十字接头万向节 / P02 | 4×5×5 倒角 + 三向正交 Ø12 通孔（盲孔陷阱） | `core`, `solid`, `surface`, `full` |
| `T08` | L3 | 大轴体 + 改模 + 导出 | 十字接头万向节 / P06 | 环槽/扁平槽 + `@alias` 语义面增厚 + STEP 导出 | `solid`, `surface`, `full` |
| `T09` | L4 | 轴-销子装配审计 | 十字接头万向节 / P06-1 + 4×P05 | §8 实测矩阵位姿 + 窄相审计消除假阳性 | `full`（`assembly` 需预建零件） |
| `T10` | L4 | 对齐改模与缓存干涉审计 | 十字接头万向节 / P02 + P03 | `catia_solve_alignment` + 缓存复判 + MD 报告 | `full`（`assembly` 需预建零件） |

## 快速使用

```powershell
# 1. 离线查看题库与各 --profile 兼容性及 Schema 体积矩阵
python benchmarks/run_benchmark.py --list

# 2. 在实机 CATIA V5 上跑参考解（默认 full，可同时导出零件供 assembly profile 复用）
python benchmarks/run_benchmark.py --mode live --profile full --label "v0.6.1-ref-full" `
  --save-parts-dir "$env:TEMP\catia_bench_parts" `
  --json out/bench_full.json --md out/bench_full.md

# 3. 对比不同 --profile（core / solid / assembly / full）
python benchmarks/run_benchmark.py --mode live --profile core --label "v0.6.1-ref-core" --json out/bench_core.json
python benchmarks/run_benchmark.py --mode live --profile solid --label "v0.6.1-ref-solid" --json out/bench_solid.json
python benchmarks/run_benchmark.py --mode live --profile assembly --label "v0.6.1-ref-assembly" `
  --prebuilt-parts-dir "$env:TEMP\catia_bench_parts" --json out/bench_assembly.json

# 4. 生成多模型 / 多 profile 排行榜对比报告
python benchmarks/run_benchmark.py --compare out/bench_core.json out/bench_solid.json out/bench_assembly.json out/bench_full.json `
  --md out/leaderboard.md --json out/leaderboard.json

# 5. 对外部 LLM / Agent 提交的实测 JSON 离线评分
python benchmarks/run_benchmark.py --mode grade --submissions my_agent_run.json `
  --json out/my_agent_graded.json --md out/my_agent_graded.md

# 6. 真实 LLM 自动评测驱动（支持 openai / anthropic / gemini / mock）
python benchmarks/eval_agent.py --provider mock --profile core --tasks T01,T04 `
  --json out/eval_mock.json --md out/eval_mock.md --transcripts-dir out/transcripts

python benchmarks/eval_agent.py --provider openai --model gpt-4o `
  --base-url https://api.openai.com/v1 --api-key-env OPENAI_API_KEY `
  --profile solid --json out/eval_gpt4o_solid.json --md out/eval_gpt4o_solid.md
```

## 外部 Agent 提交 JSON 格式（`--mode grade`）

```json
{
  "label": "claude-sonnet-core",
  "model": "claude-sonnet",
  "profile": "core",
  "results": {
    "T01": {
      "status": "OK",
      "first_pass": true,
      "tool_calls": 6,
      "elapsed_s": 4.2,
      "measured": {
        "volume_mm3": 508.938,
        "area_mm2": 490.088,
        "cog_mm": [-7.2, 0.0, 0.0],
        "faces": 5,
        "edges": 4
      }
    }
  }
}
```
