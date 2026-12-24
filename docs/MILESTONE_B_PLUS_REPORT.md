# 里程碑 B+ 验收报告：科研可靠性整改与真实提取能力增强

生成日期：2026-12-24　｜　审查基准：`917a1a1`　｜　状态：B+ 整改完成，**暂停等待负责人验收**；不自动进入里程碑 C，未修改云端生产环境。

本轮在里程碑 B 既有架构上做定点整改，真实付费模型 API 调用 **0 次、费用 0 元**。全部脚本、测试与中间结果在本地运行，可复现命令见第 10 节。

---

## 1. P0 科研数据审核与证据机制

| 整改项 | 实现 | 验证结果 |
| --- | --- | --- |
| 1.1 审核事务原子性 | `Store.review()` / `_set_status_conn()` 在同一 SQLite 连接事务内完成状态更新、`review_event`、`revision_history` 与相关 QC 更新；任一步失败整体回滚（`nucleic/store.py`） | `TestAtomicReview` 对 `review_event` 与 `revision_history` 写入注入异常：状态保持原值、无审核事件、无新修订，事务完整回滚 |
| 1.2 人工修订真正生效 | `revise_revision()` 创建新有效 revision（`parent_revision_id`、`revision_no+1`），旧版本标记 `revised` + `superseded_by_id`；`strand.normalized_sequence/effective_mod_notation`、`measurement.effective_raw_value/effective_raw_unit` 作为有效值覆盖，原始字段不可变；修订后重新执行序列校验、修饰解析与 QC，有 blocker 时写 `REVISION_RECHECK_BLOCKED` 且阻止审核通过 | 端到端测试与真实留出演示均通过：原始值不变 → 新修订生效 → 重新 QC → 审核通过 → 导出核对有效值（见第 7 节） |
| 1.3 真正的原文证据重放 | `replay_evidence(key, verify_original=True)` 核验原件 SHA-256 → 按证据位置重新打开原件 → 按提取方法重新提取（PDF 文本/原生表/跨页 ST.25/ST.25 文本/ST.26 XML/HTML 表/官方 TSV 行/OCR 缓存重新渲染）→ 与库内历史证据比较；状态区分 `replayed_ok`、`text_checksum_failed`、`original_missing`、`original_changed`、`parser_changed`、`original_content_mismatch`、`reextract_failed`、`reextract_unsupported`；`verify_original=False` 只返回 `checksum_only` 且 `replayed_ok=False` | 定向测试覆盖全部状态（含改库内文本、改原件、删原件、改解析器版本、错内容）；留出专利证据全量重放 **515/515 `replayed_ok`**（26.68 s） |
| 1.4 发布冻结 | `create_release()` 把每个成员实体的完整科研记录（化合物、修订、链、修饰、实验、测量、关系、证据定位、版本身份）以 `frozen_json` 冻结进 `release_member` 并保存 `bundle_sha256`；之后的修订不改变历史发布包；`replay_release(tag)` 独立校验冻结包哈希，不依赖当前行状态；仅允许 `approved` 修订入发布 | 测试验证发布后继续修订不影响历史重放、篡改冻结内容可被检测；`create_release` 对不存在实体转抛 `ValueError` |

数据库迁移升级至 **`schema_version = 4`**：v2 有效修订列与索引、v3 `table_audit`、v4 `reference_record` / `reference_import_run`。

---

## 2. 本地 OCR（真实运行，非 Mock）

