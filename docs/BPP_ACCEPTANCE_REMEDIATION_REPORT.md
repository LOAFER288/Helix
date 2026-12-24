# 里程碑 B++：负责人验收问题专项整改报告（CONDITIONAL PASS 复核整改）

- 基准版本：整改前 `main = 8468c72`（标签 `v0.7.0`）；本整改完成后版本记录见 `docs/版本记录.md`（`v0.7.1`）。
- 整改日期：2026-12-24。
- 触发原因：负责人对真实专利 `CN107365771B`（PDF 第 9–10 页）与旧样例导出 `bpp_cmsirnadb_sample.tsv` 人工核对后给出 **CONDITIONAL PASS**（工程基础设施暂时通过，科研数据完整性未通过）。负责人已确认 D1–D7 正反义链纯碱基序列、抑制率、细胞类型、浓度、转染时间符合原文；未通过项为：① 化学修饰信息遗漏，② 靶基因 `Target_Gene` 遗漏，③ 修饰记法方向转换存在 `anti_mod[::-1]` 字符级反转隐患。
- 开发边界：未重构整体架构、未进入里程碑 C、未修改云端生产环境、未调用任何付费模型 API（费用 0 元）；独立留出集原失败结果完整保留，未对留出集调规则。
- **官方参考数据使用声明**：CMsiRNAdb 官方 TSV 仅用于对照评测与验收工作簿“官方参考数据”列；重新提取、双链配对、修饰解析、靶基因识别、审核修订与导出均不读取官方 TSV。旧演示脚本中用官方 TSV 反查序列配对的做法已废弃。
- **复核性质声明**：本轮 `reviewer = dev_agent_simulated_review_not_independent_human`，是开发 Agent 对照原件模拟复核流程，**不是独立人工金标准**。独立人工核对须由负责人使用本报告交付的工作簿与网页审核台实际填写确认（当前独立人工金标准仍为 0 条）。
- **后续版本说明（2026-12-24，`v0.7.2`）**：负责人对 `v0.7.1` 独立验收给出 CONDITIONAL PASS 后，在源码审查与对抗测试中又发现实验关联准入、完整性评测与方向转换导出的两个 P0 和一个 P1，已在 [`v0.7.2` 专项整改](V072_RELIABILITY_REMEDIATION_REPORT.md)中修复并发布（全量 332/332）。本报告其余数据与结论为 `v0.7.1` 当轮历史实测存档，未做改动。

---

## 一、根因逐步定位链（原件 → 版面 → 候选 → 修饰解析 → 人工修订 → 持久化 → 导出）

### 1. P0：化学修饰信息遗漏

| 环节 | 整改前实际情况（根因） | 本轮根因修复 |
| --- | --- | --- |
| 原件 | `CN107365771B` PDF 第 9 页正文有文字（约 1492 字符，页面分类为 `text`），但**表 2 是嵌入位图**（bbox 约 `[112.5, 277.7, 530.1, 565.5]` PDF 点）；HTML 附件中只有表 4/6/9 等文本表，没有表 2。 | 不改动原件；识别出表 2 位于图片内。 |
| 版面提取 | 原 `extract_pdf_pages()` 只在整页字符数 `< 80` 时才 OCR；第 9 页有文本层所以不 OCR。原生 `find_tables()` 只能切出空壳表格，SS 修饰序列从未进入版面层。 | 新增 `nucleic/image_tables.py`：识别表题下方嵌入图区域（`candidate_table_image_regions`），调用局部区域 OCR `OCRClient.recognize_region()`（300 DPI 灰度渲染，独立于整页 `ocr_pages` 过滤，缓存键绑定 PDF SHA-256 与裁剪框）；暗像素投影检测横竖网格线（`detect_grid_from_dark`），并检查内部横线在各列的贯通比例识别纵向合并单元格（`build_grid_cells`）。单元格内折行 OCR 片段按 y、x 排序拼接，完整还原 25 nt 修饰记法。 |
| 候选记录 | ST.25 序列表只有纯碱基序列，修饰序列表未进入候选；`raw_mod_notation=None`；SS/AS 角色靠推测。 | `build_duplex_candidates_from_grid()` 从同一网格行产出 `role='sense'` 与 `role='antisense'` 两类候选，保留原始修饰串 `raw_mod_notation` 与 `mod_result`；`SS=正义链`、`AS=反义链` 角色必须经原文文字（如第 10 页 [0104] `SS正义链` / `反义链AS`）确认，否则为 `unknown`；序列与 ST.25 精确唯一匹配时记录 `seq_id_no`（D1–D7 SS 对应 1,3,…,13，AS 对应 2,4,…,14），不匹配时保留 OCR 序列并加 QC warning，不改写。未识别修饰 token 保留原串并加 `UNPARSED_MODIFICATION_PRESERVED` warning。 |
| 修饰解析 | 官方 TSV 中部分 `mU` 写作 `(mU)`（D1 位置 19），旧解析器归为通用 `PAREN_U`（`sugar_or_base_modified`），未对应官方 2′-O-Me 词条。 | `modifications.py` 新增 `_PAREN_M_PREFIX_RE` 识别 `(mA)/(mU)/(mC)/(mG)` 为 `2OMe_<base>`（`category='sugar'`），并映射到官方词条 `2OMe_U` 等；新增 `summarize_cm_sirnadb_modifications()` 计算 CMsiRNAdb 的 `Types`、`locations`（`Sugar`）与 `position`（逗号分隔）派生列。 |
| 化合物关联与配对 | 表 2 名称 `RB-CTN-D1` 与表 4 测量编号 `D1` 对不上；旧演示脚本 `output/bpp_real_workflow_demo.py` 用官方 TSV 的序列去库内反查 strand id 调组装函数（实质用官方答案配对）。 | `extraction.py` 在 `match_relations` 前做确定性化合物别名归一（`RB-CTN-D1` → `D1`，仅当尾段在测量编号中唯一且只对应一个完整名称时合并，否则记 `table_issues` 歧义不合并，保留 `original_compound_name` 与依据）；`workflow.py` 新增 `build_compound_duplex_revision()`，只用库内同一表行且 `role` 正确、原文支持双链互补的链组装干净新修订。 |
| 人工修订与审核 | OCR 候选带 `OCR_UNTRUSTED` blocker，无法通过证据闸门，且此前没有显式留痕解除的接口；审核页只显示证据失败，没有解除 QC 的操作入口。 | `store.py` 新增 `resolve_qc_issues()`：强制非空审核人和理由，将 `open` QC 更新为 `resolved`（不删除原记录），并写入 `decision='resolve_qc'` 的 `review_event`（含 before/after JSON）。`nucleic/workbench.py` 人工审核工作台新增“打开态 QC 问题展示与核对解除”表单（网页端同样强制理由并留痕）。实测**未解除 QC 前 7/7 修订均被证据闸门拒绝**；解除后 7/7 通过 `review(approve)` 与 `create_release()`。 |
| 持久化与导出 | 导出层 `io_excel.py` 只映射 `raw_mod_notation` / `effective_mod_notation`，不生成 4 个修饰派生列；反义列修饰为空时也不回填纯序列；未给 `3_5` 时无计算。 | `build_cm_sirnadb_rows()` 对 sense/anti 分别计算 `Modifications_*`、`Modification_Types_*`、`Modification_locations_*`、`position_*`（共 8 个修饰字段）；修饰仅绑定到对应角色链及其修订，`mod_annotation` 与 `observation_evidence`（`modification_notation`、`modification_semantics`）绑定到表 2 OCR 区域证据和 [0078] 修饰定义证据。无法可靠方向转换或未识别修饰同时写入导出 `audit_warnings`。 |

**关键实证**：表 2 区域 OCR 拼接出的 7 条正义链纯碱基序列与 ST.25/官方 100% 一致，修饰位置全部为 `1,2,3,4,5,6,7,19,20,21,22,23,24,25`（14 个位置），`locations` 全部为 `Sugar`。D1 修饰记法原串（专利原样 `mU` 无括号）为：
`mCmAmGmUmUmAmUGGUCCAUCAGCmUmUmUmCmUmAmA`。

### 2. P0：靶基因信息遗漏

