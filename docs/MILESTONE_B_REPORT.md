# 里程碑 B 验收报告：小核酸结构化数据库与智能专利提取系统

生成日期：2026-12-24　｜　状态：功能实现与本地验收完成，等待负责人科研场景验收；未进入里程碑 C，未修改云端生产环境。

本阶段完成完整链路：`专利原件 → 候选数据 → 标准化 → 关系匹配 → 质量控制 → 人工审核 → 正式数据库 → 数据导出`。全部真实调用均为本地确定性解析、规则与 SQLite，**真实付费 API 费用 0 元**。

---

## 1. 实际功能

| 模块 | 文件 | 已实现并实测的能力 |
| --- | --- | --- |
| B1 独立科研数据库 | `nucleic/db.py`、`nucleic/store.py` | 25 张关系表、迁移版本 v1、外键与 WAL、原始数据不可变触发器、证据身份与哈希回放、审核事件、修订历史、发布冻结 |
| B2 分层文档解析 | `nucleic/documents.py` | PDF 逐页分类（text/mixed/image_only）、原生文本与表格、跨页 ST.25、`SEQ ID NO` 纯文本序列表、ST.26 XML（拒绝 DTD/内部实体）、出版方辅助 HTML、Excel/CSV、中文列式内联表格、第三层语义接口（明确 `pending_verification`） |
| B2 提取流水线 | `nucleic/extraction.py` | 专利元数据、序列候选、化学修饰记法、实验上下文、表格测量读数、关系候选、入库；不无差别 OCR |
| 个性化配置 | `nucleic/profiles.py` | 5 套预设、自定义字段/专利范围/页码/表格/实施例/输出格式/QC 规则/审核策略；`nl_to_profile()` 为确定性草案，标记 `requires_owner_confirmation`，不调用 LLM |
| B3 化学修饰标准化 | `nucleic/modifications.py` | 词典含原始名、同义词、标准标识、类别、适用位置、规则来源、版本、审核状态；Trie 最长前缀 + 核苷酸 token 规则；未知修饰保留待审；兼容 CMsiRNAdb 共轭组 `(-)hmpNA(A/C/G/U)` |
| 序列精确校验 | `nucleic/sequence.py` | 严格区分 RNA/DNA/IUPAC/非标准/无碱基/未知/OCR 不确定；`X` 不解释为 padding；禁止自动 T→U、反转、互补、补齐、删修饰、OCR 纠错；只生成带依据和审核状态的建议 |
| B4 实验与关系 | `nucleic/extraction.py` | 保留原始指标名、数值、单位、比较基准、浓度/时间/细胞系/方法/递送、表头脚注、行列与原文位置；禁止缺定义时互换沉默效率、剩余表达量、相对表达量、抑制率；关系需局部编号、SEQ ID NO、互补编辑距离或指纹依据，冲突保留 |
| B5 质量控制与准入 | `nucleic/qc.py` | `candidate → normalized → pending_review → approved → published` 状态机；拒绝/冲突/证据不足/已修订；`D_blocked/C_high_risk/B_review/A_clean` 质量等级与风险标签；训练准入独立检查并预留 5 类分组键 |
| B6 网页工作台 | `nucleic/workbench.py`、`app.py`、`nucleic/owner_web.py` | 新增「小核酸数据库」「专利提取工作台」「人工审核工作台」三页签；默认入口页签保持不变，通过 `HELIX_MILESTONE_B_UI=1` 开启 |
| 导入导出 | `nucleic/io_excel.py` | 导入预览保留工作簿/表头/合并单元格/字段映射/重复与错误报告；六类导出；Helix 通用模板与已核实 26 列 CMsiRNAdb 适配器；Excel 序列列强制文本格式 |
| 任务 Harness | `nucleic/tasks.py` | 任务 ID、输入哈希、配置哈希、步骤检查点、幂等保护、有界重试、取消、资源限制、运行日志；单机 SQLite，无分布式队列 |
| 多来源交叉校验 | `nucleic/cross_source.py` | 将 CMsiRNAdb 官方 TSV 子集导入候选区；以分子指纹建立 `cross_source_candidate` 关系，不自动合并 |
| 试点与评测 | `evaluation/build_gold.py`、`evaluation/patent_gold.json`、`evaluation/patent_eval.py` | 5 份真实专利试点、20 条序列 + 7 条测量的开发候选金标准、专项评测脚本 |

---

## 2. 数据库实体与字段说明

