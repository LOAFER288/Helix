# BR-R / v0.8.1 验收报告（Scientific Evaluation Recovery Development Checkpoint）

- 版本：`v0.8.1 — Scientific Evaluation Recovery Development Checkpoint`
- 基线：`v0.8.0`（`5486abc815cc1fdfc690872b8cdc0320d76f179a`，标签 `v0.8.0`），开工时工作区干净
- 本轮范围：仅 BR-R0（科研评测器整改）与 BR-R1（独立人工金标准建设准备）；未进入 BR-R2～BR-R5，未进入里程碑 C
- 复现入口：`python -m unittest discover -s tests -p 'test_*.py'`、`python evaluation/brr/run_brr_comparison.py`、`python evaluation/eval.py`、`python ../output/v073_work/run_verification.py`

## 1. 负责人指出的四项 P0 评测缺陷是否全部修复？

**是，四项全部修复**，并保留旧版源码作为诊断证据（`evaluation/brr/br_eval_v080_legacy.py`），未修改历史冻结报告。

## 2. 每项修复的具体源码位置

| P0 | 修复源码与函数 |
| --- | --- |
| P0-1 独立身份匹配与真实 CER | `nucleic/br_eval_identity.py::match_records` / `_identity_tiers` / `assert_no_evaluated_fields_in_identity`；`nucleic/br_eval.py::levenshtein_breakdown` / `sequence_cer` / `_edit_stats` / `evaluate_patent` |
| P0-2 完整科研记录评测 | `nucleic/br_eval_record.py::evaluate_records` / `_field` / `_field_equal` / `COMPLETE_FIELDS`（17 字段、六类字段状态）；`nucleic/br_eval.py` 中 `strand_role_accuracy`、`direction_accuracy`、`experiment_condition_accuracy`、`measurement_*_accuracy` |
| P0-3 化学修饰归属评测 | `nucleic/br_eval_modification.py::evaluate_modifications` / `_entry_key`（身份+链+坐标类型+位置+修饰类型） |
| P0-4 部分参考集与额外候选分类 | `nucleic/br_eval.py::_classify_extra_candidates` / `_prf_scoped` / `REFERENCE_SCOPES` / `EXTRA_CANDIDATE_BUCKETS` |
| 配套修复（表格/覆盖/归一化/分层聚合） | `nucleic/br_eval_table.py::match_tables` / `compute_coverage`；`nucleic/br_eval_normalize.py`；`nucleic/br_eval.py::aggregate` / `_group_summary` |

## 3. 哪些测试证明旧评测器错误、新评测器正确？

全部位于 `tests/test_brr_evaluator.py`（18 项，0 失败），预期答案手工推导于 `evaluation/brr/cases.py`：

- `test_p0_1_cer_legacy_unestimable_new_0125`：旧版 `matched_sequence_cer=不可估计` → 新版 `0.125`（`AUGCUAGC` vs `AUGCUGGC`，1 替换/8）；
- `test_p0_2_complete_record_legacy_true_positive_new_rejects`：旧版 `complete_record.f1=1.0`（序列正确但抑制率 20%、999 nM、HepG2、99 h）→ 新版 `strict_match_rate=0.0` 且四字段均判错；
- `test_p0_3_modification_swap_legacy_f1_1_new_f1_0`：旧版 `position_prf.f1=1.0`（D1/D2 修饰位置互换）→ 新版 `position_prf.f1=0.0`、`joint_prf.f1=0.0`；
- `test_p0_4_partial_reference_legacy_fp_new_unestimable`：旧版 `precision=0.5`（未核验候选计 FP）→ 新版 `precision=不可估计`、`recall=1.0`、`unverified_candidate=1`；
- `test_legacy_table_same_page_and_empty_coverage`：旧版同页两表退化为 `tp=1`、`coverage={}` → 新版 `tp=2`、提取页覆盖率 `0.2`；
- `test_all_hand_computed_cases`：26 项手工设计用例（替换/插入/删除/多字符错误、同序列多记录、身份错配、修饰对抗、单位归一、指标隔离、部分参考、覆盖缺口、表格与覆盖）逐项与手算预期一致 (`output/brr_work/brr_legacy_vs_new.json` 中 `failed_cases=0`)；
- 边界与性质：`test_levenshtein_breakdown_boundaries`、`test_normalization_explicit_rules`、`test_identity_never_uses_evaluated_fields`、`test_aggregate_strict_isolation`、`test_explicit_tolerance_only_when_requested`。

## 4. 是否发现其他可能导致科研指标虚高的缺陷？

