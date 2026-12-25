# v0.8.2 最终验收报告：23 问逐项答复

版本：**v0.8.2 — Gold Standard Pipeline & Independent Annotation Checkpoint**
基线：`b4d7859`（`v0.8.1`）；最终全量 **431/431 OK**、RAG **46/50**、v0.7.3 回归 **EXIT=0**；付费 API **0 元**；云端生产未改；真实 A1/A2/C1/C2 参考数据均 **0 条**。

> 每项结论均附实际源码行号、测试、日志或原始证据文件；涉及「未达到」的项目如实标注，不以「全部完成」概括。

---

### 1. 上轮四项 P0 和两项 P1 缺陷是否真实复现？

**是，7/7 真实复现**（含 P0-2 的两种独立表现，合计 7 项）。
- 证据：`output/brr_work/brr_v082_defect_reproduction.json`、`output/brr_v082_final_repro.log`；复现脚本 `evaluation/brr/run_brr082_repro.py`，导入冻结旧实现 `evaluation/brr/brr_gold_standard_v081_legacy.py`，不修改真实金标准库。
- 逐项：`P0-1_frozen_version_overwrite` `overwritten=true`（`e7adab5d…`→`f9e43ce3…`）；`P0-2_manual_only_no_scientific_fields` `A_level_record_count=1`；`P0-2_single_bool_promotes_A` `A_level_record_count=1`；`P0-3_child_sheets_ignored` 四个子表字段全 `false`；`P0-4_scope_not_verified` `annotated=10 / valid_in_source=100` 却 `downstream_precision_estimable=true`、`downstream_recall_on_10_of_100=1.0`；`P1-1_parent_child_key_collision` 报 `重复记录ID CN107365771B/CN107365771B|T2|R01`；`P1-2_static_catalog_filtered` `catalog_rows_in_workbook=1, catalog_rows_imported=0`。
- 详见 `docs/BRR_V082_DEFECT_REPRODUCTION.md`。

### 2. 每项缺陷的具体修复源码位置是什么？

| 缺陷 | 修复源码 |
|---|---|
| P0-1 | `nucleic/brr_gold_pipeline.py:156` `validate_version_name`、`:217` `_atomic_write`、`:241` `_VersionLock`、`:694` `_write_frozen_version`、`:744` `import_annotation`、`:863` `load_frozen_version` |
| P0-2 | `nucleic/brr_gold_pipeline.py:57` `RECORD_STATES`、`:62` `SHEET_SCIENTIFIC_FIELDS`、`:86` `SHEET_REQUIRED_FIELDS`、`:320` `_derive_record_state`、`:560` `_admission` |
| P0-3 | `nucleic/brr_gold_pipeline.py:903` `gold_to_reference_v082`；`nucleic/br_eval.py:475` 跨表格关系真实评价 |
| P0-4 | `nucleic/brr_gold_pipeline.py:634` `_build_scope_manifest`；`nucleic/br_eval.py:303`、`:313`、`:424` |
| P1-1 | `nucleic/brr_gold_pipeline.py:470` 起父子/链/实验归属校验、`:903` 展开逻辑 |
| P1-2 | `nucleic/brr_gold_pipeline.py:46` 表分类、`:362` `_validate_rows` 静态目录保留与哈希校验 |

另有 `nucleic/br_eval.py:449` 修复 `experiment_condition_accuracy["joint"]` 类型错误，`nucleic/brr_gold_pipeline.py:843` 修正版本冲突错误诊断显示（由 `p.name` 改为 `p.parent.name`）。详见 `docs/BRR_V082_PIPELINE_FIXES.md`。

### 3. 哪些测试能够证明旧版错误、新版正确？

- 旧版错误：`evaluation/brr/run_brr082_repro.py` 7/7（`output/brr_v082_final_repro.log`）；旧评测器指标虚高对照 `evaluation/brr/run_brr_comparison.py` → `cases=26 legacy_cases=6 failed=0 isolation=True`（`output/brr_v082_final_brr0_comparison.log`、`output/brr_work/brr_legacy_vs_new.json`）。
- 新版正确：`tests/test_brr_v082_pipeline.py` 17/17（冻结冲突、篡改拒绝、并发与异常恢复、仅标注人不准入、单一 bool 不提升、13 表消费、范围分母、父子一对多、目录与证据哈希）；`tests/test_brr_v082_annotation_support.py` 10/10；`tests/test_brr_v082_package.py` 5/5；`tests/test_brr_evaluator.py` 18/18。
- 端到端：`evaluation/brr/brr2_e2e_validation.py` → 13/13 手算预期（`output/brr_work/brr_v082_e2e_validation.json`）。