`nucleic/db.py` 建立 25 张表，内部关系模型与最终 Excel 导出格式分离，原始值与标准化/修订值分列存储：

| 分组 | 表 | 关键字段与作用 |
| --- | --- | --- |
| 来源与证据 | `patent_family`、`patent_publication`、`source_version`、`evidence` | 原件版本、SHA-256、字节数、许可/访问状态、物理页/印刷页/表号/行列/XML 路径、原始文本及其哈希、提取方法、解析器版本、置信度；`raw_text` 与 `sha256` 有不可变触发器 |
| 分子与序列 | `gene`、`transcript`、`compound`、`compound_revision`、`strand` | 一个 `compound` 可有多次 `compound_revision` 和链；`strand` 分存 `raw_sequence`、`raw_mod_notation`、`raw_direction`、`normalized_sequence`、`normalized_direction`、`polymer_type`、`parse_status`、`quality_grade`；原始字段不可被标准化覆盖 |
| 修饰 | `mod_annotation` | `raw_token`、字符起止范围、`base`、`standard_code`、`category`、`coordinate_type`、`position`、`dict_version`、`parse_status`、`evidence_id` |
| 实验 | `experiment`、`measurement` | 同一修订可挂多次实验；浓度/时间/细胞系/方法/递送/对照/表头脚注；测量保留 `raw_metric_name`、`raw_value`、`raw_unit`、`numeric_value`、`sd`、`sem`、`n_replicates`、`metric_type`，转换字段仅留空或带明确依据 |
| 关系与追溯 | `relation`、`observation_evidence`、`review_event`、`revision_history`、`qc_issue` | 关系含 `match_basis`、`match_method`、候选、冲突、审核状态；每条数据可通过 `observation_evidence` 绑定多条原文证据；修订保留前后值、依据与审核人 |
| 任务与发布 | `extraction_profile`、`extraction_task`、`task_log`、`task_step`、`release`、`release_member`、`export_run`、`schema_meta` | 任务检查点、日志、发布冻结（仅 `approved` 实体可入 `release_member`）、导出登记与迁移哈希 |

运行时库实测完整性：`integrity = ok`，外键违规 `0`，`schema_version = 1`。

---

## 3. FENNEC 工作流参考与 Helix 自主扩展

**已核实的 FENNEC 原论文工作流**（bioRxiv v1；官方仓库 `marsico-lab/fennec`，GPLv3）：Google Patents 定向检索筛选 → PaddleOCR PP-StructureV3 版面/表格识别 → 内部 PatentMiner 工具补充 → 合并序列表与敲低读数表 → 严格质控与评测。**官方仓库实际主要是模型推理、特征工程、HELM 转换与设计代码，不是完整专利提取器**；论文中描述的数据筛选、表格解析和人工核对环节在仓库中未完整实现。Helix 未把自主设计误称为 FENNEC 原有功能。

| 来源 | 内容 |
| --- | --- |
| FENNEC 参考 | 分层解析思想（文本层优先、必要时版面/OCR）、局部证据筛选、严格 QC、修饰维度（2'-F、2'-OMe、PS、GNA、vinylphosphonate、GalNAc）与词典术语 |
| Helix 自主扩展 | 独立关系型科研 SQLite 与不可变触发器；CMsiRNAdb 修饰记法 Trie/规则词典与共轭组解析；Extraction Profile 网页表单与自然语言草案接口；状态机、训练准入与泄漏分组；原文证据哈希回放；人工审核工作台与六类导出；轻量单机任务 Harness |

---

## 4. CMsiRNAdb 格式兼容性证据

已取得官网真实 `CMsiRNA_data_update.tsv`（69,550,545 字节，43,153 行，**26 列**）及论文全文 `CMsiRNAdb.pdf`（He et al., *BMC Bioinformatics* 2026;27:33），据此核实而非猜测：

