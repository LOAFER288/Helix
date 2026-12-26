# Nucleo L-Expansion 专项执行计划

- 专项名称：L-Expansion — Literature Expansion & Continuous Ingestion
- 分支：`feature/literature-expansion`（起点 `main 92c8025`，不合并 main）
- 目标：在保护现有科研功能、数据资产、证据体系与测试基线的前提下，将文献知识库升级为规模化、可追溯、可增量更新的科研知识库。

## 0. 真实起点（L0 实测，见 `L0_KNOWLEDGE_BASE_AUDIT.md`）

| 项目 | 实测 |
|---|---:|
| 唯一全文（已解析发布） | 6 篇 |
| 仅摘要（PubMed） | 484 篇 |
| 唯一文献合计（去重后） | 490 篇 |
| 活动发布切片 / 证据重放 | 324 / 324（100%） |
| 全量自动化 / 历史 RAG | 431/431、46/50 |
| 全文检索 P50 / P95 | BM25 56.4 / 75.8 ms；Hybrid 130.2 / 272.6 ms |
| 付费 API 成本 | 0 元 |

与历史 A-Expansion 报告中的 109 篇、10,904 切片不一致：该分支未合并，本专项以其真实代码为参考而不认定其为当前仓库状态。

## 1. 架构与隔离

1. **不改动** `output/phase7.1-pilot/`（现有 6 篇 hybrid 活动发布）、`system_logs.db`、`data/literature/`、`chroma_db/` 或云端生产；现有 431 项测试和 46/50 评测作为回归基线。
2. 新建隔离私有目录 `../output/l-expansion/`（不入 Git），承载专项 SQLite 目录库、原件、解析产物、FTS5/本地向量索引、缓存、检查点与日志。
3. 复用既有经过验证的原语：
   - `literature.europe_pmc`：JATS 身份核验、许可规范化与原件校验；
   - `literature.evidence` / `literature.jats`：节点路径 + 字符区间锚点、JATS 章节/表格解析与重放；
   - `literature.passages`：章节/段落/表格感知切片；
   - `literature.local_vectors`：离线确定性词项哈希向量（1024 维），不产生付费 Embedding 费用。
4. Adapter 层解耦：P0 Europe PMC、PubMed E-utilities；P1 OpenAlex、Crossref、Unpaywall（元数据与引用发现，不作为全文来源）；Semantic Scholar 无密钥返回 429，暂不接入。
5. 状态维度分离：生命周期状态（discovered→metadata_only→abstract_only→fulltext_available→downloaded→parsed→indexed→verified / quarantined / failed）、全文访问权限、解析完整性、证据核查状态、人工审核状态分别记录。

## 2. 阶段与质量门槛

| 阶段 | 内容 | 通过门槛 |
|---|---|---|
| L0 | 审计与基线 | 已完成：431/431、46/50、324/324 重放 |
| L1 | 多源 Adapter、限流/退避/缓存/断点、许可记录 | 真实查询、幂等、缓存与断点可复现 |
| L2 | 7 方向分类、主题词库、核心种子核实、分层筛选、身份去重 | 无重复计入；种子逐篇核实真实题名/DOI/全文 |
| L3 | Pilot ~150 → Batch A ~250 → Batch B ~500 真实全文 | 每批：原件哈希 100%、解析/索引/证据重放 100%、无摘要冒充全文 |
| L4 | 元数据过滤、Hybrid+RRF、重排、层级/多文档检索与消融 | 同快照同题集对比，不预设最优 |
| L5 | Literature Hub（总览/列表/详情/任务管理） | 真实后端数据，浅/深主题，原有功能回归 |
| L6 | 增量更新、Dry-run、预算、回滚、幂等 | 二次运行无重复新增，可回滚 |
| L7 | 200 题评测集、分项报告、验收报告 | 历史不退化、证据锚点重放 100%、无虚构 |

## 3. 资源与授权边界

- 仅获取 Europe PMC 明确声明 CC BY / CC0 并通过 JATS 内许可与实际字节双重校验的开放全文；不绕过付费墙、不下载许可不明全文。
- 全文请求限流、超时、指数退避、有限重试、失败隔离；元数据响应缓存到磁盘。
- 计算使用本地哈希向量与规则筛选；不调用付费 LLM/Embedding，成本预算 0 元。如需新增付费服务须先获负责人批准。
- 批量规模：按真实可获取量与质量逐步推进；若合法高相关开放全文不足 500 篇，如实报告缺口，不以低相关、重复或摘要充数。
- 完成后保持独立分支，不合并 main、不打正式版本、不启用生产定时任务、不进入下一轮扩充。
