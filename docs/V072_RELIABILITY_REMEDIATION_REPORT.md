# Helix v0.7.2：科研数据可靠性专项整改验收报告

- 整改前基准：`main = 6cf056c6514c9d97831f6e3c8e2d27f73b4da173`（标签 `v0.7.1`）。负责人对该版本独立复跑 18/18 专项测试给出 **CONDITIONAL PASS**，并在源码审查与对抗测试中发现 **两个 P0 与一个 P1**；本次任务书同时要求额外检查 `build_compound_duplex_revision()` 单 `experiment_id` 导致多实验被新修订挤掉的问题。
- 整改日期：2026-12-24。完成后版本标签：`v0.7.2`。
- 核心目标（遵循任务书原意）：**不是让指标更好看，而是证明错误的科研数据能够被可靠发现、拦截并留下可追溯的证据。**
- 开发边界：未重构整体架构、未扩展无关功能、未扩专利覆盖率专项、未对冻结留出集事后调参（`CN112020556A` 召回 0%、实验覆盖 0% 原样保留）、未调用任何付费模型 API（费用 **0 元**）、未进入里程碑 C、未修改阿里云 ECS 云端生产环境。
- 数据安全边界：全部攻击复现、SQL 绕过注入、错误证据替换与错误注入评测均在**独立临时测试库**或**真实提取库的临时副本**上执行。负责人原始科研数据库（`bpp_remediation_reviewed.sqlite3`）与上一份验收工作簿（`Helix_B++专项整改验收工作簿_CN107365771B.xlsx`）**未被修改**（mtime 保持 Dec 24 20:23 与 Dec 24 20:40），已冻结的旧版本未做任何改动。
- **复核性质声明**：本轮审核主体为 `dev_agent_simulated_review_not_independent_human`，是开发 Agent 模拟复核流程，**不是独立人工金标准**。当前独立人工核对金标准仍为 **0 条**。完成后**暂停等待负责人独立验收**。

---

## 一、问题根因与源码位置

### 1. P0-1：错误实验关联能够通过组装、审核、发布与正式导出

负责人实测攻击输入为：`D1 化合物 + D1 正义链 + D1 反义链 + D2 实验结果`，在 v0.7.1 上得到 `assembly accepted 37`、审核前 `gate=True`、正式导出 `D1 Inhibition = 90`（D1 正确值应为 `88`）。根因分布在四处：

| 位置（v0.7.1） | 根因 |
| --- | --- |
| `nucleic/workflow.py` 原 `build_compound_duplex_revision` | 组装前只按传入 ID 取链和实验，**未核验实验所属 `compound_id` 是否等于目标化合物、链所属源修订归属哪个化合物、证据来自哪篇专利、链的 `original_compound_name` 是否与目标化合物一致**；跨专利、跨化合物、跨表行/列的拼接没有任何拦截。 |
| `nucleic/evidence_gate.py` 原 `evaluate_evidence_gate` | 闸门主要检查“有没有证据行（OE）”“证据能否在原件重放”“有没有 open blocker QC”“有没有 approve 事件”，**不检查证据绑定的 `field_path` 是不是该字段必需的证据、证据原文是否真的支撑该序列/数值、表格证据列头是不是目标化合物**。因此一条可重放但内容无关的证据（甚至 D2 列的证据）也能顶替 D1 必需证据。 |
| `nucleic/store.py` 原 `review` 与 `create_release` | `review` 未强制 `reviewer` 非空；闸门与审核/发布之间缺少对“具体字段证据绑定 + 内容归属”的统一复核；数据库层 SQL 直插的修订只要补齐若干 OE 与状态就能放行。 |
| `nucleic/io_excel.py` 原正式/训练导出 | 导出侧过滤依赖闸门结论，而一旦闸门被绕过或状态被 SQL 直接改为 `approved`，错误关联会原样进入正式 TSV 与训练集。 |

真实库结构核查结论（修复判据必须遵守的事实）：在 `bpp_remediation_extract.sqlite3` 中，专利 `CN107365771B` 的 `publication_id=1`，D1–D7 的 `compound.id` 为 23–29；每个 D_i 的正义链与反义链分属**不同的源 `compound_revision`**（例如 D1 对应源修订 23 和 24），实验与测量各 1 条（experiment id 1–7 分属 D1–D7，`cell=HeLa`、`conc=100nM`）。因此**链归属判据必须是 `strand -> compound_revision.compound_id == 目标 compound_id` 且同 `publication_id`，不能要求两链的源 `compound_revision_id` 相等**。表 4 证据的 `table_col` 是 **0 基列下标**（D1 为 1、D2 为 2），而 `measurement.source_location` 写作 `p10_t1#r2c2`（其中 `c2` 是 **1 基列号**）。数据库已有不可变触发器：直接 `UPDATE raw_value` 或 `raw_mod_notation` 会被拒绝（`raw measurement fields are immutable` / `raw strand fields are immutable`），所以攻击者只能通过 INSERT 新行、改外键或改 OE 证据绑定来造假。

### 2. P0-2：`integrity_eval.py::compare_and_evaluate` 对真实篡改仍报 100%

- 原“完整科研记录匹配”只核对了部分字段子集，导致负责人注入的 5 类篡改（反义修饰记法改错、反义 3′→5′ 记法改错、反义修饰类型改错、反义长度 25→99、新增参考集外记录）全部仍报 `100%`。
- 原 `_row_key` 只用化合物名构造字典键，**同一化合物的多条件/多测量实验记录互相静默覆盖**；行数变多时旧条目直接丢失，且无法区分“重复记录”“参考集外额外错误记录”“无法唯一匹配记录”。
- 指标只报了一个“完整记录匹配率”（实际接近参考召回口径），**不报 Precision，不惩罚多出来的错误记录**；无有效分母时返回误导性 `100%` 或 `0.0`；把原文未提供的外部数据库字段与系统提取遗漏混在一起。
- 本轮还排查出一个隐藏旧 bug：`_row_identity(row)` 返回 `(patent, compound_name)`，而原 `_row_key` 写成 `name, _ = _row_identity(row)`，导致键值实际是**专利号**而非化合物名，连带使 `field_differences` 的 `compound_name` 显示成专利号、`source_evidence_location` 永远查不到证据位置。

### 3. P1：不可靠方向转换被错误写进 3′→5′ 列

- 位置：`nucleic/io_excel.py` 原 `to_cm_sirnadb_row`（约 68–90 行附近）。
- 根因：`reverse_notation_direction` 对 `GalNAc-mAmG` 等复杂偶联/未知 token 返回 `reliable=False`，但导出函数在不可靠分支**回退把原文记法填进了标明 `3'→5'` 方向的 `Modifications_AntiSense_strand_3_5` 列**，使下游误以为该列已经是反向书写的 3′→5′ 记法。
- 同时，方向不可靠的 QC 只在部分导出路径以临时 `audit_warnings` 形式出现，**没有幂等持久化为可查询的 `qc_issue`**；训练导出未按方向可靠性规则排除不可靠链；网页审核工作台与导出文件没有明确、可追溯的提示链路；原有“解除 warning QC”操作还可能让人误以为解除后就会自动填 3_5。

### 4. 额外检查：单 `experiment_id` 参数导致同化合物其他合法实验被新修订挤掉

- 位置：`nucleic/workflow.py` 原 `build_compound_duplex_revision(..., experiment_id=...)`。
- 根因：函数签名一次只接收一个实验，新组装出的干净修订（`revision_no` 递增）只挂这一条实验；导出按每化合物最高 `revision_no` 取修订时，旧修订中同化合物的其他合法实验（如其他浓度、其他细胞系）就从导出视野里消失了。