- `CMSIRNADB_COLUMNS` 与官网表头逐列一致（单元测试 `test_cm_sirnadb_official_columns_if_tsv_present` 通过）。
- 修饰记法解析在官方全量 79,394 条非空 `Modifications_*` 记录上的确定性碱基还原率：**66,156 / 79,394 = 83.33%**（在修复共轭组 `(-)hmpNA(A/C/G/U)` 后从 76.47% 提升；剩余部分主要为大小写与 DNA 记法等未完全覆盖表示，不宣称完全兼容）。
- 适配器 `to_cm_sirnadb_row()` 用官网第一行（`CN107365771B` / `D1`）做了逐字段核对：`length_*`、`Modifications_AntiSense_strand_3_5`（已由真实样例证实是反义链修饰记法的 3'→5' 反向书写，不是互补链）及序列、靶点、细胞、浓度、时间、抑制率等字段可正确映射；`Authorization_status`、`Gene_ID`、`Modification_Types_*`、`Modification_locations_*`、`position_*` 在专利确定性提取尚不能可靠提供时**留空，不编造**。
- `Inhibition` 仅在 `metric_type == silencing_percent` 时填写，绝不把剩余表达量、相对表达量或 IC50 混作抑制率。
- 真实浏览器验收已点击生成 `cm_sirnadb_tsv` 格式文件（210 行，SHA-256 `a04383b0d2551989…`），表头与 26 列一致；逐字段导出的完整可用性仍需负责人拿课题组模板终验。

---

## 5. 真实专利清单与实际提取数量

试点目录：`E:\云端RAG智能体系统\output\milestone-b-pilot\patents\`。

| 专利公开号 | 类型特征 | 耗时 | 化合物修订 | 序列链 | 修饰注释 | 实验/测量 | 关系 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| CN107365771B | 中文文本型、ST.25、含表 3/表 4 | 4.18 s | 51 | 44 | 8 | 7 / 7 | 7 |
| WO2023138663A1 | 英文纯扫描 PDF，无本地 OCR | 2.37 s | 1 | 1 | 0 | 0 / 0 | 0 |
| WO2025064660A2 | 英文文本型、含修饰记法 | 7.34 s | 35 | 35 | 299 | 0 / 0 | 0 |
| WO2024256707A1 | 英文文本型、含修饰记法 | 4.41 s | 10 | 10 | 82 | 0 / 0 | 0 |
| WO2023003922A1 | 英文文本型、含修饰记法 | 9.02 s | 60 | 60 | 235 | 0 / 0 | 0 |

运行时库 `output/milestone-b-runtime/nucleic_db.sqlite3` 当前计数：`patent_publication 5`、`source_version 11`、`evidence 1392`、`compound 174`、`compound_revision 187`、`strand 210`、`mod_annotation 624`、`experiment 7`、`measurement 7`、`relation 474`、`observation_evidence 217`、`qc_issue 54`、`extraction_task 5`、`task_step 15`、`task_log 14`、`review_event 0`、`release 0`、`export_run 1`。

---

## 6. 序列、修饰、实验数据及关系评测

开发候选金标准：`evaluation/patent_gold.json`（由开发 Agent 从 `CN107365771B` 原文与 ST.25 辅助定位生成，**`developer_assisted_candidate_gold`，未经独立第三人核对，不宣称为最终人工金标准**）。

**真实专利开发集（CN107365771B，4.34 s）**：

| 维度 | 实测结果 |
| --- | --- |
| 序列完全匹配 | 20 / 20（Precision / Recall / F1 均 1.0；辅助文本层 20 条重复已单独排除，未冒充 PDF 原生结果） |
| 碱基级错误 | 0 / 474 |
| 原文证据定位 | 物理页精确命中 20 / 20 |
| 双链互补候选关系 | 7 / 7（互补编辑距离仅作候选证据，未自动生成互补链记录） |
| 实验数值、单位与条件 | 7 / 7、7 / 7、7 / 7 |
| 修饰评测 | `partial_rule_only_not_fully_evaluated`：表 2 为扫描图像且无本地 OCR；说明书仅给 2'-O-Me 区段规则，注释 8 个 token，不宣称逐位修饰完全正确 |
| QC / 人工审核比例 | 开发集 0 个自动拦截、0 条人工审核；真实试点库另有 54 条 `qc_issue` 记录 |

**独立来源留出检查（WO2023138663A1）**：CMsiRNAdb 官方 TSV 中该专利的 AGT 双链为 2 条唯一序列，专利 PDF 提取到 1 条，精确重合 0，召回 0.0。原因如实记录：该 WO 文件为纯扫描 PDF，环境无本地 OCR，Google Patents 辅助文本层不含完整序列表。

**独立人工核对**：`0` 条（`not_performed`）。**未验证能力**：扫描页 OCR 与图像表格识别、扫描 WO 实验数值表、真实 LLM 语义提取接口、CMsiRNAdb 全量 36 类修饰逐位映射、课题组模板逐字段终验。

---

## 7. 人工审核工作量

运行库 `review_event = 0`、`release = 0`、`release_member = 0`：本阶段尚未由负责人进行真实人工审核或发布冻结，故**不填报人工审核耗时与通过率**。网页「人工审核工作台」已支持待审范围筛选、原文证据并排对照、逐字符差异、修饰冲突、人工通过/拒绝/标记证据不足、带阻塞性 QC 守卫的批量审核和审核历史；发布冻结仅接受 `approved` 实体。审核工作量须在负责人实际科研场景验收后统计。

---

## 8. 网页使用方式

1. 在 `my_agent` 目录运行 `.\Start-Helix-B.ps1`（默认端口 8513，自动设置 `HELIX_MILESTONE_B_UI=1`，检查依赖）。也可 `python -m nucleic.owner_web`。
2. 浏览器打开 `http://127.0.0.1:8513/`，输入访问密码登录。六个页签为「智能问答 / 管线速查 / 试验复盘 / 小核酸数据库 / 专利提取工作台 / 人工审核工作台」；原有问答、管线、试验、管理员日志功能保持不变。
3. 小核酸数据库页支持序列/靶基因/专利/修饰/指标筛选、证据回放、训练准入查看与六类导出；专利提取页支持预设或自定义配置、自然语言草案、PDF 与辅助 HTML、任务检查点与日志；审核页支持并排核对与受守卫的批量审核。
4. 离线命令行：`python -m nucleic.cli init-db|status|nl-profile|fetch-aux|extract|preview-import|export|review`。

