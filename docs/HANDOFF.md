# Helix 当前交接

- **阶段与当前状态**。负责人已接受 7.2，里程碑 A 合并原 7.3 和 10。2026-12-23 完成“文献建设工具收尾”整改（无人值守续建、退避重试、网络熔断、统一解释器、拒绝静默降级、一键启动与实时进度）；等待负责人验收，未进入里程碑 B。
- **实际索引（仓库外受控目录）**。`../output/phase7.1-pilot/` 当前活动发布为 **hybrid**：6 篇已核验全文、324 个片段、Chroma 本地词项向量可用；另有 487 篇旧摘要、30 张 AI 专题书目卡片。本轮续建新增 PMC6765208、PMC8215415 两篇，并把原 FTS-only 索引升级为 hybrid。
- **建设清单状态**。`manifests/build-expansion-a1.json`：候选 352 条、相关 323 条、可尝试 187 条、已索引 6 篇、距目标 100 尚缺 94 篇；首个批次 `build-expansion-a1-0` 仍有 7 条读取超时可重试记录，批次处于 `paused`，其余 177 条在计划中待处理。网络当前对 JATS 整篇下载不稳定（metadata 查询正常、全文读取约 15–30 秒后超时），需在后续窗口续建。
- **验证证据**。Python 3.13.9（`.venv` → `../output/phase6-supplement-e518b0b/venv`，含 ChromaDB 1.5.9）。全量自动化 **215/215** 通过，0 失败；离线评测 **46/50** 与历史一致；模型 API 0 次、费用 0。真实网络验证：续建 26 次请求（其中全文请求 13 次），成功下载并索引 2 篇；随后熔断实测在 3 次连续读取超时后打开、冷却 8 秒探测再次超时后硬停止，索引保持 6 篇不变。详见[扩容验收](MILESTONE_A_EXPANSION.md#2026-12-23-续建整改实测)。
- **一键命令**。启动网页：`./Start-Helix.ps1`（可 `-Port 8512`）。续建文献（默认运行号 `expansion-a1`、目标 100、单次上限 90 分钟，自动读取清单里的批准文字）：

```powershell
./Start-LiteratureBuild.ps1
# 小步验证示例：仅允许本次最多新增 2 篇并在 8 分钟后收尾
./Start-LiteratureBuild.ps1 -MaxNew 2 -MaxMinutes 8
```

  也可直接 `python -m literature.build <run_id> --target 100 --basis "…"`；新增参数见 `python -m literature.build --help`。默认要求 ChromaDB，缺库或试图把活动 hybrid 索引降为 FTS-only 会拒绝执行，必须显式加 `--allow-fts-fallback` 才会带记录地降级。环境解析由 `scripts/helix_runtime.ps1` 统一负责，可用 `HELIX_PYTHON` 覆盖。
- **剩余事项**。待许可复核文献继续隔离；新授权只对已登记原件及本机负责人有效，禁止外发、公开展示和旧日志留存。全文建设尚未达到 50/100 篇目标，建议由负责人在网络稳定窗口重跑一键脚本，断点会从检查点继续。R13 仍阻塞付费试点。真实 PDF 跨格式、盲测、人工语义核对、真实浏览器和资源峰值仍见[任务清单](TASKS.md)。里程碑 B（小核酸结构化数据库与专利提取）只可开始阅读与准备，功能实现范围等待负责人批准。

## Astra 独立审查文件

| 文件 | 审查重点 |
| --- | --- |
| [验收报告](PHASE_6_REPORT.md)、[任务清单](TASKS.md)、[设计决策](DECISIONS.md) | 复核基线证据、待决选择和阶段开工边界 |
| [架构](ARCHITECTURE.md)、[文献流程](LITERATURE_WORKFLOW.md) | 核查版本化引用、许可撤回和索引可见性，确认持久任务的审批、恢复和预算边界 |
| [数据标准](DATA_SCHEMA.md)、[专利流程](PATENT_WORKFLOW.md)、[评测](EVALUATION.md) | 核查证据与测量修订粒度、跨表关联和复核发布是否能用固定样本验收 |
