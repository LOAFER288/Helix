# 小核酸药物研发知识库与管线追踪智能体

面向小核酸药物（以 siRNA 为代表）研发的垂直领域问答与数据查询助手：把学术文献、临床试验和监管资料放进同一个知识库，既能回答“机制是什么、证据有哪些”，也能查询“某靶点有哪些在研管线、哪些试验终止了”。

本项目是《云端 RAG 智能体系统》课程大作业的实践项目，采用 `WorkBuddy 抓取 → ChromaDB 向量库 → SQLite → Streamlit → 阿里云 ECS` 的五阶段路线。

## 当前状态

**阶段 1 已补全（40 行 siRNA 管线表入库）；阶段 2（检索层第一阶段）已完成：495 篇文档已切块（553 块）写入 SQLite FTS5 全文索引，中文问句可做关键词召回（BM25）；向量检索、LLM 问答与网页界面尚未开发。**

已完成：

- 选定题目并完成技术方案：`docs/技术方案.docx`
- 抓取并清洗三类公开数据，实际结果见下表；清洗过程与问题记录见 `docs/数据清洗报告.md`
- 建立 SQLite 数据库层（8 张表，含 FTS5 全文索引表）与幂等装载脚本
- 人工核对并装载 `pipeline` 管线表 40 行（8 个已获批 + 32 个在研/历史项目，每行带来源链接）；口径见 `docs/管线表说明.md`
- 文档分块与全文索引：`rag/chunking.py`、`ingest.py`，按 `content_hash` 支持增量新增/更新/删除/全量重建
- 关键词检索：`rag/retrieve.py`，BM25 召回 + 中文领域词表扩展 + RRF 融合接口（向量召回待接入）
- 制定开发规范与开发日志制度：`docs/开发规范.md`、`docs/开发日志.md`
- 单元测试 38 项全部通过（数据库与装载 19 项 + 分块/入库/检索 19 项）

| 数据 | 实际数量 | 存放位置 | 入库表 |
|---|---|---|---|
| siRNA 相关临床试验（ClinicalTrials.gov） | 220 条（原值 403 条，按 NCT 号去重） | `data/trials.json` | `trials` |
| 文献摘要（NCBI PubMed，2019–2026） | 487 篇 | `data/literature/*.md` | `documents` |
| FDA 说明书（openFDA，8 个 siRNA 药物） | 8 份 | `data/regulatory/*.md` | `documents` |
| 切块索引片段（`ingest.py` 生成） | 553 块（文献 494 + 说明书 59；估算 token 中位 266、最大 500） | SQLite `system_logs.db`（可由脚本重建） | `chunks_fts` |
| 管线表（人工核对） | 40 行（8 个已获批、32 个在研/历史项目；来源链接 40/40） | `data/pipeline.csv` | `pipeline` |

当前已入库：`trials` 220 行、`documents` 495 行（487 + 8）、`chunks_fts` 553 行、`pipeline` 40 行。

## 快速开始（当前可运行的数据层与检索层）

环境：Python 3.10+（实测 3.13）；当前阶段只依赖 PyYAML。

```bash
cd my_agent
python -m pip install -r requirements.txt

# 1. 重新抓取三类数据（均可重复运行，约 18 秒 / 5 分钟 / 1 分钟）
python crawler/fetch_ctgov.py
python crawler/fetch_literature.py
python crawler/fetch_labels.py

# 2. 建库并把数据装进 SQLite（生成 system_logs.db，已被 .gitignore 忽略）
python init_db.py
python scripts/load_data.py

# 3. 切块并写入 FTS5 全文索引（幂等，可反复运行；--rebuild 可全量重建）
python ingest.py

# 4. 跑单元测试（38 项）
python -m unittest discover -s tests -v
```

实测 `scripts/load_data.py` 输出：trials 220 条、文献 documents 487 条、监管 documents 8 条、documents 总行数 495、pipeline 40 条；`ingest.py` 首次运行新增 495 篇 / 553 块（0.72 秒），再次运行 495 篇全部“未变”。

当前召回只覆盖关键词（BM25）路径，可用下面命令试一条中文问句：

```bash
python -c "from rag.retrieve import search_fts; h=search_fts(None, '脱靶效应 种子区', top_k=3); print([(x['doc_id'], x['title'][:45]) for x in h])"
```