**是，另发现 6 项**（详见 `docs/BRR0_EVALUATOR_AUDIT.md`）：① 表格检测按物理页集合匹配导致同页多表漏检；② `coverage` 初始化为空字典、从未计算，无法区分已解析与已提取；③ `aggregate()` 静默混合 A/B/C/D 与不同参考范围；④ 实验条件/测量无单位归一化且未区分剩余表达率与抑制率；⑤ 字段状态未区分「原文未报告」与「系统未提取」；⑥ 修饰位置编号未区分核苷酸位置与核苷间连接位置。六项均已在 `br-eval-v0.8.1` 修复并有对应测试。

## 5. 新旧评测器在相同测试数据上的结果差异

见 `docs/BRR0_LEGACY_METRIC_COMPARISON.md` 与 `output/brr_work/brr_legacy_vs_new.json`；核心数值：

| 用例 | 指标 | 旧版 | 新版 |
| --- | --- | --- | --- |
| `legacy_p0_1_cer` | CER / 精确匹配率 | 不可估计 / 不可估计 | 0.125 / 0.0 |
| `legacy_p0_2_complete_record` | 完整记录 F1 / 严格匹配率 | 1.0（假阳性） | 0.0 |
| `legacy_p0_3_mod_swap` | 修饰位置 P/R/F1 | 1.0（漏检） | 0.0 |
| `legacy_p0_4_partial_reference` | 精确率 / 未核验候选 | 0.5 / 未分类 | 不可估计 / 1 |
| `legacy_table_same_page` | 表格检测 TP | 1（同页两表退化为 1 键） | 2 |
| `legacy_coverage_empty` | 提取页覆盖率 | `{}` | 0.2 |

历史 `BR_BENCHMARK_REPORT.md` 保持不变，其中的 A 级指标本就是「不可估计」，但其内部评测器口径缺陷已由本报告与 `BRR0_LEGACY_METRIC_COMPARISON.md` 明确标注。

## 6. 是否实现了完整科研记录的真实评测？

**是**。`nucleic/br_eval_record.py` 按 17 个字段（化合物身份、正义/反义链序列、链角色、方向、双链配对、实验编号、细胞系、浓度、时间、指标类型、测量值、单位、靶基因、序列—实验关联、字段级证据）逐字段核验；区分六类字段状态；分层输出单字段准确率、序列记录完整性、双链完整性、实验测量完整性、关联完整性、严格匹配率与完整记录 P/R/F1；有依据单位归一化（100 nM ≡ 0.1 μM，48 h ≡ 2 days）并保留原始值，默认容差 0，剩余表达率与抑制率不可等价（`test_unit_equivalence_and_metric_isolation`）。

## 7. 是否能够正确区分部分参考与完整参考？

**是**。定义 `complete_manual` / `scoped_complete` / `partial_public_db` / `partially_verified` / `none` 五类参考范围；额外候选分 `confirmed_error` / `unverified_candidate` / `reference_coverage_gap` / `confirmed_correct`；未核验候选绝不直接计 TP/FP，总体精确率不可估计时输出「不可估计」并给出已核验范围指标与分母；`reference_coverage_gap` 已实际启用（`test_partial_reference_and_coverage_gap`）。不输出精确率上下界（当前 `precision_bounds=None`）。

## 8. 是否实现 A/B/C/D 参考等级隔离？

**是**。`evaluate_patent(reference_level=...)` 强制校验等级；`aggregate(strict=True)` 默认拒绝混合 `(reference_level, reference_scope, evaluation_scope, protocol_version)`，抛 `ValueError` 列出各层与样本量（`test_aggregate_strict_isolation`）；输出逐专利、逐家族、微平均、宏平均、有效分母、可估计/不可估计指标计数与分层计数。当前真实 A 级记录数 **0 条**。

## 9. 人工标注工作簿是否具备实际使用条件？

**具备**。交付 `output/Helix_BR-R人工金标准建设工作簿_v0.8.1.xlsx`（13 表，全文本格式 `@`，下拉数据验证，人工列全部留空，读回断言通过）：使用说明、标注字段字典、专利与表格清单（17 张真实表格/逻辑表格组）、候选记录核验（保留 v0.8.0 的 80 条并标注随机/风险导向）、原始表格完整标注（170 空白行）、正反义链与双链配对、化学修饰标注、实验条件标注、实验测量标注、跨表格关系标注、歧义与争议记录、独立复核及仲裁记录、标注进度统计。配套盲法证据 16 张真实 PDF 150 DPI 截图 + 1 份出版方描述 HTML 切片（约 5 MB，位于 `output/brr_work/evidence/`，清单 `brr1_evidence_manifest.json` 记录原件与截图 SHA-256，无生成式重建）。导入冻结工具 `nucleic/brr_gold_standard.py` 通过 6 项测试（`tests/test_brr_gold_standard.py`），校验重复/非法字符/引用完整性/仲裁复核人，不自动修正人工标注、不写正式库。

