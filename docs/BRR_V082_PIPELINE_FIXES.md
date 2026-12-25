# BR-R0.10：金标准流水线修复清单（brr-gold-pipeline-v0.8.2）

核心实现：`nucleic/brr_gold_pipeline.py`（协议 `brr-gold-pipeline-v0.8.2`，Schema `brr-gold-schema-v0.8.2`，清单 `gold-manifest-v0.8.2`）。
旧版 `nucleic/brr_gold_standard.py` 保留为历史兼容模块，不用于 v0.8.2 新冻结；旧行为冻结副本见 `evaluation/brr/brr_gold_standard_v081_legacy.py`。

## 1. 六项缺陷逐项修复

| 编号 | 修复源码位置 | 具体机制 | 反证测试（`tests/test_brr_v082_pipeline.py`） |
|---|---|---|---|
| P0-1 冻结不可变 | `brr_gold_pipeline.py:156` `validate_version_name`、`:217` `_atomic_write`、`:241` `_VersionLock`、`:694` `_write_frozen_version`、`:744` `import_annotation`、`:863` `load_frozen_version` | 按版本独立目录 `output_dir/<version>/manifest.json|content.json|raw_workbook.xlsx|raw_source.json`；临时文件 + fsync + `os.replace` 原子写，manifest 最后落地、异常清理半成品；进程内线程锁 + 文件锁；区分 `content_hash`（规范化科研内容）、`content_sha256`（content.json 字节）、`raw_file_sha256`（原始文件）；同版本同内容幂等 `frozen_idempotent`，异内容抛 `FrozenVersionConflict`；修订需 `parent_version` + `revision_reason` 或显式 `new_lineage=True`；加载时重算三方哈希，任何篡改拒绝 | `test_same_version_same_content_idempotent`、`test_same_version_different_content_rejected`、`test_tamper_raw_workbook_manifest_content_detected`、`test_injected_write_exception_leaves_no_frozen_manifest`、`test_concurrent_freeze_requests`、`test_illegal_version_names_rejected`、`test_revision_requires_parent_and_reason` |
| P0-2 真实人工准入 | `brr_gold_pipeline.py:57` `RECORD_STATES`、`:62` `SHEET_SCIENTIFIC_FIELDS`、`:86` `SHEET_REQUIRED_FIELDS`、`:320` `_derive_record_state`、`:560` `_admission` | 9 个记录级状态；按分表定义实质科研字段与必填字段；仅 `标注人/备注/人工结论` 推导 `pending`；A1/A2 要求 `approved` + 逐条人工确认人/日期/结论 + 合规来源 + 子记录父记录已人工确认；C1 要求 `independent_ai` 来源 + 可定位原件证据 + 字段级验证状态；程序只能核验声明与证据，不证明标注者确为真人 | `test_only_annotator_or_remark_never_admitted`、`test_single_bool_cannot_promote_C1_to_A1`、`test_human_sampling_does_not_promote_all_records` |
| P0-3 全部标注分表消费 | `brr_gold_pipeline.py:903` `gold_to_reference_v082` | 消费 13 张表：原始表格、正反义链与双链配对、化学修饰、实验条件、实验测量、跨表格关系、歧义争议、独立复核仲裁、字段级证据、参考范围清单；支持一条序列对应多修饰、一双链对应多实验、同实验多测量；按父记录展开实验条件 × 测量组合，为展开行生成唯一 `record_id`/`annotation_id` 并保留 `parent_annotation_id`；`nucleic/br_eval.py:475` 使用跨表格关系真实评价 | `test_all_annotation_sheets_consumed_by_evaluator`、`test_e2e_all_18_requirements` |
| P0-4 参考范围完整性 | `brr_gold_pipeline.py:634` `_build_scope_manifest`；`nucleic/br_eval.py:303`、`:313`、`:424` | 范围清单由每张表 `原件有效记录数`、`计数依据`、`已标注记录数`、`已复核记录数`、`排除项`、`未解决歧义`、`范围确认人/日期` 实际推导；存在覆盖缺口时 `derived_reference_scope=partially_verified` 且 `scope_override_rejected=true`；评测器以 `scope_manifest.reference_complete` 覆盖声明，并将 coverage gap 下的序列/完整记录召回率与 F1 输出「不可估计」 | `test_reference_scope_10_of_100_and_true_complete_10`、`test_e2e_all_18_requirements` 第 18 项 |
| P1-1 一对多父子关系 | `brr_gold_pipeline.py:470` 起父子引用/链/实验归属校验、`:903` 展开逻辑 | 子表按 `(公开号, 稳定记录ID)` 判重；强制 `父记录ID` 引用有效父记录、链归属与实验归属一致、禁止非法跨专利引用；合法一对多展开不冲突 | `test_parent_child_duplicates_and_references` |
| P1-2 静态目录与证据引用 | `brr_gold_pipeline.py:46` `STATIC_SHEETS/CATALOG_SHEETS/SCOPE_SHEETS`、`:362` `_validate_rows` | 静态/目录/范围表保留全部行，不按人工结论过滤；校验目录公开号/表格 ID 唯一性、`原件SHA256`/`截图SHA256` 格式与 `source_manifest` 一致性；标注行必须引用目录内表格并给出字段级证据定位 | `test_static_catalog_preserved_and_evidence_hash_checked` |

## 2. 评测器同步修复（`nucleic/br_eval.py`）

- `:303–311`：`reference_scope_manifest.reference_complete` 优先于 `reference_complete` 声明，拒绝用参数强行声明完整。
- `:313–318`、`:424–438`：按 `valid_record_count - annotated_record_count` 计算 `reference_coverage_gap`；有缺口时序列与完整记录召回率/F1 为「不可估计」，并置 `full_table_recall_estimable=false`。
- `:449–455`：`experiment_condition_accuracy["joint"]` 改用 `safe_div(correct, denominator)`，避免返回「不可估计」字符串造成类型错误或虚高。
- `:475–490`：新增 `cross_table_relation_prf` 与 `cross_table_association_accuracy`，策略 `cross_table_relation_not_field_evidence_proxy`，不再以字段级证据准确率替代跨表格关系评价。

## 3. 验证结果

- 缺陷复现：`python evaluation/brr/run_brr082_repro.py` → **7/7 reproduced**（`output/brr_work/brr_v082_defect_reproduction.json`）。
- 流水线测试：`python -m unittest tests.test_brr_v082_pipeline -v` → **17/17 OK**。
- 支持测试：`python -m unittest tests.test_brr_v082_annotation_support -v` → **10/10 OK**。
- 任务包兼容：`python -m unittest tests.test_brr_v082_package -v` → **5/5 OK**。
- 最终全量：`python -m unittest discover -s tests` → **431/431 OK**（`output/brr_v082_final_tests.log`）。