- 环境：独立虚拟环境 `E:\云端RAG智能体系统\output\ocr-venv`（Python 3.13.14），安装 `rapidocr-onnxruntime==1.2.3`、`onnxruntime==1.32.0`、`opencv-python==5.1.0.95`、`pillow==13.0.0`、`numpy==2.5.5`、`pymupdf==2.3`。主环境不装 OCR 框架；依赖清单见 `requirements-ocr.txt`。
- 实现：`nucleic/ocr.py`（客户端、独立进程调用 `nucleic/ocr_worker.py`、按 `sha256(engine|pdf_sha|page|dpi)` 缓存、成功/失败均缓存、失败有限重试 `max_attempts=3`、单页超时 180 s、结果保留逐行文本/置信度/像素→PDF 点坐标、`ocr_char_risks()` 对疑似核苷酸片段逐字符提示不可靠字符但不改写）与 `nucleic/documents.py`（仅对 `chars<80` 的页按需触发 OCR，OCR 证据标 `ocr_low_confidence`、候选带 `OCR_UNTRUSTED` blocker）。
- **真实 OCR 实测**：
  - `CN107365771B.pdf`（18 页，mixed）：18 页 OCR 全部成功，**113.0 s**，每页 11–90 行；页面坐标示例 `[262.08, 36.0, 333.6, 50.4]`（PDF 点）。
  - `WO2023138663A1.pdf`（131 页，全扫描）：**131/131 页 OCR 成功**，**642.0 s**，每页 29–191 行，平均行置信度约 0.78–0.83。
  - **扫描表格定位**：WO 第 **102–110 页**共识别到 **15 个表题（表 1–表 15）**，含表 1 dsRNA 列表、表 2/表 6 有义/反义链修饰序列、表 4/表 10 引物表、表 11 PHH 细胞多剂量抑制率、表 12/13 Hep3B 抑制率、表 15 猴 PCH 抑制率。
  - 表 11（p108）OCR 读出 4 个化合物、每个 7 个浓度点抑制率，如 `TRD008109`: `16.71% / 23.83% / 31.24% / 47.88% / 71.47% / 93.06% / 95.04%`；`TRD008110`: `16.62% / 19.44% / 22.40% / 35.56% / 58.05% / 78.19% / 98.50%`；`TRD008112`: `13.37% / 19.13% / 25.48% / 36.61% / 57.23% / 90.41% / 101.86%`；`TRD008113`: `18.10% / 28.49% / 36.66% / 48.81% / 71.12% / 95.55% / 107.07%`。
  - 表 2（p103）OCR 读出 `TJR4373-SS`、`TJR013485S`、`TJR0414-AS` 等序列行（例：`CmsAmsGm...`、`UmsUfsAm...`）。
  - 结果文件：`output/milestone-b-runtime/ocr_validation.json`、`ocr_table_scan.json`、`ocr_table_extraction_validation.json`。
- **接入策略与局限**：OCR 页仅在出现明确表题（`表N`/`Table N`）且满足多行多列时才生成 `p{pno}_ocr_t1` 表格候选并进入 `table_audit` 待审；其余 OCR 页只保留原始行与坐标，避免把正文误报成表格。WO 启用 OCR 提取后仍只得到 1 条来自 HTML 辅助文本的序列、**9 张 OCR 表进入审核队列（未自动转为正式测量值）**；一页多表尚未自动拆分，OCR 字符未经独立人工逐字核对，不冒充高置信度正式数据。

---

## 3. 表格提取安全与实体关系

- `parse_inline_text_table()` 重构：显式 tab/`|` 分隔保留空单元格；表头与数值行/列数不一致记 `column_count_mismatch`；缺格记 `missing_cell`；列式 token 表行首非 token 或数量不成整数倍时拒绝并不静默错位。
- `_parse_table_rows()` 支持最多 3 层表头，记录 `column_count_mismatch`、`empty_cell`、`first_cell_empty_possible_shift`；有风险表格不生成测量候选，而是写入 `table_audit`（`status='pending_review'`）。
- 关系落库：`duplex_pair` 写真实 strand→strand 关系，`compound_seqid` 写 `compound_revision→strand` 真实实体关系；废除原 `from_id=0 / to_type='measurement_candidate'` 占位关系。
- 对抗测试覆盖故意缺失一个单元格、列数不一致、多层表头、跨页风险与 OCR 低置信候选的 blocker 行为（测试 `TestTableSafety`）。
- **五份真实专利重跑对比（无 OCR，全新库 `bplus_patents_noocr.sqlite3`，完整性与外键检查 ok/0）**：

