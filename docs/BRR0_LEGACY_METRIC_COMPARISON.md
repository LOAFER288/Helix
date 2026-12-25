# BR-R0：旧版与新版评测器相同数据对照结果

- 复现命令（在 `my_agent` 目录）：`python evaluation/brr/run_brr_comparison.py`
- 原始数据：`output/brr_work/brr_legacy_vs_new.json`
- 旧版：`evaluation/brr/br_eval_v080_legacy.py`（`v0.8.0` 冻结副本）；新版：`nucleic/br_eval.py`（`br-eval-v0.8.1`）

## 1. 旧格式输入：四项 P0 的具体数值差异

| 用例 | 指标 | v0.8.0 旧评测器 | v0.8.1 新评测器 | 手算正确值 |
| --- | --- | --- | --- | --- |
| `legacy_p0_1_cer`（参考 `AUGCUAGC`，预测 `AUGCUGGC`） | `matched_sequence_cer` / `matched_exact_match_rate` | 不可估计 / 不可估计 | 0.125 / 0.0 | 0.125 / 0.0 |
| `legacy_p0_2_complete_record`（D1 序列正确，抑制率 20%、999 nM、HepG2、99 h；参考 88%、100 nM、HeLa、48 h） | `complete_record.f1` / `complete_scientific_record.strict_match_rate` | **1.0（假阳性）** | **0.0** | 0.0 |
| `legacy_p0_3_mod_swap`（D1/D2 修饰位置 2 与 5 互换） | `modification.position_prf.f1` / `joint_prf.f1` | **1.0（漏检）** | **0.0 / 0.0** | 0.0 / 0.0 |
| `legacy_p0_4_partial_reference`（1 条正确 + 1 条未核验候选，参考不完整） | `sequence.all_candidates.precision` / `unverified_candidate` | **0.5（未核验判错）** | **不可估计 / 1** | 不可估计 / 1 |
| `legacy_table_same_page`（同页两张无表号表，坐标互换） | `table_detection.tp` | 1（按物理页集合退化为 1 键） | 2（bbox IoU 一对一） | 2 |
| `legacy_coverage_empty`（10 页、解析 8 页、提取 2 页） | `coverage` | `{}`（未计算） | `total=10, parsed=8, record_extracted=2, ratio=0.2` | 0.2 |

## 2. 规范输入：26 项手工设计用例对照

26 项用例（含单碱基替换/插入/删除、多字符错误、同序列多记录、身份错配、完整记录字段错误、修饰互换/偏移/无法解析、部分参考与覆盖缺口、单位等价、表格身份与覆盖）在旧版与新版上的完整逐项结果见 `output/brr_work/brr_legacy_vs_new.json` 的 `cases` 数组；新版 26/26 与手算预期一致（`expected_check_failures=[]`），旧版因忽略 `records` 规范字段而全部返回「不可估计」或空集，同样表明旧版无法承接新版记录结构。

## 3. 分层隔离对照

`isolation.mixed_level_rejected = true`：把 A 级与 B 级评测结果同时传入 `aggregate()` 时，旧版直接微平均混合，新版抛出 `ValueError` 并列出各层名称与样本量，拒绝静默混合。

## 4. 对历史报告的影响

- `docs/BR_BENCHMARK_REPORT.md`、`docs/MILESTONE_B_RESEARCH_REPORT.md` 等 `v0.8.0` 历史报告**保持不变**，作为当时评测器行为的历史诊断证据；
- 其中所有 A 级指标本来就是「不可估计」，但报告中关于「候选数」「额外候选分类」的评测口径说明自 `br-eval-v0.8.1` 起以 `docs/BRR0_EVALUATION_PROTOCOL.md` 为准；
- `output/Helix_B-Research人工核验工作簿_v0.8.0.xlsx` 保留作为历史 80 条候选样本，后续以 `output/Helix_BR-R人工金标准建设工作簿_v0.8.1.xlsx` 开展 A 级标注；
- 在独立人工金标准建立并冻结前，任何新版指标也不得用于宣称生产级专利提取能力。