**真实浏览器验收（2026-12-24）**：Playwright 无头 Chromium 打开本地工作台，真实登录成功；六个页签全部渲染，浏览器控制台 0 错误 0 警告；数据库页实测 210 序列链 / 7 实验 / 7 测量 / 1392 证据、完整性 ok、外键违规 0；序列子串检索命中并可展开证据；在网页中选择 `cm_sirnadb_tsv` 并点击导出，生成 210 行文件并回显 SHA-256；提取页与审核页控件、任务日志和历史正常显示。截图见 `output/milestone-b-pilot/browser_review.png`。

---

## 9. 已知限制

- 扫描型专利（如 WO2023138663A1）无本地 OCR，全部标低置信度，不得作为可信科研数据；未安装 PaddleOCR 等多套大型框架，遵循零额外模型预算。
- 复杂合并单元格、跨页表格与多层表头仍需人工核对；形式合法但错行的风险以 `TABLE_ROW_SHIFT_RISK` 等 QC 规则提示。
- 修饰词典确定性还原率 83.33%，未知修饰保留原始记法并待审，未用 LLM 编造映射。
- CMsiRNAdb 适配器仅映射有明确证据的官方字段，授权状态、Gene_ID、逐位修饰位置/类型等留空；课题组指定格式的最终兼容性待负责人样例验证。
- Excel/CSV 导入目前提供 CLI 预览与错误报告，网页端导入入口尚未接入。
- 独立人工金标准 0 条；复杂语义提取接口为 `pending_verification`。
- 不修改云端生产环境，不自动进入里程碑 C。

---

## 10. 模型与 API 成本、自动化测试结果、Git 状态

- **真实模型 API 成本**：0.00 元（未调用 DeepSeek / DashScope / 任何付费接口）。新增依赖仅本地 `pymupdf==2.3`、`openpyxl==3.1.5`，已写入 `requirements.txt`。
- **自动化测试**：全量 `python -m unittest discover -s tests` → **250 / 250 通过**（既有 215 项 + 里程碑 B 新增 35 项，无跳过）。核心与流水线定向 `tests.test_nucleic_core` + `tests.test_nucleic_pipeline` → 36 / 36 通过（含真实 5 份试点 PDF 与官方 TSV 核对）。
- **历史离线评测**：`python evaluation/eval.py --out evaluation/results.csv` → **46 / 50**，与历史基线一致（规则路由 50/50、BM25 Hit@5 18/20、SQL 15/15、混合 SQL 15/15、混合 BM25 13/15、混合全环节 13/15）。
- **专利专项评测**：`python evaluation/patent_eval.py` → 报告写入 `output/milestone-b-pilot/patent_eval_report.json`（见第 6 节）。
- **数据库完整性**：`integrity_check` → `ok`，外键违规 `0`，`schema_version = 1`。
- **Git 状态**：本轮改动按 Conventional Commits 小步提交至 `main` 并推送；私有专利 PDF、辅助 HTML、运行时 SQLite、导出数据、临时验收快照与 `.env` 均不入库。具体提交哈希见 `git log` 与 `docs/开发日志.md`。