| 专利 | 上一版 B 序列链 | B+ 重跑序列链 | 修饰注释 | 实验/测量 | 关系 | table_audit |
| --- | --- | --- | --- | --- | --- | --- |
| CN107365771B | 44 | 44 | 8 | 7 / 7 | 26（19 双链候选 + 7 化合物-序列） | 1 |
| WO2023138663A1 | 1 | 1 | 0 | 0 / 0 | 0 | 0 |
| WO2025064660A2 | 35 | **34** | 741 | 0 / 0 | 0 | 2 |
| WO2024256707A1 | 10 | 10 | 193 | 0 / 0 | 0 | 0 |
| WO2023003922A1 | 60 | **59** | 514 | 0 / 0 | 0 | 2 |
| 合计 | 150 | **148** | 1456 | 7 / 7 | 26 | 5 |

  两条减少的候选来自新表格安全规则拦截的风险行（不再静默进入正式候选，风险表格记录在 `table_audit`）。启用 OCR 时 CN 与无 OCR 一致（table_audit 1）；WO 产生 9 条 OCR 表审核记录。序列-实验自动关联覆盖率仍低：只有 CN 有实验数据，且其 7 条测量的化合物编号与 44 条序列的化合物编号不是同一套（0 条 strand↔experiment 自动关联），这是尚未解决的关键缺口。

---

## 4. 化学修饰标准化增强

- 分词器修复（`nucleic/modifications.py`）：`(LNA-mC)/(GNA-A)/(UNA-U)/(TNA-U)` 等括号核苷占一位；`(moc)/(mou)` 2'-OMe；`[ademA-GalNAc]`、`NAG*`、`cPrp` 等偶联/前缀不占碱基位；`Ab` 无碱基残基输出单字符占位 `A`（与官方序列列占位一致，避免 `AB` 两字符导致整条链错位）；`M` 后缀、前后缀 `m/d` 判定与 `unknown_modifier_letter` 保留；官方 TSV 序列列末尾字面注解 `(INVAB)` 通过 `normalize_official_sequence()` 仅去除注解、不改碱基。
- **全量 79,394 条官方 TSV 修饰记法回归结果**：
  - 严格逐字符一致：**72,592 / 79,394 = 91.43%**（原基线 66,156/79,394 = 83.33%）。
  - 官方口径归一化后：**77,662 / 79,394 = 97.82%**（归一化仅包含：官方序列列省略 3' 端 TT/UU 悬垂 4,966 条、T/U 同义 62 条、官方序列列 AB 占位 42 条）。
  - 仍余 **1,732 条**未还原。按官方字段核对：**938 条**官方序列列长度与其自身 `position_*`/`Modification_Types_*` 条目数不一致（官方列内部矛盾，如 `014-04-11-05048` 官方序列比标注多一个 A、`070-12-11-12999` 的 `H1.` 前缀多一个 U、`007-03-07-03161` 的 `(-NAG0052')` 后多 `AG`）；**780 条**长度一致但字母不一致（如 `002-01-02-00213` 第 10 位记法为 `U`/官方序列为 `G`，且官方 `Modification_Types` 与序列列亦需逐条人工裁决）；13 条位置列与类型条目数不一致；1 条长度与类型条目数相近但不同。**没有**通过放宽匹配、删难例或忽略未知修饰来凑 95%。分析文件：`output/milestone-b-runtime/residual_mod_analysis.json`。
- **独立修饰类别与位置准确性评测**（`evaluation/mod_accuracy_eval.py`，与碱基还原率分开统计）：79,394 条链、1,627,717 个位置比较；类别-位置 **precision 0.9601 / recall 0.9521 / F1 0.9561**；整链逐位完全一致 **60,116 / 79,394 = 75.72%**；PS 计数一致率 **93.95%**。分项（节选）：2'-OMe P 0.9871/R 0.9849，2'-F P 0.8661/R 0.8524，2'-MOE P 0.0772/R 0.6429，LNA P/R 高，5'-Phosphate 未识别（P/R=0），VP/cPrp/conjugate 0。结果文件：`output/milestone-b-runtime/mod_accuracy_eval.json`。
- 回归测试 `TestModificationRegression` 固定：总数 79,394，严格 ≥0.8333 且 ≥0.90，归一化 ≥0.95，并新增官方 TSV 序列注解规范化断言。

