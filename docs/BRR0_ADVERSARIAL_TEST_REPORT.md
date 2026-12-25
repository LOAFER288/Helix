# BR-R0：独立评测器对抗测试报告

- 测试运行：`python -m unittest tests.test_brr_evaluator -v`（18 项，0 失败）；`python evaluation/brr/run_brr_comparison.py`（26 项手算用例 + 6 项旧格式 P0 复现，0 失败）。
- 预期答案来源：`evaluation/brr/cases.py` 人工设计与手算推导；不从新版评测器输出反推。
- 对照原始数据：`output/brr_work/brr_legacy_vs_new.json`。

## 1. 每项 P0 的旧版暴露测试与新版通过测试

| P0 | 旧版暴露测试（旧版输出错误） | 新版通过测试（手算预期） |
| --- | --- | --- |
| P0-1 CER / 序列准确率 | `test_p0_1_cer_legacy_unestimable_new_0125`：旧版 `matched_sequence_cer = 不可估计`，`matched_exact_match_rate = 不可估计` | 同一用例新版 `CER = 0.125`、`denominator = 8`、`substitutions = 1`；`cer_substitution`、`cer_insertion`、`cer_deletion`、`cer_multi_error`（4 次替换 → 0.5） |
| P0-2 完整科研记录 | `test_p0_2_complete_record_legacy_true_positive_new_rejects`：旧版 `complete_record.f1 = 1.0`（D1 序列正确但抑制率 20%、999 nM、HepG2、99 h） | 同一用例新版 `complete_scientific_record.strict_match_rate = 0.0`，四项实验字段均 `equal=False`；`complete_record_all_correct`（全对）为 1.0 |
| P0-3 化学修饰归属 | `test_p0_3_modification_swap_legacy_f1_1_new_f1_0`：旧版 `position_prf.f1 = 1.0`（D1/D2 位置 2/5 互换） | 同一用例新版 `position_prf.f1 = 0.0`、`joint_prf.f1 = 0.0`；另有 8 项修饰对抗 |
| P0-4 部分参考集 | `test_p0_4_partial_reference_legacy_fp_new_unestimable`：旧版 `fp = 1`、`precision = 0.5`，未核验候选被判错 | 同一用例新版 `precision = 不可估计`、`recall = 1.0`、`unverified_candidate = 1`；`reference_coverage_gap_used` 正确产生 `reference_coverage_gap = 1` |

## 2. 26 项手工设计用例与手算预期（全部通过）

| 类别 | 用例 | 手算预期 |
| --- | --- | --- |
| 序列 CER | `cer_substitution` | `AUGCUAGC` → `AUGCUGGC`：1 替换 / 8 = 0.125，tp=0，fn=1 |
| | `cer_insertion` | `AUGCUAGC` → `AUGCUAGGC`：1 插入 / 8 = 0.125 |
| | `cer_deletion` | `AUGCUAGC` → `AUGCUAG`：1 删除 / 8 = 0.125 |
| | `cer_multi_error` | `AUGCUAGC` → `AGUCUGGA`：4 替换 / 8 = 0.5 |
| 身份匹配 | `same_sequence_multiple_records` | D1/D2 同序列：匹配 2、tp=2、分母 16 |
| | `sequence_correct_identity_wrong` | D9 持正确序列而参考为 D1：匹配 0、tp=0、ambiguous=2 |
| | `sequence_wrong_identity_correct` | D1 单碱基错误：匹配 1、CER=0.125、tp=0、fn=1 |
| | `all_predictions_wrong` | 3 条全错：24 碱基中 6 位相同 → 18 替换 / 24 = 0.75 |
| | `no_reference_records` | 无参考：CER 与召回率「不可估计」 |
| 完整记录 | `complete_record_all_correct` | 17 字段全对：strict=1.0、f1=1.0 |
| | `complete_record_wrong_experiment` | 序列正确但实验全错：strict=0.0、complete tp=0、seq tp=1 |
| | `complete_record_not_reported_fields` | 靶基因显式 `not_reported_in_source`：strict=1.0 |
| | `complete_record_missing_extraction_vs_not_reported` | `missing_extraction` ≠ `not_reported_in_source`：strict=0.0 |
| 修饰 | `mod_swap_across_records` | 跨记录位置互换：joint tp=0、f1=0、单链模式匹配率 0 |
| | `mod_type_wrong_position_right` | 位置对、类型错：位置 f1=1.0、联合 f1=0 |
| | `mod_type_right_position_wrong` | 类型对、位置错：位置 f1=0、联合 f1=0 |
| | `mod_terminal_vs_internal` | `5prime` 与位置 1 不混用：联合 f1=0 |
| | `mod_ps_linkage_offset` | `link:3-4` 与 `link:2-3` 偏移：联合 f1=0 |
| | `mod_unparseable` | 无法解析记法：unknown 比例 1.0，不自动推断 |
| | `mod_multiple_coexist` | 多种修饰共存且正确：联合 f1=1.0 |
| 部分参考 | `partial_reference_extra_candidates` | 未核验候选 1、精确率「不可估计」、召回率 1.0 |
| | `reference_coverage_gap_used` | 声明范围 page 9、候选在 page 20：coverage_gap=1、unverified=0 |
| 条件与测量 | `unit_equivalence_concentration_time` | 100 nM ≡ 0.1 μM、48 h ≡ 2 days：条件准确率 1.0、strict=1.0 |
| | `metric_not_equated` | 剩余表达率 20% ≠ 抑制率 80%：指标准确率 0、strict=0 |
| 表格与覆盖 | `same_page_two_tables` | 同页 T2a/T2b 精确身份：tp=2、fp=0、fn=0 |
| | `coverage_real_computation` | parsed=8 ≠ record_extracted=2，提取页覆盖率 0.2 |

## 3. 边界与性质测试

- `test_levenshtein_breakdown_boundaries`：空串、完全相同、全替换、全插入、全删除与空参考分母；
- `test_normalization_explicit_rules`：单位换算等价与不等价、不可换算质量浓度、区间/均值±误差标记、周不自动换算；
- `test_identity_never_uses_evaluated_fields`：身份键不含任何待评价字段值；
- `test_aggregate_strict_isolation`：混合 A/B 级直接拒绝，同层分组与小样本告警；
- `test_explicit_tolerance_only_when_requested`：默认容差 0 拒绝 88.2 vs 88，显式 0.5 才通过并登记。

## 4. 结论与边界

18 项 BR-R0 测试与 26 项手算用例全部通过，证明旧评测器的四项 P0 与其余虚高问题可复现、新评测器按手算预期修复。上述均为人工构造评测器验证数据，**不构成 A 级独立人工金标准，也不代表真实专利提取准确率**；A 级金标准仍为 0 条。
