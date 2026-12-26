# L-Expansion 采集、解析与索引架构

## 1. 设计原则

1. **隔离**：专项数据落在仓库外私有目录 `../output/l-expansion/`，不改动 `output/phase7.1-pilot/`（现有 6 篇 hybrid 发布）、`system_logs.db`、`data/literature/`、云端生产与其他专项分支。
2. **复用**：复用 `literature.europe_pmc`（身份与许可校验）、`literature.evidence` / `literature.jats`（JATS 节点锚点与重放）、`literature.passages`（章节/段落/表格切片）、`literature.local_vectors`（离线确定性词项哈希向量）。
3. **可重放**：每条正式入库证据保存 `work_id / version_id / artifact_id / parse_id / anchor_id`、JATS 稳定节点路径与 XML ID、0 起算 Unicode 半开区间、原文 SHA-256、解析器与切片配置版本。发布前对当次全部切片执行原件重放，失败即回滚至上一代发布。
4. **状态分离**：文献生命周期、许可状态、解析完整性、证据核查状态、人工审核状态分别存储，不混为一字段。

## 2. 模块与数据流

```
P0/P1 Adapter (sources.py)
   │  HttpClient (reliability.py): 限流 / 指数退避 / 超时 / 有限重试 / 熔断 / 磁盘缓存 / 预算 / JSONL 日志
   ▼
discover / discover_broad (pipeline.py) ──► candidates 表（题录、摘要、评分、方向、筛选理由、检查点）
   │  taxonomy.py: 22 主题检索式 + 3 宽口径游标查询 + 分层规则筛选
   ▼
acquire (pipeline.py): NCBI PMC efetch JATS 主通道 + Europe PMC fullTextXML 回退；
   并发仅下载原件；主线程登记、核验、解析、锚点校验
   │  LStore.register_fulltext: normalize_license + verify_artifact + 原件 SHA-256 + 许可决策
   │  JatsParser + passages: 章节/段落/表格独立切片与父子证据范围
   ▼
parse_products（不可变解析产物） ──► publish_pending / LStore.publish
   │  每代发布生成 FTS5 表 fts_<gen> + chunks 表 + 清单 SHA-256 + head 指针
   │  replay_all: 按原件缓存 XML 根节点，逐条校验全部证据区间
   ▼
Retriever (retrieval.py): BM25 / 本地向量 / RRF / 重排 / 层级 / 多文档 / 元数据过滤
   ▼
Literature Hub (hub.py + hub_ui.py) / 增量更新 (incremental.py) / 200 题评测 (evaluation/l_expansion_benchmark.py)
```

## 3. 文献身份与去重

`identity.py` 以 DOI → PMID → PMCID → 标准化题名哈希的顺序构造 `work_key`；同一作品的不同来源与版本归入 `works → versions → identifiers`，按 `(version_id, format, source_url, sha256)` 识别原件。重复来源不重复计入唯一文献；预印本与正式发表版本保留关联，不覆盖历史引用。

## 4. 授权与证据闸门

- 仅接收 `normalize_license` 判定为 CC BY（2.0–4.0）或 CC0 1.0，且 JATS `<permissions><license>` 与 Europe PMC 元数据声明一致、XML 内 identifiers 与元数据一致的原件；NCBI `efetch` 返回 `<pmc-articleset>` 时先解包 `<article>`，不修改任何节点与文本，再走同一核验与锚定流程。
- `HttpClient` 默认 `min_interval=0.35` 秒/主机，遵守 NCBI E-utilities 匿名 3 req/s 限制；`pipeline.jsonl` 逐条记录实际 `endpoint`。
- 原件按 SHA-256 落盘，权限决策记录 `local_parse / local_index / local_read / local_replay / web_display` 允许，`external_embedding / external_llm / qa_log / file_download / export` 拒绝。
- 许可不明、CC BY-NC-ND、扫描 PDF、JATS 缺许可或身份冲突者保持 `quarantined`，不进入全文索引。
- 发布清单绑定 `head` 指针与 SHA-256；回滚仅切换指针，不删除原件与历史证据。

## 5. 检查点与幂等

- 发现阶段保存每个主题的 `cursorMark` 到 `tasks.checkpoint_json`；中断后从断点继续，不重复翻页。
- 获取阶段逐候选写入 `task_items`（状态、尝试次数、失败原因、可重试标记）。
- 已登记原件在后续批次直接复用本地 SHA-256 文件，不重复下载；同一批次重跑幂等。
- 批量驱动 `scripts/l_expansion_batch.py` 将检查点写入 `manifests/batch_checkpoint.json`，记录真实累计全文数、切片数、预算与失败原因。

## 6. 检索策略与消融

保留原有 BM25/FTS、向量、Hybrid、Router、SQL 与拒答路径不变。L-Expansion 独立实现 5 种策略并在同一快照、同一题集、同一评分规则下消融：`bm25_only`、`dense_only`（本地词项哈希向量）、`hybrid`（RRF）、`hybrid_reranker`（本地词项覆盖与章节权重重排）、`hybrid_hierarchical`（先选论文再在文内检索）。默认策略由真实评测结果决定，不预设某种技术更优。
