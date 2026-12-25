# BR-R0.10：v0.8.1 金标准流水线缺陷复现（7/7）

- 基线：`b4d7859`（标签 `v0.8.1`），全量 399/399、RAG 46/50、v0.7.3 回归通过。
- 复现方式：冻结旧实现到 `evaluation/brr/brr_gold_standard_v081_legacy.py`（不改历史版本），由 `evaluation/brr/run_brr082_repro.py` 导入旧模块与 `nucleic.br_eval.evaluate_patent()`，在临时目录执行，输出 `output/brr_work/brr_v082_defect_reproduction.json`。
- 复跑命令：`python evaluation/brr/run_brr082_repro.py`（最终日志 `output/brr_v082_final_repro.log`）。
- 结果：**7/7 缺陷真实复现**，全部 `defect_reproduced: true`。

| 编号 | 负责人指出的问题 | 旧版源码位置 | 复现证据（原始 JSON 字段） |
|---|---|---|---|
| P0-1 | 冻结金标准版本可被同版本覆盖 | `brr_gold_standard_v081_legacy.py:104` 直接 `gold_path.write_text(...)`、`manifest_path.write_text(...)` | `P0-1_frozen_version_overwrite`: `first_hash=e7adab5d…`, `second_hash=f9e43ce3…`, `same_path=true`, `overwritten=true` |
| P0-2a | 仅填标注人/备注/结论被视为完成并计入 A 级 | `brr_gold_standard_v081_legacy.py:69` `_validate_rows()`；`:104` `A_level_record_count` | `P0-2_manual_only_no_scientific_fields`: `status=frozen`, `A_level_record_count=1` |
| P0-2b | 单一布尔参数把 C 级提升为 A 级 | `brr_gold_standard_v081_legacy.py:104` `real_a = bool(is_independent_human and declared_grade == "A")` | `P0-2_single_bool_promotes_A`: `declared_grade=A`, `is_independent_human=true`, `A_level_record_count=1` |
| P0-3 | 仅消费「原始表格完整标注」，忽略修饰/实验/测量/关系分表 | `brr_gold_standard_v081_legacy.py:227` `gold_to_reference()` 只读 `rows = gold.get("sheets", {}).get("原始表格完整标注", [])` | `P0-3_child_sheets_ignored`: `consumed_sheets=[publication, records, reference_complete, reference_level, reference_scope]`，`has_modifications/experiments/measurements/relations` 全 `false` |
| P0-4 | 默认 `scoped_complete` 未验证覆盖，下游按 10/100 算精确率 | `brr_gold_standard_v081_legacy.py:227` `reference_scope = "scoped_complete"`；下游 `nucleic/br_eval.py` | `P0-4_scope_not_verified`: `annotated=10`, `valid_in_source=100`, `resulting_scope=scoped_complete`, `reference_complete=false`, `downstream_precision_estimable=true`, `downstream_recall_on_10_of_100=1.0` |
| P1-1 | 父子记录用 `(公开号, 稳定记录ID)` 判重，合法一对多误判 | `brr_gold_standard_v081_legacy.py:69` `key = (pub, rid)` | `P1-1_parent_child_key_collision`: `status=validation_failed`, `errors=["实验测量标注!3: 重复记录ID CN107365771B/CN107365771B|T2|R01"]` |
| P1-2 | 同一套行校验用于全部 13 表，静态目录行被过滤；`catalog_ids` 未用于引用校验 | `brr_gold_standard_v081_legacy.py:69` `_validate_rows()` | `P1-2_static_catalog_filtered`: `catalog_rows_in_workbook=1`, `catalog_rows_imported=0` |

## 结论与边界

1. 复现脚本操作临时目录，不写真实金标准库，不修改历史冻结版本或历史报告。
2. 缺陷在 **v0.8.1 及更早版本真实存在**；新实现 `nucleic/brr_gold_pipeline.py` 的对应修复与反证测试见 `docs/BRR_V082_PIPELINE_FIXES.md` 与 `tests/test_brr_v082_pipeline.py`。
3. `output/brr_work/brr_v082_defect_reproduction.json` 为原始证据，可直接核对每个字段。
