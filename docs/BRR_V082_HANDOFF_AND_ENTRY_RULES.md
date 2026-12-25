# v0.8.2 负责人交接手册与后续准入规则

版本定位：**v0.8.2 — Gold Standard Pipeline & Independent Annotation Checkpoint**（开发检查点，非生产级专利提取能力，非 B-Research 正式结项）。

## 1. 负责人需要下载哪些附件（GitHub Release `v0.8.2`）

1. `Helix_Independent_Annotation_Batch01_v0.8.2.zip` — 独立标注任务包（提示词、5 表原件证据、400 DPI 局部渲染、清单、质量与盲法报告）。
2. `Helix_Independent_Annotation_Workbook_v0.8.2.xlsx` — 14 表空白工作簿（人工列留空，含枚举下拉与哈希目录）。
3. `Helix_Annotation_Schema_v0.8.2.json` — JSON Schema draft 2020-12（独立 AI 可直接产出机器可读标注）。
4. `Helix_BRR_E2E_Validation_Report_v0.8.2.md` — 端到端 13/13 闭环验证报告。
5. `Helix_BRR_Acceptance_Report_v0.8.2.md` — 23 问逐项验收报告（每项附源码/测试/日志/原始证据）。

## 2. 如何把任务包交给独立 ChatGPT 会话

1. 解压 `Helix_Independent_Annotation_Batch01_v0.8.2.zip`。
2. 在新开的独立 ChatGPT 会话中，直接粘贴 `ANNOTATION_PROMPT.md` 全文，并上传 `evidence/` 中的 5 组原件证据（先 400 DPI 局部渲染，必要时对照 150 DPI 全页）与 `batch01_manifest.json`。
3. 指定输出格式：按 `Helix_Annotation_Schema_v0.8.2.json` 生成 JSON，或使用新版空白 Excel 工作簿。
4. **不要**发送 Helix 的预测结果、候选表、置信度或本仓库内部评测日志；任务包已通过盲法检查（`blind_check.json`）。
5. 独立 AI 返回后，请负责人核对：是否填了人工确认字段、是否将等级写成 A1/A2、是否逐行给出证据定位、是否声明了未经逐行核实的范围完整。

## 3. 独立标注完成后如何导入 Helix

在 `my_agent` 目录执行（示例，实际路径按下载位置调整）：

```python
import json
from pathlib import Path
from nucleic.brr_gold_pipeline import import_annotation, import_annotation_json

source_manifest = json.loads(
    Path("../output/brr_work/brr1_evidence_manifest.json").read_text(encoding="utf-8"))

# JSON 路径（推荐）
res = import_annotation_json(
    "独立标注_Batch01.json",
    output_dir="../output/brr_work/frozen_gold",
    dataset_version="batch01_ai_c1_v1",
    declared_grade="C1",
    declared_source="independent_ai",
    declared_scope="partially_verified",
    source_manifest=source_manifest,
)
# Excel 路径（同一核心校验与准入）
# res = import_annotation(
#     xlsx_path="Helix_Independent_Annotation_Workbook_v0.8.2.xlsx", ...)

print(res["status"], res["manifest"]["content_hash"], res["C1_count"])
```

- 冻结后版本目录不可覆盖；同版本同内容幂等，异内容拒绝；修订须 `parent_version` + `revision_reason`。
- 冻结结果**不会**自动写入正式科研数据库或训练数据集；默认状态 `frozen_not_counted_as_A`。
- 之后使用 `gold_to_reference_v082()` 转换完整参考结构，用 `br_eval.evaluate_patent()` 评测，并用 `brr_diff_arbitration.analyze_differences()` / `export_arbitration_queue()` 生成人工仲裁队列。
- 真实人工确认与复核只能由负责人执行；仅逐条确认并复核的记录才可能进入 A1/A2。

## 4. 后续准入规则

| 阶段 | 准入条件 | 当前状态 |
|---|---|---|
| BR-R2（算法升级立项） | v0.8.2 评测闭环通过负责人验收 + 第一批独立 AI C1 参考数据已冻结 | 未满足（C1=0 条，等待独立验收与标注） |
| BR-R3（关系提取评价） | 使用独立参考评价跨表格关系，不得用字段证据准确率替代 | 未满足 |
| BR-R4（真实大模型辅助） | 负责人明确批准、合规与付费边界确认 | 未批准 |
| BR-R5（新独立留出集） | 未参与开发的新独立留出集；C1 不得替代最终人工确认 | 未满足 |
| 里程碑 C | 负责人对 B-Research 正式结项给出明确批准 | 未批准 |

## 5. 暂停位置

本版本发布后暂停，等待负责人独立验收及第一批独立 AI 标注结果；未获明确批准前不得进入 BR-R2～BR-R5 或里程碑 C，不修改云端生产，不调用付费 API。
