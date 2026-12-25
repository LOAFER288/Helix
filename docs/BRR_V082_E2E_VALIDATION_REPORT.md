# BR-R1.7：端到端科研评测闭环验证报告（v0.8.2）

- 脚本：`evaluation/brr/brr2_e2e_validation.py`
- 原始结果：`output/brr_work/brr_v082_e2e_validation.json`
- 最终日志：`output/brr_v082_final_e2e.log`
- 合成工作簿与 JSON：`output/brr_work/e2e_v082/`
- **所有数据标 `synthetic_test_only: true`、`counted_as_real_reference: false`，不计入任何真实参考集或真实 A 级金标准。**

## 1. 执行链路（完整闭环）

合成 Excel/JSON 工作簿 → Schema 与导入校验 → 父子记录及原件证据引用验证 → 标注来源与参考等级判定（C1）→ 不可变版本冻结 → 冻结内容重新加载与哈希三方核验 → `gold_to_reference_v082()` 完整参考结构转换 → Helix 预测记录身份匹配 → CER / P / R / F1 / 完整记录 / 修饰 / 跨表格关系评测 → 差异分析与人工仲裁队列。

## 2. 手算预期与实测（13/13 通过）

| 检查项 | 手算预期 | 实测结果 |
|---|---|---|
| 1 正确预测 | CER=0、完整记录 F1=1、修饰联合 F1=1、跨表关系召回=1 | `sequence_cer=0.0`, `complete_f1=1.0`, `modification_joint_f1=1.0`, `cross_table_relation_recall=1.0` |
| 2 单碱基替换 | CER > 0 且等于编辑数/参考长度 | true |
| 3 修饰位置错误 | 修饰联合指标下降 | true |
| 4 修饰类型错误 | 修饰联合指标下降 | true |
| 5 正反义链互换 | 被评测器检出 | true |
| 6 测量值错误 | 完整记录指标下降 | true |
| 7 实验条件错误 | 条件联合指标下降 | true |
| 8 删除跨表格关系 | 关系召回下降 | true |
| 9 删除预测记录 | 产生 FN | true |
| 10 部分范围 | 精确率「不可估计」，不输出虚假整表召回 | `reference_scope=partially_verified`, `precision=不可估计`, `fn=7` |
| 18 范围分母一致性 | 缺口 = 范围清单 `valid_record_count - annotated_record_count` 之和 | true |
| diff_queue_runs | 突变预测生成差异与仲裁队列 | true |
| diff_detects_substitution | 检出单碱基替换差异类型 | true |

参考结构实测：`records=16`、`modifications=6`、`experiments=3`、`measurements=4`、`relations=1`；Excel 与 JSON 规范化内容哈希一致 `excel_json_canonical_equal=true`；不可变性：`idempotent=frozen_idempotent`、`conflict_rejected=true`、`revision_parent=synth_v1`。

## 3. 对指标虚高的复核结论

1. **部分标注不再虚报精确率/召回率**：范围清单有缺口时 `br_eval.py:303/313/424` 将精确率与整表召回/F1 置为「不可估计」，`full_table_recall_estimable=false`。
2. **双链角色与修饰位置敏感**：修饰位置/类型突变均使联合指标下降，不再出现"修饰交换仍满分"。
3. **跨表格关系不再用字段证据准确率代替**：`br_eval.py:475` 直接计算关系 P/R/F1；删除关系使关系召回下降。
4. **实验条件 joint 指标修复**：`br_eval.py:449` 改为 `safe_div(correct, denominator)`，消除字符串比较错误与虚高。
5. **严格分层隔离**：`aggregate(strict=True)` 与 `strict_aggregate_by_grade()` 禁止混合参考等级/范围/协议版本。

## 4. 局限

本闭环使用合成数据验证**流水线正确性**，不能证明真实专利提取精度；真实 A1/A2/C1 参考数据仍为 0 条，真实科研指标仍为「不可估计」。
