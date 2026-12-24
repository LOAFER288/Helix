# Helix v0.7.3 科研数据审核、发布与版本一致性专项整改报告

- 基准版本：`v0.7.2`（`f74a3ed762ff165a6d7bb2eb65186234ca0e4c71`）
- 本轮范围：仅修复科研数据审核、发布与版本一致性的根本性问题，并完成实验条件字段级证据链；不涉及里程碑 C、生产服务器、付费 API、官方参考库回填或历史冻结留出集调参。
- 独立人工金标准：**0 条**。本轮差量审核与发布均为开发 Agent 模拟审核（`dev_simulated_reviewer_not_independent_human`），不得称为独立人工核验。

## 1. 根本问题与整改设计

### 1.1 P0：审核绑定的是「审核记录 ID」，不是「审核确定的科研数据内容」

`v0.7.2` 已具备字段级证据闸门与 `release_member.frozen_json` 冻结包，但 `review_event` 只记录审核主体与时间；`create_release` 与正式/训练导出只查询 `status IN ('approved','published')` 并运行证据闸门。具有本地数据库写权限时，在审核之后修改有效字段（抑制率、浓度、细胞系、时间、修饰记法），证据闸门与审核事件仍放行，正式与训练导出读取实时数据。

**v0.7.3 整改**：新增 `nucleic/content_hash.py`，建立版本化科研内容清单 `sci-manifest-v1` 与确定性 SHA-256 哈希，把审核从「审核记录 ID」升级为「审核确定的科研数据内容版本」：

- 覆盖：专利与化合物身份、正反义链角色/序列/原始与有效修饰记法/方向、修饰注释、靶基因与转录本、实验条件、测量指标/原始值与有效值/单位/误差、实体关系、字段级 `observation_evidence` 与 `scope_json`、来源版本与原件 SHA-256、解析规则/字典/方向策略版本。
- 明确排除：审核状态、审核人、QC、评级、时间戳、日志、导出次数、界面状态；哈希采用键排序 + 集合排序 + 内容派生实体键，JSON 键顺序、查询行顺序、证据绑定顺序、无关日志与导出次数不影响哈希；重复测量保留为独立元素。
- `nucleic/db.py` 迁移 `v5`：增量添加 `review_event.content_hash/content_manifest_version`、`release.content_hash`、`release_member.content_hash`、`observation_evidence.scope_json`，新增 `training_dataset` 与 `source_revocation` 表；不修改、不伪造历史审核事件与历史发布记录。
- `Store.review(approve)` 在同一事务内计算并写入审核内容哈希；`Store.create_release()` 在同一 SQLite 事务内执行证据闸门（含最新审核绑定哈希校验）、重算内容哈希、冻结 `frozen_json` 与逐成员/整包哈希并更新发布状态；`evaluate_evidence_gate()` 对最新审核通过事件强制校验 `content_hash` 与当前科研内容一致。
- 旧库无绑定哈希时保守判 `review_content_binding_missing:legacy_approval_requires_rereview`，历史记录保留，允许退回 `pending_review` 重新审核后发布新版本，不自动把未验证历史数据提升为可信。

### 1.2 P0：正式发布与训练导出不可复现

不新建发布系统，复用 `create_release()` 的冻结快照。新增 `nucleic/frozen_view.py`：按 `release_tag` 校验 `frozen_json` 的 `bundle_sha256`、科研内容哈希、审核绑定、当前来源授权与原件哈希，再在内存中按同一表结构重建只读连接，使导出 SQL 规则与实时路径完全一致但不混入实时数据。

- `published`：必须显式指定 `release_tag`，禁止静默选择历史版本；只从校验通过的冻结快照读取；实时数据漂移记为 `anomalies` 而不污染冻结导出；发布后授权撤回通过不可变原件登记的 `source_revocation` 审计事件阻断导出。
- `approved`：读取当前已审核修订，逐条校验证据闸门与审核内容哈希，未重新审核的变化不得进入导出。
- `training`：指定 `release_tag` 时由冻结版本生成；未指定时仅取通过哈希绑定的当前已审核修订；登记 `training_dataset` 版本清单（数据集标签、来源发布版本、内容哈希、导出规则版本 `export-rules-v0.7.3`、行数、行级摘要与文件 SHA-256），数据变化产生新版本。
- `raw`：保留未审核候选，`data_grade=raw_candidates_not_reviewed`，与正式科研数据及训练集明确区分，不删除原始信息。
- 网页工作台导出区增加发布版本选择器、数据性质、异常告警与训练集版本展示；审核台准入检查 JSON 直接展示内容哈希与绑定状态。