### 4. 是否真正阻止冻结版本被覆盖？

**是**。同版本同内容幂等 `frozen_idempotent`，同版本异内容抛 `FrozenVersionConflict`（`brr_gold_pipeline.py:829–841`）；`_atomic_write()` 写临时文件 + fsync + `os.replace`，manifest 最后落地，异常清理半成品；`_VersionLock` 线程锁 + 文件锁保护并发；`load_frozen_version()` 重算 manifest、content.json、原始文件三方哈希，篡改任一即拒绝。测试：`test_same_version_same_content_idempotent`、`test_same_version_different_content_rejected`、`test_tamper_raw_workbook_manifest_content_detected`、`test_injected_write_exception_leaves_no_frozen_manifest`、`test_concurrent_freeze_requests`、`test_illegal_version_names_rejected`、`test_revision_requires_parent_and_reason`；E2E `immutability` 三项均 true。

### 5. 是否完整支持一对多修饰、实验及测量记录？

**是**。子表按 `(公开号, 稳定记录ID)` 判重（`brr_gold_pipeline.py:470` 起），`父记录ID` 指向父记录，校验链归属/实验归属/跨专利引用与作用域冲突；`gold_to_reference_v082()` 消费 13 张表并按父记录展开实验条件 × 测量组合，为每个展开行生成唯一 `record_id`/`annotation_id` 并保留 `parent_annotation_id`。E2E 参考结构实测 `records=16, modifications=6, experiments=3, measurements=4, relations=1`；测试 `test_parent_child_duplicates_and_references`、`test_all_annotation_sheets_consumed_by_evaluator`。

### 6. 所有科研标注分表是否真正进入评测器？

**是**。13 张表全部消费（`brr_gold_pipeline.py:903`）：原始表格、正反义链与双链配对、化学修饰、实验条件、实验测量、跨表格关系、歧义争议、独立复核仲裁、字段级证据与参考范围清单。旧版 `P0-3_child_sheets_ignored` 的 `has_modifications/experiments/measurements/relations` 全 `false`，新版 E2E 中修饰、实验条件、测量、关系突变均使对应指标下降（第 3–8 项 true）。跨表格关系由 `br_eval.py:475–490` 的 `cross_table_relation_prf` 直接评价，不再以字段证据准确率替代。

### 7. 参考范围完整性如何决定评测分母？

`_build_scope_manifest()`（`brr_gold_pipeline.py:634`）按每张表 `原件有效记录数`、`计数依据`、`已标注记录数`、`已复核记录数`、`排除项`、`未解决歧义`、`范围确认人/日期` 实际推导 `derived_reference_scope` 与 `reference_complete`；调用参数不能覆盖实际覆盖。评测器 `br_eval.py:303–311` 以 `scope_manifest.reference_complete` 覆盖声明并置 `scope_override_rejected=true`；`:313–318`、`:424–438` 按 `Σ(valid_record_count - annotated_record_count)` 计算 `reference_coverage_gap`，有缺口时序列与完整记录召回率/F1 输出「不可估计」、`full_table_recall_estimable=false`。测试 `test_reference_scope_10_of_100_and_true_complete_10`；E2E 第 10 项 `precision=不可估计, fn=7`，第 18 项分母一致性 true。

### 8. 是否存在新的指标虚高问题？

**未发现**。复核证据见 `docs/BRR_V082_EVALUATOR_METRIC_AUDIT.md`：除第 7 问的覆盖范围修复外，修复了 `experiment_condition_accuracy["joint"]` 误取字符串导致比较错误（`br_eval.py:449`），并将跨表格关系改为真实 P/R/F1（`br_eval.py:475`）。BR-R0 既有防虚高机制（独立身份匹配、真实 Levenshtein CER、6 类字段状态、修饰归属单位、有依据单位归一化、表格 IoU 匹配、严格聚合）继续有效：`run_brr_comparison.py` 26+6 用例 failed=0、`tests.test_brr_evaluator` 18/18。**注意**：此处仅证明评测器在合成与手算用例上不虚高，真实专利指标因无参考集仍「不可估计」。

