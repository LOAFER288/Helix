# BR-R1.6：独立 ChatGPT 标注任务包与新版工作簿说明（v0.8.2）

生成脚本：`evaluation/brr/brr2_build_annotation_package.py`
产物位置：
- `output/Helix_Independent_Annotation_Batch01_v0.8.2/`（含 `ANNOTATION_PROMPT.md`、`batch01_manifest.json`、`blind_check.json`、`evidence_quality_report.json`、`README.md`、`evidence/`）
- `output/Helix_Independent_Annotation_Workbook_v0.8.2.xlsx`
- `output/Helix_Annotation_Schema_v0.8.2.json`

## 1. 17 张原件证据质量核查

`evidence_quality_report.json` 逐张核查 v0.8.1 的 16 张 PDF 150 DPI 全页截图 + 1 份出版方 HTML 切片：`all_present_hash_blind_ok=true`（17/17 文件存在、SHA-256 与清单一致、盲法标记成立、无生成式重建）。图像尺寸均为 1238–1240 × 1752–1755 px；其中 4 张被选入 Batch01 的 PDF 表另做 **400 DPI 表格区域局部渲染**（纯 PDF 渲染，无生成式重建），经人工目视复核表头、数值与序列字符完整清晰。

## 2. Batch01 选择的 5 个代表性表格/逻辑表格组

全部来自开发集（`br2_dataset_split.json` 中 `dataset_role=development`），不含冻结测试集 5 篇，不消耗独立泛化资格。

| 序号 | 公开号 | 物理页/表格ID | 抽样/角色 | 选择依据 | 原件质量 |
|---|---|---|---|---|---|
| 1 | CN107365771B | p9 / T2 | control，非诊断 | 嵌入位图化学修饰序列表（SS/AS、mA/mU/mC/mG、D1–D7），检验细微字符与修饰逐字判读 | 150 DPI 全页可读；400 DPI 局部清晰，字符完整 |
| 2 | CN107365771B | p10 / T4 | control，非诊断 | 原生文本抑制率表（D1–D7、CTNNB1、HeLa 48 h），与 T2 构成化合物–测量跨表关系 | 150 DPI 清晰；400 DPI 局部含表题与全部数值 |
| 3 | CN112020556A | p212 / SCAN_P212 | risk_oriented，历史诊断 | 全页扫描、多列头 10 nM / 0.1 nM 人类/食蟹猴信息残留百分比，检验跨列数值与单位归属 | 无文本层；400 DPI 局部渲染后 30 行 × 4 列清晰可辨 |
| 4 | WO2023003922A1 | p396 / SCAN_P396 | risk_oriented，历史诊断 | 全页扫描、10/1/0.1 nM 三浓度 × 剩余表达率与 STDEV，检验指标类型与浓度绑定 | 无文本层；400 DPI 局部渲染后 40 行 × 6 列清晰可辨 |
| 5 | US20240309370A1 | — / desc_t14 | random，非诊断 | 出版方 HTML 描述节文本层，含大小写修饰 wired 双链序列，检验修饰记法与 SEQ ID 对应 | 182 B 原文切片，直接文本判读 |

400 DPI 局部渲染文件及 SHA-256 见 `batch01_manifest.json`；原始 150 DPI 全页截图与 HTML 切片哈希沿用 v0.8.1 证据清单，未被覆盖。

## 3. 盲法与准入约束

- `blind_check.json`：`blind_isolation_ok=true`、`forbidden_content_hits=[]`；任务包不含任何系统侧预测答案、候选或置信度。
- `ANNOTATION_PROMPT.md`：负责人可直接复制到独立 ChatGPT 会话的完整提示词，明确 C1 级要求、证据定位、父记录关系、字段状态、禁止猜测模糊碱基与禁止代填人工确认字段。
- `Helix_Independent_Annotation_Workbook_v0.8.2.xlsx`：14 张工作表（13 张必需 + `参考范围清单`），表头全文本 `@` 格式，含枚举下拉；人工标注列全部空白；`专利与表格清单` 仅 5 行且哈希与 `brr1_evidence_manifest.json` 一致；通过 `_validate_rows()` 校验（0 错误、0 警告）。
- `Helix_Annotation_Schema_v0.8.2.json`：JSON Schema draft 2020-12，要求 `declared_grade="C1"`、`annotation_source="independent_ai"`，列定义与新版工作簿逐表一致；Excel 与 JSON 共用 `import_annotation()` / `import_annotation_json()` 核心校验与准入，同一内容导入的规范化 `content_hash` 相同（`tests/test_brr_v082_package.py` 5/5 验证）。

## 4. 交接与使用

1. 负责人下载 `Helix_Independent_Annotation_Batch01_v0.8.2.zip`、新版工作簿与 JSON Schema（GitHub Release 附件）。
2. 将 `ANNOTATION_PROMPT.md` 与任务包证据交给独立 ChatGPT 会话；不得把 Helix 预测结果一并发送。
3. 独立 AI 返回 JSON 或填写后的 Excel；负责人先用 `import_annotation()` / `import_annotation_json()` 冻结为 `C1`、`partially_verified` 版本，再走评测、差异分析与人工仲裁。
4. **当前真实 A1/A2/C1 参考数据均为 0 条**；本任务包尚未发出、尚无独立 AI 标注结果。
