# Nucleo L-Expansion 专项验收报告

- 生成时间（UTC）：2026-12-26T12:11:14+00:00
- 定位：**独立分支工程检查点**，非生产发布、非人工科研金标准认证

## A. 项目真实状态

| 项 | 实测 |
|---|---|
| 当前分支 | `feature/literature-expansion` |
| Git 提交 | 随本验收提交入库（报告生成于 `92c8025`） |
| 工作树状态 | 本报告与全部专项产物随同一提交入库；入库后工作树干净 |
| 是否修改 main | 否（`main` 保持 `92c8025`；本分支从该提交切出） |
| 与其他专项关系 | 未合并 A-Expansion / UI 品牌重塑 / BR 标注分支；未改 `data/`、`output/phase7.1-pilot/`、`system_logs.db`、`chroma_db/` 与云端生产 |

## B. 文献资产变化

| 指标 | L0 审计基线 | 当前实测 |
|---:|---:|---:|
| 唯一作品（works） | 8 | 548 |
| 真实全文原件 | 6 | 548 |
| 活动全文 / 切片 | 6 / 324 | 548 / 48762 |
| 仅摘要记录 | 484 | 2396 |
| 证据锚点重放 | 324/324 | 48762/48762（失败 0） |
| 重复标识/题名对 | 5 | 0（按 work_key/version_key 唯一约束去重） |
| 文献相关存储 | 13.20 MiB | 1992.08 MiB |

- 高相关性题录（去重、score≥0.35）：**3439** 条；候选状态分布：`{"abstract_only": 2396, "fulltext_candidate": 570, "indexed": 548, "metadata_only": 14, "quarantined": 110}`
- 版本 / 解析产物 / 证据锚点总数：548 / 548 / 128942
- 研究方向分布（多标签，不重复计入唯一文献）：`{"D1 siRNA效率预测与设计": 1762, "D2 化学修饰与构效关系": 1058, "D3 脱靶与安全性": 968, "D4 RNAi基础机制": 1648, "D5 递送与GalNAc": 1392, "D6 数据集与Benchmark": 287, "D7 相关AI方法": 107}`
- 发表年份分布：`{"2003": 1, "2004": 1, "2006": 9, "2007": 6, "2008": 10, "2009": 8, "2010": 11, "2011": 19, "2012": 31, "2013": 18, "2014": 30, "2015": 49, "2016": 44, "2017": 40, "2018": 60, "2019": 60, "2020": 99, "2021": 184, "2022": 288, "2023": 306, "2024": 419, "2025": 635, "2026": 1088, "2027": 22}`
- 批量检查点：cycles=12，目标=500，已登记原件=548，活动发布成员=548，stop_reason=`未停止`

## C. 科研质量

| 项 | 实测 |
|---|---:|
| 来源真实性 | Europe PMC REST（元数据）+ NCBI PMC efetch JATS（全文主通道）+ Europe PMC fullTextXML（回退）；P1 OpenAlex/Crossref/Unpaywall 仅元数据发现；逐条结构化日志记录 `endpoint` |
| 授权准入 | CC BY / CC0 且通过 `verify_artifact`（元数据许可、JATS 许可、XML DOI/PMID/PMCID 身份与结构） |
| 许可分布 | CC BY: 546; CC0: 2 |
| 原件 SHA-256 哈希覆盖 | 548/548（逐件读回重算 SHA-256 与字节数） |
| 活动发布证据重放 | 48762/48762（失败 0） |
| 随机抽样原文核查 | 见 `LITERATURE_QUALITY_REPORT.md` |

未解决的科研数据问题：
- 核心种子中 Huesken 2005（`10.1038/nbt1118`）无 PMC OA；CMsiRNAdb 论文与 FENNEC 预印本为 CC BY-NC-ND，均按授权规则排除全文；详见 `CORE_SEED_VERIFICATION.json`。
- 任务失败/隔离原因统计（含早期修复前的历史记录）：`[{"reason": "verify_failed:JATS license absent, unsupported or conflicting", "n": 110}, {"reason": "download_failed", "n": 79}, {"reason": "parse_failed:KeyError:'identity'", "n": 10}, {"reason": "parse_failed:AttributeError:'xml.etree.ElementTree.Element' object has no attribute 'decode'", "n": 10}, {"reason": "store_error:ProgrammingError:SQLite objects created in a thread can only be used in that same thread. The object was created in t", "n": 9}, {"reason": "store_error:ProgrammingError", "n": 9}]`。其中 `parse_failed:KeyError:'identity'`、`replay_jats` 参数错误与 SQLite 跨线程错误属于早期已修复缺陷的留存记录；当前剩余失败主要是 JATS 未声明合规许可（严格闸门隔离）与 Europe PMC 全文接口超时/HTTP 500/502，均保留在 `task_items` 可 bounded retry，未进入正式索引。
- 本轮未建立独立人工确认的科研金标准。

