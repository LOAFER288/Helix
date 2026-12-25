# BR-R0：记录匹配、参考覆盖范围与分层评测协议

- 协议版本：`br-eval-v0.8.1`；身份协议 `identity-v0.8.1`；修饰协议 `mod-eval-v0.8.1`；记录协议 `record-eval-v0.8.1`；归一化协议 `norm-v0.8.1`；表格协议 `table-identity-v0.8.1`。
- 源码：`nucleic/br_eval.py` 及 `nucleic/br_eval_*.py`；可复现对照脚本：`evaluation/brr/run_brr_comparison.py`。

## 1. 独立记录身份匹配（BR-R0.1）

匹配优先级（仅使用身份证据，禁止读取待评价字段值；`assert_no_evaluated_fields_in_identity()` 做防御性校验）：

1. `annotation_record_id`：`(publication, annotation_id)`，独立人工标注记录 ID；
2. `evidence_coordinate`：`(publication, physical_page, table_id, table_row, table_col)`；或显式共享的 `evidence_key`；
3. `compound_seq_experiment_measurement`：`(publication, compound_scope, compound_id, seq_id_no, strand_slot, experiment_id, measurement_id)`；
4. `compound_seq_experiment` / `compound_seq_measurement`；
5. `compound_seq_slot`：`(publication, compound_scope, compound_id, seq_id_no, strand_slot)`；
6. `compound_scoped`（仅完整记录粒度，不对单条链记录降级到仅化合物键）；`experiment_measurement`。

规则：
- 按层级顺序执行确定性一对一匹配，已配对记录退出后续层级；
- 同一身份键出现多条记录（1 对多、多对 1、多对多）时，**不做猜测配对**，整组标 `ambiguous`，记录 `duplicate_identity_*` 原因；
- 同一证据坐标但 `compound_id` 或 `annotation_id` 冲突时标 `ambiguous`，原因 `identity_conflict_same_evidence_coordinate`；
- 其余未配对记录标 `unresolved`，并记录原因；
- 主指标不使用任何相似度或模糊匹配；如需相似度仅作单独报告的辅助诊断（`similarity_diagnostic_only=True`）。

该机制保证：序列错误但身份正确的记录进入 CER 计算；序列正确但身份错误的记录不会混为 TP；同一序列可对应多个化合物、修饰、实验条件与测量结果。

## 2. 序列与 CER（BR-R0.2）

- 对每一对身份匹配且参考有序列的记录，计算原始序列文本与规范化碱基序列的 Levenshtein 编辑距离（替换/插入/删除分别统计），`CER = edits / reference_length`；
- 分别报告 `matched_sequence_cer`（原始）与 `normalized_matched_sequence_cer`（规范化：仅去空白与统一大小写，不纠错、不掩盖修饰或 OCR 错误）、`matched_exact_match_rate`、`cer_denominator_bases`、`cer_edit_counts`、`all_candidates` / `sirna_like`（18–28 nt）的 P/R/F1、`matched_record_count`、`unmatched_prediction_count`、`unmatched_reference_count`、`ambiguity_count`、`matched_coverage`；
- 未匹配参考记录进入 FN 与召回率分母，不静默删除；分母 0 返回「不可估计」。

## 3. 完整科研记录（BR-R0.3、BR-R0.6）

必填字段（17 项，见 `br_eval_record.COMPLETE_FIELDS`）：化合物身份、正义链/反义链序列、链角色、方向、双链配对、实验编号、细胞系/体系、浓度、时间、指标类型、测量值、单位、靶基因、序列—实验关联、字段级证据。

条件必填与字段状态：`reported` / `not_reported_in_source` / `not_applicable` / `ambiguous` / `missing_extraction` / `extraction_error`。原文未报告时须显式声明相同状态才算满足；`missing_extraction` 不等于 `not_reported_in_source`；缺失值不得填 0 或 `unknown` 视为正确。