---

## 5. CMsiRNAdb 官方参考数据库建设

- 官方 TSV 实测：**26 列**、43,153 数据行；此前“25 列与 26 列”不一致描述已统一更正（`nucleic/io_excel.py` 注释等）。
- 独立参考库 `output/milestone-b-runtime/reference_cmsirnadb.sqlite3`：表 `reference_record`、`reference_import_run`，`source_type` 区分 `official_reference` / `helix_candidate` / `web_spreadsheet_import`；保存来源路径、文件 SHA-256、版本、原始行号、原始行 JSON、审核状态与训练准入标记。
- 导入流程（`nucleic/reference.py`）：批量 `executemany` 事务提交、断点续跑（`resume`/`last_row_no`）、去重（14 个关键字段 hash）、逐行失败计数不断批。实测导入 **43,153 行成功，失败 0，缺失 0，重复 0，用时 14.38 s**。
- 检索接口 `search_reference()` 支持按来源类型、靶点、序列、修饰、实验条件过滤；`reference_summary()` 统计分区/正式库状态；官方记录绝不自动标为已审核或进入训练集（`official_auto_approved = 0`）。
- **口径核对（210 / 150 / 148）**：
  - 旧运行时库 `nucleic_db.sqlite3` 的 **210 条 strand** = 当前有效修订 184 条（150 `normalized` + 34 `pending_review`）+ 26 条已被替换的历史修订链；按证据来源分：`publisher_html` 128、`curated_import`（B 阶段从官方 TSV 导入的候选子集）60、`pdf_body` 22；人工审核 0、发布 0。
  - 上一版 B 五份专利试点共 150 条链；B+ 以修订后的表格安全规则重跑为 **148 条**（见第 3 节），差异 2 条来自被拦截的风险表格行。
  - 官方参考库 43,153 行与上述正式库/候选库物理隔离，不混用口径。

---

## 6. 网页工作台补全

- 数据库页签：仅显示每个化合物当前有效修订；新增数据性质列（正式/候选）、有效序列/修饰/测量列、证据重放状态、`table_audit` 待审队列、官方参考库分区计数与检索、六类导出入口。
- 网页 Excel/CSV 导入：上传 `.csv/.tsv/.xlsx` → 预览（总行数、SHA-256、缺失必需字段、重复数、错误报告）→ 字段映射下拉框 → 映射后重新预览 → 导入到 `web_spreadsheet_import` 候选分区（未审核，不进入正式表）。已修复「只导入预览前 20 行」的隐患：实际导入时按完整总行数重新读取全部行，并清理冗余读数代码。
- 专利提取页签：支持局部 OCR 开关与指定页码，展示 `table_issues`、任务状态/错误/日志。
- 人工审核页签：仅显示当前有效修订，原文与候选并排，有效序列/修饰/测量值可编辑；提交人工修订调用 `revise_revision()`（生成新修订并重跑 QC）；批量审核自动排除有 blocker 的修订；保留审核历史。
- 说明：网页导入与审核流程已用单元测试/脚本验证；本轮未做真实浏览器重新登录截图验收（上一版 B 已验证页面可登录），负责人验收时可按第 10 节命令复验。

---

## 7. 留出专利验证与最终科研场景验收

**留出专利**：`WO2023003922A1`（文本层专利，未用于 B+ 修饰/表格规则调参；以官方 CMsiRNAdb TSV 中该专利 3,690 行、1,334 条唯一序列作为独立参考；开发 Agent 标注不称人工金标准）。结果文件 `output/milestone-b-runtime/heldout_validation.json`、`heldout_review_export.json`。