## 10. 负责人具体需要完成哪些人工标注任务？

1. 由独立科研人员（非开发 Agent）按 `docs/BRR1_ANNOTATION_GUIDE.md` 盲法完成任务 A：核验 80 条候选记录（区分随机与风险导向）；
2. 完成任务 B：对 17 张选定真实表格/逻辑表格组范围内的**全部有效科研记录**逐行独立标注，并填写双链配对、化学修饰、实验条件、实验测量与跨表格关系分表；
3. 在「歧义与争议记录」「独立复核及仲裁记录」登记模糊字符与争议，并由复核人仲裁；
4. 依据 `docs/BRR1_HUMAN_EFFICIENCY_PROTOCOL.md` 开展 AB/BA 交叉平衡的人工效率对照计时（当前表为空）；
5. 冻结标注工作簿并运行 `nucleic.brr_gold_standard.import_annotation_workbook()` 生成真实 A 级金标准版本与哈希，再运行 `br-eval-v0.8.1` 计算真实科研指标。

## 11. 当前真实 A 级金标准数量是多少？

**0 条**。工作簿人工列全部留空；导入工具对空白工作簿返回 `A_level_record_count=0`；开发 Agent 模拟审核、C 级辅助标注与人工构造评测器用例均标 `counted_as_real_A_level=False` 且被 `gold_to_reference()` 拒绝。

## 12. 哪些科研指标仍不可估计，为什么？

所有基于真实专利的 A 级指标（序列 CER、精确匹配率、P/R/F1，完整科研记录严格匹配率与 P/R/F1，修饰类别/位置/联合 P/R/F1，双链/条件/测量准确率，序列—实验关联 P/R/F1）及人工效率节省比例均为「不可估计」，因为 A 级独立人工金标准为 0 条、无有效分母或对照计时数据；同样，样本不足 5 篇时 `aggregate()` 给出样本量不足提示。绝不以 0% 或 100% 冒充。

## 13. 历史工程及数据安全功能是否存在回退？

**无回退，全部实测复跑通过**：

| 项目 | 结果 | 日志 |
| --- | --- | --- |
| 全量自动化测试 | **399/399 通过**（375 基线 + 18 BR-R0 + 6 BR-R1，0 失败 0 跳过，132.579 s） | `output/brr_v081_final_tests.log` |
| 历史 RAG 50 题 | **46/50**（规则 50/50、文献 Hit@5 18/20、查表 15/15、混合 13/15） | `output/brr_v081_final_rag.log` |
| v0.7.1–v0.7.3 真实样本可靠性回归 | 注入后证据闸门失败 4 项、冻结发布 SHA-256 不变 `09b693fd…d1e`、D1 88/89 双版本复现、授权撤回阻断、条件跨组继承防护与状态翻转旁路有效；`live_scientific_content_diverged_from_frozen_release` 为预期告警 | `output/brr_v081_final_v073.log` |
| Excel/TSV 导出读回 | TSV 7 行×26 列（D1 抑制率 88）；v0.7.3 六表、v0.8.0 四表、BR-R 十三表、效率记录表二表均可读回 | 实际读回检查 |
| 付费 API / 云端生产 | 0 次、0 元；云端生产环境未修改 | 运行记录 |

## 14. 是否存在未经负责人批准的技术决策、遗留风险或未完成事项？

**有，如实列出**：

- 在本轮授权的工程范围内自主确定并实现协议版本 `br-eval-v0.8.1`、`identity-v0.8.1`、`mod-eval-v0.8.1`、`record-eval-v0.8.1`、`norm-v0.8.1`、`table-identity-v0.8.1`、`brr-gold-v0.8.1`，包括表格 IoU 阈值 0.5、单位归一化覆盖范围、17 字段必填/条件必填规则、身份匹配层级与歧义处理；这些属于评测器与金标准工程口径，需负责人独立验收；
- 依据 BR-R1.1 纪律，将 v0.8.0 原冻结测试 5 篇转为历史诊断集（历史清单与结果不变），下一轮另行建立独立留出集；
- 未完成：真实独立人工标注、A 级金标准冻结、人工效率对照实验、BR-R2～BR-R5 算法升级与真实科研指标估计；
- 遗留风险详见 `docs/BRR_REMAINING_RISKS.md`（R1–R10）。

## 结论

BR-R0 四项 P0 与六项附加评测缺陷已修复并经旧版/新版对照与手算预期验证；BR-R1 金标准建设条件已具备但**真实 A 级金标准仍为 0 条**。本版本明确为 `v0.8.1 — Scientific Evaluation Recovery Development Checkpoint`，等待负责人独立验收与人工标注；未获明确批准前不进入 BR-R2～BR-R5 或里程碑 C。
