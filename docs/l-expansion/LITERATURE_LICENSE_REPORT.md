# L-Expansion 文献来源与授权报告

## 1. 许可准入规则

| 检查项 | 规则 |
|---|---|
| 元数据声明 | Europe PMC `license` 经 `normalize_license` 判定为 CC BY 2.0/2.5/3.0/4.0 或 CC0 1.0 |
| JATS 内许可 | `<permissions><license>` 的 xlink:href 与元数据声明一致且单一 |
| 身份一致性 | XML 内 `article-id`（DOI/PMID/PMCID）与元数据一致 |
| 原件完整性 | JATS 可解析、含非空正文、SHA-256 与字节数登记，禁止外部实体与内部 DTD |
| 用途边界 | 仅负责人本机 `local_parse / local_index / local_read / local_replay / web_display`；`external_embedding / external_llm / qa_log / file_download / export` 一律拒绝 |

## 2. 实际准入与排除

- 候选筛选查询强制附加 `OPEN_ACCESS:Y AND (LICENSE:"CC BY" OR LICENSE:"CC0") AND SRC:MED`。
- 元数据声明 CC BY-NC-ND 的论文（如 CMsiRNAdb 论文 `10.1186/s12859-025-06359-y`、FENNEC bioRxiv 预印本 `10.64898/2026.06.13.732049`）**不进入全文库**，仅可保留题录/摘要或完全排除。
- 无 PMC 开放全文的经典论文（如 Huesken 2005 `10.1038/nbt1118`）**不下载、不伪造全文**，只记录核实结果。
- 下载超时、HTTP 500/502、JATS 缺许可或身份不匹配者在 `task_items` 与 `candidates` 记为 `failed` / `quarantined`，附真实原因，不进入索引。
- 全文获取采用双 P0 通道：NCBI PMC `efetch.fcgi?db=pmc&rettype=xml`（主）与 Europe PMC `fullTextXML`（回退）。EBI 端点在批量阶段频繁超时/500 后切换主通道；两条通道返回的解包 `<article>` 均须通过同一 `verify_artifact` 许可、身份与结构校验，不降低任何授权或证据标准。每条采集在 `logs/pipeline.jsonl` 记录 `endpoint`。

## 3. 成本与外发

- 采集与索引全程使用公开免费 API 与本地确定性向量，付费模型 API 调用 **0 次、0 元**。
- 原件、解析产物与问答片段不外发至第三方模型服务，不提交至公开 Git 仓库。
- 公开可访问不等于允许任意批量下载与再分发；本专项仅用于负责人本机科研检索与研究，再分发须逐篇复核许可条款。

## 4. 可复核方法

```bash
python -c "import sqlite3; c=sqlite3.connect('../output/l-expansion/store.sqlite3'); \
print(c.execute('SELECT license_type, count(DISTINCT artifact_id) FROM artifacts JOIN licenses USING(license_id) GROUP BY license_type').fetchall())"
```

每条原件同时在 `artifacts`（SHA-256、字节数、来源 URL）、`licenses`（许可依据与来源）、`decisions`（逐操作允许/拒绝与授权依据）三表留痕。
