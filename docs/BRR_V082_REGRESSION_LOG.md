# v0.8.2 全量测试与回归日志汇总

所有结果均为本轮最后一次代码改动后**实际复跑**，非引用历史报告。Git 基线 `b4d7859`（v0.8.1），最终提交见 `docs/版本记录.md` 与 `main` 标签 `v0.8.2`。

| 项目 | 命令 | 实际结果 | 日志/原始证据 |
|---|---|---|---|
| 开工基线全量 | `python -m unittest discover -s tests` | `Ran 399 tests in 143.963s — OK` | `output/brr_v082_baseline_tests.log` |
| 开工 RAG | `python evaluation/eval.py` | 整题通过 `46/50`（规则路由 50/50、查表 SQL 15/15、混合 SQL 15/15） | `output/brr_v082_baseline_rag.log` |
| 开工 v0.7.3 回归 | `python ../output/v073_work/run_verification.py` | `V073_EXIT=0`，冻结发布 SHA-256 `09b693fd80397668…d1e` 不变，D1 88/89 双版本复现，授权撤回阻断 | `output/brr_v082_baseline_v073.log` |
| BR-R0.10 修复后全量 | `python -m unittest discover -s tests` | `Ran 416 tests in 142.622s — OK` | `output/brr_v082_after_r010_tests.log` |
| 缺陷复现 | `python evaluation/brr/run_brr082_repro.py` | `REPRODUCED 7/7 defects` | `output/brr_v082_final_repro.log`、`output/brr_work/brr_v082_defect_reproduction.json` |
| BR-R0 新旧评测器对照 | `python evaluation/brr/run_brr_comparison.py` | `cases=26 legacy_cases=6 failed=0 isolation=True` | `output/brr_v082_final_brr0_comparison.log`、`output/brr_work/brr_legacy_vs_new.json` |
| BR-R1.7 端到端闭环 | `python evaluation/brr/brr2_e2e_validation.py` | `E2E 13/13`，`excel_json_canonical_equal=true`，`synthetic_test_only=true` | `output/brr_v082_final_e2e.log`、`output/brr_work/brr_v082_e2e_validation.json` |
| BR-R1.6 任务包兼容 | `python -m unittest tests.test_brr_v082_package -v` | `Ran 5 tests — OK`（17 张证据、盲法、400 DPI 哈希、Excel/JSON 规范化哈希一致） | `tests/test_brr_v082_package.py` |
| **最终全量** | `python -m unittest discover -s tests` | **`Ran 431 tests in 151.016s — OK`（431 通过、0 失败、0 跳过）** | `output/brr_v082_final_tests.log` |
| **最终 RAG** | `python evaluation/eval.py` | **整题通过 `46/50`**（路由 50/50、查表 15/15、混合 SQL 15/15、混合环节 13/15） | `output/brr_v082_final_rag.log` |
| **最终 v0.7.3 真实性回归** | `python ../output/v073_work/run_verification.py` | **`V073_EXIT=0`**；五项注入 `attack_approved_rows=6`、`attack_training_rows=6`、`attack_published_sha256=09b693fd80397668…d1e`（与冻结发布一致）；合法修订 `release_1(D1_Inhibition)=88`、`release_2=89`；`authorization_revocation_blocked=true`；预期漂移告警 `ANOMALIES ['live_scientific_content_diverged_from_frozen_release']` | `output/brr_v082_final_v073.log` |
| Excel/TSV/JSON 读回 | openpyxl + json 读回 | 新版工作簿 14 表 54 行；v0.7.3 工作簿 6 表 143 行；B++ 工作簿 5 表 127 行；`bpp_remediation_cmsirnadb.tsv` 8 行 26 列；`Helix_Annotation_Schema_v0.8.2.json` 14 表 | 终端读回校验（本轮实际执行） |

## 新增测试构成（相对 v0.8.1 的 399 项）

- `tests/test_brr_v082_pipeline.py`：17 项（BR-R0.10 不可变冻结、准入、13 表消费、参考范围、父子一对多、静态目录、证据哈希、并发/异常恢复、v0.7.3 真实性回归精神下的对抗）。
- `tests/test_brr_v082_annotation_support.py`：10 项（BR-R1.5 等级、盲法、字段验证、差异仲裁、抽查）。
- `tests/test_brr_v082_package.py`：5 项（BR-R1.6 Schema、17 证据、盲法、400 DPI 哈希、Excel/JSON 核心规则等价）。
- 合计 399 + 17 + 10 + 5 = **431 项**。

## 付费 API 与云端生产

本轮未调用付费 API（0 元），未修改云端生产环境（ECS `121.43.121.187:8501` 保持 v0.5.1 状态），未外发专利或科研数据到外部模型。