| 指标 | 结果 |
| --- | --- |
| 提取产出 | 59 条 strand（其中 19–27 nt siRNA 样候选 21 条；其余 38 条为序列列表中的过长时间 DNA 片段）；0 实验、0 测量 |
| 序列 P/R/F1（全部 59 条 vs 官方 1,334 条唯一序列） | P 0.2881 / R 0.0127 / F1 0.0244（TP 17） |
| 序列 P/R/F1（21 条 siRNA 样候选） | P 0.8095 / R 0.0127 / F1 0.0251（TP 17，FP 4） |
| 完全匹配率（siRNA 样候选） | 17/21 = **80.95%** |
| 碱基错误率（4 条未匹配候选 vs 最近官方序列） | 54/91 = **59.34%**（4 条均含 `I` 等非标准字符，示例 `IGUCTITTAATIATUAAGTIIUAAIIG` 最近编辑距离 15） |
| 修饰类别与位置准确性（官方该专利 7,380 条链） | P/R/F1 **1.0000 / 1.0000 / 1.0000**，整链完全一致 7,380/7,380，PS 计数一致 100%（该专利主要为 2'-OMe/2'-F/GNA/DNA 简单模式；不代表全部修饰类型） |
| 实验数据覆盖率 | **0 / 3,690 行 = 0%**（该专利留出提取未产出实验数值；HTML 表格风险项不计入） |
| 序列-实验关联准确性 | 实验记录 0 条 → **不可估计**；59/59 strand 均正确归属化合物修订（100%） |
| OCR 实际效果 | 见第 2 节：WO2023138663A1 131/131 页 OCR 成功，102–110 页 15 张表，表 11 实读 4×7 个抑制率数值；自动流程只把 9 张 OCR 表送入审核队列，未自动采纳 |
| 人工审核与修订后导出 | 工程演示（**由开发 Agent 执行，非真人审核**）：留出专利修订 #125 由 `normalized → pending_review → approved`；CN 专利 strand #21 修订修饰记法 `UUCUCCGAACGUGUCACGUdTdT → ...(dT)(dT)`，生成 revision_no=2，原始记法不变、有效记法为新值，重新 QC 通过后审核通过；`approved` 导出 2 行，其中 1 行包含修订后的 `effective_mod_notation`、原始 `raw_mod_notation` 保留，`evidence_key` 已填入（`c31911d6822e050822afd33e`），文件 SHA-256 `08139a3d…`。**真实人工审核/修订记录仍为 0 条**。 |
| 证据重放 | 留出专利 515/515 条证据全部 `replayed_ok`（26.68 s）；定向测试覆盖原件缺失/变化/解析器变化/文本校验失败等异常状态 |

**未解决/需负责人人工核对清单（精简版）**：
1. 对 `CN107365771B` 的 44 条链、7 条测量及 `WO2023003922A1` 的 21 条 siRNA 样候选逐条核对来源页与数值（开发 Agent 未做独立人工复核）。
2. 核对 WO2023138663A1 表 11/12/13/15 的 OCR 数值（至少抽查每表 2–3 个单元格，核对小数点、单位 `%`、化合物编号）以及表 2/6 修饰序列的字符（特别关注 `-`、`()`、上下标）。
3. 处理 `table_audit` 中 5 条 HTML 表格风险 + 9 条 WO OCR 表审核记录，确认是否手工修表。
4. 决定 `WO2023003922A1` 序列列表中 38 条长 DNA 片段是否保留（当前不当作 siRNA 候选）。
5. 复核碳修饰残余 1,732 条中官方列内部矛盾的样本（主要为 `invAb`/`H1,H2`/`(-NAG0052')`/GNA 周边），因为不能自动猜测补碱基。

---

## 8. 复杂语义提取接口

`nucleic/documents.py` 新增：
- `semantic_extract_interface(evidence, model_adapter=None, *, budget, timeout_seconds=30, max_retries=1, cache=None, model_name="unconfigured")`：只接收局部证据窗口（≤1500 字符），要求输出 Schema（`records[].kind/fields/evidence_key/evidence_quote`），`validate_semantic_output()` 校验 Schema、证据键在输入内、引用片段能在证据原文归一化定位、每个字段值可在证据中定位（否则计入 `ungrounded_fields` 拒收）；禁止无证据补全。
- `OpenAICompatibleSemanticAdapter`：默认 `https://api.deepseek.com` / `deepseek-chat`，从环境读 `DEEPSEEK_API_KEY`；缺密钥直接抛错不调用。
- 预算控制：默认 `max_calls=0` 直接返回 `pending_verification`/`budget_exhausted`，不发起任何付费调用；缓存命中返回 `cache_hit=True`；使用线程池执行超时；支持有限重试。
- 测试用 Mock 适配器验证正常提取（grounded `ok`）、无依据字段被拒、缓存命中、预算耗尽、超时、缺密钥报错。**未经真实付费模型效果验证，所有返回均 `model_verified=False` 并标注**。

