# BR-3～BR-6 分层提取、模型辅助与批量工作台架构说明

- 适用版本：Helix `v0.8.0` 开发检查点（基于 `v0.7.3`，commit `c557585`）
- 代码基线：BR-3/BR-4 检查点 `b6b8efc`，BR-5/BR-6 待提交
- 原则：确定性解析优先、辅助来源显式登记、不绕过 v0.7.3 证据闸门与内容哈希审核、不调用付费 API、不回填官方参考库

## 1. 总体分层

| 层 | 模块 | 职责 | 证据等级 | 能否进入正式数据 |
| --- | --- | --- | --- | --- |
| L0 确定性主线 | `nucleic/extraction.py`、`nucleic/image_tables.py`、`nucleic/description_html.py` | 原生文本层、局部 OCR、出版方描述节表格、ST.25/ST.26 | 原文定位可重放 | 经 v0.7.3 审核与内容哈希绑定后可以 |
| L1 辅助恢复 | `nucleic/page_pipeline.py`、`nucleic/br_scan_ingest.py`、`nucleic/br_description_ingest.py` | 分层页分类、两阶段低成本筛页、整页扫描 OCR 行列恢复、描述表候选入库 | `confidence=ocr_low_confidence` / `auxiliary_text`，逐行可重放 | 不可以，需人工核对原件 |
| L2 模型辅助 | `nucleic/br_model_assist.py` | 局部证据窗口 → JSON Schema 输出 → 逐字证据绑定 → 不确定性分级 | 逐字引用证据窗口，但 `model_verified=False` | 不可以，默认离线 Mock |
| L3 拒绝 | 同上 `rejected` | 字段无原文依据、引用不在证据窗口内 | 不入库 | 不可以 |

所有辅助候选写入 `evidence` 表时均登记 `extraction_method`、`parser_version`、`physical_page`、`table_id`、`table_row`、`table_col` 与 `bbox_json`，可通过 `Store.replay_evidence()` 从原件重放；`nucleic/store.py` 中新增 `publisher_html_table` + `desc_tN` 分支，保证描述表逐行证据可重放。

## 2. BR-3 分层页面解析与两阶段筛查

`nucleic/page_pipeline.py`（`page-pipeline-v0.8.0`）逐页读取 PyMuPDF 文本层与嵌入图像覆盖率，将页面分为四类：

- `native_text`：字符数 ≥ 120 且单页最大图像覆盖 < 50%；
- `hybrid_text_fullpage_scan`：有文本层但含大块整页扫描图；
- `embedded_fullpage_scan`：字符数 < 120 且图像覆盖 ≥ 50%；
- `low_text_image`：低文本低覆盖页。

`select_candidate_pages()` 先按关键词（`nM`、`%`、`抑制`、`SEQ`、`IC50` 等）和整页扫描图线索做低成本筛页，再仅对候选页做高分辨率 OCR，避免全页统一 OCR。`multiscale_sequence_recheck()` 提供多尺度 OCR 复核接口，输出 `suspicious_chars` 与 `requires_human_review`，策略固定为 `never_auto_correct_sequence_characters`——只提示疑似字符，禁止自动纠正碱基或修饰。

`nucleic/description_html.py`（`desc-html-v0.8.0`）只解析 Google Patents 页面 `<section itemprop="description">` 内的表格，排除引证与同族元数据噪声；对 HTML5 隐式闭合 `<table>` 做 `</section>` 兜底 flush。

## 3. BR-4 候选恢复与关联边界

- **出版方描述表**（`nucleic/br_description_ingest.py`）：将描述表序列行登记为 `publisher_html_table` 证据与 raw 候选，角色固定 `unknown`，不猜靶基因、不补实验条件、不自动纠错。
- **整页扫描 OCR 读数**（`nucleic/br_scan_ingest.py`，`br-scan-ingest-v0.8.0`）：150 DPI 单页 OCR，按文本框坐标聚行（y 容差）、按列排序恢复行列与多列对齐块；`_find_header_rows()` 跳过页眉/页码伪多列行；`_metric_type()` 严格区分 `remaining_expression_pct`、`inhibition_pct`、`ic50_nM`、`unknown_metric`，不合并不同指标，不把缺失值填 0。每条读数附字段级证据与 `qc_issues=[]`。
- **不硬编码单篇专利**：表号、段落号、化合物别名与实验条件均不写死为通用规则；跨证据关联仍受 `nucleic/association_guard.py` 与 `nucleic/evidence_gate.py` 约束。