---

## 二、修复方案与统一规则

### 1. P0-1 修复：组装前核验 + 字段级证据归属核验 + 全流程统一闸门

新增模块 **`nucleic/association_guard.py`**（集中放置归属与内容核验，避免 `workflow`/`evidence_gate`/`store` 之间循环依赖），重写 **`nucleic/evidence_gate.py`** 并改造 `workflow.py`、`store.py`、`io_excel.py`。

**（1）组装前核验（`workflow.py:396` `build_compound_duplex_revision`）**
- 核验每条链：属于目标 `compound_id`（`strand -> compound_revision.compound_id`）、与目标同 `publication_id`、链的 OE 证据来源与目标同专利、`role_raw.original_compound_name` 与目标化合物名/确定性别名匹配（支持 `D1` 与 `RB-CTN-D1` 配对，拒绝 `D1` 与 `D2` 配对，见 `association_guard.py:87` `compound_label_matches`）、`raw_sequence` 与 `raw_mod_notation` 有内容支撑的字段级证据。
- 核验实验与测量：`experiment.compound_id == 目标 compound_id` 且同专利；测量的 `raw_value` 证据必须支撑该数值且指向该化合物的表格列（`association_guard.py:156` `evidence_supports_measurement_value`）。
- 上述任一核验失败时在**写入任何新修订/子实体之前抛 `ValueError`**，不产生半套残留修订。
- 同样给旁路入口 `assemble_verified_compound_revision`（`workflow.py:209`）与 `confirm_compound_association`（`workflow.py:315`）加上了跨专利与跨化合物归属守卫，防止从别的公开函数绕开。

**（2）字段级证据绑定与内容支撑规则（`evidence_gate.py:45` `evaluate_evidence_gate`）**
- 进入闸门时采用 `strict_field_paths=True`：
  - 每条链必须有 `field_path` 为 `raw_sequence`/`sequence` 的 OE 且证据原文支撑该序列；`raw_mod_notation` 非空时必须有 `modification_notation`/`modification_semantics` 字段证据。
  - 每个实验必须有 `experiment_conditions`/`context`/`target_gene` 字段证据；每条测量必须有 `raw_value` 字段证据。
  - **抹掉 `field_path`（改成无字段名的通用 OE）会直接报 `missing_measurement_value_evidence` / 链字段证据缺失而失败。**
  - 有效值与原始值不同（如人工修订后的 `effective_raw_value` / `effective_mod_notation`）必须在 `revision_history` 中有显式人工修订记录或在 `source_lineage` 中有可追溯来源，否则拒绝。
- 测量值证据核验（`evidence_supports_measurement_value`）：
  - 对表格行文本（以 `|` 或 `\t` 分隔），优先按证据的 `table_col`（或 `source_location` 解析出的 1 基列号减 1）定位单元格，要求：① 证据 `source_location` 的行列号与 `table_row/table_col` 一致；② 该列单元格数值等于测量 `raw_value`；③ `experiment.header_json[col_idx]` 的列头匹配目标化合物（支持 `RB-CTN-D1` 别名且排除指标/条件列头）。
  - **即使 D2 列的数值碰巧等于 D1（例如都是 88），只要列头写的是 `D2` 仍拒绝**（对抗测试 `test_06` 专门覆盖了这种“同数值他列陷阱”）。
- 专利与证据完整性：
  - 收集修订内全部 OE、`relation` 关联证据与 `mod_annotation` 证据，逐条检查来源专利与修订专利一致、原件授权有效、SHA-256 哈希一致、按位置从原件重放成功（OCR 证据同样重放）。
  - 状态非 `rejected`/`conflict` 的子实体才计入准入；必要 confirmed 关系必须存在：`compound_seqid`（每条链）、同修订同时含 anti+sense 时的 `duplex_pair`、`compound_measurement`（每个实验连到 anti 链），且关系两端点都在本修订内、`evidence_id` 非空且证据同专利。
  - 无 open blocker QC、`reviewer` 非空且有非空 reviewer 的 `approve` 审核事件（`store.py:417` `review` 已强制 `reviewer` 非空）。
- **纵深防御（防 SQL 直接改库）**：正式导出（`approved`/`published`）与训练导出（`training`）在 `io_excel.py` 中统一调用 `gate_revisions_for_export`（`evidence_gate.py:328`），即使有人用 SQL 把 `status` 改成 `'approved'` 并手工插入一条 `review_event`，只要字段证据归属不通过，导出仍然是 **0 行**。`review`、`create_release` 与导出报告使用同一套 `evaluate_evidence_gate`，标准完全一致，没有靠放宽 QC 或关闭闸门放行。

### 2. 多实验保留/修改/排除与旧修订回溯规则（`workflow.py:396` 起）

`build_compound_duplex_revision` 新签名支持 `experiment_ids: list[int] | None`、`exclude_experiment_ids: list[int] | None`、`source_mappings: dict | None`（`experiment_id` 保留兼容为可选参数）。

| 类别 | 明确规则 | 记录的排除/保留原因 |
| --- | --- | --- |
| 默认保留 | 目标实验（若传 `experiment_id` 则排第一）+ 同化合物其余归属与证据核验通过的合法非重复实验。显式 `experiment_ids` 时按调用方指定范围处理。 | 写入 `experiment_retention_report.retained_experiments`（含 `source_experiment_id` → 新 ID、条件与测量数）。 |
| 调用方显式排除 | `exclude_experiment_ids` 中列出的实验（目标实验本身不能被排除）。 | `excluded_by_caller_request`。 |
| 归属/证据不合格的非目标实验 | 非目标实验若跨化合物、跨专利或测量证据核验不通过，不拖垮整次干净组装，予以排除并留痕；**若目标实验本身不合格，直接抛错终止组装**。 | `excluded_ownership_or_evidence_mismatch`。 |
| 精确重复副本 | 按 `(source_experiment_id, cell, conc, time, assay_method, [(metric, raw_value, source_location), ...])` 签名与**已保留**实验去重（保证主副本被调用方显式排除时，剩余未参与重复比对的副本仍保留、不丢数据）。 | `duplicate_source_copy_of_retained_experiment`。 |
| 是否修改实验/测量值 | 组装器**绝不暗改**实验条件或测量值（`experiments_modified` 恒为 `[]`）；改值必须走 `store.revise_revision` 产生新的有效修订。 | `store.py:500` `_apply_revision` 现写入以新子实体 ID 为锚点的 `revision_history`（链 `normalized_sequence`/`effective_mod_notation`、实验修改字段、测量 `raw_value`），供闸门溯源核验。 |

跨修订与跨来源可追溯：新修订的 `revision_history` 同时写入 `source_lineage`（新旧链/实验/测量 ID 映射、`source_revision_ids`、源化合物与源专利 ID、证据 ID 与 `caller_source_mappings` 显式跨修订映射）和 `experiment_retention_report`（`workflow.py:742` 附近）。旧修订行、旧实验与旧测量行**一律不删除不覆盖**，可随时按 `parent_revision_id` / `source_lineage` 回溯。`role_raw` 采用合并写入（保留 `original_compound_name`、`table_id`、`table_row` 等原始元数据，不再被覆盖丢失）。新组装的链会补齐 `raw_sequence`/`modification_notation` 字段证据 OE，并在本修订内建立带证据 ID 的 confirmed `duplex_pair`/`compound_seqid`/`compound_measurement` 关系。

### 3. P0-2 修复：22 个必需字段 + 内在一致性 + 一对一最大匹配 + P/R/F1（`nucleic/integrity_eval.py`）

