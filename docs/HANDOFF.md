# Helix 当前交接

- **阶段与当前状态**。负责人已批准里程碑 B；2026-12-24 完成 B1–B7 本地连续开发与验收，**等待负责人真实科研场景验收**，不自动进入里程碑 C，未修改云端生产环境。里程碑 A（2026-12-23 文献建设工具收尾整改）保持已交付状态，文献扩容目标仍未达到。详见[里程碑 B 报告](MILESTONE_B_REPORT.md)。
- **里程碑 B 一键启动**。在 `my_agent` 目录运行 `.\Start-Helix-B.ps1`（默认 `http://127.0.0.1:8513`，自动设置 `HELIX_MILESTONE_B_UI=1`，原有问答/管线/试验页签保持不变）。默认工作台使用本地受控库 `../output/milestone-b-runtime/nucleic_db.sqlite3`，可用环境变量 `HELIX_NUCLEIC_DB` 指向其他库。
- **里程碑 B 实测基线**。全量自动化 **250/250** 通过（既有 215 + 新增 35）；历史离线评测 **46/50**；真实专利专项评测开发集 20/20 序列完全匹配、0/474 碱基错误、物理页 20/20、双链候选 7/7、7/7 数值与单位及条件、处理 4.34 s；修饰 `partial_rule_only_not_fully_evaluated`，独立人工核对 0 条，付费 API 费用 0 元；数据库完整性 ok、外键违规 0。真实浏览器登录、三页签渲染、序列检索与 CMsiRNAdb TSV 导出均 0 错误。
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
- **剩余事项**。待许可复核文献继续隔离；新授权只对已登记原件及本机负责人有效，禁止外发、公开展示和旧日志留存。全文建设尚未达到 50/100 篇目标，建议由负责人在网络稳定窗口重跑一键脚本，断点会从检查点继续。R13 仍阻塞付费试点。里程碑 B 仍待负责人真实科研场景验收：独立人工核对金标准（当前 0 条）、扫描件本地 OCR、网页 Excel 导入入口、课题组模板逐字段终验、人工审核工作量统计与云端发布均未做；真实 PDF 跨格式、盲测、人工语义核对和资源峰值仍见[任务清单](TASKS.md)。

## Astra 独立审查文件

| 文件 | 审查重点 |
| --- | --- |
| [验收报告](PHASE_6_REPORT.md)、[任务清单](TASKS.md)、[设计决策](DECISIONS.md) | 复核基线证据、待决选择和阶段开工边界 |
| [架构](ARCHITECTURE.md)、[文献流程](LITERATURE_WORKFLOW.md) | 核查版本化引用、许可撤回和索引可见性，确认持久任务的审批、恢复和预算边界 |
| [数据标准](DATA_SCHEMA.md)、[专利流程](PATENT_WORKFLOW.md)、[评测](EVALUATION.md) | 核查证据与测量修订粒度、跨表关联和复核发布是否能用固定样本验收 |
