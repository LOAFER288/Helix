# Helix 当前交接

- **阶段与当前状态（最新）**。负责人对 B++ `v0.7.0`（`8468c72`）人工核对 `CN107365771B` PDF 第 9–10 页给出 **CONDITIONAL PASS** 后，2026-12-24 已完成 **里程碑 B++ 负责人验收问题专项整改**：修复化学修饰遗漏（表 2 位图区域 OCR + 网格/合并单元格切分 + `(mU)` 官方词条 + 8 个修饰列派生，废弃官方 TSV 反查配对）、靶基因遗漏（`gene`/`experiment.gene_id` 持久化 + 合并单元格继承与页内证据约束、取消字母序默认猜测）、修饰方向转换（单元级 `reverse_notation_direction` 替代 `[::-1]`，双重反转恒等、未知保留原文进审核）；补齐 `pdf_raster_table_ocr` 证据重放、`resolve_qc_issues` 留痕解除及网页 QC 解除表单、`integrity_eval.py` 9 指标与五类归因、四表（共五表）`.xlsx` 验收工作簿与留出 `0.0` 不可估计修正。**全量 305/305 通过（0 跳过）、历史 RAG 46/50；D1–D7 原文提供但遗漏从 56 格降为 0，完整科研记录匹配率 0/7→7/7（9 项语义口径核心指标全 1.0）**；剩余与官方字符串差异为 4 个原文未提供的外部数据库字段（28 格）与 3 类语义等价格式变体（21 格）。独立人工金标准仍为 0 条，开发复核不代表独立人工验收。**暂停等待负责人再次验收**；不自动进入里程碑 C，未修改云端生产环境，付费 API 0 元。详见[专项整改报告](BPP_ACCEPTANCE_REMEDIATION_REPORT.md)；验收 Excel 位于 `../output/Helix_B++专项整改验收工作簿_CN107365771B.xlsx`，重提审核发布库为 `../output/milestone-b-runtime/bpp_remediation_reviewed.sqlite3`（7 个 published 修订），正式 TSV 为 `bpp_remediation_cmsirnadb.tsv`。注意：旧 B++ 报告中“7/7 逐字段一致”已勘误撤回（见[里程碑 B++ 报告](MILESTONE_B_PLUS_PLUS_REPORT.md)顶部说明）。
- **B++ 旧版状态与产物（历史存档）**。`v0.7.0`（`8468c72`）时全量 **286/286**、RAG **46/50**；修饰 4 列与 `Target_Gene` 在导出中实为空值，闭环演示库 `bpp_workflow_demo.sqlite3`、旧样例 `bpp_cmsirnadb_sample.tsv` 保留作整改前对照基线，勿再当作正确交付样例。详见旧[里程碑 B++ 报告](MILESTONE_B_PLUS_PLUS_REPORT.md)。
- **里程碑 B++ 实测摘要（历史存档，其中“逐字段一致”结论已被勘误撤回）**。当时全量 **286/286** 通过（0 跳过）、历史 RAG **46/50**、5 库完整性与旧库迁移兼容通过；碱基还原原始逐字 90.13%、有据规范化 91.48%、碱基错误率 0.9791%；旧称 CN107365771B D1–D7“7/7 逐字段一致”经负责人核对不实（实际只核对了序列与抑制率等部分列），已于 `v0.7.1` 勘误撤回；独立留出 `CN112020556A` 冻结实测召回 0%、实验覆盖 0%、证据重放 249/249，研发目标**未达标**且已如实标注；真实 Chrome 登录/上传/提取/证据/修订/审核拒绝/导出 0 错误（修 3 个界面与幂等缺陷）；付费 API 0 元、独立人工金标准 0 条。产物在 `../output/milestone-b-runtime/`，开发演示库 `bpp_workflow_demo.sqlite3`、闭环导出 `bpp_cmsirnadb_sample.tsv`。
- **里程碑 B+ 实测摘要**。全量自动化 **273/273** 通过（0 跳过）；修饰官方 79,394 条严格一致 **91.43%**、官方口径归一化 **97.82%**（基线 83.33%），独立类别位置评测 F1 0.9561；本地 RapidOCR 实测 WO2023138663A1 **131/131 页**成功（642 s），102–110 页识别表 1–15（表 11 实读 4 化合物×7 浓度抑制率），CN107365771B 18 页成功（113 s）；官方参考库独立导入 43,153 行（0 失败/0 缺失）；留出专利 `WO2023003922A1` 证据重放 **515/515 `replayed_ok`**，siRNA 样候选完全匹配 17/21（80.95%），实验数据覆盖率 0%，真实人工审核/修订仍为 0 条；付费 API 费用 0 元。关键输出在 `../output/milestone-b-runtime/`。
- **B+ 一键启动与库**。`./Start-Helix-B.ps1`（默认 `http://127.0.0.1:8513`）；B+ 五专利重跑库为 `../output/milestone-b-runtime/bplus_patents_noocr.sqlite3`（可用 `HELIX_NUCLEIC_DB` 指向）。本地 OCR 使用独立环境 `../output/ocr-venv`（依赖见 `requirements-ocr.txt`），不装入主环境；无 OCR 环境时 OCR 返回失败状态不影响主流程。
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