**字段范围定义**（`integrity_eval.py:121` 附近）：
- CMsiRNAdb 26 列中，明确排除 4 个**原文未提供的外部数据库字段**：`EXTERNAL_DATABASE_FIELDS = {"ID", "Authorization_status", "Accession_number", "Gene_ID"}`。它们不计入系统提取遗漏，单列统计与归因（`not_provided_in_source` / `ATTRIBUTION_NOT_IN_SOURCE`）。
- 其余 **22 个必需字段**（`required_record_fields`）正反义完全对称，涵盖：专利与化合物身份（`patent_ID`、`Target_Gene`、`The_name_of_double_helix`）、反义序列/长度/修饰原文/修饰类型/修饰位置/修饰位置集/3′→5′ 记法（`Antisense_seqence`、`length_anti_sense_strand`、`Modifications_AntiSense_strand`、`Modification_Types_Antisense_strand`、`Modification_locations_Antisense_strand`、`position_Antisense_strand`、`Modifications_AntiSense_strand_3_5`）、正义序列/长度/修饰原文/修饰类型/修饰位置/修饰位置集（`Sense_seqence`、`length_sense_strand`、`Modifications_sense_strand`、`Modification_Types_Sense_strand`、`Modification_locations_Sense_strand`、`position_Sense_strand`）、实验条件与测量及序列-实验关联（`Inhibition`、`SD`、`Cell_Type`、`Concentration`、`Time_of_administration`）、标题身份（`Title`）。
- 除了逐字段比对，还对每条 Helix 记录做**跨字段内在一致性检查**（`_internal_record_errors`，`integrity_eval.py:292`）：序列长度与长度列一致、修饰记法纯碱基序列与序列一致、修饰类型/位置与 `summarize` 重算一致、位置不越界、`3_5` 列与可靠方向转换一致。因此即使篡改成一对互相“串供”但内部矛盾的值也会被拦下。
- **修饰语义等价规则**（`_mod_signature`/`_mod_semantic_equal`，`integrity_eval.py:153`）：只在有据时判等价——`mU` 与 `(mU)` 解析为同一 `2OMe_U` 故等价；同位置不同修饰类型（`mA` vs `fA`）**不等价**；含未知 token（如 `(mX)` vs `(mY)`）或解析覆盖不一致时，除逐字完全相同外一律**不等价**。类别列遇到未知 token 直接返回 `None`，防止把未知修饰误判为类别正确。

**匹配与记录集合统计（不覆盖、不静默丢行）**：
- 不再用 `_row_key` 字典覆盖，而是把每条 Helix 记录与每条参考记录之间建立“22 必需字段全等且内在一致”的兼容边，用**确定性 Kuhn 最大一对一匹配**（`_max_bipartite_matching`，`integrity_eval.py:349`；邻接表预先排序，**打乱 Helix 行顺序结果完全不变**）。令匹配数为 `M`、Helix 记录数为 `n_h`、参考记录数为 `n_r`。
- 明确区分并分别报告：`extra_error_record_count`（额外错误记录总数）、`pure_extra_record_count`（非重复纯多余记录）、`incorrect_paired_record_count`（同键但内容错误导致未完整匹配的记录）、`missing_reference_record_count`、`completely_missing_reference_record_count`、`duplicate_excess_record_count`、`duplicate_identical_helix_rows_count`、`ambiguous_full_match_helix_records` / `ambiguous_full_match_reference_records`（多候选歧义）。
- 差异归因区分任务书要求的六类（原文未提供/原文缺失、提取遗漏、值错误、关联错误、格式差异、无法可靠解析/无法估计），并保留五类计数 `five_category_counts` 与 `format_equivalent_variant_cells` 兼容前版报告口径；每条 `field_differences` 现在正确带上 `patent_ID`、`reference_row_index` 和 `source_evidence_location`（`_row_key` 解包 bug 已修复，实测 49/49 条非逐字差异均带上了非空原文证据位置）。

**指标与分母定义（写入报告与工作簿）**：

| 指标 | 公式 | 分母为 0 时的行为 |
| --- | --- | --- |
| `full_scientific_record_match_rate`（m9，召回口径） | `M / n_r` | `n_r == 0` → 字符串 `"不可估计（分母为 0：参考记录数为 0）"` |
| `record_precision` | `M / n_h`（分母为 Helix 导出记录数） | `n_h == 0` → 含“不可估计”的字符串（不是误导性 1.0） |
| `record_recall` | `M / n_r` | `n_r == 0` → 含“不可估计”的字符串 |
| `record_f1` | `2M / (n_h + n_r)`（`numerator`/`denominator` 保留整数原值） | `n_h == 0` 或 `n_r == 0` → 含“不可估计”的字符串 |
| 集合级完整无多无缺 `set_level_all_records_complete_match` | `M == n_r == n_h` 的布尔值 | 双方皆空时虽为 True，但所有比率指标均明确标为“不可估计”，不会拿 100% 冒充有效匹配 |

注意区分：**分母非 0 且真实零匹配时返回数值 `0.0`**（如 Helix 导出为空、参考有 7 条时 `recall = 0.0`、`m9 = 0.0`；或 7 条全部错配时 `0.0`），只有分母本身为空才返回“不可估计”。新增参考外错误记录不稀释召回口径的 m9（保持 `M/n_r`），但会明确拉低 `record_precision` 与 `record_f1`、增加 `extra_error_record_count` 并使集合级指标变为 `False`，从而消除“多加错误记录仍报 100% 通过”的假象。

### 4. P1 修复：方向可靠性策略 `dir-rel-2026-12-24-v1` 全链路贯通

策略常量与版本号定义在 `association_guard.py:18`（`DIRECTION_RELIABILITY_POLICY_VERSION = "dir-rel-2026-12-24-v1"`），规则文本在 `DIRECTION_RELIABILITY_POLICY` 中明确声明并写入导出报告：

1. **3_5 列填写规则**：只有 `reverse_notation_direction(raw_mod_notation)` 返回 `reliable=True` 且不含未解析 `has_unknown` 时，`to_cm_sirnadb_row`（`io_excel.py:68`）才把转换结果写入 `Modifications_AntiSense_strand_3_5`；否则**该派生列留空 `""`**，**绝不把原文塞进 3_5 列**（删掉了原来的回退逻辑），固定 26 列键与顺序完全不变。
2. **原文与原始方向保留**：`Modifications_AntiSense_strand` 列始终保留专利原文记法；`direction_original` 原始方向信息保留在诊断/审核提示中，原始候选在数据库中不删不改。
3. **可持久化、可查询的 QC**：`sync_direction_reliability_qc`（`association_guard.py:375`）幂等写入 `status='open'` 的 warning 级 `qc_issue`（`DIRECTION_CONVERSION_UNRELIABLE`、`UNPARSED_MODIFICATION_PRESERVED`）。它在三个时机被调用，保证不依赖导出参数也会落库：
   - 提取持久化阶段：`extraction.py:982`（`persist_candidates` 写链 QC 后立即同步）；
   - 组装/正式行构建阶段：`build_cm_sirnadb_rows`（`io_excel.py:156`，幂等，多次调用不重复插行）；
   - 导出执行时同步落库。
