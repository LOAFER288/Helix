# BR-R1.5：参考等级细分、盲法隔离、字段验证、差异仲裁与人工抽查协议（v0.8.2）

## 1. 参考等级协议（`nucleic/brr_reference_grades.py`）

一级分类 A/B/C/D 保留，细分正交建模：`reference_grade`、`annotation_source`、`human_confirmation_status`、`field_verification_status`、`scope_completeness` 相互独立，禁止用单一布尔参数提升等级。

| 等级 | 定义 | 准入条件 | 用途 |
|---|---|---|---|
| A1 | 独立人工完整标注并复核 | `independent_human` + 逐条人工确认 + `approved` + 实质科研字段与证据 | 正式科研性能认证（当前 **0 条**） |
| A2 | AI 辅助标注、人工逐条确认 | `ai_assisted_human_confirmed` + 逐条人工确认 + `approved` + 父记录已人工确认 | 正式认证辅助（当前 **0 条**） |
| B | CMsiRNAdb 等公开数据库 | 仅验证实际覆盖字段，不与原文证据重复计为独立验证，不得回填自动提取结果 | 同源参考 |
| C1 | 独立 AI 标注 + 原件证据 + 独立交叉验证 | `independent_ai` 或 `ai_assisted_human_confirmed` + 可定位原件证据 + 字段验证状态达到 `independently_verified`/`source_supported`/`structurally_valid` | 开发参考集，可进入 BR-R2 申请（当前 **0 条**） |
| C2 | AI 标注或候选推断、尚未充分验证 | 不充分验证 | 诊断，不进入主指标 |
| D | ST.25/ST.26 官方序列表专项参考 | 专项序列表范围 | 仅序列表字段 |

`assert_no_grade_escalation()` 禁止 C1→A2 静默提升；`strict_aggregate_by_grade()` 按 `(reference_grade, reference_scope, evaluation_scope, protocol_version)` 严格隔离，拒绝混合聚合。

## 2. 盲法隔离（`:100` `build_blind_package_check`）

- 分工：Codex 负责系统开发、测试、工程验证与技术文档；独立 ChatGPT 会话负责阅读原件、独立辅助标注与证据核查；负责人负责科研决策、人工抽查、疑难仲裁与最终确认。
- 任务包禁止出现 `helix_prediction`、`helix_answer`、`predicted_sequence`、`prediction_confidence`、`候选置信度`、`系统预测答案`、`helix_extraction_result` 等内容；须声明 `source_manifest_sha256`、`blind_annotation=true`、`generative_reconstruction_used=false`。
- 核验结果：`output/Helix_Independent_Annotation_Batch01_v0.8.2/blind_check.json` → `blind_isolation_ok=true`、`forbidden_content_hits=[]`。
- 局限声明：盲法与多来源交叉验证不能证明 AI 标注绝对正确；不同 AI 会话仍可能共享系统性错误。

## 3. 字段级交叉验证（`nucleic/brr_field_verification.py`）

- 状态枚举：`independently_verified`、`source_supported`、`structurally_valid`、`model_agreement_only`、`conflicting`、`unverified`、`ambiguous`。
- `verify_sequence_pair()`：序列互补性仅作 advisory 诊断，**不自动改写**错配、悬垂端或特殊设计真实序列，不自动修正歧义碱基。
- `verify_modification_entries()`：检查修饰位置与链长、连接位置编码约定；序列校验不自动验证修饰。
- `verify_condition_and_measurement()`：使用 `normalize_concentration()` / `normalize_time()` 检查浓度与时间；`remaining_expression_pct` 与 `inhibition_pct` 严格隔离不可等价。
- `cross_validate_fields()`：CMsiRNAdb 属 B 级同源参考，不与原文证据重复计为独立验证；合成测试记录标 `counted_as_real_verification=false`。
- 两个 AI 给出一致答案仅记 `model_agreement_only`，不得直接认定为科研正确。

## 4. 差异分析与人工仲裁队列（`nucleic/brr_diff_arbitration.py`）

- `analyze_differences()` 覆盖至少 17 类差异：序列完全一致、单碱基替换、插入/删除、链角色冲突、链方向冲突、修饰类型/位置冲突、化合物编号冲突、实验条件冲突、测量值/单位/指标类型冲突、跨表格关系冲突、Helix 漏提取、独立标注遗漏、原件歧义、证据不足等，并标注高/中/低风险。
- 明确 `difference_does_not_automatically_mean_helix_error`：差异不等于 Helix 错误。
- `export_arbitration_queue()` 保留双方原始结果、证据、风险等级、当前判定状态与人工仲裁人/日期/结论/依据字段；高风险或程序无法验证冲突进入人工仲裁队列。

## 5. 人工抽查策略（`nucleic/brr_human_sampling.py`）

| 方法 | 用途 | 能否用于无偏总体错误估计 |
|---|---|---|
| 随机抽查 | 无偏总体错误估计 | 可以 |
| 分层抽查 | 覆盖不同专利/表格/字段类型 | 可以（按比例分层） |
| 风险导向抽查 | 优先发现严重科研错误 | 不可以 |
| 疑难仲裁 | 处理无法确认记录 | 不可以 |

`design_sampling_plan()` 记录抽样方法、范围、样本量、随机种子、抽查前参考版本；`record_human_check()` 的确认仅作用于实际确认记录或字段，不自动扩展。当前 `human_results.status=not_collected`、`error_rate=不可估计`，未虚构人工耗时或节省比例。

## 6. 测试依据

`tests/test_brr_v082_annotation_support.py` 10/10 OK：等级卡、禁止等级提升、严格聚合、盲法隔离、序列互补仅辅助、修饰位置与连接、指标隔离、序列验证不自动验证修饰、差异分类与仲裁队列、抽查方法与非扩展确认。
