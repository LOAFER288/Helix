# L-Expansion 文献来源登记与授权状态

本文件记录真实探测过的数据源、实际用途、授权依据与限制。探测时间：2026-12-26（UTC+8），环境 `my_agent/.venv`（Python 3.13.9）。

## P0 主通道

| 来源 | 端点 | 用途 | 实测状态 | 授权与使用边界 |
|---|---|---|---|---|
| Europe PMC REST | `https://www.ebi.ac.uk/europepmc/webservices/rest/search`（`resultType=core`, `cursorMark` 分页） | 题录、摘要、DOI/PMID/PMCID、OA 与许可声明、引用关系 | 200 OK；`("siRNA" OR "small interfering RNA") AND OPEN_ACCESS:Y AND LICENSE:"CC BY"` 命中 160,323；CC0 命中 709；`("RNA interference" OR "Argonaute") AND OPEN_ACCESS:Y AND LICENSE:"CC BY"` 命中 72,320 | 遵守 Europe PMC 使用条款；仅取公开元数据并缓存；作者与许可逐篇核验 |
| Europe PMC 全文（回退通道） | `{BASE}/{PMCID}/fullTextXML` | 开放 JATS XML 原件 | 探测阶段 11 次下载：5 次通过 `verify_artifact`；批量阶段 EBI 端点频繁 ReadTimeout / HTTP 500/502，已降级为回退通道 | 仅保留元数据声明 CC BY/CC0 且 JATS `<permissions><license>` 一致、身份与 DOI/PMID/PMCID 一致、SHA-256 登记的原件；本地解析与索引限负责人本机，禁止外发与再分发 |
| PubMed / NCBI E-utilities | `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/`（`esearch`, `efetch`, `esummary`） | 题录、摘要、PMID 精确查询、增量更新时间筛查；**PMC 开放全文 JATS 主通道** | 200 OK，`term=siRNA` 命中 145,531；`efetch.fcgi?db=pmc&id={PMCID}&rettype=xml` 实测 3.4s 返回 231KB JATS，经解包 `<article>` 后与 EBI 原件通过同一 `verify_artifact` + `JatsParser` 核验 | 遵守 NCBI 3 req/s 频率限制（`min_interval=0.35`）；仅 OA 且 JATS 许可明确的全文，非 OA 正文不获取；逐条在 `pipeline.jsonl` 记录 `endpoint=ncbi-pmc-efetch` 或 `europe-pmc-fulltextxml` |

## P1 辅助通道（元数据与引用发现，不作为全文来源）

| 来源 | 端点 | 实测状态 | 备注 |
|---|---|---|---|
| OpenAlex | `https://api.openalex.org/works` | 200 OK，无密钥共享免费额度提示 | 用于 DOI/题名核对、引用关系发现；限流并缓存，避免消耗共享额度 |
| Crossref | `https://api.crossref.org/works` | 200 OK | 用于 DOI 与出版信息核对 |
| Unpaywall | `https://api.unpaywall.org/v2/{doi}?email=...` | 200 OK | 仅记录合法 OA 位置与许可，不抓取受限出版方内容 |
| Semantic Scholar | `https://api.semanticscholar.org/graph/v1/paper/search` | HTTP 429（匿名限流） | 无 API 密钥，暂不接入；不虚构其响应 |

## P2 通道

- bioRxiv / arXiv / 合法公开期刊全文 / 用户主动导入：本阶段仅保留书目卡片或用户显式导入入口；未获明确许可不批量抓取。

## 授权与禁止事项

1. 公开可访问不等于允许任意批量下载、存储与再分发；每条入库原件同时登记来源 URL、声明许可、JATS 内许可依据、获取时间与 SHA-256。
2. 仅 CC BY / CC0 且通过 `literature.europe_pmc.verify_artifact` 双重校验的原件进入全文索引；其余保持 `metadata_only` / `abstract_only` 或 `quarantined`。
3. 不绕过付费墙、访问控制或数据源条款；不使用付费 API；不外发原件或私有科研数据。