4. **训练与正式准入规则**：训练导出 `_export_rows(store, kind="training")`（`io_excel.py:333`）按策略排除方向不可靠或含未解析 token 的那条链（同修订中方向可靠的正义链仍可按链×测量粒度正常导出）；方向不可靠的链在正式导出中 3_5 留空并随附审计警告。`raw`/`normalized` 导出完整保留原始候选。
5. **导出报告与落盘**：`export_from_store`（`io_excel.py:525`）在导出文件旁自动落盘 `<out_path>.export_report.json`，包含 `audit_warnings`、`audit_warning_count`、`direction_reliability_policy`、`gate_report`（含 `excluded_by_gate`）等；`export_run.filter_json` 记录策略版本与报告路径，`info` 返回值同步携带这些字段。
6. **网页提示**：数据库工作台导出成功区（`workbench.py:200`）用 `st.warning` 显示方向/未解析修饰告警数量与前 50 条明细表，并显示被证据闸门排除的修订数与导出报告 JSON 路径；审核工作台 QC 列表（`workbench.py:495`）对 `DIRECTION_CONVERSION_UNRELIABLE` 与 `UNPARSED_MODIFICATION_PRESERVED` 单独给出醒目提示，**明确写明“解除该 QC 只是确认已知悉，不会使不可靠转换生成 3_5 值”**。

---

## 三、真实库修复前后对照：D1/D2 攻击链全链路实测

### 测试方法

- 未修改的 v0.7.1 原版代码通过 `git archive 6cf056c nucleic` 解出到 `E:\云端RAG智能体系统\output\v072_work\v071_src`；v0.7.2 使用 `my_agent` 当前代码。
- 同一源库 `output/milestone-b-runtime/bpp_remediation_extract.sqlite3` 每次复制出独立临时 SQLite 副本（含独立 WAL/SHM 清理）；OCR 重放使用与提取时一致的本地环境变量 `HELIX_OCR_PYTHON=E:/云端RAG智能体系统/output/ocr-venv/Scripts/python.exe` 与 `HELIX_OCR_CACHE=E:/云端RAG智能体系统/output/milestone-b-runtime/ocr_cache`，确保“证据重放”在两边都真实执行而非因路径报错假拦截。
- 脚本：`E:\云端RAG智能体系统\output\v072_work\run_verification.py`；原始输出 JSON：`output\v072_work\results_v071.json` 与 `results_v072.json`。

### 干净基线（无回退验证）

两版干净数据均成功：正式导出 7 行，D1–D7 `Inhibition` 依次为 **`88, 90, 90, 89, 87, 91, 62`**，`Target_Gene` 全部为 `CTNNB1`。v0.7.2 下每个干净修订在解除 2 条 OCR blocker QC 并填写审核人之前闸门按预期拒绝（`open_blocker_qc:2` + `review_approval_missing_or_anonymous`），解除 QC 并模拟审核后 `review_error=None`、`release_error=None`，7/7 建立 `release`（`release_id` 1–7），反义 `3_5` 非空 7/7、正义修饰非空 7/7。

### 5 组攻击与伪造状态实测（同一脚本前后对照）

| 攻击项 | v0.7.1 修复前实测 | v0.7.2 修复后实测 |
| --- | --- | --- |
| **A1 公开 API 组装 D1 双链 + D2 实验** | `assembly: accepted rev_id=37`；`review_approve: accepted`；`create_release: accepted (release_id=1)`；`gate ok: true, failures: []`；正式导出 1 行 **`D1 Inhibition = ["90"]`**；伪造状态导出也 1 行。 | **组装阶段即拒绝**：`rejected: ValueError: experiment 2 not found or not owned by compound 23`；尚未写入任何新行，D1 的修订总数保持不变（`total_revisions_for_D1_unchanged_check: 2`）；后续审核/发布/导出未到达。 |
| **A2 SQL 直插拼装 D1 双链 + D2 实验**（伪造 confirmed 关系与 field_path，绕过 API） | 手工拼出的 `rev_id=37` 直接通过：`review_approve: accepted`、`release_id=1`、`gate ok: true`、正式导出 **`D1 = 90`**；伪造状态导出 1 行。 | **审核阶段拒绝**：`review(approve)` 抛 `ValueError: cannot approve: evidence gate failed: measurement_evidence_does_not_support_value_or_compound:measurement#8:measurement_column_header_not_target_compound:header[2]='D2',expect='D1'`；`create_release` 拒绝（未审核实体不可发布）；正式导出 **0 行**；**强制 SQL 改 `status='approved'` 并插入伪造 approve `review_event` 后，`approved` 导出仍为 0 行、`training` 导出也为 0 行**。 |
| **A3 错列证据替换**（把 D1 测量的 `raw_value` OE 证据换成 D2 列 evidence id=16，列值为 90；先解除 OCR blocker 隔离字段检查） | 闸门 `ok: true, failures: []`；审核 `accepted`、发布 `release_id=1`、正式导出 1 行（导出值取 `raw_value` 显示 88，但证据绑定指向 D2 的 90 列，归属链断裂且无任何告警）。 | 即使已解除 OCR blocker，仍报三项字段级错误而拒绝：`measurement_column_header_not_target_compound:header[2]='D2',expect='D1'`、`measurement_evidence_col_mismatch:source_location_1based_c2_evidence_0based_col2`、`measurement_value_not_at_bound_evidence_column:col=2,expect=88`；审核拒绝、发布拒绝、正式导出 **0 行**，伪造 `approved` 状态后正式/训练导出仍 **0 行**。 |
| **A4 抹掉测量必需证据的 `field_path`**（把 `raw_value` OE 的 `field_path` 清空） | `review_approve: accepted`、`release_id=1`、正式导出 1 行（D1=88），无任何拦截。 | 报 `missing_measurement_value_evidence:measurement#8`：审核 `review(approve)` 拒绝、发布拒绝、正式导出 **0 行**，伪造 `approved` 状态后正式/训练导出仍 **0 行**。 |
| **A5 跨专利同名 `D1` 链与目标化合物组装** | **`assembly accepted (VULNERABLE)`**：跨专利链成功混入组装。 | **组装拒绝**：`ValueError: strand ownership/provenance rejected: cross_patent_strand_evidence:strand#37,evidence#33,src_pub=2; strand_not_owned_by_target_compound:strand#37,rev_compound=30,target=23; strand_sequence_not_supported_by_bound_evidence:strand#37`。 |

---

## 四、真实 D1–D7 导出数据的 P0-2 错误注入前后指标

### 1. 干净基线指标（v0.7.2 全新库重提 → 模拟审核发布 → 导出）

- 完整记录指标：`full_scientific_record_match_rate = 1.0`（7/7）、`record_precision = 1.0`（7/7）、`record_recall = 1.0`（7/7）、`record_f1 = 1.0`（14/14）、`set_level_all_records_complete_match = True`。
- m1–m7 七项序列/角色/修饰/条件/关联核心指标全部为 `1.0`。
- 边界指标如实保留：26 列逐格全字符串相等（`strict_all_26_columns_verbatim_match`）仍为 **`0.0`（0/7）**；`field_completeness_rate = 0.869565...`（140/161）。这说明本轮修复**没有把 4 个原文没有的外部字段编出来，也没有篡改原文格式去迎合官方字符串**。

**数字口径勘误与核对（`SOURCE_PROVIDED_CORE_FIELDS`）**：前版代码注释把该列表长度误写为“19 个”，实际代码列表为 **21 个字段**。计算关系为：26 列减去 4 个原文未提供外部字段 = 22 个原文来源字段；其中 `Modification_locations_Antisense_strand` 在反义链上恒为空，故非空参考格数为 `21×7 − 14 = 133` 格（与 `total_compared_field_cells=182`（26×7）、`exact_equal_field_cells=133`、非逐字格 `182−133=49` 完全吻合）。这 49 个非逐字格 = **28 格原文未提供外部字段**（4 字段×7 行，`not_provided_in_source`）+ **21 格语义等价格式变体**（`mU`/`(mU)`、`88`/`88.0`、`HeLa`/`Hela` 等，`format_equivalent_variant_cells=21`）；五类归因中“原文提供但系统遗漏、系统提取错误、跨实体关联错误、无法可靠解析”均为 **0**。本轮已把注释/说明字符串里的“19”修正为动态 `len(...)`（21）。