| 环节 | 根因 | 修复 |
| --- | --- | --- |
| 合并单元格继承 | 表 2 的 `CTNNB1` 是跨 7 行纵向合并单元格；跨行区域在普通逐行读取时后 6 行为空。 | `build_grid_cells` 通过横线贯通检测识别合并单元格，在 `text_rows` 中为覆盖行填充合并值，并在候选中记录 `merged_gene_inherited`（D2–D7 为 `True`）与 `cell_bbox`。 |
| 靶基因证据核验 | 原代码取 `meta["target_genes"][0]`（全篇匹配到的基因按字母序排序后的第一个）当全局默认基因——属于跨基因猜测；测量默认基因也无页内证据约束。 | 取消 `default_gene = meta["target_genes"][0]`（改为 `None`）；新增 `_page_explicit_gene(text)`：仅当页内紧凑文本唯一匹配 `<GENE>靶基因` 时返回该基因；`resolve_table_target_gene()` 要求合并单元格基因与专利正文 `<GENE>靶基因` 或 `表{N}所示的<G>靶基因` 核对一致才返回（D1–D7 由第 9 页 [0080] `表2所示的CTNNB1靶基因` 与第 10 页 [0100] `D1-D7分别为针对CTNNB1靶基因的7个siRNA` 证实）。 |
| 持久化 | `persist_candidates()` 从不写 `gene` 表与 `experiment.gene_id`，导出 SQL `LEFT JOIN gene g ON g.id=e.gene_id` 永远为空。 | 新增 `_upsert_gene(symbol)`（先按 `symbol` 查重再插入，避免 NULL taxonomy 下唯一约束失效），写入 `experiment.gene_id`；在 `strand` 和 `experiment` 上写入 `field_path='target_gene'` 的 `observation_evidence`；`workflow.build_compound_duplex_revision()` 复制实验时保留 `gene_id` 和 `target_gene` 证据。 |

### 3. P0：修饰记法方向转换

- 根因：`nucleic/io_excel.py` 中 `Modifications_AntiSense_strand_3_5` 直接用 `anti_mod[::-1]` 做字符级反转，`mAmG` 被错转成 `GmAm`（正确为 `mGmA`）。
- 修复：彻底移除 `[::-1]`。`modifications.py` 新增三个区分明确的操作：
  - `reverse_notation_direction()`：**仅反向书写方向转换，不做碱基互补**。把修饰 token 拆为核苷本体 `core` 与右侧骨架键 `link`（如 `*s`），逆序输出单元并重排骨架键（`mA*mG → mG*mA`）。核苷酸修饰（`mA`）、骨架后缀/键（`mA*sGmU → mUG*smA`）、末端 5′ 帽（`cPrpmAmG → mGmAcPrp`）与无碱基残基（`AbmA → mAAb`）均保持化学结构语义不变。
  - `complement_notation()`：只做碱基互补、不改变书写顺序（`mAmG → mUmC`）。
  - `reverse_complement_notation()`：先互补再单元级反向（`mAmG → mCmU`）。
- 双重反转一致性：对 `mAmG`、`mA*mG`、`cPrpmAmG`、`AbmA`、`mA*sGmU` 以及 D1 全长修饰串均实测满足 `reverse(reverse(x)) == x`。
- 不可靠输入保护：`BRACKET_*` 未验证组、未知修饰字母、悬挂末端骨架键（如 `mA*`）、连字符包裹的未知标签（如 `GalNAc-mAmG`）均返回 `reliable=False` 并**原样返回输入字符串**，同时写入导出 `audit_warnings` 和 QC warning 供人工审核，绝不硬转。

### 4. 附带修复：专利标题 `Title` 与图像表格证据重放

- `Title`：根因是 `detect_patent_metadata()` 未解析扉页 INID `(54) 发明名称` 块。新增 `extract_patent_title()` 从第 1 页 `(54) 发明名称` 到 `(57) 摘要` 之间合并折行提取，实测结果 `用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物` 与官方逐字一致。
- 证据重放：`pdf_raster_table_ocr` 证据初次在 `review(approve)` 时因 `_reextract_from_original()` 无对应分支返回 `reextract_unsupported` 被证据闸门正确拦截。现已在 `store.py` 实现确定性重放：核验原件 SHA-256 与库内文本哈希后，按证据 `bbox_json.clip_bbox`（或从区域缓存元数据恢复原始裁剪框）重新执行 300 DPI 区域 OCR，比对 `raw_text`。单测验证内容一致时 `replayed_ok=True`、内容不一致时 `original_content_mismatch`，不做橡皮图章。

---

## 二、全新库重新提取、审核、发布与导出实测

没有编辑旧导出文件，而是从 PDF 原件重新跑完整链路：

- 提取脚本：`output/bpp_reextract_step1.py`（仓库外运行时脚本，参数 `mode="hybrid"`、`use_local_ocr=True`、`ocr_pages=[1]`，自动触发表题下方嵌入图区域 OCR）。
- 全新提取库：`../output/milestone-b-runtime/bpp_remediation_extract.sqlite3`（SHA-256 `39e4e7d91e457b88117468bfbca1980df2e1a028719b068d932d78a57ab02435`）。
- 提取耗时 6.07 s、持久化 0.06 s；写入 `compound 29, strand 36, mod_annotation 102, experiment 7, measurement 7, relation 40`；`gene` 表 1 条 `CTNNB1`，7 条实验 `gene_id` 均指向 `CTNNB1`，细胞 `HeLa`、浓度 `100nM`、时间 `48h`、方法 `RT-PCR`、抑制率 `88/90/90/89/87/91/62`（原文整数）。
- 非双链表自动跳过：第 7 页 `p7_raster_t1`（表 1）与第 10 页 `p10_raster_t1`（表 3 引物）返回 `SS_or_AS_header_not_recognized` 正常跳过，未误作双链序列。
- 双链关系核验：7 条表 2 双链关系全部升级 `confirmed`（互补编辑距离 0 且有原文双链表述）。
- 审核与发布（`output/bpp_reextract_step2.py`）：复制全新提取库为 `bpp_remediation_reviewed.sqlite3`（SHA-256 `909a9e38e582f4e8216578c81bb913c1643933300b225e965489871f17324897`）；只用库内表 2 区域 OCR 产生的链（`extraction_method='pdf_raster_table_ocr'`）调 `build_compound_duplex_revision`。
  - 解除 QC 前：7/7 证据闸门为 `False`（`open_blocker_qc` + `review_approval_missing_or_anonymous`）。
  - 显式 `resolve_qc_issues` 后：7/7 证据闸门为 `True`，`review(approve)` 与 `create_release` 全部成功，7 个修订状态均为 `published`。
  - 字段级证据核验：7 个发布修订全部具备 `modification_notation`、`modification_semantics`、`target_gene`（链与实验）、`experiment_conditions`、`raw_value` 的 `observation_evidence` 绑定；底层去重后的 10 个证据键调用 `store.replay_evidence(key)` 结果 **10/10 `replayed_ok`**；数据库完整性 `integrity: ok`、外键违规 0。
- 正式 TSV 导出：`../output/milestone-b-runtime/bpp_remediation_cmsirnadb.tsv`（7 行，26 列，SHA-256 `09b693fd80397668da4149e8de285fb8e85c4b9ae2a3674d2661f265e6db9d1e`）。

---

## 三、科研数据完整性评测：9 项独立指标与五类归因

新增 `nucleic/integrity_eval.py`（`compare_and_evaluate()`），官方参考取 `CMsiRNA_data_update.tsv` 中 `patent_ID='CN107365771B'` 且编号 `D1–D7` 的 7 行。评测区分逐字字符串相等与语义/化学结构等价（如 `(mU)` 与 `mU` 经 `ModificationParser` 解析后类型、作用域和位置完全一致）。

### 3.1 9 项指标前后真实对照