## D. RAG 性能

- 历史基线：全量自动化测试 431 通过；历史 RAG `46/50`。
- 最终复跑：全量自动化测试 **443/443 通过**（431 基线 + 8 项 L-Expansion 单元测试 + 4 项 Literature Hub 测试）；`python evaluation/eval.py` = **46/50**，无退化。
- 新增评测集：`lex-bench-v1` 共 200 题（`programmatic_auto`，`human_confirmed=False`）。
- 默认策略 `hybrid`：Recall@5/10 = 0.1686/0.2743，证据召回 0.2743，引用正确率 0.8114，无答案拒答率 1.0000，P50/P95 = 1324.6/3711.9 ms。
- 五策略消融详见 `RETRIEVAL_ABLATION_REPORT.md`；全部策略付费 API 成本 ¥0。
- 基线检索延迟：FTS P50/P95 = 56.4084/75.8337 ms；Hybrid P50/P95 = 130.222/272.6263 ms。

## E. 前端功能

- Literature Hub 通过 `HELIX_LITERATURE_HUB=1` 与 `HELIX_LITERATURE_ROOT` 显式开启；五个子页签：文献总览、文献列表、文献详情、采集任务、检索试验。
- 所有统计来自真实后端 SQLite；证据重放指标来自 `release_replays` 持久化记录，无硬编码演示数字。
- 采集任务支持暂停、恢复、失败重试、取消；长任务在独立进程执行，不阻塞科研问答。
- 主题沿用当前主线浅色默认主题与组件，不重复执行全局品牌重塑；Nucleo 浅色/深色双主题属于尚未合并 main 的独立 `feature/ui-rebranding` 分支，本分支不宣称深色主题验收。
- 真实 Chrome 1440×900 截图留档：`hub_light.png`（总览）、`hub_list.png`（列表）、`hub_detail.png`（详情）、`hub_tasks.png`（采集任务）；控制台 0 错误。AppTest 验证文献中心与原有页签共存、无异常。
- 原有科研对话、专利上传/OCR/审核、SQL、证据展示路径未改动，全量回归通过。

## F. 自动更新能力

- 增量更新：`incremental.py` 支持 Dry-run、单次最大新增、时间与请求预算、并发限制、前后快照、报告落盘与回滚；开发与验收期间**未启用生产定时任务**。
- 幂等性：两次相同 `since` 的 Dry-run 均发现 1 条、去重新增 0 条，候选与活动发布不变（`dry_run_idempotent=True`）；已登记原件通过本地 SHA-256 复用，不重复下载。
- 受控单次正式运行（`docs/l-expansion/L6_VERIFICATION.json`）：发现 1 条、去重新增 0 条；尝试上限 3 件全文，均因 JATS 未声明合规许可被严格闸门隔离，新增全文 0，活动发布保持不变，未造成退化。
- 断点恢复：`manifests/batch_checkpoint.json` 记录 cycles、artifacts、active_members、active_chunks、budget 与 stop_reason；`--retry-failed` 有界重试失败项。
- 回滚：`LStore.rollback(gen)` 仅切换 head，不删除原件与历史证据；实测回滚至 `34e9fbeb447b4acc9b371732f9d5dcc0` 后证据重放 48762/48762 成功，随后恢复活动 head。

## G. 已知不足

1. 全文目标 500 篇：**已达成**（当前 548 篇，缺口 0 篇），未使用低相关、重复、虚构文献或摘要冒充全文凑数；但核心种子中 Huesken 2005、CMsiRNAdb 与 FENNEC 预印本因授权限制未纳入全文。
2. 高相关题录目标 3,000～5,000 篇：**已达成**（当前 3439 条，缺口 0 条）。
3. 检索质量未达理想水平：中文问句与英文 JATS 全文的词汇鸿沟导致精确切片召回偏低；未调用付费语义模型，不通过降低标准制造达标。
4. 200 题评测集为程序自动构建，未经独立人工原文核查与确认，不能作为正式科研性能认证。
5. 未覆盖大模型生成式答案正确性评测；无答案题以 distinctive 锚点与唯一标识符缺证为准，非语义级拒答证明。
6. 付费 API 调用 0 次、费用 ¥0；云端生产未改，未合并 main，未发布正式版本，未自动进入下一轮 2,000 篇扩充。