### 9. A1/A2/B/C1/C2/D 如何区分及隔离？

正交建模 `reference_grade`、`annotation_source`、`human_confirmation_status`、`field_verification_status`、`scope_completeness`（`nucleic/brr_reference_grades.py:36` `build_grade_card`，`brr_gold_pipeline.py:560` `_admission`）：A1=独立人工完整标注复核；A2=AI 辅助人工逐条确认；B=公开库同源参考；C1=独立 AI + 原件证据 + 独立字段验证；C2=未充分验证 AI 候选；D=ST.25/ST.26 序列表专项。`assert_no_grade_escalation()` 禁止 C1→A2 静默提升；`strict_aggregate_by_grade()` 与 `br_eval.aggregate(strict=True)` 拒绝混合等级/范围/协议版本。测试 `test_grade_card_orthogonal_fields`、`test_no_silent_c1_to_a2_escalation`、`test_strict_aggregate_rejects_mixed_grades`。

### 10. 独立 AI 标注如何避免提前接触 Helix 答案？

`nucleic/brr_reference_grades.py:100` `build_blind_package_check()` 检查 `blind_annotation=true`、`generative_reconstruction_used=false`、`source_manifest_sha256` 与禁用内容词（系统侧预测/答案/置信度等）。任务包 `output/Helix_Independent_Annotation_Batch01_v0.8.2/blind_check.json` 实测 `blind_isolation_ok=true`、`forbidden_content_hits=[]`，提示词与新版工作簿文本一并纳入检查；`batch01_manifest.json` 声明 `predictions_included=false`。测试 `test_blind_package_isolation`、`test_02_evidence_quality_17_and_blind_isolation`。局限：盲法不能证明 AI 标注绝对正确，独立会话仍可能共享系统性错误。

### 11. C1 级准入需要哪些证据？

`brr_gold_pipeline.py:560` `_admission()`：① `标注来源` 为 `independent_ai` 或 `ai_assisted_human_confirmed`；② 字段级可定位原件证据 `证据定位`（页码/表格/行列/原文坐标）+ `原始证据哈希` 与目录/证据清单一致；③ 字段验证状态达到 `independently_verified`、`source_supported` 或 `structurally_valid`；④ 记录级状态处于 `annotated/review_pending/reviewed/approved/disputed` 且具备实质科研字段与必填字段；⑤ 不填写人工确认字段、不声明 A1/A2。测试 `test_only_annotator_or_remark_never_admitted`、`test_single_bool_cannot_promote_C1_to_A1` 与 `tests/test_brr_v082_package.py::test_05_excel_and_json_share_same_core_validation_and_freeze`。

### 12. 如何避免将 AI 一致性误认为科研正确性？

`nucleic/brr_field_verification.py` 两模型一致仅记 `model_agreement_only`，不计 `independently_verified`；`verify_sequence_pair()` 的互补性仅作 advisory，不自动改写错配或悬垂端，不猜测模糊碱基；`verify_modification_entries()` 独立检查修饰位置与连接编码；`verify_condition_and_measurement()` 隔离剩余表达率与抑制率；`cross_validate_fields()` 中 CMsiRNAdb 属 B 级同源参考，不与原文证据重复计为独立验证，合成记录标 `counted_as_real_verification=false`。测试 `tests/test_brr_v082_annotation_support.py` 第 3–6 项。

### 13. 人工抽查如何影响记录及字段的确认状态？

`nucleic/brr_human_sampling.py:22` `design_sampling_plan()` 支持随机/分层/风险导向/疑难仲裁并记录方法、范围、样本量、种子、抽查前参考版本；`:67` `record_human_check()` 的确认**只作用于实际确认的记录或字段**，不自动扩展；随机与分层可用于无偏总体错误估计，风险导向与疑难仲裁不可。测试 `test_human_sampling_does_not_promote_all_records`、`test_sampling_methods_and_no_scope_extension`。当前 `human_results.status=not_collected`、`error_rate=不可估计`，未虚构人工耗时或效率提升。

### 14. 端到端测试是否真正覆盖 Excel/JSON 到最终评测指标？