| 指标 | 整改前（旧样例 TSV） | 整改后（全新库重提发布导出） | 口径说明 |
| --- | --- | --- | --- |
| 纯碱基序列完全匹配率 | **1.0000**（14/14） | **1.0000**（14/14） | 正/反义纯碱基逐字匹配，链粒度 |
| 链角色正确率 | **1.0000**（7/7） | **1.0000**（7/7） | 反义列未与正义列互换 |
| 化学修饰原文保留率 | **0.0000**（0/14） | **1.0000**（14/14） | 修饰列非空且保留参考修饰位置集合与碱基（整改前 `Modifications_sense_strand` 与 `Modifications_AntiSense_strand` 两列均整列为空，故 14 个链槽均未保留） |
| 修饰类别准确率 | **0.0000**（0/14） | **1.0000**（14/14） | 修饰类别集合（sugar 等）与参考一致 |
| 修饰位置准确率 | **0.0000**（Jaccard 0.0/7） | **1.0000**（7.0/7） | 有修饰参考位置链的位置集合 Jaccard 均值；位置集合精确一致率整改前 0/7 → 整改后 7/7 |
| 实验条件准确率 | **1.0000**（7/7，语义） | **1.0000**（7/7，语义） | 细胞名忽略大小写、抑制率按数值比较；**严格逐字一致率整改前后均为 0/7**（`HeLa` vs `Hela`、`88` vs `88.0`） |
| 序列与实验关联准确率 | **1.0000**（7/7） | **1.0000**（7/7） | 每行 `(反义序列, 抑制率)` 属于参考真实组合 |
| 字段完整率（26 列） | **0.5217**（84/161） | **0.8696**（140/161） | 参考非空单元格中 Helix 非空的比例；另设“原文提供字段完整率”（19 个原文提供的核心字段）整改前 **0.5789（77/133）** → 整改后 **1.0000（133/133）** |
| 完整科研记录匹配率 | **0.0000**（0/7） | **1.0000**（7/7） | 同一记录内序列、角色、修饰保留/类别/位置/作用域、实验条件（语义归一）、序列-实验关联、`Target_Gene` 同时达标；26 列全部逐字相等记录数整改前后均为 **0/7** |

### 3.2 差异归因（区分五种情况）

共比对 26 列 × 7 行 = **182 个字段单元格**。

| 归因类别 | 整改前 | 整改后 | 整改后剩余差异的真实原因 |
| --- | --- | --- | --- |
| `source_provided_but_system_omitted`（原文提供但系统遗漏） | **56** | **0** | 整改前 8 列 × 7 行：`Target_Gene`、正义链 4 个修饰列、反义 `Modifications_AntiSense_strand` 与 `Modification_Types_Antisense_strand` 2 列、`Title`，均可在专利原文文本层或表 2 网格 OCR 重组单元格文本中检出。 |
| `system_extraction_error`（系统提取错误） | **0** | **0** | 无 |
| `cross_entity_linkage_error`（跨实体关联错误） | **0** | **0** | 无 |
| `not_reliably_parseable`（尚无法可靠解析） | **0** | **0** | 本批 D1–D7 修饰全部可解析 |
| `not_provided_in_source`（原文未提供） | **28** | **28** | 仅 4 列：`ID`（官方 `001-01-01-...` 为数据库自编流水号）、`Authorization_status`（官方默认 `Unknown Status`）、`Accession_number`（`NM_001330729.2` 全文检索 0 命中）、`Gene_ID`（Entrez `1499` 全文检索 0 命中）。均为官方外部注释，按规则不猜测填入。 |
| 非五类错误：`format_equivalent_variant`（等价格式/记法变体，单列不计错） | **14** | **21** | `Inhibition`（`88` vs `88.0`）7 格、`Cell_Type`（原文 `HeLa` vs 官方 `Hela`）7 格，以及整改后保留专利原串 `mU` 而官方部分位置写 `(mU)` 的 7 格；化学结构与数值完全一致。 |
| 逐字完全一致单元格 | **84 / 182（46.15%）** | **133 / 182（73.08%）** | 语义一致（逐字一致 + 等价格式变体）合计 **154 / 182（84.62%）**，剩余 28 格全部为原文未提供的数据库外部字段。 |

> 注：若把官方 `Modifications_sense_strand` 的 `(mU)` 括号字符串也视为“必须与官方写法逐字相同”，可将 `(mU)` 也归入格式差异——本评测选择忠实保留专利原图记法 `mU`，并将语义等价性同时公开，供负责人裁决偏好。

---

## 四、独立留出评测误导性 `0.0` 修复

- 文件：`../output/bpp_heldout_metrics.py`（仓库外脚本），原逻辑第 113 行分子只对未匹配 siRNA 样候选（0 条）求编辑距离和、分母却除以全部 3 条 DNA 探针长度之和，导致得到误导性的 `base_error_rate_all_candidates: 0.0`。
- 修复：当匹配参考候选数为 0 时，`base_error_rate_all_candidates` 输出明确不可估计说明：
  `"不可估计（0 条候选序列与官方参考匹配，碱基误差比对的有效匹配分母为 0；另有 3 条候选与最近官方参考的编辑距离比 0.6000 供参考，不计为匹配样本误差）"`。
  同时新增独立参考字段 `all_candidates_nearest_official_edit_distance_ratio: 0.6` 与 `matched_candidate_count: 0`。
- 已重跑更新 `../output/milestone-b-runtime/bpp_heldout_metrics.json`（修改前 JSON 备份为 `bpp_heldout_metrics_before_0fix.json`）。**留出集真实失败结果完整保留**：唯一序列对官方召回率仍为 `0.0`、实验覆盖率仍为 `0.0`，未对留出样本做任何规则调整。

---

## 五、方便人工核对的 Excel 验收工作簿

- 文件路径：`E:\云端RAG智能体系统\output\Helix_B++专项整改验收工作簿_CN107365771B.xlsx`
- SHA-256：`74dc31770f9c20c6f6161f33dc10d8188754735bd6c2af9a00c28aa6390eb16f`
- 生成函数：`nucleic/io_excel.py` 中 `export_acceptance_workbook()`（代码入库、可复用）。
- 工作表（共 5 个，满足“至少 4 个”要求）：
  1. `Helix提取结果`：7 行 × 26 列完整 CMsiRNAdb 列。
  2. `官方参考数据`：同专利 D1–D7 官方 26 列参考（明确标注仅作对照）。
  3. `逐字段差异`：列出全部逐字不完全一致的 49 个字段单元格（其余 133 个逐字一致格见前两表），列含 `Helix值`、`官方参考值`、`逐字一致`、`语义一致`、`差异类型`、`五类归因代码`、`五类归因(中文)`、`归因说明`、`原文证据位置`（精确到物理页、表/区域 `table_id`、行列、bbox、段落编号与证据键）；差异行用底色区分（浅红=五类归因项，浅黄=等价格式变体），已开启自动筛选。
  4. `人工审核记录`：7 个化合物 × 6 个核查维度 = 42 行，预填 Helix 核对值与参考值，预留 5 列浅黄空白列（`核对结论`、`正确值`、`问题说明`、`审核人`、`审核日期`）供负责人直接填写。
  5. `指标与口径说明`：9 项指标前后对照、严格逐字口径说明、五类归因汇总及官方数据使用边界与 Agent 模拟复核声明。
- 格式保护实测：读回 `.xlsx` 校验，所有数据单元格 `number_format='@'`（文本格式），**301 个非空单元格 `data_type='s'` 且字符串逐字不变**（`mC…`、`1*2'-O-Methyl...` 中的 `′`/`'` 与 `||`、逗号位置串均原样保留，无科学计数或日期化破坏）；空字符串在 Excel 中自然存为空单元格。

---

## 六、D1–D7 全部 26 列真实对照（逐字由 TSV 生成）

#### D1