### 1.3 实验条件字段级证据完善

新增 `nucleic/condition_evidence.py`（策略 `cond-evidence-v0.7.3`）：以 CN107365771B 为例，把 PDF 第 9 页 [0080] HeLa、[0082] 终浓度 100nM、第 10 页 [0084]/[0086] 转染 48h 按 `cell_line_raw`/`concentration_raw`/`time_raw` 字段独立绑定，靶基因绑定表 4 行与实施例文字，测量值绑定表 4 具体单元格；`scope_json` 明确记录同实施例 2 适用范围 `[0075]–[0100]` 与表 4 各化合物列继承依据，并同步锚定测量证据范围。`association_guard.verify_experiment_ownership_and_evidence` 在严格模式下逐字段核对原文支撑与同实验组范围，拒绝同篇专利其他实验条件（如 [0122] 成套 siRNA 100nM、[0140] SOD1/MYC 实验）的复用；原文提供但无法可靠定位的条件保持缺失并进入人工审核。

## 2. 已实现 / 已测试 / 已真实样本验证 / 尚未验证

| 类别 | 内容 |
| --- | --- |
| 已实现 | 科研内容清单与确定性哈希、审核/发布哈希绑定、迁移 v5、冻结快照只读视图、四级导出路径与训练集版本清单、来源撤回审计、字段级条件证据与范围核验、网页版本选择与告警展示 |
| 已测试 | `tests/test_v073_version_consistency.py` 新增 22 项对抗测试（A 11 项、B 4 项、C 1 项、D 6 项）；全量 `unittest discover` 354 项（332 基线 + 22 新增，含 v0.7.2 全部 27 项对抗回归）通过；历史 RAG 50 题 46/50 |
| 已真实样本验证 | 在 `v0.7.2` 审核发布库独立副本上完成迁移、14 个实验条件字段级证据补齐、7 个修订重新审核绑定、两个发布版本独立导出、5 项有效字段注入前后对照、合法修订双版本、授权撤回阻断、数据库完整性检查 |
| 已独立人工核验 | **0 条**；无负责人独立填写的人工审核结论 |
| 尚未验证 | 负责人独立验收与独立复跑；非 CN107365771B 专利的条件证据自动抽取覆盖率；多发布版本的网页端跨版本切换实测；云端生产环境（本轮未改） |

## 3. 真实样本前后对照（CN107365771B，独立副本）

源库：`output/v072/CN107365771B_D1-D7_审核发布库_v0.7.2_开发模拟非独立人工金标准.sqlite3`（只读复制，原库未改）。验证脚本：`output/v073_work/run_verification.py`，完整数值见 `output/v073_work/v073_verification_summary.json`。

### 3.1 迁移与旧版保守兼容

- `init_db` 从 schema v4 迁移至 v5；`integrity_check=ok`、外键违规 0；历史 21 条审核事件、7 条发布成员完整保留。
- 迁移后未重审时，旧审核闸门失败项：`condition_field_evidence_missing:cell_line_raw:HeLa`、`concentration_raw:100nM`、`time_raw:48h`、`review_content_binding_missing:legacy_approval_requires_rereview`。历史数据未被自动提升为可信。

### 3.2 条件字段级证据补齐与重新审核

- 14 个实验补齐 `cell_line_raw`/`concentration_raw`/`time_raw` 字段级证据，靶基因字段证据同步锚定实施例 2 范围；段落证据 [0080]/[0082]/[0084]/[0086] 与表 4 单元格分开绑定，非整页关键词匹配。
- 7 个修订重新审核后写入内容哈希绑定，`v073_rel_1` 冻结 7 个成员并导出 7 行：D1–D7 抑制率 88/90/90/89/87/91/62，全部 `HeLa`、`100nM`、`48h`、`CTNNB1`。

### 3.3 五项有效字段错误注入前后对照

在独立副本 `output/v073_work/v073_attack_copy.sqlite3` 注入：D1 有效抑制率 88→90、浓度 100nM→999nM、细胞 HeLa→WRONG_CELL、时间 48h→99h、正义链有效修饰记法 mC 开头→fC 开头；不改源码、原始证据、触发器与审核事件。