---

## 9. 环境与测试复现

- 主环境：`E:\云端RAG智能体系统\my_agent\.venv\Scripts\python.exe`，Python **3.13.9**；关键包：`pymupdf==2.3`、`openpyxl==3.1.5`、`streamlit==1.68.0`、`chromadb==1.5.9`、`numpy==2.5.5`、`pydantic==2.14.4`、`openai==3.69.1`。
- `pymupdf==2.3` 来源核验：PyPI `pymupdf` 元包，`WHEEL` Tag `cp311-abi3-win_amd64`，`Requires-Python >=3.11`，Author Artifex，许可 Dual GNU AGPL 3.0 / Commercial，安装来源 `pip`；Windows x64 + Python ≥3.11 可复现。OCR 独立依赖见 `requirements-ocr.txt`。
- **测试统计（本次实测）**：`python -m unittest discover -s tests` → **273 项全部通过（0 失败、0 跳过）**，耗时 70.7 s。其中包括既有核心离线测试、真实专利集成测试（本机存在 5 份 PDF）、官方 TSV 测试（本机存在 TSV）、OCR 测试（本机存在 `output/ocr-venv`）与 B+ 新增 22 项。
- 另一组定向测试：`tests.test_milestone_b_plus` + `tests.test_nucleic_core` + `tests.test_nucleic_pipeline` 共 58 项通过（30.5 s）。
- 历史离线问答评测仍为 **46/50**（未改动该链路，保持基线）。
- 说明：真实付费模型调用没有测试用例消耗预算；语义接口使用 Mock 适配器测试，未计入真实模型效果。
- 一键启动：在 `my_agent` 目录执行 `./Start-Helix-B.ps1`（默认 `http://127.0.0.1:8513`，数据库可用 `HELIX_NUCLEIC_DB` 指向新库，例如 `E:\云端RAG智能体系统\output\milestone-b-runtime\bplus_patents_noocr.sqlite3`）。OCR 需要独立环境 `output/ocr-venv`，无该环境时 OCR 功能返回失败状态而不影响主流程。
- 关键产物位置（仓库外）：`output/milestone-b-runtime/bplus_patents_noocr.sqlite3`（五专利重跑库）、`bplus_noocr_summary.json`、`bplus_patents_ocr.sqlite3`/`bplus_ocr_summary.json`、`reference_cmsirnadb.sqlite3`、`ocr_table_scan.json`、`ocr_table_extraction_validation.json`、`mod_accuracy_eval.json`、`residual_mod_analysis.json`、`heldout_validation.json`、`heldout_review_export.json`、`heldout_approved_export.csv`。

---

## 10. 成本与未解决问题

- 付费 API 费用：**0 元**；所有测试与验证在本地完成。
- 未解决问题（如实列出）：
  1. 留出专利的序列召回仍低（siRNA 样候选 R 1.27%），实验数据覆盖率 0%，因为该专利序列表/表格结构未适配；五份专利的序列-实验自动关联仍未打通。
  2. 修饰还原残余 1,732 条主要为官方 TSV 序列列与自身修饰位置列不一致，需逐条人工规则/数据方确认；5'-Phosphate、VP、cPrp、conjugate 等类别识别仍不完整。
  3. OCR 自动表格仅做了整页聚合，尚未支持一页多表切分与精确行归属；OCR 表格全部进入待审队列，未自动入库。
  4. 真实人工审核/修订记录为 0，留出验证与演示均由开发 Agent 执行，不是独立人工金标准。
  5. 真实付费语义模型效果未验证；云端生产环境按要求未改动。
  6. 网页工作台本轮未重跑浏览器登录截图验收。