| 字段 | Helix 新导出 | 官方参考值 | 整改前列旧值 | 对比结论 |
|---|---|---|---|---|
| `ID` | CN107365771B-D1 | 001-01-01-00001-100n-48h-88.00 | CN107365771B-D1 | 原文未提供（官方数据库外部字段/流水号） |
| `patent_ID` | CN107365771B | CN107365771B | CN107365771B | 逐字一致 |
| `Authorization_status` | （空） | Unknown Status | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Accession_number` | （空） | NM_001330729.2 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Target_Gene` | CTNNB1 | CTNNB1 | （空） | 逐字一致 |
| `Gene_ID` | （空） | 1499 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `The_name_of_double_helix` | D1 | D1 | D1 | 逐字一致 |
| `Antisense_seqence` | UUAGAAAGCUGAUGGACCAUAACUG | UUAGAAAGCUGAUGGACCAUAACUG | UUAGAAAGCUGAUGGACCAUAACUG | 逐字一致 |
| `length_anti_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_AntiSense_strand` | UUAGAAAGCUGAUGGACCAUAACUG | UUAGAAAGCUGAUGGACCAUAACUG | （空） | 逐字一致 |
| `Modification_Types_Antisense_strand` | 1*U \|\| 2*U \|\| 3*A \|\| 4*G \|\| 5*A \|\| 6*A \|\| 7*A \|\| 8*G \|\| 9*C \|\| 10*U \|\| 11*G \|\| 12*A \|\| 13*U \|\| 14*G \|\| 15*G \|\| 16*A \|\| 17*C \|\| 18*C \|\| 19*A \|\| 20*U \|\| 21*A \|\| 22*A \|\| 23*C \|\| 24*U \|\| 25*G | 1*U \|\| 2*U \|\| 3*A \|\| 4*G \|\| 5*A \|\| 6*A \|\| 7*A \|\| 8*G \|\| 9*C \|\| 10*U \|\| 11*G \|\| 12*A \|\| 13*U \|\| 14*G \|\| 15*G \|\| 16*A \|\| 17*C \|\| 18*C \|\| 19*A \|\| 20*U \|\| 21*A \|\| 22*A \|\| 23*C \|\| 24*U \|\| 25*G | （空） | 逐字一致 |
| `Modification_locations_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `position_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `Sense_seqence` | CAGUUAUGGUCCAUCAGCUUUCUAA | CAGUUAUGGUCCAUCAGCUUUCUAA | CAGUUAUGGUCCAUCAGCUUUCUAA | 逐字一致 |
| `length_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_sense_strand` | mCmAmGmUmUmAmUGGUCCAUCAGCmUmUmUmCmUmAmA | mCmAmGmUmUmAmUGGUCCAUCAGC(mU)mUmUmCmUmAmA | （空） | 等价格式变体（语义一致） |
| `Modification_Types_Sense_strand` | 1*2'-O-Methylcytidine \|\| 2*2'-O-Methyladenosine \|\| 3*2'-O-Methylguanosine \|\| 4*2'-O-Methyluridine \|\| 5*2'-O-Methyluridine \|\| 6*2'-O-Methyladenosine \|\| 7*2'-O-Methyluridine \|\| 8*G \|\| 9*G \|\| 10*U \|\| 11*C \|\| 12*C \|\| 13*A \|\| 14*U \|\| 15*C \|\| 16*A \|\| 17*G \|\| 18*C \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methyluridine \|\| 21*2'-O-Methyluridine \|\| 22*2'-O-Methylcytidine \|\| 23*2'-O-Methyluridine \|\| 24*2'-O-Methyladenosine \|\| 25*2'-O-Methyladenosine | 1*2'-O-Methylcytidine \|\| 2*2'-O-Methyladenosine \|\| 3*2'-O-Methylguanosine \|\| 4*2'-O-Methyluridine \|\| 5*2'-O-Methyluridine \|\| 6*2'-O-Methyladenosine \|\| 7*2'-O-Methyluridine \|\| 8*G \|\| 9*G \|\| 10*U \|\| 11*C \|\| 12*C \|\| 13*A \|\| 14*U \|\| 15*C \|\| 16*A \|\| 17*G \|\| 18*C \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methyluridine \|\| 21*2'-O-Methyluridine \|\| 22*2'-O-Methylcytidine \|\| 23*2'-O-Methyluridine \|\| 24*2'-O-Methyladenosine \|\| 25*2'-O-Methyladenosine | （空） | 逐字一致 |
| `Modification_locations_Sense_strand` | Sugar | Sugar | （空） | 逐字一致 |
| `position_Sense_strand` | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | （空） | 逐字一致 |
| `Inhibition` | 88 | 88.0 | 88 | 等价格式变体（语义一致） |
| `SD` | （空） | （空） | （空） | 逐字一致 |
| `Cell_Type` | HeLa | Hela | HeLa | 等价格式变体（语义一致） |
| `Concentration` | 100nM | 100nM | 100nM | 逐字一致 |
| `Time_of_administration` | 48h | 48h | 48h | 逐字一致 |
| `Title` | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | （空） | 逐字一致 |
| `Modifications_AntiSense_strand_3_5` | GUCAAUACCAGGUAGUCGAAAGAUU | GUCAAUACCAGGUAGUCGAAAGAUU | GUCAAUACCAGGUAGUCGAAAGAUU | 逐字一致 |

#### D2

| 字段 | Helix 新导出 | 官方参考值 | 整改前列旧值 | 对比结论 |
|---|---|---|---|---|
| `ID` | CN107365771B-D2 | 001-01-01-00002-100n-48h-90.00 | CN107365771B-D2 | 原文未提供（官方数据库外部字段/流水号） |
| `patent_ID` | CN107365771B | CN107365771B | CN107365771B | 逐字一致 |
| `Authorization_status` | （空） | Unknown Status | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Accession_number` | （空） | NM_001330729.2 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Target_Gene` | CTNNB1 | CTNNB1 | （空） | 逐字一致 |
| `Gene_ID` | （空） | 1499 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `The_name_of_double_helix` | D2 | D2 | D2 | 逐字一致 |
| `Antisense_seqence` | UACAAUAGCAGACACCAUCUGAGGA | UACAAUAGCAGACACCAUCUGAGGA | UACAAUAGCAGACACCAUCUGAGGA | 逐字一致 |
| `length_anti_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_AntiSense_strand` | UACAAUAGCAGACACCAUCUGAGGA | UACAAUAGCAGACACCAUCUGAGGA | （空） | 逐字一致 |
| `Modification_Types_Antisense_strand` | 1*U \|\| 2*A \|\| 3*C \|\| 4*A \|\| 5*A \|\| 6*U \|\| 7*A \|\| 8*G \|\| 9*C \|\| 10*A \|\| 11*G \|\| 12*A \|\| 13*C \|\| 14*A \|\| 15*C \|\| 16*C \|\| 17*A \|\| 18*U \|\| 19*C \|\| 20*U \|\| 21*G \|\| 22*A \|\| 23*G \|\| 24*G \|\| 25*A | 1*U \|\| 2*A \|\| 3*C \|\| 4*A \|\| 5*A \|\| 6*U \|\| 7*A \|\| 8*G \|\| 9*C \|\| 10*A \|\| 11*G \|\| 12*A \|\| 13*C \|\| 14*A \|\| 15*C \|\| 16*C \|\| 17*A \|\| 18*U \|\| 19*C \|\| 20*U \|\| 21*G \|\| 22*A \|\| 23*G \|\| 24*G \|\| 25*A | （空） | 逐字一致 |
| `Modification_locations_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `position_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `Sense_seqence` | UCCUCAGAUGGUGUCUGCUAUUGUA | UCCUCAGAUGGUGUCUGCUAUUGUA | UCCUCAGAUGGUGUCUGCUAUUGUA | 逐字一致 |
| `length_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_sense_strand` | mUmCmCmUmCmAmGAUGGUGUCUGCmUmAmUmUmGmUmA | mUmCmCmUmCmAmGAUGGUGUCUGC(mU)mAmUmUmGmUmA | （空） | 等价格式变体（语义一致） |
| `Modification_Types_Sense_strand` | 1*2'-O-Methyluridine \|\| 2*2'-O-Methylcytidine \|\| 3*2'-O-Methylcytidine \|\| 4*2'-O-Methyluridine \|\| 5*2'-O-Methylcytidine \|\| 6*2'-O-Methyladenosine \|\| 7*2'-O-Methylguanosine \|\| 8*A \|\| 9*U \|\| 10*G \|\| 11*G \|\| 12*U \|\| 13*G \|\| 14*U \|\| 15*C \|\| 16*U \|\| 17*G \|\| 18*C \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methyladenosine \|\| 21*2'-O-Methyluridine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methylguanosine \|\| 24*2'-O-Methyluridine \|\| 25*2'-O-Methyladenosine | 1*2'-O-Methyluridine \|\| 2*2'-O-Methylcytidine \|\| 3*2'-O-Methylcytidine \|\| 4*2'-O-Methyluridine \|\| 5*2'-O-Methylcytidine \|\| 6*2'-O-Methyladenosine \|\| 7*2'-O-Methylguanosine \|\| 8*A \|\| 9*U \|\| 10*G \|\| 11*G \|\| 12*U \|\| 13*G \|\| 14*U \|\| 15*C \|\| 16*U \|\| 17*G \|\| 18*C \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methyladenosine \|\| 21*2'-O-Methyluridine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methylguanosine \|\| 24*2'-O-Methyluridine \|\| 25*2'-O-Methyladenosine | （空） | 逐字一致 |
| `Modification_locations_Sense_strand` | Sugar | Sugar | （空） | 逐字一致 |
| `position_Sense_strand` | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | （空） | 逐字一致 |
| `Inhibition` | 90 | 90.0 | 90 | 等价格式变体（语义一致） |
| `SD` | （空） | （空） | （空） | 逐字一致 |
| `Cell_Type` | HeLa | Hela | HeLa | 等价格式变体（语义一致） |
| `Concentration` | 100nM | 100nM | 100nM | 逐字一致 |
| `Time_of_administration` | 48h | 48h | 48h | 逐字一致 |
| `Title` | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | （空） | 逐字一致 |
| `Modifications_AntiSense_strand_3_5` | AGGAGUCUACCACAGACGAUAACAU | AGGAGUCUACCACAGACGAUAACAU | AGGAGUCUACCACAGACGAUAACAU | 逐字一致 |

