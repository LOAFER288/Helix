# BR-R0：v0.8.0 科研评测器审计与整改记录

- 审计基线：`v0.8.0`（`5486abc`），冻结旧版源码副本 `evaluation/brr/br_eval_v080_legacy.py`。
- 整改版本：`nucleic/br_eval.py`（`br-eval-v0.8.1`）及配套模块 `br_eval_identity.py`、`br_eval_record.py`、`br_eval_modification.py`、`br_eval_table.py`、`br_eval_normalize.py`。
- 审计原则：保留历史错误指标作为诊断证据，不修改 `docs/BR_BENCHMARK_REPORT.md` 等历史冻结报告；所有对照数据可复现。

## 1. 负责人指出的四项 P0 缺陷

| 编号 | 旧版源码位置（`evaluation/brr/br_eval_v080_legacy.py`） | 缺陷 | 新版源码位置 | 验证用例 |
| --- | --- | --- | --- | --- |
| P0-1 | L106–L110：`matched = pred_seqs & gold_seqs`，`sequence_cer(g,h)` 实为 `sequence_cer(s,s)` | 仅对完全相同的序列计算编辑距离，错误序列失去记录对应，CER 必然 0 或「不可估计」，精确匹配率必然 100% | `nucleic/br_eval_identity.py::match_records`、`nucleic/br_eval.py::levenshtein_breakdown` / `_edit_stats` | `tests/test_brr_evaluator.py::test_p0_1_cer_legacy_unestimable_new_0125`；`cer_substitution` 等 9 项 |
| P0-2 | L170–L172：`rec_pred = {(c["compound_name"], c["sequence"])}` | 完整科研记录只比较化合物名与序列，实验条件/测量/修饰/关联错误全部漏判 | `nucleic/br_eval_record.py::evaluate_records`、`_field`、`_field_equal` | `test_p0_2_complete_record_legacy_true_positive_new_rejects`；`complete_record_wrong_experiment` |
| P0-3 | L148–L156：全局集合 `{str(m.get("position")) for c in cands ...}` | 修饰位置跨记录汇总为全局集合，无法发现修饰归属/链归属错误 | `nucleic/br_eval_modification.py::evaluate_modifications`、`_entry_key` | `test_p0_3_modification_swap_legacy_f1_1_new_f1_0`；`mod_swap_across_records` 等 8 项 |
| P0-4 | L115–L127：所有不在参考集的预测计入 FP；`reference_coverage_gap` 仅定义未使用 | 部分参考集下未核验候选被判为错误，精确率虚低/虚高且无覆盖边界 | `nucleic/br_eval.py::_classify_extra_candidates`、`_prf_scoped` | `test_p0_4_partial_reference_legacy_fp_new_unestimable`；`partial_reference_extra_candidates`、`reference_coverage_gap_used` |

## 2. 审计发现的其他指标虚高/失真问题

1. **表格检测按物理页集合匹配**（旧版 L138–L141）：同一物理页多张表退化为 1 个键，表号或区域互换仍报 F1=1.0（`legacy_table_same_page`）。新版 `br_eval_table.py::match_tables` 使用 `(publication, physical_page, table_id)` 精确身份 + 同页 bbox IoU 一对一匹
配（阈值 0.5，显式登记）。
2. **`coverage` 仅初始化为空字典**（旧版 L99）：从未实际计算页面扫描/解析/结构恢复/记录提取覆盖，无法区分「执行过解析」与「成功提取」。新版 `br_eval_table.py::compute_coverage` 真实计算并附跳过/失败原因与截断候选数。
3. **`aggregate()` 静默混合不同参考等级与范围**（旧版 L176–L224）：微平均会掩盖 A 级缺失与 B/C/D 级差异。新版 `nucleic/br_eval.py::aggregate` 默认 `strict=True`，混合 `(reference_level, reference_scope, evaluation_scope, protocol_version)` 直接 `ValueError` 拒绝。
4. **单位与指标未归一化**（旧版 L165–L169 / L170–L172）：100 nM 与 0.1 μM、48 h 与 2 days 直接按字符串比较；剩余表达率与抑制率未分开。新版 `br_eval_normalize.py` 有依据归一化并保留原始值，默认容差 0。
5. **字段状态未区分**（旧版无字段状态机制）：无法区分「原文未报告」「原文存在但系统未提取」「不适用」「歧义」「提取错误」。新版 `br_eval_record.py` 显式五类状态，且 `missing_extraction` 不等于 `not_reported_in_source`。
6. **修饰位置编号口径缺失**（旧版无坐标类型）：核苷酸位置与核苷间连接位置混用。新版 `mod-eval-v0.8.1` 约定 `nucleotide:1..N`、`internucleotide_linkage:link:k-k+1`、`terminal:5prime/3prime`，禁止混淆。

## 3. 未放松的评测标准与红线

- 未降低任何指标阈值、未修改分母、未删除历史失败案例、未修改历史冻结报告；
- 旧版源码冻结保存于 `evaluation/brr/br_eval_v080_legacy.py`，仅用于对照，不参与生产评测；
- 所有 26 项手工设计用例的预期答案由人工按规则推导（见 `evaluation/brr/cases.py`），不从新版输出反推；
- 规范化碱基序列仅去空格与统一大小写，不自动纠错 OCR 字符、不推断未知修饰；
- CMsiRNAdb 官方 TSV 仅作 B 级参考，不回填自动提取结果；
- A 级独立人工金标准仍为 0 条，工程测试通过不等于科研指标达标。

## 4. 冻结的 v0.8.0 基线实测（开工准备）

| 项目 | 实际复跑结果 | 日志 |
| --- | --- | --- |
| 全量单元测试 | 375/375，0 失败，0 跳过（151.263 s） | `output/brr_v081_baseline_tests.log` |
| 历史 RAG 50 题 | 46/50（规则 50/50、文献 Hit@5 18/20、查表 15/15、混合 13/15） | `output/brr_v081_baseline_rag.log` |
| v0.7.3 真实样本可靠性回归 | 注入后证据闸门失败 4 项、冻结发布 SHA-256 不变、D1 88/89 双版本复现、授权撤回阻断；`live_scientific_content_diverged_from_frozen_release` 为预期告警 | `output/brr_v081_baseline_v073.log` |
| Git 基线 | `main = 5486abc815cc1fdfc690872b8cdc0320d76f179a`，标签 `v0.8.0`，工作区干净 | `git status` / `git log -1` |
