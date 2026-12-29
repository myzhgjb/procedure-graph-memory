# procedure-graph-memory · 过程图记忆

## 1. 项目介绍

重复任务不必每次重新推理出一份计划。本项目把 Agent 历史工具调用轨迹编码为带权过程图：参数归一化后合并相同步骤、统计节点与边上的成功率，遇到相似任务时用图搜索外推工作流，只向 prompt 注入一个约 50 token 的过程指针；复用结果还能通过反馈调整边权并清理失效过程。

## 2. 核心架构

- **canonical_args / TraceStep**：把路径、文件名、数字、密钥与带值 flag 归一化为 `{v}`，让不同参数但相同步骤的轨迹能够合并。
- **ProcedureGraph**：`record_trace` 增量更新节点（`occurrences / successes`）与边（`count / successes`），重兴奋高频连续子序列，剔除被更长高频路径覆盖的短路径。
- **search / extrapolate**：按任务词覆盖度、过程支持度、成功率与边权综合打分；从命中过程出发沿最高权重边外推更长工具链。
- **inject / feedback / prune**：生成 `[procedure:id ...]` 短指针并估算相对完整计划的 token 节省；正反馈提升成功率，负反馈降低边权并修剪低成功率过程；过程 ID 使用 SHA-256 保证跨进程稳定。

## 3. 目录结构

```
procedure-graph-memory/
  src/procedure_graph.py        # 核心实现（377 行，零第三方依赖）
  tests/test_procedure_graph.py # 14 项 unittest
  tests/make_screenshots.py     # 微软雅黑中文截图脚本
  screenshots/                  # 2 张真实运行截图
  README.md / .gitignore
```

## 4. 运行过程（真实实测）

```bash
python src/procedure_graph.py
python src/procedure_graph.py --save .work/graph.json
python -m unittest discover -s tests
```

实测输出节选：

```
=== 过程图记忆 · 真实运行 ===
图统计: {"traces": 5, "nodes": 6, "edges": 6, "procedures": 2, "feedback": 0}
任务: 发布前跑单元测试并检查依赖
指针注入: {"hit": true, "procedure_id": "proc-f51b7ba7", "score": 2.94, "pointer": "[procedure:proc-f51b7ba7 support=2 ok=100%] read_config -> run_tests -> check_deps (节点 read_config({v}),run_tests({v}),check_deps({v}))", "pointer_tokens": 45, "full_plan_tokens": 320, "saved_tokens": 275, "extrapolated": ["read_config", "run_tests", "check_deps", "install_deps"]}
全部候选过程:
  proc-f51b7ba7 score=2.94 support=2 [procedure:proc-f51b7ba7 support=2 ok=100%] read_config -> run_tests -> check_deps
  proc-db156f75 score=1.81 support=2 [procedure:proc-db156f75 support=2 ok=100%] check_deps -> install_deps -> run_tests
图外推工具链: ['read_config', 'run_tests', 'check_deps', 'install_deps']
负反馈后统计: {"traces": 5, "nodes": 6, "edges": 6, "procedures": 1, "feedback": 1}
```

测试：`python -m unittest discover -s tests` → Ran 14 tests, OK。

## 5. 截图说明

- `01-demo-output.png`：过程图统计、指针注入、图外推与负反馈修剪的真实输出。
- `02-unittest-result.png`：14 项 unittest 详细结果。

## 6. 与参考项目的差距

参考项目与出处：
- **Memorable**（YC 公司：把 tool-call trace 存成轻量图，相似任务用图搜索外推并注入 50-100 token 指针，宣称减少 60% 工具调用）：https://ycombinator.com/companies/memorable
- **cocoindex-io/cocomem**（直接索引各编码 Agent 的 session 日志，把「记什么」推迟到查询时）：https://github.com/cocoindex-io/cocomem
- **akitaonrails/ai-memory**（编译成 Markdown wiki、绑定 Git 仓库与 claim-once 交接）：https://github.com/akitaonrails/ai-memory

差距：本项目只做过程图归纳与指针生成，没有接入 Claude Code / Codex / Cursor 的真实 trace 采集，也没有向量检索与加密存储；任务相似度依赖词覆盖，未使用嵌入模型，参数归一化是规则式而非语义式。优势是零依赖、过程挖掘与反馈剪枝全部可验证，指针长度与节省量可直接量化。

## 许可

MIT License.