#### D3

| 字段 | Helix 新导出 | 官方参考值 | 整改前列旧值 | 对比结论 |
|---|---|---|---|---|
| `ID` | CN107365771B-D3 | 001-01-01-00003-100n-48h-90.00 | CN107365771B-D3 | 原文未提供（官方数据库外部字段/流水号） |
| `patent_ID` | CN107365771B | CN107365771B | CN107365771B | 逐字一致 |
| `Authorization_status` | （空） | Unknown Status | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Accession_number` | （空） | NM_001330729.2 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Target_Gene` | CTNNB1 | CTNNB1 | （空） | 逐字一致 |
| `Gene_ID` | （空） | 1499 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `The_name_of_double_helix` | D3 | D3 | D3 | 逐字一致 |
| `Antisense_seqence` | UGAACAAGACGUUGACUUGGAUCUG | UGAACAAGACGUUGACUUGGAUCUG | UGAACAAGACGUUGACUUGGAUCUG | 逐字一致 |
| `length_anti_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_AntiSense_strand` | UGAACAAGACGUUGACUUGGAUCUG | UGAACAAGACGUUGACUUGGAUCUG | （空） | 逐字一致 |
| `Modification_Types_Antisense_strand` | 1*U \|\| 2*G \|\| 3*A \|\| 4*A \|\| 5*C \|\| 6*A \|\| 7*A \|\| 8*G \|\| 9*A \|\| 10*C \|\| 11*G \|\| 12*U \|\| 13*U \|\| 14*G \|\| 15*A \|\| 16*C \|\| 17*U \|\| 18*U \|\| 19*G \|\| 20*G \|\| 21*A \|\| 22*U \|\| 23*C \|\| 24*U \|\| 25*G | 1*U \|\| 2*G \|\| 3*A \|\| 4*A \|\| 5*C \|\| 6*A \|\| 7*A \|\| 8*G \|\| 9*A \|\| 10*C \|\| 11*G \|\| 12*U \|\| 13*U \|\| 14*G \|\| 15*A \|\| 16*C \|\| 17*U \|\| 18*U \|\| 19*G \|\| 20*G \|\| 21*A \|\| 22*U \|\| 23*C \|\| 24*U \|\| 25*G | （空） | 逐字一致 |
| `Modification_locations_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `position_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `Sense_seqence` | CAGAUCCAAGUCAACGUCUUGUUCA | CAGAUCCAAGUCAACGUCUUGUUCA | CAGAUCCAAGUCAACGUCUUGUUCA | 逐字一致 |
| `length_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_sense_strand` | mCmAmGmAmUmCmCAAGUCAACGUCmUmUmGmUmUmCmA | mCmAmGmAmUmCmCAAGUCAACGUC(mU)mUmGmUmUmCmA | （空） | 等价格式变体（语义一致） |
| `Modification_Types_Sense_strand` | 1*2'-O-Methylcytidine \|\| 2*2'-O-Methyladenosine \|\| 3*2'-O-Methylguanosine \|\| 4*2'-O-Methyladenosine \|\| 5*2'-O-Methyluridine \|\| 6*2'-O-Methylcytidine \|\| 7*2'-O-Methylcytidine \|\| 8*A \|\| 9*A \|\| 10*G \|\| 11*U \|\| 12*C \|\| 13*A \|\| 14*A \|\| 15*C \|\| 16*G \|\| 17*U \|\| 18*C \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methyluridine \|\| 21*2'-O-Methylguanosine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methyluridine \|\| 24*2'-O-Methylcytidine \|\| 25*2'-O-Methyladenosine | 1*2'-O-Methylcytidine \|\| 2*2'-O-Methyladenosine \|\| 3*2'-O-Methylguanosine \|\| 4*2'-O-Methyladenosine \|\| 5*2'-O-Methyluridine \|\| 6*2'-O-Methylcytidine \|\| 7*2'-O-Methylcytidine \|\| 8*A \|\| 9*A \|\| 10*G \|\| 11*U \|\| 12*C \|\| 13*A \|\| 14*A \|\| 15*C \|\| 16*G \|\| 17*U \|\| 18*C \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methyluridine \|\| 21*2'-O-Methylguanosine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methyluridine \|\| 24*2'-O-Methylcytidine \|\| 25*2'-O-Methyladenosine | （空） | 逐字一致 |
| `Modification_locations_Sense_strand` | Sugar | Sugar | （空） | 逐字一致 |
| `position_Sense_strand` | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | （空） | 逐字一致 |
| `Inhibition` | 90 | 90.0 | 90 | 等价格式变体（语义一致） |
| `SD` | （空） | （空） | （空） | 逐字一致 |
| `Cell_Type` | HeLa | Hela | HeLa | 等价格式变体（语义一致） |
| `Concentration` | 100nM | 100nM | 100nM | 逐字一致 |
| `Time_of_administration` | 48h | 48h | 48h | 逐字一致 |
| `Title` | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | （空） | 逐字一致 |
| `Modifications_AntiSense_strand_3_5` | GUCUAGGUUCAGUUGCAGAACAAGU | GUCUAGGUUCAGUUGCAGAACAAGU | GUCUAGGUUCAGUUGCAGAACAAGU | 逐字一致 |

#### D4

