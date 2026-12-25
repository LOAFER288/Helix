# BR-R0.11：v0.8.2 评测器指标虚高复核（nucleic/br_eval.py）

复核对象：v0.8.2 修订后的 `nucleic/br_eval.py` 与 `evaluation/brr/br_eval_v080_legacy.py`（v0.8.0 旧尺子诊断副本）。
判据：手算预期 26 项 + 6 项旧格式 P0 对照（`evaluation/brr/cases.py`、`run_brr_comparison.py`），端到端 13/13 手算闭环（`brr2_e2e_validation.py`）。

## 1. 本轮修复的四处潜在虚高

| 风险点 | 旧/初版行为 | v0.8.2 修复位置与行为 | 验证 |
|---|---|---|---|
| 部分标注表格声明 `scoped_complete` | 调用参数或 `reference_complete` 声明可覆盖实际覆盖；10/100 仍算精确率 | `br_eval.py:303–311` 以 `scope_manifest.reference_complete` 覆盖声明，置 `scope_override_rejected=true`；`output/brr_work/brr_v082_defect_reproduction.json` 的 `P0-4` 复现旧错 | `test_reference_scope_10_of_100_and_true_complete_10`；E2E 第 10 项 `precision=不可估计`、`fn=7` |
| 覆盖缺口下仍输出整表召回/F1 | 缺口未计入分母 | `br_eval.py:313–318`、`:424–438` 计算 `reference_coverage_gap = Σ(valid - annotated)`；有缺口时序列与完整记录召回率/F1 为「不可估计」，`full_table_recall_estimable=false` | E2E 第 18 项范围分母一致性 true |
| 实验条件 `joint` 返回「不可估计」字符串 | `br_eval.py:449` 初版取 `field_level_results["experiment_measurement"]["strict_match_rate"]` | 改为 `safe_div(exp_joint.get("correct", 0), exp_den)`，无分母时才返回「不可估计」 | E2E 初版曾触发 `TypeError: '<' not supported between 'str' and 'float'`，修复后 13/13 |
| 跨表格关系以字段证据准确率代替 | `cross_table_association_accuracy` 用字段证据准确率近似 | `br_eval.py:475–490` 直接计算 `cross_table_relation_prf`（TP/FP/FN），策略 `cross_table_relation_not_field_evidence_proxy` | E2E 第 8 项：删除关系使关系召回下降 |

## 2. 既有 BR-R0 防虚高机制继续有效

- `identity-v0.8.1`（`br_eval_identity.py`）：身份匹配只用公开号、标注 ID、化合物编号作用域、SEQ ID、实验/测量编号、表格 ID + 行列坐标、原件证据位置；禁止读取待评价字段值建立匹配；多对多显式 `ambiguous`，一对一匹配；CER 用真实 `levenshtein_breakdown()` 计算（`AUGCUAGC` vs `AUGCUGGC` → 0.125）。
- `record-eval-v0.8.1`（`br_eval_record.py`）：17 字段与 6 类状态；`missing_extraction` 不等于 `not_reported_in_source`，不得填 0 或 `unknown` 视为正确。
- `mod-eval-v0.8.1`（`br_eval_modification.py`）：`记录身份 + 链身份 + 坐标类型 + 位置 + 修饰类型` 评测单位，未知修饰不自动推断。
- `norm-v0.8.1`（`br_eval_normalize.py`）：有依据单位归一化（100 nM ≡ 0.1 μM，48 h ≡ 2 days），剩余表达率与抑制率不可等价，默认严格容差 0。
- `table-identity-v0.8.1`（`br_eval_table.py`）：表格精确身份 + 同页 bbox IoU 一对一匹配，`compute_coverage()` 真实计算，`parse_not_equal_extract=True`。
- `aggregate(strict=True)` 与 `strict_aggregate_by_grade()`：拒绝混合 `(reference_grade, reference_scope, evaluation_scope, protocol_version)`；未核验候选不计 TP/FP，总体精确率不可估计时输出「不可估计」。

## 3. 对照与回归结果

- `python evaluation/brr/run_brr_comparison.py` → `cases=26 legacy_cases=6 failed=0 isolation=True`（`output/brr_work/brr_legacy_vs_new.json`，最终日志 `output/brr_v082_final_brr0_comparison.log`）。
- `python -m unittest tests.test_brr_evaluator -v` → 18/18（历史 BR-R0 手算/对抗测试保持通过）。
- `python -m unittest tests.test_brr_v082_pipeline -v` → 17/17；`tests.test_brr_v082_annotation_support` → 10/10；`tests.test_brr_v082_package` → 5/5。

## 4. 结论

v0.8.2 未发现新的指标虚高路径；已修复 P0-4 暴露的下游覆盖率虚高与两处实现缺陷。需要强调：**真实专利指标仍不可估计**（A1/A2/C1 参考数据 0 条），上述结论仅针对评测器在合成与手算用例上的正确性。