## 4. BR-5 模型辅助接口

`nucleic/br_model_assist.py`（`br-model-assist-v0.8.0`）复用 `nucleic/documents.py` 的 `semantic_extract_interface`、`SEMANTIC_SCHEMA`、`validate_semantic_output` 与 `nucleic/semantic_budget.py` 的预算/外发授权/持久化缓存：

- 默认 `model_adapter=None` → `BrMockModelAdapter` 离线确定性 Mock，`model_verified=False`、`network_requests=0`、`estimated_cost_cny=0`；
- 真实 OpenAI 兼容适配器必须显式 `egress_authorized=True` 与 `cost_cap_cny>0`，否则返回 `egress_not_authorized` 或 `budget_exhausted`，不发请求；
- 每条输出必须有 `evidence_key` 与 `evidence_quote`，且所有字段值可在对应证据窗口逐字定位；否则进入 `L3_rejected`；
- 通过校验的记录统一标 `L2_model_assisted_candidate`、`confirmed=False`，准入策略明确禁止直接写入正式数据。

## 5. BR-6 批量工作台与审核队列

`nucleic/br_batch.py`（`br-batch-v0.8.0`）复用 `nucleic/tasks.py` 的 `TaskRunner` 状态机：

- `enqueue()` 按 `公开号 + PDF SHA-256 + 配置哈希` 去重；
- `run_next()` 依次执行 `classify → extract → scan_ocr → persist` 检查点，支持失败后原位恢复；
- `cached_page_classification()` 按 `PDF SHA-256 + PIPELINE_VERSION` 缓存页面分类，避免重复扫描；
- `pause()` / `resume()` / `retry_failed()` 支持暂停与恢复；
- `review_queue_summary()` 汇总表计数、未解决 QC 与风险优先级，只提示人工核对，不提供直接发布按钮。

Streamlit 入口 `nucleic/workbench.py::render_br_batch_workbench()` 通过 `HELIX_BR_BATCH_UI=1` 显式开启（默认入口不变），正式审核仍引导至「人工审核工作台」按 v0.7.3 内容哈希绑定执行。

## 6. 开发集与验证集实测（2026-12-24，`b6b8efc`）

脚本：`output/br_work/br34_dev_eval.py`；结果：`output/br_work/br34_dev_eval.json`；**不含冻结测试集**。

| 范围 | 篇数 | 主线序列候选 | 主线测量候选 | 描述表序列条目 | OCR 候选页 | 耗时合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| development | 13 | 278 | 7 | 11,720 | 235 | 约 195 s |
| validation | 3 | 32 | 0 | 452 | 20 | 约 23 s |
| 合计 | 16 | 310 | 7 | 12,172 | 255 | 219.3 s |

与 v0.7.3 基线逐篇一致（6 篇重叠专利的序列与测量数无回退）。描述节表格主要集中在 US 家族公开文本：`US20240309370A1`（82 表 / 13,903 行 / 11,720 条序列条目）、`US20230013022A1`（76 表 / 1,397 行 / 452 条序列条目）；多数 CN/WO 公开 HTML 的描述节表格为 0，不能把描述表解析当作 CN/WO 扫描 PDF 的通用解法。

整页扫描 OCR 读数恢复已在 `CN112020556A` 第 212 页实测：单页恢复 120 条读数候选（如 `AD-288094.1 | 66.8 | remaining_expression_pct | 0.1NM`），持久化后 `compound=4, strand=3, experiment=120, measurement=120, integrity=ok`。这些仍为 raw/L1 候选，未经人工核对与审核发布，不计入正式科研数据。

## 7. 尚未解决与边界

1. 独立人工金标准仍为 0 条，A 级参考标准空缺；B/C/D 级不与 A 级混合。
2. 描述表序列条目数量大（单篇上万条），需 BR-6 队列与人工优先级排序控制审核工作量，不能把候选数当作提取准确率。
3. CN/WO 整页扫描 OCR 的碱基字符错误风险仍高，禁止自动纠错，必须对照原件与序列表交叉核验。
4. 冻结测试集 5 篇尚未运行，BR-7 前不得查看或据此调参。
5. 模型辅助接口未调用真实付费模型，L2 辅助效果尚未验证，不得宣称模型语义辅助已产生科研收益。