| 字段 | Helix 新导出 | 官方参考值 | 整改前列旧值 | 对比结论 |
|---|---|---|---|---|
| `ID` | CN107365771B-D4 | 001-01-01-00004-100n-48h-89.00 | CN107365771B-D4 | 原文未提供（官方数据库外部字段/流水号） |
| `patent_ID` | CN107365771B | CN107365771B | CN107365771B | 逐字一致 |
| `Authorization_status` | （空） | Unknown Status | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Accession_number` | （空） | NM_001330729.2 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Target_Gene` | CTNNB1 | CTNNB1 | （空） | 逐字一致 |
| `Gene_ID` | （空） | 1499 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `The_name_of_double_helix` | D4 | D4 | D4 | 逐字一致 |
| `Antisense_seqence` | UUUAGUUGCAGCAUCUGAAAGAUUC | UUUAGUUGCAGCAUCUGAAAGAUUC | UUUAGUUGCAGCAUCUGAAAGAUUC | 逐字一致 |
| `length_anti_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_AntiSense_strand` | UUUAGUUGCAGCAUCUGAAAGAUUC | UUUAGUUGCAGCAUCUGAAAGAUUC | （空） | 逐字一致 |
| `Modification_Types_Antisense_strand` | 1*U \|\| 2*U \|\| 3*U \|\| 4*A \|\| 5*G \|\| 6*U \|\| 7*U \|\| 8*G \|\| 9*C \|\| 10*A \|\| 11*G \|\| 12*C \|\| 13*A \|\| 14*U \|\| 15*C \|\| 16*U \|\| 17*G \|\| 18*A \|\| 19*A \|\| 20*A \|\| 21*G \|\| 22*A \|\| 23*U \|\| 24*U \|\| 25*C | 1*U \|\| 2*U \|\| 3*U \|\| 4*A \|\| 5*G \|\| 6*U \|\| 7*U \|\| 8*G \|\| 9*C \|\| 10*A \|\| 11*G \|\| 12*C \|\| 13*A \|\| 14*U \|\| 15*C \|\| 16*U \|\| 17*G \|\| 18*A \|\| 19*A \|\| 20*A \|\| 21*G \|\| 22*A \|\| 23*U \|\| 24*U \|\| 25*C | （空） | 逐字一致 |
| `Modification_locations_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `position_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `Sense_seqence` | GAAUCUUUCAGAUGCUGCAACUAAA | GAAUCUUUCAGAUGCUGCAACUAAA | GAAUCUUUCAGAUGCUGCAACUAAA | 逐字一致 |
| `length_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_sense_strand` | mGmAmAmUmCmUmUUCAGAUGCUGCmAmAmCmUmAmAmA | mGmAmAmUmCmUmUUCAGAUGCUGC(mA)mAmCmUmAmAmA | （空） | 等价格式变体（语义一致） |
| `Modification_Types_Sense_strand` | 1*2'-O-Methylguanosine \|\| 2*2'-O-Methyladenosine \|\| 3*2'-O-Methyladenosine \|\| 4*2'-O-Methyluridine \|\| 5*2'-O-Methylcytidine \|\| 6*2'-O-Methyluridine \|\| 7*2'-O-Methyluridine \|\| 8*U \|\| 9*C \|\| 10*A \|\| 11*G \|\| 12*A \|\| 13*U \|\| 14*G \|\| 15*C \|\| 16*U \|\| 17*G \|\| 18*C \|\| 19*2'-O-Methyladenosine \|\| 20*2'-O-Methyladenosine \|\| 21*2'-O-Methylcytidine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methyladenosine \|\| 24*2'-O-Methyladenosine \|\| 25*2'-O-Methyladenosine | 1*2'-O-Methylguanosine \|\| 2*2'-O-Methyladenosine \|\| 3*2'-O-Methyladenosine \|\| 4*2'-O-Methyluridine \|\| 5*2'-O-Methylcytidine \|\| 6*2'-O-Methyluridine \|\| 7*2'-O-Methyluridine \|\| 8*U \|\| 9*C \|\| 10*A \|\| 11*G \|\| 12*A \|\| 13*U \|\| 14*G \|\| 15*C \|\| 16*U \|\| 17*G \|\| 18*C \|\| 19*2'-O-Methyladenosine \|\| 20*2'-O-Methyladenosine \|\| 21*2'-O-Methylcytidine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methyladenosine \|\| 24*2'-O-Methyladenosine \|\| 25*2'-O-Methyladenosine | （空） | 逐字一致 |
| `Modification_locations_Sense_strand` | Sugar | Sugar | （空） | 逐字一致 |
| `position_Sense_strand` | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | （空） | 逐字一致 |
| `Inhibition` | 89 | 89.0 | 89 | 等价格式变体（语义一致） |
| `SD` | （空） | （空） | （空） | 逐字一致 |
| `Cell_Type` | HeLa | Hela | HeLa | 等价格式变体（语义一致） |
| `Concentration` | 100nM | 100nM | 100nM | 逐字一致 |
| `Time_of_administration` | 48h | 48h | 48h | 逐字一致 |
| `Title` | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | （空） | 逐字一致 |
| `Modifications_AntiSense_strand_3_5` | CUUAGAAAGUCUACGACGUUGAUUU | CUUAGAAAGUCUACGACGUUGAUUU | CUUAGAAAGUCUACGACGUUGAUUU | 逐字一致 |

#### D5

| 字段 | Helix 新导出 | 官方参考值 | 整改前列旧值 | 对比结论 |
|---|---|---|---|---|
| `ID` | CN107365771B-D5 | 001-01-01-00005-100n-48h-87.00 | CN107365771B-D5 | 原文未提供（官方数据库外部字段/流水号） |
| `patent_ID` | CN107365771B | CN107365771B | CN107365771B | 逐字一致 |
| `Authorization_status` | （空） | Unknown Status | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Accession_number` | （空） | NM_001330729.2 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Target_Gene` | CTNNB1 | CTNNB1 | （空） | 逐字一致 |
| `Gene_ID` | （空） | 1499 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `The_name_of_double_helix` | D5 | D5 | D5 | 逐字一致 |
| `Antisense_seqence` | UUUCGAAUCAAUCCAACAGUAGCCU | UUUCGAAUCAAUCCAACAGUAGCCU | UUUCGAAUCAAUCCAACAGUAGCCU | 逐字一致 |
| `length_anti_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_AntiSense_strand` | UUUCGAAUCAAUCCAACAGUAGCCU | UUUCGAAUCAAUCCAACAGUAGCCU | （空） | 逐字一致 |
| `Modification_Types_Antisense_strand` | 1*U \|\| 2*U \|\| 3*U \|\| 4*C \|\| 5*G \|\| 6*A \|\| 7*A \|\| 8*U \|\| 9*C \|\| 10*A \|\| 11*A \|\| 12*U \|\| 13*C \|\| 14*C \|\| 15*A \|\| 16*A \|\| 17*C \|\| 18*A \|\| 19*G \|\| 20*U \|\| 21*A \|\| 22*G \|\| 23*C \|\| 24*C \|\| 25*U | 1*U \|\| 2*U \|\| 3*U \|\| 4*C \|\| 5*G \|\| 6*A \|\| 7*A \|\| 8*U \|\| 9*C \|\| 10*A \|\| 11*A \|\| 12*U \|\| 13*C \|\| 14*C \|\| 15*A \|\| 16*A \|\| 17*C \|\| 18*A \|\| 19*G \|\| 20*U \|\| 21*A \|\| 22*G \|\| 23*C \|\| 24*C \|\| 25*U | （空） | 逐字一致 |
| `Modification_locations_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `position_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `Sense_seqence` | AGGCUACUGUUGGAUUGAUUCGAAA | AGGCUACUGUUGGAUUGAUUCGAAA | AGGCUACUGUUGGAUUGAUUCGAAA | 逐字一致 |
| `length_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_sense_strand` | mAmGmGmCmUmAmCUGUUGGAUUGAmUmUmCmGmAmAmA | mAmGmGmCmUmAmCUGUUGGAUUGA(mU)mUmCmGmAmAmA | （空） | 等价格式变体（语义一致） |
| `Modification_Types_Sense_strand` | 1*2'-O-Methyladenosine \|\| 2*2'-O-Methylguanosine \|\| 3*2'-O-Methylguanosine \|\| 4*2'-O-Methylcytidine \|\| 5*2'-O-Methyluridine \|\| 6*2'-O-Methyladenosine \|\| 7*2'-O-Methylcytidine \|\| 8*U \|\| 9*G \|\| 10*U \|\| 11*U \|\| 12*G \|\| 13*G \|\| 14*A \|\| 15*U \|\| 16*U \|\| 17*G \|\| 18*A \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methyluridine \|\| 21*2'-O-Methylcytidine \|\| 22*2'-O-Methylguanosine \|\| 23*2'-O-Methyladenosine \|\| 24*2'-O-Methyladenosine \|\| 25*2'-O-Methyladenosine | 1*2'-O-Methyladenosine \|\| 2*2'-O-Methylguanosine \|\| 3*2'-O-Methylguanosine \|\| 4*2'-O-Methylcytidine \|\| 5*2'-O-Methyluridine \|\| 6*2'-O-Methyladenosine \|\| 7*2'-O-Methylcytidine \|\| 8*U \|\| 9*G \|\| 10*U \|\| 11*U \|\| 12*G \|\| 13*G \|\| 14*A \|\| 15*U \|\| 16*U \|\| 17*G \|\| 18*A \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methyluridine \|\| 21*2'-O-Methylcytidine \|\| 22*2'-O-Methylguanosine \|\| 23*2'-O-Methyladenosine \|\| 24*2'-O-Methyladenosine \|\| 25*2'-O-Methyladenosine | （空） | 逐字一致 |
| `Modification_locations_Sense_strand` | Sugar | Sugar | （空） | 逐字一致 |
| `position_Sense_strand` | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | （空） | 逐字一致 |
| `Inhibition` | 87 | 87.0 | 87 | 等价格式变体（语义一致） |
| `SD` | （空） | （空） | （空） | 逐字一致 |
| `Cell_Type` | HeLa | Hela | HeLa | 等价格式变体（语义一致） |
| `Concentration` | 100nM | 100nM | 100nM | 逐字一致 |
| `Time_of_administration` | 48h | 48h | 48h | 逐字一致 |
| `Title` | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | （空） | 逐字一致 |
| `Modifications_AntiSense_strand_3_5` | UCCGAUGACAACCUAACUAAGCUUU | UCCGAUGACAACCUAACUAAGCUUU | UCCGAUGACAACCUAACUAAGCUUU | 逐字一致 |