**是**。BR-R1.7 使用完整合成工作簿与手算预期（`evaluation/brr/brr2_e2e_validation.py`，结果 `output/brr_work/brr_v082_e2e_validation.json`）：Excel 与 JSON → Schema 与导入校验 → 父子与证据引用 → 等级判定 → 不可变冻结 → 重新加载核验 → 完整参考结构转换 → Helix 预测身份匹配 → CER/P/R/F1/完整记录/修饰/跨表关系 → 差异分析与人工仲裁队列，**13/13 通过**、`excel_json_canonical_equal=true`。另 `tests/test_brr_v082_package.py` 5/5 验证同一 C1 标注经 Excel 与 JSON 导入产生相同规范化内容哈希（`48dbb469…` 对比一致），并证明空白工作簿冻结后 A1/A2/C1 全为 0。所有合成数据标 `synthetic_test_only=true`、`counted_as_real_reference=false`。

### 15. 第一批独立标注任务包包含哪些专利及表格？

5 个表格/逻辑表格组，全部来自 21 篇开发集（`br2_dataset_split.json` 中 `dataset_role=development`），不含冻结测试集 5 篇：
1. `CN107365771B` p9 `T2`（嵌入位图化学修饰序列表）
2. `CN107365771B` p10 `T4`（原生文本抑制率表，与 T2 构成跨表关系）
3. `CN112020556A` p212 `SCAN_P212`（全页扫描多列头残留百分比表，历史诊断）
4. `WO2023003922A1` p396 `SCAN_P396`（全页扫描三浓度剩余表达率与 STDEV 表，历史诊断）
5. `US20240309370A1` `desc_t14`（出版方 HTML 描述节修饰双链切片）
清单与原件哈希见 `output/Helix_Independent_Annotation_Batch01_v0.8.2/batch01_manifest.json`；说明见 `docs/BRR_V082_ANNOTATION_PACKAGE_REPORT.md`。

### 16. 每张表格的选择依据及原件质量如何？

选择依据与质量逐表见 `docs/BRR_V082_ANNOTATION_PACKAGE_REPORT.md` 第 2 节与 `batch01_manifest.json` 的 `selection_rationale_batch01` / `quality_note`。17 张 v0.8.1 原件证据逐张核查 `all_present_hash_blind_ok=true`（`evidence_quality_report.json`）；Batch01 的 4 张 PDF 表另做 400 DPI 表格区域局部渲染（纯 PDF 渲染、无生成式重建）并目视确认表头、数值与序列完整清晰；哈希见 `batch01_manifest.json` 的 `high_res_sha256`，测试 `test_03_batch01_crops_and_hashes` 读回一致。

### 17. 负责人需要下载哪些附件？

GitHub Release `v0.8.2` 至少 5 个 ASCII 附件：`Helix_Independent_Annotation_Batch01_v0.8.2.zip`、`Helix_Independent_Annotation_Workbook_v0.8.2.xlsx`、`Helix_Annotation_Schema_v0.8.2.json`、`Helix_BRR_E2E_Validation_Report_v0.8.2.md`、`Helix_BRR_Acceptance_Report_v0.8.2.md`。用途与操作见 `docs/BRR_V082_HANDOFF_AND_ENTRY_RULES.md`。

### 18. 负责人如何将任务包交给独立 ChatGPT 会话？

解压任务包 → 在新开的独立 ChatGPT 会话粘贴 `ANNOTATION_PROMPT.md` 全文 → 上传 `evidence/` 中 5 组原件证据与 `batch01_manifest.json` → 指定按 JSON Schema 或新版 Excel 输出 → **不得**发送 Helix 预测、候选或内部评测日志。步骤详见 `docs/BRR_V082_HANDOFF_AND_ENTRY_RULES.md` 第 2 节；提示词原文见 `output/Helix_Independent_Annotation_Batch01_v0.8.2/ANNOTATION_PROMPT.md`。

### 19. 独立标注完成后，如何导入 Helix？

用 `nucleic.brr_gold_pipeline.import_annotation_json()`（JSON）或 `import_annotation()`（Excel），统一传 `declared_grade="C1"`、`declared_source="independent_ai"`、`declared_scope="partially_verified"`、`source_manifest=brr1_evidence_manifest.json`；输出不可变冻结版本（状态 `frozen_not_counted_as_A`），再用 `gold_to_reference_v082()`、`br_eval.evaluate_patent()`、`brr_diff_arbitration.analyze_differences()` 完成评测与仲裁。可运行代码示例见 `docs/BRR_V082_HANDOFF_AND_ENTRY_RULES.md` 第 3 节；Excel/JSON 等价性由 `tests/test_brr_v082_package.py` 证明。