| 项目 | v0.7.2 整改前（独立验收实证） | v0.7.3 整改后实测 |
| --- | --- | --- |
| 证据闸门 | `gate True []`，放行 | `gate False`：`condition_field_evidence_missing:cell_line_raw:WRONG_CELL`、`concentration_raw:999nM`、`time_raw:99h`、`review_content_hash_mismatch:approved=1143dfff3f9cec85,current=ef9e2e1ee0428238` |
| approved 正式导出 | 实际导出 D1=90、999nM | 污染 D1 **0 行**；其余 6 条干净记录 6 行 |
| training 训练导出 | D1 [('90','999nM',...)] | 污染 D1 **0 行**；其余 6 条干净记录 6 行 |
| 按 `v073_rel_1` 导出 | 快照为 88/100nM，但正式导出读实时库 | 仍为 D1=88、100nM、HeLa、48h；SHA-256 与注入前完全一致 `09b693fd80397668…` |
| 数据状态异常 | 无记录 | 检出 `live_scientific_content_diverged_from_frozen_release` |
| 发布后授权撤回 | 历史快照存在即忽略 | `source_revocation` 审计事件登记后阻断，抛 `authorization revoked` |

### 3.4 合法科研修订与双版本可复现导出

- 通过 `Store.revise_revision` 将 D1 抑制率 88→89，保留原值与修订理由；新修订 `#44` 未经审核时正式/训练导出均不含该修订。
- 人工模拟复核并留痕解除修订后 QC，重新审核并发布 `v073_rel_2`；按 `release_tag` 导出：`v073_rel_1` D1=88，`v073_rel_2` D1=89，两个版本独立可回溯。
- 训练集版本清单：`ds-v073_rel_1-11e597193c19`，内容哈希 `11e597193c19965cad01002aae502d552a547dbd2554df54b487fc00f93f38cb`，规则 `export-rules-v0.7.3`，7 行，含逐行摘要与文件 SHA-256。

## 4. 交付物

- 源码：`nucleic/content_hash.py`、`nucleic/frozen_view.py`、`nucleic/condition_evidence.py`（新增）；`db.py`、`store.py`、`evidence_gate.py`、`association_guard.py`、`io_excel.py`、`qc.py`、`workbench.py`（修改）。
- 测试：`tests/test_v073_version_consistency.py`（新增 22 项）。
- 正式导出样例：`output/v073_work/CN107365771B_D1-D7_CMsiRNAdb导出_v0.7.3_rel1.tsv`、`..._rel2.tsv`（含 `.export_report.json`）。
- 训练集版本清单：`output/v073_work/v073_verification_summary.json` 中的 `release_1_training_dataset` 与数据库 `training_dataset` 表。
- 审计报告：`output/v073_work/v073_verification_summary.json`。
- 人工验收工作簿：`output/Helix_v0.7.3科研数据审核与版本一致性验收工作簿_CN107365771B.xlsx`（保留 v0.7.2 五表原样 + 追加第 6 表「v0.7.3版本一致性核验」；人工审核记录 42 行结论栏保持空白；旧文件未覆盖）。

## 5. 尚存问题与评测边界

1. 独立人工金标准仍为 0 条；本轮审核为开发 Agent 模拟审核，报告中的正确值均来自已有 PDF 证据与官方参考库对照，不代表负责人独立核对结论。
2. 条件字段级证据与同实施例范围规则已在 CN107365771B 真实样本上验证；其他专利的自动定位覆盖率尚未验证，原文明确提供但未能可靠定位的条件应保持缺失并提示人工审核。
3. 本轮测试是本地数据库写权限下的数据一致性对抗，不代表已证实普通网页用户存在远程攻击路径。
4. 保留评测边界：严格 26 列全字符串相等仍受 4 个原文未提供外部字段（`ID`/`Authorization_status`/`Accession_number`/`Gene_ID`）与 3 类格式等价变体影响；本次不调整评测口径，也不使用官方参考库回填答案。
5. 冻结快照与审核哈希绑定保证「审核确定的版本」不被未审修改污染，但不能替代对原始 PDF 语义的人工判断；授权撤回需通过 `source_revocation` 审计事件登记，直接修改不可变 `source_version` 会被数据库触发器拒绝。

## 6. 验收清单（待负责人独立执行）

- 复跑 `python -m unittest discover -s tests`（354 项）和 `python evaluation/eval.py`（46/50）；
- 复跑 `python ../output/v073_work/run_verification.py`（在 `my_agent` 目录执行），核对两项发布版本导出 SHA-256 与 5 项注入前后对照；
- 在新版 Excel「人工审核记录」表或网页审核台独立填写核对结论；
- 确认条件字段级证据粒度、4 个原文未提供外部字段留空与 3 类格式差异是否可接受。

负责人批准前不进里程碑 C、不改云端生产环境、不调用付费模型 API。