有依据单位归一化（`norm-v0.8.1`）：
- 浓度 nM / μM(μM=uM) / mM → canonical nM（100 nM ≡ 0.1 μM）；质量浓度需分子量，不可换算；
- 时间 min / h / d → canonical h（48 h ≡ 2 days）；周以上不自动换算；
- 数值容差默认严格 0，仅显式传入 `numeric_tolerance` 时允许并登记；区间、均值±误差单独标记，不模糊合并；
- `remaining_expression_pct` 与 `inhibition_pct` 属不同指标，禁止等价或互推；不同细胞系、剂量、时间点、实验批次不得合并。

分层报告：单字段准确率、序列记录完整性、双链结构完整性、实验测量记录完整性、序列—实验关联完整性、完整科研记录严格匹配率、完整记录 P/R/F1。

## 4. 化学修饰（BR-R0.4）

评测单位：`record_identity + strand_id + coordinate_type + position + mod_type`。
位置编号约定：核苷酸 `1..N`（该链 5′→3′）；核苷间连接 `link:k-k+1`（连接第 k 与 k+1 位）；末端 `5prime` / `3prime`；偶联 `conjugate:<site>`；无碱基 `abasic:<position>`；未知 `unknown` / `raw:<原始记法>`。
报告：修饰类别、位置、类型与位置联合 P/R/F1；单链与双链完整修饰模式匹配率；未知修饰比例；无法解析修饰比例。未知修饰绝不自动推断为常见修饰。

## 5. 参考覆盖范围与额外候选（BR-R0.5）

参考类型：`complete_manual`（A 级完整人工）、`scoped_complete`（指定页/表范围完整）、`partial_public_db`（B 级不完整公开库，如 CMsiRNAdb）、`partially_verified`（仅部分核验）、`none`（无参考）。

额外预测候选分类：`confirmed_error`（已确认错误或非法碱基）、`unverified_candidate`（范围内未核验）、`reference_coverage_gap`（超出声明参考范围）、`confirmed_correct`（独立核验确认正确）。

- 未核验候选不计入 TP 或 FP；总体精确率/召回率不可估计时输出「不可估计」，并报告已核验范围指标、覆盖范围与分母；
- 仅显式给出上下界并注明成立条件时才报告 `precision_bounds`，不冒充真实准确率；
- 声明 `reference_complete=True` 或 `complete_manual` / `scoped_complete` 时，范围内未匹配预测计 FP；
- 评分脚本不输出「精确率上下界」字段值（当前 `precision_bounds=None`），避免误用。

## 6. 表格检测、页面覆盖与分层聚合（BR-R0.7、BR-R0.8）

表格身份：`(publication, physical_page, table_id)` 精确匹配优先，剩余同页 bbox 按 IoU 一对一贪心匹配（默认阈值 0.5，显式登记）；跨页逻辑表单独评测合并准确率。报告页面筛查、表格检测、单元格识别、行列归属、跨页合并指标。

页面覆盖真实计算：`total_pages`、`scanned_pages`、`parsed_pages`、`ocr_candidate_pages`、`ocr_executed_pages`、`structure_recovered_pages`、`record_extracted_pages`、`skipped_pages`（附原因）、`failed_pages`（附原因）、`truncated_candidates`；执行解析不计为成功提取（`parse_not_equal_extract=True`）。

`aggregate()` 默认严格隔离，禁止混合不同 `reference_level`、`reference_scope`、`evaluation_scope`、`protocol_version`；输出逐专利、逐家族、微平均、宏平均、有效分母、参考覆盖范围、可估计/不可估计指标数量、未匹配与歧义数量及分层计数（text/scan/hybrid PDF、有线/无线/跨页表、序列表、修饰表、实验测量表、来源与语言）。少于 5 篇给出样本量不足提示；无有效分母输出「不可估计」，绝不输出 0% 或 100%。

## 7. 旧版与新版口径不可直接比较

v0.8.0 的 `BR_BENCHMARK_REPORT.md` 中 A 级指标均为「不可估计」，但其评测器内部存在上述四项 P0；`docs/BRR0_LEGACY_METRIC_COMPARISON.md` 给出相同测试数据上的新旧对照，旧版带有虚高/失真指标的历史结果仅作诊断证据，不得作为科研结论引用。