### 2. 错误注入结果汇总（全部在真实 D1–D7 导出独立副本上进行）

完整 32 项矩阵已落盘为 `output/v072/CN107365771B_完整科研记录评测篡改矩阵_v0.7.2.md` 与同名 `.json`（含每项前后完整指标值与分母）。关键结果如下：

| 注入分组 | 注入操作 | m9 完整记录匹配率（前→后） | Precision（后） | Recall（后） | F1（后） | 额外错误记录数 | 缺失参考记录数 | 集合级完整 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 干净基线 | 不注入 | 1.0 → 1.0 | 1.0 (7/7) | 1.0 (7/7) | 1.0 (14/14) | 0 | 0 | True |
| 负责人复现 1 | 反义链修饰记法改错 | 1.0 → 0.857143（6/7） | 0.857143 | 0.857143 | 0.857143 | 1 | 1 | False |
| 负责人复现 2 | 反义链 3′→5′ 记法改错 | 1.0 → 0.857143 | 0.857143 | 0.857143 | 0.857143 | 1 | 1 | False |
| 负责人复现 3 | 反义链修饰类型改错 | 1.0 → 0.857143 | 0.857143 | 0.857143 | 0.857143 | 1 | 1 | False |
| 负责人复现 4 | 反义链长度 25 改 99 | 1.0 → 0.857143 | 0.857143 | 0.857143 | 0.857143 | 1 | 1 | False |
| 负责人复现 5 | 新增 1 条参考集外记录 | 1.0 → 1.0（m9 为参考召回口径，分母 7 不变） | **0.875（7/8）** | 1.0 | **0.933333（14/15）** | **1** | 0 | **False** |
| 22 必需字段逐一篡改 | 对 22 个必需字段**逐字段单独篡改真实 D1 值**（22 次独立注入） | **22/22 全部从 1.0 降至 0.857143（6/7）** | 全部 0.857143 | 全部 0.857143 | 全部 0.857143 | 全部 1 | 全部 1 | 全部 False |
| 集合机制 | 删除 1 条正确记录 | 1.0 → 0.857143 | 1.0 | 0.857143 | 0.923077（12/13） | 0 | 1 | False |
| 集合机制 | 精确重复插入 1 条 D1 记录 | 1.0 → 1.0 | **0.875（7/8）**（重复行不能重复命中参考） | 1.0 | 0.933333（14/15） | 1 | 0 | False |
| 集合机制 | 打乱 Helix 7 行顺序 | 1.0 → 1.0 | 1.0 | 1.0 | 1.0 | 0 | 0 | True（顺序不变性通过） |
| 修饰未知项 | 同位置两种未知修饰 token（`(mX)` 类） | 1.0 → 0.857143 | 0.857143 | 0.857143 | 0.857143 | 1 | 1 | False |
| 外部字段边界 | 4 个原文未提供外部字段全部置空 | 1.0 → 1.0 | 1.0 | 1.0 | 1.0 | 0 | 0 | True |
| 零分母边界 | 双方皆空（Helix 0 条、参考 0 条） | 返回“不可估计（分母为 0…）”字符串 | 同左（不可估计） | 同左（不可估计） | 同左（不可估计） | — | — | 不以 100% 冒充有效匹配 |
| 零分母边界 | Helix 0 条、参考 7 条 | 0.0（真实零匹配） | “不可估计”字符串（Helix 分母为 0） | 0.0 | “不可估计”字符串 | — | 7 | False |

22 个被逐一验证的必需字段完整名单（全部 22/22 检出）：`patent_ID`、`Target_Gene`、`The_name_of_double_helix`、`Antisense_seqence`、`length_anti_sense_strand`、`Modifications_AntiSense_strand`、`Modification_Types_Antisense_strand`、`Modification_locations_Antisense_strand`、`position_Antisense_strand`、`Sense_seqence`、`length_sense_strand`、`Modifications_sense_strand`、`Modification_Types_Sense_strand`、`Modification_locations_Sense_strand`、`position_Sense_strand`、`Inhibition`、`SD`、`Cell_Type`、`Concentration`、`Time_of_administration`、`Title`、`Modifications_AntiSense_strand_3_5`。（注：其中反义 `Modification_locations_Antisense_strand` 在干净参考中本身为空，注入测试给它填入了非空值 `1`，同样被判定为与参考不等而拒绝。）

---

## 五、对抗测试明细与既有测试夹具变更说明

### 1. 新增对抗测试文件 `tests/test_v072_reliability_remediation.py`（27 项，全部通过）

测试基座 `ReliabilityBase`（`test_v072_reliability_remediation.py:99`）在临时目录构造双专利数据库：专利 A（`CN111111111B`）含 `D1`/`D2`，专利 B（`CN222222222B`）含**同名 `D1`**；D1 的正义链与反义链故意放在**不同源修订**；D1 另含多浓度实验 `exp_e2` 及其精确副本 `exp_e2_dup`、同实验双重复读数实验 `exp_e_rep`（81.0 与 79.5）、坏证据实验 `exp_e_bad`（测量值 99 但证据原文不含 99）和可显式排除实验 `exp_e3`。所有正常文本证据均为真实落盘 `.txt` 文件，可从原件 100% 重放。

**P0-1 对抗测试（14 项，`TestP01AssemblyAndGateAdversarial`，第 336 行起）**——完整覆盖任务书 9 类必增要求：