> 文献通道说明：Europe PMC 在当前网络下单次请求需 8–30 秒且多次超时，实际改用 NCBI E-utilities（PubMed 官方接口），产出的 Markdown 与元数据格式不变。

## 技术与模型分工

| 模块 | 选型 | 说明 |
|---|---|---|
| 对话、改写、路由、NL→SQL | DeepSeek `deepseek-chat` | 通过 OpenAI 兼容接口调用，`base_url` 为 `https://api.deepseek.com` |
| 文本向量化 | DashScope `text-embedding-v3` | DeepSeek 不提供 Embedding 接口，向量化使用 DashScope |
| 向量库 | ChromaDB | 保存文献片段向量与元数据；`hybrid_search` 已预留 `vector_hits` 融合接口，待接入与实测 |
| 关系库 / 全文检索 | SQLite + FTS5 | 保存试验、管线、文档元数据、日志；FTS5 已用于 BM25 关键词召回（553 块） |
| Web 界面 | Streamlit | 四个页面：智能问答、管线速查、试验复盘、系统日志（尚未开发） |
| 部署 | 阿里云 ECS | 2 核 2 GB，Ubuntu，systemd 或 nohup 守护进程 |

## 目录结构

```text
my_agent/
├── crawler/
│   ├── fetch_ctgov.py        # ClinicalTrials.gov 试验抓取与清洗（已运行，产出 220 条）
│   ├── fetch_literature.py   # NCBI PubMed 摘要抓取（已运行，产出 487 篇 Markdown）
│   ├── fetch_labels.py       # openFDA 说明书抓取（已运行，产出 8 份 Markdown）
│   └── raw/                  # 原始响应缓存（不入库）
├── data/
│   ├── trials.json           # 清洗后的临床试验数组
│   ├── literature/*.md       # 每篇文献一个 Markdown（YAML front matter + 摘要）
│   ├── regulatory/*.md       # 每份说明书一个 Markdown（按章节整理）
│   ├── pipeline.csv          # 人工核对的 siRNA 管线表（40 行，含来源链接）
│   └── cleaning_*.json       # 三类数据的抓取与清洗统计
├── database.py               # SQLite 连接、建表、日志写入函数
├── init_db.py                # 初始化 8 张表
├── ingest.py                 # 文档切块并增量写入 FTS5 全文索引
├── rag/
│   ├── chunking.py           # 按章节/段落分块（估算 token、重叠、标题前缀）
│   └── retrieve.py           # FTS5 BM25 召回、中文词表扩展、RRF 融合与混合检索
├── scripts/load_data.py      # 幂等装载 trials.json、Markdown 文档与 pipeline.csv
├── tests/
│   ├── test_database.py      # 19 项 unittest（建表、只读连接、日志、装载、pipeline）
│   └── test_rag.py           # 19 项 unittest（分块、查询扩展、增量入库、检索与 RRF）
├── docs/                     # 技术方案、数据清洗报告、管线表说明、开发规范、开发日志
├── .env.example              # 环境变量模板（不含真实密钥）
├── .gitignore
└── requirements.txt
```

规划中（尚未创建）：`rag/` 中的检索问答与 SQL Agent 模块、`evaluation/`、`app.py`。

## 文档

- `docs/技术方案.docx`：完整技术方案（架构、数据源、表结构、检索与生成、部署、评测与排期）
- `docs/数据清洗报告.md`：实际抓取数量、查询式、清洗规则、已修正的问题与数据局限
- `docs/管线表说明.md`：40 行管线表的字段口径、数据来源、统计与局限
- `docs/开发日志.md`：用非技术语言记录每次做了什么、怎么验证、下一步做什么
- `docs/开发规范.md`：Git 提交、开发日志、密钥与数据的管理规则

## 安全与数据说明

- 本仓库不提交 API 密钥、向量库与日志数据库文件；真实密钥只保存在本地或服务器上的 `.env` 中。
- 数据来自 NCBI PubMed（E-utilities）、ClinicalTrials.gov API v2、openFDA 等公开渠道；非开放获取文献只保存摘要与元数据。
- 监管文档的 `year` 字段是当前说明书版本的生效年份（openFDA `effective_time`），不是药物获批年份。
- 系统输出仅用于研发信息检索与整理，不构成任何疗效判断、用药或剂量建议。
