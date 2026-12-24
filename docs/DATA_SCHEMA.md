# 小核酸数据标准

Phase 6 逻辑模型。Phase 8 在独立 SQLite 中实现，Phase 9 接入专利候选与审核。字段选择参考 CMsiRNAdb 的专利、双链、修饰、实验条件及抑制率记录。Helix 另外保存证据、审核和发布版本。[CMsiRNAdb 原论文](https://link.springer.com/article/10.1186/s12859-025-06359-y)

```mermaid
erDiagram
  PATENT_FAMILY o|--o{ PATENT_PUBLICATION : groups
  PATENT_PUBLICATION ||--o{ SOURCE_VERSION : has
  SOURCE_VERSION ||--o{ EVIDENCE : locates
  PATENT_PUBLICATION ||--o{ COMPOUND : reports
  COMPOUND ||--o{ COMPOUND_REVISION : versions
  COMPOUND_REVISION ||--|{ STRAND : contains
  STRAND ||--o{ MOD_ANNOTATION : has
  GENE ||--o{ TRANSCRIPT : has
  COMPOUND_REVISION ||--o{ EXPERIMENT : tested_in
  TRANSCRIPT o|--o{ EXPERIMENT : reported_for
  EXPERIMENT ||--|{ MEASUREMENT : produces
  EVIDENCE ||--o{ OBSERVATION_EVIDENCE : supports
  MEASUREMENT ||--o{ OBSERVATION_EVIDENCE : cites
  MEASUREMENT ||--o{ REVIEW_EVENT : reviewed_by
  RELEASE ||--o{ RELEASE_MEMBER : includes
  MEASUREMENT ||--o{ RELEASE_MEMBER : frozen_in
  RELEASE ||--o{ EXPORT_RUN : exported_as
```

## 字段与关系

| 实体 | 粒度及核心字段 |
| --- | --- |
| `patent_family` | 来源命名空间、族类型、族标识，联合唯一。无可靠族信息时保持空关联 |
| `patent_publication` | 管辖机构、标准化公开编号（保留 kind code）、原编号、标题、语言、公开日、申请人、族 ID |
| `source_version` | 原件角色（正文、序列表、勘误等）、出版物或授权导入集、原始 URL、获取时间、文件哈希、媒介类型、路径引用、许可及访问状态 |
| `evidence` | 原件版本、PDF 页序号起始于 1、印刷页标、表 ID、原表行列及跨页片段、可选 bbox 与坐标单位、文本原样、XML 节点路径、提取方法与版本 |
| `gene`、`transcript` | 物种 taxonomy ID、来源基因 ID、原始及规范符号。转录本保留原始 accession、规范 accession、版本、命名空间及引用来源。只有基因确证时仍可保留记录 |
| `compound`、`compound_revision` | 公开文献内的原始化合物编号及命名范围（如 Example）、来源、siRNA/ASO、递增修订。无编号时用证据位置作为源端识别键；修订记录标准版本、解析版本及旧版本引用 |
| `strand` | 所属化合物修订、链角色（sense/antisense/单链，guide/passenger 原词单存）、来源序列号及其原件作用域、原始序列、原始修饰表示、原方向、规范序列及方向、聚合物类型、解析状态。候选允许残缺，发布的双链分角色记录 |
| `mod_annotation` | 链 ID、原始 token 及字符范围、字典版本、标准代码、类型（核苷酸、骨架、末端、偶联物）、坐标类型和位置、原始位置、证据、解析状态 |
| `experiment` | 化合物修订、报告靶基因及可空转录本、源实验 ID/上下文、细胞系或生物系统、浓度原值与单位及标准值、时长及单位、转染/递送方式、测定方法、对照及归一化说明 |
| `measurement` | 实验 ID、源测量位置、重复/汇总标识、读数原文、指标类型、数值、单位、范围或比较符、均值/SD/SEM 和样本数（如有）、标准指标和标准值、转换依据及规则版本、审核状态。更正产生新修订 |
| `observation_evidence` | 测量修订 ID、证据 ID、字段路径和证据角色，覆盖序列、关联键、实验条件和读数，可对同字段挂多条原文 |
| `review_event` | 测量修订、复核人、时间、结论、理由、前后修订和引用证据。审批覆盖发布所用的链、实验与测量修订 |
| `release`、`release_member`、`export_run` | 发布版本、schema 版本、审核者、冻结的测量修订及上游不可变引用。导出记录发布 ID、筛选、格式、执行时间、行数和文件哈希 |

来源授权数据同样走证据合同。公共数据库导入以来源数据集版本和行号记录来源，不完整的专利定位保留字段状态。证据关联以实际原件版本为准，避免把专利族其他成员的页号套到当前文件。

## 标准化与完整性

- 数值字段使用 SQL NULL 配合 `not_reported`、`unknown`、`ambiguous`、`not_applicable`、`present` 区分未披露、明确未知、歧义、不适用和已知。0 与实测零值按原文保留。单位可确定时转换并保留原值，质量浓度和摩尔浓度需要有证据的换算量。
- 规范方向统一 5′→3′，证据清晰时可反转 token 顺序并重映射位置，来源方向不明时标未知。链内坐标以 1 起算，骨架用相邻两个位置，末端用 5′ 或 3′，偶联物记录挂接位点或未知。原文字段存储未经替换的表示。
- 保留 T 与 U，糖型和碱基独立，混合链允许逐位记录类型。真实无碱基位点是一个结构化位置，未识别符号是歧义，算法填充只存在于派生表示，三者均有不同状态。位置越界、不明修饰及方向冲突进入复核。
- `silencing_percent` 与 `mrna_remaining_percent` 分开。只在读数确为同一对照 100% 的互补定义时，经版本化规则派生 `silencing_percent = 100 - mrna_remaining_percent` 并保存来源指标。范围、截断、非标准对照、蛋白读数保持独立，区间与不等式不转为单点。
- 导入幂等键依据来源、原件版本、测量位置和重复标识。不同实验条件、对照、指标、重复及修订各有记录。跨同族来源可为同一实验建立经审核的等价关系，同时保留各出处。序列指纹只生成疑似重复候选。
- 每连接开启外键约束，发布事务检查证据、必填条件、修订及审核状态。暂存状态可为待复核、已拒绝或证据待补。审批后的更正生成新修订和新发布，旧导出可追溯。索引优先覆盖来源位置、状态、物种/靶基因和实验外键。

## 里程碑 B+ 增量（schema_version = 4）

- `compound_revision` 新增 `superseded_by_id`、`parent_revision_id`：人工修订生成新有效修订（`revision_no+1`），旧修订标记 `revised`；有效值列 `strand.effective_mod_notation`、`measurement.effective_raw_value`、`measurement.effective_raw_unit`，原始列 `raw_*` 始终不可被覆盖；当前有效修订按 `MAX(revision_no)` 取。
- 新增 `table_audit`（表 ID、物理页、风险原因、风险明细 JSON、`status='pending_review'`）：列数不一致、空单元格、可能错位的表格一律进入审核队列，不直接生成正式测量。
- 新增独立参考数据分区表 `reference_record`（`source_type`：`official_reference` / `helix_candidate` / `web_spreadsheet_import`；来源路径/文件 SHA-256/版本/原始行号/原始行 JSON/审核状态/训练准入）与 `reference_import_run`（导入统计、去重、失败、缺失、断点位置）；官方参考记录不自动标为已审核或进入训练集。
- CMsiRNAdb 官网 TSV 实测为 **26 列**、43,153 行（此前“25 列”描述已更正）；`Modification_Types_*` / `position_*` 与序列列存在少量官方内部不一致，评测时单独报告为残余，不擅自改写官方数据。