| 测试方法（行号） | 对抗输入 / 操作 | 预期结果 | 实测结果 |
| --- | --- | --- | --- |
| `test_01_d1_duplex_plus_d2_experiment_rejected_at_assembly_no_partial_rows`（337） | 公开 API 传 D1 双链 + D2 实验 ID | 抛 `ValueError`，库内 `compound_revision` 总数不变（无半套残留） | 符合预期，通过 |
| `test_02_sql_bypass_d1_duplex_plus_d2_experiment_blocked_at_review_release_and_exports`（355） | 用 SQL 直接拼 D1 双链+D2 实验修订，补齐伪造 confirmed 关系与 `field_path` | 闸门 `ok=False` 且含 `measurement_column_header_not_target_compound`；`review(approve)`、`create_release` 抛错；正式导出 0 行 | 符合预期，通过 |
| `test_03_forged_approved_status_and_forged_review_event_still_blocked_by_export_gate`（363） | SQL 直改 `status='approved'` 并伪造 `approve` 的 `review_event`，调正式/训练导出 | 正式导出与训练导出均为 0 行，不被伪造状态穿透 | 符合预期，通过 |
| `test_04_cross_patent_experiment_and_cross_patent_strand_rejected`（379） | 混入他专利实验、他专利链、他专利的测量证据（即使数值相同） | 组装抛错拒绝（跨专利归属与跨专利证据检查） | 符合预期，通过 |
| `test_05_strand_ownership_and_original_compound_label_mismatch_rejected`（408） | 改链所属 `compound_id` 外键，但保留 `role_raw.original_compound_name` 为另一化合物；或跨表行配对 | 被 `original_compound_name` 与行/链归属核验拒绝 | 符合预期，通过 |
| `test_06_wrong_table_row_and_wrong_column_evidence_rejected_even_when_values_equal`（434） | ① 错表格行证据；② 把 D1 测量 OE 指向 D2 列证据（含列头为 D2 但数值碰巧与 D1 相等的陷阱） | 错行与“列头为 D2”均被拒绝 | 符合预期，通过 |
| `test_07_irrelevant_replayable_evidence_cannot_replace_required_field_evidence`（476） | 用同专利、可 100% 重放的无关标题证据替换链序列证据或测量 `raw_value` 证据；或抹掉 `field_path` | 因字段证据缺失或原文不支撑序列/数值而被闸门拒绝 | 符合预期，通过 |
| `test_08_missing_required_relations_and_cross_revision_endpoints_rejected`（521） | 删除 `duplex_pair` / `compound_measurement` / `compound_seqid`，或把关系端点指向别的修订实体 | 报对应关系缺失/跨修订端点错误并拒绝 | 符合预期，通过 |
| `test_09_cross_patent_same_name_compounds_never_merged`（559） | 两篇不同专利各有同名 `D1`（抑制率分别为 88 与 33） | 各自独立组装审核导出，值不串（88 归 A、33 归 B） | 符合预期，通过 |
| `test_10_legal_cross_revision_multi_experiment_retention_exclusion_and_traceback`（573） | 合法跨修订多实验组装，同时混入重复副本、坏证据实验与显式排除实验 | 合法多实验（含 `exp_e_rep` 的 81.0/79.5 两个测量）全部保留；三类排除原因精确匹配；`source_lineage` 完整、旧行不删可回溯 | 符合预期（保留 4 条目标测量），通过 |
| `test_11_revise_revision_preserves_all_experiments_and_writes_auditable_history`（628） | 对多实验修订执行 `revise_revision` 人工修订测量值 | 所有实验保留，新 `revision_history` 写入有效值修改记录并通过证据闸门 | 符合预期，通过 |
| `test_12_clean_d1_d2_publish_and_export_and_anonymous_review_blocked`（655） | 干净 D1/D2 正常审核发布导出；另测 `reviewer=""` 空审核人 | 干净数据正常导出；空审核人直接抛 `ValueError` | 符合预期，通过 |
| `test_13_sibling_assembly_and_confirm_bypass_paths_guarded_and_preserve_provenance`（670） | 改走旁路 `assemble_verified_compound_revision` / `confirm_compound_association` 传跨化合物/跨专利实体 | 旁路同样被归属与跨专利守卫拦截，且合并 `role_raw` 不丢原始溯源 | 符合预期，通过 |
| `test_14_workbench_export_warnings_and_qc_review_alerts_render_without_exception`（710） | 用 Streamlit `AppTest` 渲染导出页与审核工作台（含不可靠方向 QC） | 两个页面无异常渲染，且方向不可靠告警文案真实出现在界面上 | 符合预期，通过 |

**P0-2 对抗测试（11 项，`TestP02IntegrityEvaluatorAdversarial`，第 866 行起）**——完整覆盖任务书 9 类必增要求：

| 测试方法（行号） | 输入 / 注入 | 预期与实测结果（全部通过） |
| --- | --- | --- |
| `test_01_clean_baseline_is_100_and_set_level_true`（874） | 干净基线 | m9/P/R/F1 全 1.0，`set_level_all_records_complete_match=True` |
| `test_02_tamper_every_single_required_field_drops_full_match`（881） | **22 个必需字段逐一单独篡改** | 22/22 使 `full_matched_records` 从 4 降为 3，m9/P/R/F1 = 0.75，集合级 False |
| `test_03_antisense_and_sense_symmetric_tampering_all_detected`（899） | 正反义对称篡改（长度、记法、修饰列等） | 正反义两侧篡改对称检出，无一漏报 |
| `test_04_extra_wrong_record_lowers_precision_not_recall_and_exact_duplicate_cannot_double_match`（909） | 新增参考外错误记录；精确重复行 | 额外错误记录使 P=4/5、F1=8/9 而 R=1；精确重复行不能重复命中参考（P 同样下降） |
| `test_05_delete_record_true_recall_drop_and_precision_kept`（930） | 删除 1 条正确记录 | Recall 降为 3/4、P 保持 1.0 |
| `test_06_multi_condition_duplicate_cannot_mask_missing_condition`（939） | 同化合物复制一个条件记录，删掉另一个条件记录 | 多条件复制不能掩盖缺失条件，正确判为缺记录/不匹配 |
| `test_07_row_order_shuffle_invariance`（949） | 4 个不同随机种子打乱 Helix 行序 | 4 次结果与基线完全一致 |
| `test_08_same_name_different_patent_swap_not_matched`（960） | 跨专利同名化合物互换序列 | 专利身份属于必需字段，跨专利同名记录不误判匹配 |
| `test_09_same_position_different_mod_type_not_equivalent_and_unknowns_not_equivalent`（970） | `mA` vs `fA`（同位异类型）；`(mX)` vs `(mY)`（未知 token）；`mU` vs `(mU)` | 前两者判不等价（正确拦截），`mU` 与 `(mU)` 判语义等价 |
| `test_10_zero_denominator_unestimable_vs_true_zero`（992） | 全空、Helix 空参考非空、全非空但零匹配 | 全空返回“不可估计”字符串；Helix 空时 R/m9=0.0 而 P/F1 不可估计；真零匹配返回 `0.0` |
| `test_11_external_database_fields_excluded_and_classified`（1011） | 4 个外部数据库字段置空/不一致 | 不影响 22 必需字段完整匹配，并在差异归因中正确归入 `not_provided_in_source` |

**P1 方向可靠性测试（2 项，`TestP1DirectionReliability`，第 1032 行起）**：

- `test_01_eight_notation_classes_and_double_reverse_identity`（1033）实测 8 类记法矩阵：

| 记法类别 | 代表输入 | `reliable` | `has_unknown` | 双重方向转换往返一致 |
| --- | --- | --- | --- | --- |
| 普通未修饰记法 | 常规 `mA/mU` 组合 | True | False | 是 |
| 2′-O-Me 括号记法 | `(mU)(mC)` 类 | True | False | 是 |
| 骨架 PS 修饰（`*`） | `mA*sGmU` | True | False | 是 |
| 末端修饰 | `cPrp...` 类 | True | False | 是 |
| 无碱基残基 | `Ab` 类 | True | False | 是 |
| 复杂偶联标签 | `GalNAc-mAmG` | **False** | **True** | 不强行转换（保留原输入） |
| 未知标签混合 | `mXmU` | **False** | **True** | 不强行转换 |
| 未知标签括号混合 | `(mX)mUmA` | **False** | **True** | 不强行转换 |

- `test_02_end_to_end_qc_persistence_export_report_training_exclusion_and_qc_resolve_invariant`（1061）端到端验证 `GalNAc-mAmG`：
  1. 导出 3_5 列为 `""`（留空），`Modifications_AntiSense_strand` 原文仍为 `GalNAc-mAmG`；
  2. 不传 `audit_warnings` 参数直接调 `build_cm_sirnadb_rows` 也会把 QC 幂等写入数据库，重复调用 `qc_issue` 行数不增加；
  3. `export_from_store` 落盘 `<tsv>.export_report.json` 且含 `audit_warnings` 与策略版本 `dir-rel-2026-12-24-v1`，TSV 保持 26 列；
  4. 训练导出不含 `GalNAc-mAmG` 且无该 anti 链行，而同修订方向可靠的正义链正常保留；`raw`/`normalized` 导出仍保留该原文候选；
  5. **人工在网页/数据库解除该 warning QC 后再次导出，3_5 依然留空**（不会伪装已转换）。

### 2. 既有测试夹具变更与唯一收紧断言的专项说明（诚实披露）

本轮新闸门要求“字段级证据真实支撑内容 + confirmed 关系齐全”。既有部分单元测试写于 v0.7.0/v0.7.1，夹具里只建了“无 `field_path` 的通用 OE + 不含序列/数值的文本证据”，或漏建 `compound_measurement` 关系。我们的处理原则是：**不改闸门去迁就旧夹具，而是把旧夹具补成真实合规的数据形态**，并在每一处保留原有业务断言：