### 20. 当前真实 A1、A2、C1、C2 参考数据数量分别是多少？

**A1=0、A2=0、C1=0、C2=0**（均为 0 条）。依据：任务包尚未发出、独立 AI 标注尚未返回、负责人未做真实人工确认；空白工作簿冻结测试 `test_04_blank_workbook_passes_validation_and_yields_zero_real_reference` 验证 A1/A2/C1 计数全 0 且 `counted_as_real_A_level=false`；工作簿「标注进度统计」亦如实填 `0/0/0`。合成的 13/13 E2E 数据标 `synthetic_test_only=true`，不计入真实参考集。

### 21. 哪些科研指标仍不可估计？

- 真实专利的序列 CER 与精确匹配率、P/R/F1；完整科研记录 P/R/F1；化学修饰归属 P/R/F1；跨表格关系 P/R/F1；表格级覆盖率评价（因真实参考集 0 条）。
- 原冻结测试 5 篇实验/测量候选仍为 0，A 级金标准 0 条，且已转为历史诊断集，不再具备独立泛化资格。
- 人工效率对照 `status=no_data`、`mode_means=不可估计`（`evaluation/brr/brr1_efficiency_log.py`）。
- 任何含覆盖缺口的部分参考集，其整表召回率与 F1 由流水线强制输出「不可估计」（`br_eval.py:424–438`）。
详见 `docs/BRR_V082_REMAINING_RISKS.md`。

### 22. 历史工程及数据安全功能是否存在回退？

**无回退**。最终复跑（`docs/BRR_V082_REGRESSION_LOG.md`）：全量 `431/431 OK`（`output/brr_v082_final_tests.log`）、历史 RAG `46/50`（路由 50/50、查表 SQL 15/15、混合 SQL 15/15，`output/brr_v082_final_rag.log`）、v0.7.3 真实性回归 `V073_EXIT=0`（冻结发布 SHA-256 `09b693fd80397668…d1e` 不变、D1 88/89 双版本复现、授权撤回阻断、五项注入全拦截，`output/brr_v082_final_v073.log`）、BR-R0 对照 26+6 用例 failed=0、Excel/TSV/JSON 读回正常。付费 API 0 元；云端生产（ECS `121.43.121.187:8501`）未改动；未外发专利或科研数据。

### 23. 是否存在未经负责人批准的技术决策、遗留风险或未完成事项？

**存在以下需负责人知悉的事项，均已限定在授权范围内，未越界：**
1. 技术决策（工程实现层，未涉及算法升级/发布/云端/付费）：① 冻结旧版 `brr_gold_standard_v081_legacy.py` 作缺陷复现证据；② 新增 400 DPI PDF 表格区域局部渲染（纯 PDF 渲染，无生成式重建）；③ 修复 `brr_gold_pipeline.py:843` 版本冲突报错显示 `p.name`→`p.parent.name`；④ 新增可选 `参考范围清单` 与任务包兼容测试。
2. 未完成事项：真实 A1/A2/C1/C2 参考数据仍为 0 条；第一批独立 AI 标注尚未发出与回收；真实专利科研指标不可估计；人工效率无真实数据；原冻结测试 5 篇失去独立泛化资格；OCR/表格识别/关系提取算法本轮未升级（按负责人要求）。
3. 遗留风险 R1–R7 及后续准入规则详见 `docs/BRR_V082_REMAINING_RISKS.md`。
4. 明确未做：未进入 BR-R2～BR-R5 或里程碑 C；未修改云端生产；未调用付费 API；未伪造 AI/人工标注；未删除真实失败案例；未覆盖历史冻结版本或历史报告。

---

## 验收结论

v0.8.2 作为 **Gold Standard Pipeline & Independent Annotation Checkpoint** 的工程交付已完成并具备交接条件：四项 P0、两项 P1 全部复现并修复，评测闭环 13/13、全量 431/431、RAG 46/50、v0.7.3 真实性回归通过，独立标注任务包与 Excel/JSON 导入接口就绪且盲法核验通过。**但由于真实 A 级及独立 AI 参考数据均为 0 条，本版本不构成 B-Research 正式结项，也不证明生产级专利提取精度**。现暂停等待负责人独立验收与第一批独立 AI 标注结果。