#### D6

| 字段 | Helix 新导出 | 官方参考值 | 整改前列旧值 | 对比结论 |
|---|---|---|---|---|
| `ID` | CN107365771B-D6 | 001-01-01-00006-100n-48h-91.00 | CN107365771B-D6 | 原文未提供（官方数据库外部字段/流水号） |
| `patent_ID` | CN107365771B | CN107365771B | CN107365771B | 逐字一致 |
| `Authorization_status` | （空） | Unknown Status | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Accession_number` | （空） | NM_001330729.2 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Target_Gene` | CTNNB1 | CTNNB1 | （空） | 逐字一致 |
| `Gene_ID` | （空） | 1499 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `The_name_of_double_helix` | D6 | D6 | D6 | 逐字一致 |
| `Antisense_seqence` | UUCAAUGGGAGAAUAAAGCAGCUGC | UUCAAUGGGAGAAUAAAGCAGCUGC | UUCAAUGGGAGAAUAAAGCAGCUGC | 逐字一致 |
| `length_anti_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_AntiSense_strand` | UUCAAUGGGAGAAUAAAGCAGCUGC | UUCAAUGGGAGAAUAAAGCAGCUGC | （空） | 逐字一致 |
| `Modification_Types_Antisense_strand` | 1*U \|\| 2*U \|\| 3*C \|\| 4*A \|\| 5*A \|\| 6*U \|\| 7*G \|\| 8*G \|\| 9*G \|\| 10*A \|\| 11*G \|\| 12*A \|\| 13*A \|\| 14*U \|\| 15*A \|\| 16*A \|\| 17*A \|\| 18*G \|\| 19*C \|\| 20*A \|\| 21*G \|\| 22*C \|\| 23*U \|\| 24*G \|\| 25*C | 1*U \|\| 2*U \|\| 3*C \|\| 4*A \|\| 5*A \|\| 6*U \|\| 7*G \|\| 8*G \|\| 9*G \|\| 10*A \|\| 11*G \|\| 12*A \|\| 13*A \|\| 14*U \|\| 15*A \|\| 16*A \|\| 17*A \|\| 18*G \|\| 19*C \|\| 20*A \|\| 21*G \|\| 22*C \|\| 23*U \|\| 24*G \|\| 25*C | （空） | 逐字一致 |
| `Modification_locations_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `position_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `Sense_seqence` | GCAGCUGCUUUAUUCUCCCAUUGAA | GCAGCUGCUUUAUUCUCCCAUUGAA | GCAGCUGCUUUAUUCUCCCAUUGAA | 逐字一致 |
| `length_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_sense_strand` | mGmCmAmGmCmUmGCUUUAUUCUCCmCmAmUmUmGmAmA | mGmCmAmGmCmUmGCUUUAUUCUCC(mC)mAmUmUmGmAmA | （空） | 等价格式变体（语义一致） |
| `Modification_Types_Sense_strand` | 1*2'-O-Methylguanosine \|\| 2*2'-O-Methylcytidine \|\| 3*2'-O-Methyladenosine \|\| 4*2'-O-Methylguanosine \|\| 5*2'-O-Methylcytidine \|\| 6*2'-O-Methyluridine \|\| 7*2'-O-Methylguanosine \|\| 8*C \|\| 9*U \|\| 10*U \|\| 11*U \|\| 12*A \|\| 13*U \|\| 14*U \|\| 15*C \|\| 16*U \|\| 17*C \|\| 18*C \|\| 19*2'-O-Methylcytidine \|\| 20*2'-O-Methyladenosine \|\| 21*2'-O-Methyluridine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methylguanosine \|\| 24*2'-O-Methyladenosine \|\| 25*2'-O-Methyladenosine | 1*2'-O-Methylguanosine \|\| 2*2'-O-Methylcytidine \|\| 3*2'-O-Methyladenosine \|\| 4*2'-O-Methylguanosine \|\| 5*2'-O-Methylcytidine \|\| 6*2'-O-Methyluridine \|\| 7*2'-O-Methylguanosine \|\| 8*C \|\| 9*U \|\| 10*U \|\| 11*U \|\| 12*A \|\| 13*U \|\| 14*U \|\| 15*C \|\| 16*U \|\| 17*C \|\| 18*C \|\| 19*2'-O-Methylcytidine \|\| 20*2'-O-Methyladenosine \|\| 21*2'-O-Methyluridine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methylguanosine \|\| 24*2'-O-Methyladenosine \|\| 25*2'-O-Methyladenosine | （空） | 逐字一致 |
| `Modification_locations_Sense_strand` | Sugar | Sugar | （空） | 逐字一致 |
| `position_Sense_strand` | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | （空） | 逐字一致 |
| `Inhibition` | 91 | 91.0 | 91 | 等价格式变体（语义一致） |
| `SD` | （空） | （空） | （空） | 逐字一致 |
| `Cell_Type` | HeLa | Hela | HeLa | 等价格式变体（语义一致） |
| `Concentration` | 100nM | 100nM | 100nM | 逐字一致 |
| `Time_of_administration` | 48h | 48h | 48h | 逐字一致 |
| `Title` | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | （空） | 逐字一致 |
| `Modifications_AntiSense_strand_3_5` | CGUCGACGAAAUAAGAGGGUAACUU | CGUCGACGAAAUAAGAGGGUAACUU | CGUCGACGAAAUAAGAGGGUAACUU | 逐字一致 |

#### D7