| 修改的既有测试文件 | 夹具补强内容 | 原断言是否保留 |
| --- | --- | --- |
| `tests/test_nucleic_core.py` | `test_review_blocked_by_qc_and_release_requires_approval` 的文本文件与 `evidence.raw_text` 改为 `"seed evidence D1 AUGCUU"`（真实包含链序列），链 OE 补 `field_path='raw_sequence'`。 | 全部保留 |
| `tests/test_milestone_b_plus.py` | 新增 `build_seed_raw_text(seq, mod, value)` 与 `add_text_fragment_evidence(...)` 辅助函数；种子原件文件与证据写入真实包含 D1、序列、修饰、实验条件和数值的文本；链 OE 设 `raw_sequence`/`modification_notation`、实验设 `experiment_conditions`、测量设 `raw_value`；补 confirmed `compound_measurement` 关系；`TestReleaseFreeze` 手插的重复 `compound_seqid` 补上 `evidence_id`。 | 全部保留 |
| `tests/test_milestone_b_plus_plus.py` | 第 205 行恢复文件内容与 `bad_key` 原文改用 `build_seed_raw_text()`；多实验多测量测试为每组实验/每条测量建立独立可重放 `.txt` 证据与 `field_path` + confirmed `compound_measurement`（`len(rows)==12` 等全部原断言保留）；`test_verified_duplex_pair_populates_sense_in_formal_export` 给正义链补 `field_path='raw_sequence'` 与 confirmed `compound_seqid`（原导出 1 行断言保留）。 | 除下述 1 处安全收紧外全部保留 |
| `tests/test_bpp_acceptance_remediation.py` | `_run_pipeline` 合成 HTML 中补入 `SENSE_SEQ_D1`、`SENSE_MOD_D1`、`ANTI_SEQ_D1` 字符串，使 `publisher_html_parse` 证据原文真实包含链序列与修饰，以通过字段级内容核验与原文重放。 | 18 项测试断言全部保留 |

**唯一收紧的旧断言（属加强安全要求，非放松）**：`tests/test_milestone_b_plus_plus.py` 中 `test_duplex_pairing_requires_confirmed_evidence_in_formal_export`。
- 原断言：同一修订同时含 anti+sense 链、但没有 confirmed `duplex_pair` 关系时，仍断言正式导出 `1` 行（仅把 Sense 列留空）。
- 现断言：该情形必须在 `evaluate_evidence_gate` 失败（失败项含 `duplex_pair`），正式导出 `rows == []`；同时断言 `raw` 导出仍完整保留这 2 条原始候选（数据未丢）。
- 收紧理由：任务书 P0-1 明确要求封堵“缺双链/实验关系”与“未经明确证据支持的双链关联”进入正式导出；同修订里存在两条未确认配对的链不能当作“已核验双链”发布，否则会把未配对链写入双链表格。原始候选在 `raw` 层完整保留可审，符合“候选与发布隔离”原则。

---

## 六、全量回归、库完整性与交付物读回验证

| 验证项 | 实际命令 / 方法 | 实际运行结果 |
| --- | --- | --- |
| 新增 v0.7.2 对抗测试 | `python -m unittest tests.test_v072_reliability_remediation` | **27 / 27 通过**（0 失败、0 错误、0 跳过） |
| 全量单元测试（最后一次代码改动后完整运行） | `python -m unittest discover -s tests` | **`Ran 332 tests in 102.125s — OK`**（原 305 项 + 新增 27 项；**332 通过 / 0 失败 / 0 错误 / 0 跳过 / 0 未运行**） |
| 既有 B / B+ / B++ 与 B++ 专项 | 包含在上述全量 332 项内（`test_nucleic_core.py`、`test_milestone_b_plus.py`、`test_milestone_b_plus_plus.py`、`test_bpp_acceptance_remediation.py` 等） | 全部随全量通过；B++ 专项 18/18 在补强可重放文本夹具后通过，原 18 项业务断言全保留 |
| 历史 RAG 50 题离线评测 | `python evaluation/eval.py --out .../output/v072/rag50_results.csv` | **整题通过 46/50**（与历史基线完全一致，无回退）：规则路由 `50/50`、文献 BM25 Hit@5 `18/20`、查表 SQL `15/15`、混合 SQL `15/15`、混合 Hit@5 `13/15`、混合全环节 `13/15`；未调用模型 API |
| 新审核发布库完整性 | `output/v072/CN107365771B_D1-D7_审核发布库_v0.7.2_开发模拟非独立人工金标准.sqlite3`（sqlite backup 落盘，无 WAL 残留） | `PRAGMA integrity_check` = **`ok`**，外键违规 **`[]`**；`release=7`、`release_member=7`、`review_event=21`、`revision_history` 含 `source_lineage` |
| 正式导出与证据/闸门报告 | `CN107365771B_D1-D7_CMsiRNAdb导出_v0.7.2.tsv` + `.export_report.json` | 7 行、26 列固定顺序；抑制率 `88/90/90/89/87/91/62`、靶基因 `CTNNB1`；导出报告 JSON 记录策略版本、闸门报告与审计告警字段 |
| 验收工作簿读回 | `Helix_v0.7.2科研数据可靠性专项验收工作簿_CN107365771B.xlsx` | 5 个工作表名称与顺序不变：`Helix提取结果`、`官方参考数据`、`逐字段差异`、`人工审核记录`、`指标与口径说明`；前 4 表结构保持（Sheet 3 为 12 固定列）；Sheet 3 共 49 行非逐字差异；Sheet 4 保持 **42 行空白人工核对行**；**301 个非空数据单元格全部 `number_format='@'` 且读回字符串一致**（`all_data_cells_text_format=True`）；Sheet 5 整改前/后对照完整（整改前 m9=0.0 → 整改后 1.0，整改前数值均填实测值，无前次计算项显示 `—（前次报告未计算）`，无 `None` 空值） |
| 网页界面验证 | `AppTest` 渲染 `render_database_workbench` 与 `render_review_workbench` | 无异常；方向不可靠告警、QC 提示、被闸门排除修订数与导出报告路径均真实渲染 |
| 原交付物未改动核对 | 核对 `Helix_B++专项整改验收工作簿_CN107365771B.xlsx`、`bpp_remediation_reviewed.sqlite3`、`bpp_remediation_cmsirnadb.tsv` 修改时间 | mtime 仍为 `Dec 24 20:40` 与 `Dec 24 20:23`，未被本轮覆盖 |
| 付费 API 与云端 | 全流程本地运行 | 付费 API 调用 0 次、费用 **0 元**；阿里云 ECS（121.43.121.187）与云端数据库未做任何改动 |

---

## 七、是否仍存在未解决的审核绕过路径与剩余技术风险

### 1. 审核绕过路径排查结论

**结论：在本次源码审查与全部对抗测试覆盖范围内，未发现仍可把错误实验关联审核、发布并进入正式/训练导出的已知应用层绕过路径。**

