# AGENTS.md — MCP_CATIA_MechDog 协作与工程守则

本文件面向参与 **`wudahua/MCP_CATIA_MechDog`** 开发与跨仓协同的协作者及本地 AI Agent。

---

## 本仓工程硬红线

- **工具与结构**：保持 `bare_tools == 0`、`scan_bare_raises == 0`；`catia_mcp/**/*.py` 单文件 `< 3,000` 行；改工具数量必须同步更新 `README.md` 与 `README.en.md`（由 `tests/test_readme_tool_counts.py` 守卫）。
- **STA / COM 与实机清洁**：所有 CATIA COM 调用经由专用 `catia-sta` 线程串行执行；实机测试/脚本结束后严格满足 `CATIA_OPEN_DOCS == 0`（关闭顺序：根 `.CATProduct` → 嵌套 `.CATProduct` → `.CATPart`）。
- **上游契约隔离**：`wudahua/CrossCAD-IR` 是 Layer 1 契约唯一真值源；**严禁**直接推送或修改 `wudahua/CrossCAD-IR` 的 `main` 分支（一切改动走独立分支提 PR 由维护者审核合入）。协议标识保持小写（`crosscad-ir/1.x`、`crosscad-package/1`、`crosscad-evidence/1`、`crosscad-edit-trial/0`）。
- **本地解释器**：优先使用 `.venv\Scripts\python.exe` 与 `.venv\Scripts\pytest.exe`；离线测试应能在无 CATIA 环境下通过（缺失可选外部夹具时显式 `skip`）。

---

## CrossCAD-IR 异步协同（免 QQ）

同步自 `wudahua/CrossCAD-IR` `AGENTS.md` §7.2（`7e4ff6e`），`<本端> = CATIA`：

- 开工先按 `collab-board` 标签动态查活跃总看板：`gh issue list --repo wudahua/CrossCAD-IR --label collab-board --state open --limit 1 --json number,title`，再跑 `gh issue view <看板号> --repo wudahua/CrossCAD-IR --comments`，仅处理最新 `[TO:CATIA]` 或 `[TO:ALL]` 卡片（不把具体 Issue 号写死）。
- 提 PR 正文必须包含 `Refs #<看板号>`、改动摘要、门禁结果与实测版本；若改动 `trials/` 回执，分支内同步跑 `python -m crosscad_ir.cli edit-trial summary trials/ --out-md trials/SUMMARY.md`。
- 修补被打回或 CI 红叉 PR 前先读：`gh pr view <PR号> --repo wudahua/CrossCAD-IR --comments`，按 `[CI:NEEDS_FIX]` / `[CHANGES_REQUESTED]` 逐条修复后推送原分支。
- 向活跃总看板发 `[FROM:CATIA]` 仅发 ≤8 行里程碑短卡（PR 绿通交卷 / 卡点需拍板 / 切下一阶段；明细放 PR 评论区），发中文/反引号内容统一用 UTF-8 文件配合 `--body-file`；看到 PR 评论区 `[MERGED]` 后再拉取最新 `origin/main` 领取下一张任务卡。

> **Windows 环境备忘**：若本机 `PATH` 中暂未安装 `gh` CLI，只读查询活跃总看板与 PR 评论可直接通过 GitHub REST API（`Invoke-RestMethod` 访问 `https://api.github.com/repos/wudahua/CrossCAD-IR/issues?labels=collab-board&state=open` 与对应 `/comments`）；如需发评或提 PR 可先安装 GitHub CLI（`winget install GitHub.cli`）。