| 字段 | Helix 新导出 | 官方参考值 | 整改前列旧值 | 对比结论 |
|---|---|---|---|---|
| `ID` | CN107365771B-D7 | 001-01-01-00007-100n-48h-62.00 | CN107365771B-D7 | 原文未提供（官方数据库外部字段/流水号） |
| `patent_ID` | CN107365771B | CN107365771B | CN107365771B | 逐字一致 |
| `Authorization_status` | （空） | Unknown Status | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Accession_number` | （空） | NM_001330729.2 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `Target_Gene` | CTNNB1 | CTNNB1 | （空） | 逐字一致 |
| `Gene_ID` | （空） | 1499 | （空） | 原文未提供（官方数据库外部字段/流水号） |
| `The_name_of_double_helix` | D7 | D7 | D7 | 逐字一致 |
| `Antisense_seqence` | AAGAUCAGCAGUCUCAUUCCAAGCC | AAGAUCAGCAGUCUCAUUCCAAGCC | AAGAUCAGCAGUCUCAUUCCAAGCC | 逐字一致 |
| `length_anti_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_AntiSense_strand` | AAGAUCAGCAGUCUCAUUCCAAGCC | AAGAUCAGCAGUCUCAUUCCAAGCC | （空） | 逐字一致 |
| `Modification_Types_Antisense_strand` | 1*A \|\| 2*A \|\| 3*G \|\| 4*A \|\| 5*U \|\| 6*C \|\| 7*A \|\| 8*G \|\| 9*C \|\| 10*A \|\| 11*G \|\| 12*U \|\| 13*C \|\| 14*U \|\| 15*C \|\| 16*A \|\| 17*U \|\| 18*U \|\| 19*C \|\| 20*C \|\| 21*A \|\| 22*A \|\| 23*G \|\| 24*C \|\| 25*C | 1*A \|\| 2*A \|\| 3*G \|\| 4*A \|\| 5*U \|\| 6*C \|\| 7*A \|\| 8*G \|\| 9*C \|\| 10*A \|\| 11*G \|\| 12*U \|\| 13*C \|\| 14*U \|\| 15*C \|\| 16*A \|\| 17*U \|\| 18*U \|\| 19*C \|\| 20*C \|\| 21*A \|\| 22*A \|\| 23*G \|\| 24*C \|\| 25*C | （空） | 逐字一致 |
| `Modification_locations_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `position_Antisense_strand` | （空） | （空） | （空） | 逐字一致 |
| `Sense_seqence` | GGCUUGGAAUGAGACUGCUGAUCUU | GGCUUGGAAUGAGACUGCUGAUCUU | GGCUUGGAAUGAGACUGCUGAUCUU | 逐字一致 |
| `length_sense_strand` | 25.0 | 25.0 | 25.0 | 逐字一致 |
| `Modifications_sense_strand` | mGmGmCmUmUmGmGAAUGAGACUGCmUmGmAmUmCmUmU | mGmGmCmUmUmGmGAAUGAGACUGC(mU)mGmAmUmCmUmU | （空） | 等价格式变体（语义一致） |
| `Modification_Types_Sense_strand` | 1*2'-O-Methylguanosine \|\| 2*2'-O-Methylguanosine \|\| 3*2'-O-Methylcytidine \|\| 4*2'-O-Methyluridine \|\| 5*2'-O-Methyluridine \|\| 6*2'-O-Methylguanosine \|\| 7*2'-O-Methylguanosine \|\| 8*A \|\| 9*A \|\| 10*U \|\| 11*G \|\| 12*A \|\| 13*G \|\| 14*A \|\| 15*C \|\| 16*U \|\| 17*G \|\| 18*C \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methylguanosine \|\| 21*2'-O-Methyladenosine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methylcytidine \|\| 24*2'-O-Methyluridine \|\| 25*2'-O-Methyluridine | 1*2'-O-Methylguanosine \|\| 2*2'-O-Methylguanosine \|\| 3*2'-O-Methylcytidine \|\| 4*2'-O-Methyluridine \|\| 5*2'-O-Methyluridine \|\| 6*2'-O-Methylguanosine \|\| 7*2'-O-Methylguanosine \|\| 8*A \|\| 9*A \|\| 10*U \|\| 11*G \|\| 12*A \|\| 13*G \|\| 14*A \|\| 15*C \|\| 16*U \|\| 17*G \|\| 18*C \|\| 19*2'-O-Methyluridine \|\| 20*2'-O-Methylguanosine \|\| 21*2'-O-Methyladenosine \|\| 22*2'-O-Methyluridine \|\| 23*2'-O-Methylcytidine \|\| 24*2'-O-Methyluridine \|\| 25*2'-O-Methyluridine | （空） | 逐字一致 |
| `Modification_locations_Sense_strand` | Sugar | Sugar | （空） | 逐字一致 |
| `position_Sense_strand` | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | 1,2,3,4,5,6,7,19,20,21,22,23,24,25 | （空） | 逐字一致 |
| `Inhibition` | 62 | 62.0 | 62 | 等价格式变体（语义一致） |
| `SD` | （空） | （空） | （空） | 逐字一致 |
| `Cell_Type` | HeLa | Hela | HeLa | 等价格式变体（语义一致） |
| `Concentration` | 100nM | 100nM | 100nM | 逐字一致 |
| `Time_of_administration` | 48h | 48h | 48h | 逐字一致 |
| `Title` | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | 用于抑制CTNNB1靶基因mRNA表达的寡核酸分子及其成套组合物 | （空） | 逐字一致 |
| `Modifications_AntiSense_strand_3_5` | CCGAACCUUACUCUGACGACUAGAA | CCGAACCUUACUCUGACGACUAGAA | CCGAACCUUACUCUGACGACUAGAA | 逐字一致 |


---

## 七、测试与回归结果

- 新增专项测试文件：`tests/test_bpp_acceptance_remediation.py`（**18 项**测试，覆盖三个新 P0、方向转换三种操作与双重反转、未知修饰保留原文与 QC、`(mU)` 解析、合并单元格继承、无证据不猜靶基因、禁止字母序默认基因、标题提取、`pdf_raster_table_ocr` 证据重放与内容不一致拒绝、`resolve_qc_issues` 审核人与理由强校验、端到端干净修订审核发布导出与证据绑定、完整性 9 指标与五类归因、零分母不可估计、工作簿 4 表与文本格式读回，以及人工审核工作台 QC 解除表单的 Streamlit AppTest）。
- 全量自动化测试命令：`python -m unittest discover -s tests`（在 `my_agent` 目录，Windows 本地环境）：
  **Ran 305 tests in 84.176s — OK（0 失败、0 错误、0 跳过）**。
- 历史 RAG 50 题离线评测命令：`python evaluation/eval.py --out .../rag_eval_50_after_bpp_remediation.csv`：
  **整题通过 46/50**（规则路由 50/50、文献 BM25 Hit@5 18/20、查表 SQL 15/15、混合 SQL 15/15、混合 BM25 13/15），与历史基线 46/50 完全一致，未调用模型 API。
- 权限隔离、证据闸门、人工审核与发布机制：全部保留并通过原有测试与本专项测试。

---

## 八、仍存在的问题（如实列出，提交负责人复核）

1. **独立人工金标准仍为 0**：本轮审核人是 `dev_agent_simulated_review_not_independent_human`，不能替代负责人亲自核对。请负责人在 Excel 第 4 表填写结论，或在网页审核工作台核对后操作。
2. **4 列与官方字符串仍不同且将长期不同**：`ID`、`Authorization_status`、`Accession_number`、`Gene_ID` 在专利原文中没有（已全文检索核验），Helix 分别填内部标识或留空。需要负责人确认：正式交付中是否接受这 4 列留空/用内部 ID，或未来单独批准接入 Entrez/RefSeq 外部权威注释（并单独标注来源为外部数据库而非专利原文）。
3. **3 列语义等价但字符串格式与官方不同**：`Modifications_sense_strand`（专利原图写 `mU`，官方 TSV 把部分位置写成 `(mU)`）、`Inhibition`（`88` vs `88.0`）、`Cell_Type`（原文 `HeLa` vs 官方 `Hela`）。Helix 选择忠实保留原文写法；如课题组模板要求完全模仿官方 TSV 的括号/小数位/小写写法，可在导出层另加显式格式选项（本轮未擅自把原文改成官方字符串）。
4. **严格 26 列全字符串相等率仍为 0/7**：这是由上述第 2、3 点共同决定的必然结果，不能宣传为“26 列全部逐字一致”；准确结论是：**原文明确提供的 19 个核心科研字段 100% 非空完整，9 项科研完整性核心指标全部 100%（语义口径），五类归因中遗漏/提取错误/跨实体错误/不可解析四项均为 0**。
5. **方向转换对复杂连字符偶联标签偏保守**：如 `GalNAc-mAmG`、`mA-sGmU` 这类带 `-` 复合后缀或未知标签记法目前判为 `reliable=False` 并原样保留进入审核（不会出错，但需人工确认）；后续可在词典中正式收录这些偶联/末端标签后再放开自动转换。
6. **OCR 表格提取依赖本地 RapidOCR 独立环境且需人工把关**：新引入的 `pdf_raster_table_ocr` 只对有明确表题下方嵌入图且检出 SS/AS 表头的表格生效；`OCR_UNTRUSTED` 默认阻塞发布，必须人工核对后解除。不同专利的扫描分辨率、斜线表头或无框线位图表格尚未大规模验证；网页端虽已接入 QC 解除表单，但“上传 PDF → 自动做局部网格切分 → 生成干净修订”的一键按钮仍需在工作台界面确认其交互路径（当前干净修订组装函数在 `workflow.build_compound_duplex_revision` 中提供）。
7. **独立留出集 `CN112020556A` 研发目标仍未达标**：序列召回仍为 0%、实验覆盖仍为 0%（200+ 页 Alnylam 风格长修饰序列专利的规则覆盖缺口），本轮按任务边界未对留出集调参，结果原样保留。