已验证被封堵的路径包括：
1. 公开 API `build_compound_duplex_revision` 跨化合物/跨专利拼接（插入前抛错，无半套残留）；
2. SQL 直插修订 + 伪造 `field_path` + 伪造 confirmed 关系绕过 API（卡在审核闸门与字段证据归属检查）；
3. SQL 强改 `status='approved'` + 伪造 `review_event` 后调正式导出或训练导出（导出侧闸门独立复核，仍返回 0 行）；
4. 把必需测量/序列证据替换成同专利可重放但内容无关的证据、错列/错行证据、或同数值的他列证据（`field_path` + 列头化合物匹配 + 列值 + 坐标一致性多重核验）；
5. 抹掉 OE 的 `field_path` 伪装成通用上下文证据（strict 模式直接报缺失必需字段证据）；
6. 缺 `duplex_pair`/`compound_seqid`/`compound_measurement` 或关系端点跨修订（关系存在性、confirmed 状态、证据非空与端点归属检查）；
7. 通过 `revise_revision` 无历史暗改有效测量值/修饰值（有效值与原始值不同时强制要求 `revision_history` 修订记录或 `source_lineage`）；
8. 旁路入口 `assemble_verified_compound_revision` / `confirm_compound_association` 跨化合物关联（已加同等归属与跨专利守卫）；
9. 空审核人（`reviewer=""` 或纯空白）审核（`store.review` 与闸门双重非空校验）；
10. 不可靠方向转换借“解除 QC”混入 3_5 列（解除 warning QC 后 3_5 仍强制留空）。

**边界声明**：这不是数学意义上的形式化证明。拥有服务器文件系统写权限、可以直接修改 Python 源码或删除 SQLite 触发器的本机超级用户，不受应用层闸门约束；数据库不可变触发器只防常规 SQL UPDATE，不防恶意重建表。上述结论限定于“不修改系统代码的前提下，通过正常 API、公开函数参数或业务表 SQL 写入尝试让错误科研数据过审导出”的威胁模型。

### 2. 剩余技术风险（如实列出，未隐瞒）

1. **实验条件文本证据的内容粒度限制**：真实库中现有 `experiment_conditions` OE 绑定的是表 4 行文本（如 `CTNNB1 | 88 | 90 | ...`），行内并不包含 `HeLa`、`100nM`、`48h` 字样。为避免误伤真实干净数据，闸门目前对这些条件证据做“存在性 + 同专利 + 可重放”核验，**未对 `HeLa`/`100nM` 等条件文本做硬子串强校验**。因此若攻击者把 `Cell_Type`/`Concentration` 改成另一个也能找到同专利条件证据的值，单靠条件 OE 原文子串无法直接识别；当前主要靠 `revise_revision` 修订历史核验、评测器跨字段一致性/参考比对和人工审核拦截。后续若要把条件文本也纳入强内容核验，需要先把条件段落/表头级证据单独抽取绑定。
2. **正式导出每化合物只展示最高 `revision_no` 修订**：`build_cm_sirnadb_rows` 按化合物取 `MAX(revision_no)`。本轮已保证**单次干净组装默认保留同化合物全部合法非重复实验**；但如果之后有人为同一化合物合法地新建了一个只包含部分实验条件的更高 `revision_no` 修订，正式导出的这一行只展示该最高修订内的实验（旧修订、历史 `release` 冻结快照和 `source_lineage` 仍完整保存在库内可回溯，不会丢库，但不会自动并排显示在最新一行里）。若课题组希望“跨所有历史修订合并全部条件导出”，需另定合并口径。
3. **修饰词典与方向规则版本依赖**：方向可靠性判定与 `mU`/`(mU)` 等语义等价判断依赖当前修饰词典版本（策略已用 `dir-rel-2026-12-24-v1` 固定并写入导出报告）。未来扩充词典后，部分曾被标为“不可靠/未知”的记法可能变为可解析，需重跑提取或显式重评 QC，不能静默改写已冻结的 `release`。
4. **4 个外部字段与 3 类格式差异仍待负责人拍板**：`ID`/`Authorization_status`/`Accession_number`/`Gene_ID` 原文未提供（28 格留空或内部 ID）；`mU` 不加括号、`88` 整数、`HeLa` 大写 A 等 21 格保持专利原文写法。本轮按任务书要求未为追求逐字一致去改原文写法，严格 26 列字符串全等仍为 `0/7`（9 项语义口径核心指标为 1.0）。
5. **独立人工验收仍未完成**：本轮 7 条 `release` 是开发 Agent 模拟复核生成，数据库文件名已显式标注 `开发模拟非独立人工金标准`，不可直接当作训练金标准或正式对外发布数据集；独立人工金标准仍为 **0 条**。
6. **冻结独立留出集未改善也未调参**：`CN112020556A` 序列召回 0%、实验覆盖 0% 保持原状，相关比率分母为 0 的指标仍显示“不可估计”，本轮未扩专利覆盖率专项。

---

## 八、交付物清单与复现说明

所有大型二进制与运行时产物均按规范放在仓库外 `output/` 目录（不进 Git，不含密钥）：

| 产物 | 绝对路径 | 说明 |
| --- | --- | --- |
| v0.7.2 验收工作簿 | `E:\云端RAG智能体系统\output\Helix_v0.7.2科研数据可靠性专项验收工作簿_CN107365771B.xlsx` | 5 表文本格式，42 行人工审核空白行；SHA-256 `06cb99ed391f0bc76d3a10e3e9744186bd95d23ad12cd10d153ecdbdc857cd14` |
| 审核发布库（模拟） | `E:\云端RAG智能体系统\output\v072\CN107365771B_D1-D7_审核发布库_v0.7.2_开发模拟非独立人工金标准.sqlite3` | 7 个 released 修订，integrity `ok` |
| 正式 TSV 与导出报告 | `E:\云端RAG智能体系统\output\v072\CN107365771B_D1-D7_CMsiRNAdb导出_v0.7.2.tsv`（及 `.export_report.json`） | 26 列 7 行干净导出 |
| 篡改矩阵 | `E:\云端RAG智能体系统\output\v072\CN107365771B_完整科研记录评测篡改矩阵_v0.7.2.md`（及 `.json`） | 32 项注入前后完整指标对照 |
| 干净流水线与工作簿摘要 | `E:\云端RAG智能体系统\output\v072\v072_clean_pipeline_and_workbook_summary.json` | 含 7 化合物闸门/QC/审核/release 明细与库完整性 |
| 攻击链前后对照脚本与原始输出 | `E:\云端RAG智能体系统\output\v072_work\run_verification.py`、`results_v071.json`、`results_v072.json` | 同脚本对 v0.7.1（`v071_src`）与 v0.7.2 各跑一遍 |
| 历史 RAG 50 题结果 | `E:\云端RAG智能体系统\output\v072\rag50_results.csv` | 46/50 |

**复现注意事项**：在独立目录运行涉及 OCR 证据重放的脚本（如 `run_verification.py`、`build_v072_artifacts.py`）时，除 `HELIX_CODE_ROOT` 外，必须显式设置：
`HELIX_OCR_PYTHON=E:/云端RAG智能体系统/output/ocr-venv/Scripts/python.exe` 和 `HELIX_OCR_CACHE=E:/云端RAG智能体系统/output/milestone-b-runtime/ocr_cache`，否则相对路径找不到 OCR 解释器会报 `reextract_failed: OCR python missing`。

---

## 九、暂停等待事项

按任务书要求，v0.7.2 发布后**立即暂停**，等待负责人独立验收：
1. 请负责人独立复跑 `tests/test_v072_reliability_remediation.py`（27 项）与全量测试（332 项），复核本报告第三、四节的前后可复现证据；
2. 请负责人在新版工作簿 `人工审核记录` 工作表（或网页审核工作台）独立填写 D1–D7 的人工核对结论（本轮模拟审核不计入独立人工金标准）；
3. 请负责人确认剩余 4 个原文未提供外部字段的处理方式、3 类原文格式写法是否保留，以及第 7.2 节剩余技术风险是否可接受；
4. 在负责人批准前，不进入里程碑 C、不修改云端生产环境、不动冻结留出集。
