# 小核酸药物研发知识库与管线追踪智能体

面向小核酸药物（以 siRNA 为代表）研发的垂直领域问答与数据查询助手：把学术文献、临床试验和监管资料放进同一个知识库，既能回答“机制是什么、证据有哪些”，也能查询“某靶点有哪些在研管线、哪些试验终止了”。

本项目是《云端 RAG 智能体系统》课程大作业的实践项目，采用 `WorkBuddy 抓取 → ChromaDB 向量库 → SQLite → Streamlit → 阿里云 ECS` 的五阶段路线。

## 当前状态

**阶段 5 · v0.5.0**　网页使用“Helix 小核酸研究台”作为界面名称。沿用原有账号权限和数据库，普通用户使用 3 个页签，管理员另有系统日志。系统已在阿里云 ECS（Ubuntu 24.04，2 核 1.7 GB）部署验收：systemd 服务 `my-agent` 监听 `0.0.0.0:8501`，公网健康检查返回 `ok`；部署步骤、安全提示与可选的域名 + HTTPS 加固方案见 [deploy/README.md](deploy/README.md)。当前 DashScope 免费额度已用尽，文献提问的查询向量化会失败并退回 BM25 关键词检索。

历史版本（标签 `v0.4.0`、`v0.5.0`、`v0.5.1`）的查看方式与每个版本改了什么，见 [版本记录](docs/版本记录.md)；GitHub 的 [Releases 页](https://github.com/LOAFER288/Helix/releases) 可直接下载各版本源码。

![智能问答首页](docs/screenshots/home.png)

[登录界面](docs/screenshots/login.png) · [手机布局](docs/screenshots/mobile.png) · [管线速查](docs/screenshots/pipeline.png) · [试验复盘](docs/screenshots/trials.png)

### 使用网页

- **智能问答**　点任一示例，把文字填入输入框。可以先修改，再按回车或点“提问”。提交后页面会缩小提问区，给回答留出空间。查表语句放在“查看 SQL 与查询结果”中。
- **管线速查**　输入公司、药物或靶点，再选阶段与状态。图表和明细会一起更新。“下载 CSV”只导出当前筛选结果，“重置”恢复全部数据。
- **试验复盘**　先选状态和分期，查看筛选后的数量。需要了解试验为何停止时，展开“终止与撤回原因”查看登记原文。
- **退出登录**　右上角退出会清空本次会话，数据库里的日志仍会保留。

### 从旧版本升级

1. 保留现有本地 `.env`。请把 `APP_PASSWORD` 改为自己设置的长随机密码。留空或使用 `change-me` 会阻止常规登录。要看全站日志，再设置一个不同的 `ADMIN_PASSWORD`，用它在同一登录框登录。修改后重启服务。
2. 已经建过库的用户可直接用 `python -m streamlit run app.py` 启动，无需重新抓取数据或重建向量。建议先问“已完成的临床试验有哪些？”，再追问“其中三期的有多少项？”。按仓库快照，第二问应为 15 项（含联合分期）。点击“开始新对话”可清空会话上下文，管理员日志仍会保留。
3. 只能在本机免密码演示时，可临时将 `ALLOW_LOCAL_DEMO=1`，同时显式使用 `python -m streamlit run app.py --server.address=127.0.0.1`，仅在没有有效访问密码时生效。勿用于公网或代理转发。
4. 更新资料遇到读文件失败时，程序会保留旧搜索记录、暂停清理，并报告失败。修复后重跑入库。切勿用空的来源目录覆盖真实资料。

### 离线验收

运行 `python evaluation/eval.py --out evaluation/results.csv`。程序读取仓库数据，在临时库复核 50 题。题目和标准答案见 [题库](evaluation/qa_set.jsonl)，每一题的结果见 [明细](evaluation/results.csv)。查表题核对指定列的所有值，文献题检查前 5 个片段是否包含预期文档，混合题要两项都通过。所有题还要选对查询方式。

| 检查项 | 结果 |
|---|---|
| 查询方式 | 50/50 |
| 文献题检索 | 18/20 |
| 查表题 | 15/15 |
| 混合题查表、检索 | 15/15、13/15 |
| 全部适用环节通过 | 46/50 |

E05、E06、E47、E49 未命中指定资料。题集中复用了 8 道冒烟题。以上结果不衡量在线模型生成、向量检索或引用支撑率。对话最多回看本会话最近三轮，靠规则识别常见指代。复杂的多靶点并列查询仍需核对。

### 对照实验

运行 `python evaluation/ablation.py --with-vectors --out evaluation/ablation_results.csv`，在 35 道带预期文献的题上只考检索（Hit@5、Hit@10、MRR@10），逐项结果见 [对照实验汇总](evaluation/ablation_results.csv)，方法、结论与局限见 [对照实验说明](docs/对照实验.md)。

| 实验组 | 设置 | 片段数 | Hit@5 | Hit@10 | MRR@10 |
|---|---|---|---|---|---|
| 分块大小 | 256 / 36 | 879 | 28/35 | 33/35 | 0.751 |
| 分块大小 | 384 / 54 | 598 | 31/35 | 32/35 | 0.747 |
| 分块大小（默认） | 500 / 70 | 553 | 31/35 | 33/35 | 0.766 |
| 分块大小 | 768 / 108 | 533 | 31/35 | 32/35 | 0.768 |
| 分块大小 | 1024 / 143 | 529 | 31/35 | 32/35 | 0.768 |
| 查询扩展 | 启用领域词表（线上默认） | 553 | 31/35 | 33/35 | 0.766 |
| 查询扩展 | 关闭领域词表（仅问句里的英文词） | 553 | 29/35 | 30/35 | 0.727 |
| 混合检索 | 仅向量 / BM25+向量 RRF | 553 | 未运行 | 未运行 | 未运行 |

“设置”里分块组为“块上限 / 重叠（估算 token）”，重叠按块上限约 14% 等比例放大。混合检索一组要调用 DashScope 把问句向量化，2026-12-17 复跑时返回 HTTP 403（免费额度用尽），脚本会写明原因并跳过；额度恢复后用同一条命令即可补齐，不需要改代码。

已完成：

- 选定题目并完成技术方案：`docs/技术方案.docx`
- 抓取并清洗三类公开数据，实际结果见下表；清洗过程与问题记录见 `docs/数据清洗报告.md`
- 建立 SQLite 数据库层（8 张表，含 FTS5 全文索引表）与幂等装载脚本
- 人工核对并装载 `pipeline` 管线表 40 行（8 个已获批 + 32 个在研/历史项目，每行带来源链接）；口径见 `docs/管线表说明.md`
- 文档分块与全文索引：`rag/chunking.py`、`ingest.py`，按 `content_hash` 支持增量新增/更新/删除/全量重建
- 关键词检索：`rag/retrieve.py`，BM25 召回 + 中文领域词表扩展 + RRF 融合
- 向量化与向量库代码：`rag/env.py`、`rag/embed.py`（DashScope `text-embedding-v3`）、`rag/vector_store.py`（ChromaDB）、`rag/vector_sync.py`（按 `content_hash` 增量同步）；`ingest.py` 支持 `--vectors / --no-vectors`
- 带引用问答链路：`rag/llm.py`（DeepSeek 客户端）、`rag/prompts.py`、`rag/qa.py`（混合检索 → 编号参考资料 → 解析 `[Sn]` 引用 → 写入 `chat_logs`；向量不可用时降级为 BM25 并记录原因）
- 三路路由与 NL→SQL：`rag/router.py`（规则优先 + 可选大模型兜底）、`rag/sql_agent.py`（可组合的参数化 SQL 模板 + 大模型生成 SQL + sqlglot 校验 + 只读连接 + 执行超时保护）、`rag/agent.py`（统一问答入口，hybrid 路线先查表再用文献解释）
- Streamlit 页面 `app.py`：智能问答（含引用来源、SQL 明细、有用/没用反馈）、管线速查（筛选 + 阶段/递送分布图 + CSV 下载）、试验复盘（状态统计、终止/撤回试验及原因）、系统日志（各表行数、最近问答、SQL 审计、反馈、入库批次）；`APP_PASSWORD` 访问密码
- 10 题冒烟集与脚本：`evaluation/smoke_10.json`、`evaluation/smoke.py`
- 制定开发规范与开发日志制度：`docs/开发规范.md`、`docs/开发日志.md`

| 数据 | 实际数量 | 存放位置 | 入库表 |
|---|---|---|---|
| siRNA 相关临床试验（ClinicalTrials.gov） | 220 条（原值 403 条，按 NCT 号去重） | `data/trials.json` | `trials` |
| 文献摘要（NCBI PubMed，2019–2026） | 487 篇 | `data/literature/*.md` | `documents` |
| FDA 说明书（openFDA，8 个 siRNA 药物） | 8 份 | `data/regulatory/*.md` | `documents` |
| 切块索引片段（`ingest.py` 生成） | 553 块（文献 494 + 说明书 59；估算 token 中位 266、最大 500） | SQLite `system_logs.db`（可由脚本重建） | `chunks_fts` |
| 管线表（人工核对） | 40 行（8 个已获批、32 个在研/历史项目；来源链接 40/40） | `data/pipeline.csv` | `pipeline` |
| 向量索引（ChromaDB） | 553 条向量（`text-embedding-v3`，1024 维；集合 `sirna_chunks`，全量构建约 220 秒；二次运行会跳过未变文档） | `chroma_db/`（不入库，可由 `python ingest.py --vectors` 重建） | Chroma 集合 `sirna_chunks` |


## 快速开始（当前可运行的数据层与检索层）

环境：Python 3.10+（实测 3.13）；依赖见 `requirements.txt`（已锁定实际验证版本）。

```bash
cd my_agent
python -m pip install -r requirements.txt

# 0. 首次安装请复制 .env.example 为 .env，填写 APP_PASSWORD，模型密钥可按需填写
#    注意：不要把真实密钥写进 .env.example（该模板受 Git 跟踪）；.env 已被 .gitignore 忽略
#    （不配置也能运行数据层与纯关键词检索，向量化与问答会明确提示缺密钥）

# 1. 可选，仓库已有数据，首次运行建议跳到第 2 步。重新抓取三类数据（均可重复运行，约 18 秒 / 5 分钟 / 1 分钟）
python crawler/fetch_ctgov.py
python crawler/fetch_literature.py
python crawler/fetch_labels.py

# 2. 建库并把数据装进 SQLite（生成 system_logs.db，已被 .gitignore 忽略）
python init_db.py
python scripts/load_data.py

# 3. 切块写入 FTS5；配置了 DASHSCOPE_API_KEY 时同时增量同步 Chroma 向量
#    （--no-vectors 只做 FTS5；--vectors 强制同步，缺密钥会失败退出；--rebuild 全量重建）
python ingest.py

# 4. 跑单元测试
python -m unittest discover -s tests -v

# 5. 10 题冒烟：--bm25-only 只检查关键词检索；加 --with-llm 调用 DeepSeek 检查回答与引用
python evaluation/smoke.py --bm25-only
# 在线评测会调用已配置的模型，可能计费
# python evaluation/smoke.py --with-llm

# 6. 命令行问一句（自动路由：结构化问题走 SQL 模板，不需要密钥；文献问题需要 DEEPSEEK_API_KEY）
python -m rag.qa "GalNAc 偶联 siRNA 是如何进入肝细胞的？"
python -c "from rag.agent import answer_query; r=answer_query('已获批的 siRNA 药物有哪些？'); print(r['route'], r['ok']); print(r['answer'])"

# 7. 启动网页（管理员比普通用户多一个系统日志页签）
python -m streamlit run app.py
```

> 启动方式请用 `python -m streamlit run app.py`（以装齐依赖的那个 Python 环境运行）；直接敲 `streamlit run` 可能调用到缺 `sqlglot`/`chromadb` 的其他环境，导致 SQL 类问题报“缺少依赖”。
> 页面外观由 `.streamlit/config.toml`、`ui_style.py` 和 `workspace.css` 控制。`ui_art.py` 在本地绘制双螺旋装饰图。升级时请同步这些文件，并重启 Streamlit。
> 不配密钥时：`已获批的 siRNA 药物有哪些？`、`哪些 siRNA 临床试验被终止了？`、`各阶段的管线数量分布` 等清单/统计问题可直接查库回答；机制/文献类问题会提示“未配置 DEEPSEEK_API_KEY”。

实测 `scripts/load_data.py` 输出：trials 220 条、文献 documents 487 条、监管 documents 8 条、documents 总行数 495、pipeline 40 条；`ingest.py --no-vectors` 在已有索引上重跑 495 篇全部“未变”（553 块，0.73 秒）。10 题冒烟在“仅 BM25、无密钥”下的实际基线为：知识库内命中 6/8，知识库外正确无命中 2/2（详见开发日志）。

## 全文文献建设（里程碑 A）

Phase 7 的受控文献库放在仓库外 `../output/phase7.1-pilot/`，不进入 Git。一键续建（无人值守、断点续传、有限重试与退避、网络熔断、实时进度）：

```powershell
./Start-LiteratureBuild.ps1
./Start-LiteratureBuild.ps1 -MaxNew 2 -MaxMinutes 8   # 小步验证
```

- 默认运行号 `expansion-a1`、目标 100 篇、单次 90 分钟；脚本自动读取现有清单中的负责人批准文字，新运行号需用 `-Basis` 传入。
- 统一解释器由 `scripts/helix_runtime.ps1` 解析：优先 `HELIX_PYTHON`、`.venv`（本机目录联接至已验证的 Python 3.13.9 + ChromaDB 1.5.9 环境），再回退 `../output/phase6-supplement-e518b0b/venv`。
- 默认要求 ChromaDB；活动索引为 hybrid 时拒绝自动降级为 FTS-only，确需降级要显式加 `-AllowFtsFallback`（报告里标记 `mode_downgraded`）。
- 构造参数：`--max-attempts`、`--retry-delay`、`--retry-max-delay`、`--max-minutes`、`--max-new`、`--circuit-threshold`、`--circuit-cooldown`、`--read-timeout`、`--connect-timeout`、`--fts-only`、`--allow-fts-fallback`。详细实测见 `docs/MILESTONE_A_EXPANSION.md`。

> 文献通道说明：Europe PMC 在当前网络下单次请求需 8–30 秒且多次超时，实际改用 NCBI E-utilities（PubMed 官方接口），产出的 Markdown 与元数据格式不变。
> 向量阈值说明：Chroma 对任何问句都会返回“最近邻”，`rag/vector_store.py` 默认丢弃余弦相似度低于 0.25 的命中（可通过 `min_similarity` 调整）；真实 Embedding 下这个阈值需要结合冒烟结果再定。

## 技术与模型分工

| 模块 | 选型 | 说明 |
|---|---|---|
| 对话、改写、路由、NL→SQL | DeepSeek `deepseek-chat` | 通过 OpenAI 兼容接口调用，`base_url` 为 `https://api.deepseek.com` |
| 文本向量化 | DashScope `text-embedding-v3` | DeepSeek 不提供 Embedding 接口，向量化使用 DashScope |
| 向量库 | ChromaDB | 保存片段向量与元数据（集合 `sirna_chunks`，余弦距离）；增量同步与相似度阈值已实现，新环境请单独建立索引 |
| 关系库 / 全文检索 | SQLite + FTS5 | 保存试验、管线、文档元数据、日志；FTS5 已用于 BM25 关键词召回（553 块） |
| Web 界面 | Streamlit | 四个页签：智能问答、管线速查、试验复盘、系统日志（`app.py` 已实现，可用 AppTest 无头验证） |
| 部署 | 阿里云 ECS | Ubuntu 24.04，2 核 1.7 GB；systemd 服务 `my-agent` 当前演示直连 `0.0.0.0:8501`，正式使用建议按 `deploy/README.md` 改 Nginx + HTTPS |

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
├── ingest.py                 # 文档切块并增量写入 FTS5；配置密钥时同步 Chroma 向量
├── ui_style.py               # 页面组件
├── ui_art.py                 # 本地图形
├── workspace.css             # 桌面和手机布局
├── app.py                    # Streamlit 四页签页面（智能问答/管线速查/试验复盘/系统日志）
├── rag/
│   ├── chunking.py           # 按章节/段落分块（估算 token、重叠、标题前缀）
│   ├── retrieve.py           # FTS5 BM25 召回、中文词表扩展、RRF 融合与混合检索
│   ├── env.py                # 读取 .env / 环境变量
│   ├── embed.py              # DashScope text-embedding-v3 客户端（含测试用哈希向量）
│   ├── vector_store.py       # ChromaDB 集合读写、相似检索与阈值过滤
│   ├── vector_sync.py        # 片段向量化并增量同步（新增/更新/删除/重建）
│   ├── llm.py                # DeepSeek 对话客户端
│   ├── prompts.py            # 带引用问答提示词
│   ├── qa.py                 # 混合检索 → 带引用回答 → 写 chat_logs（可命令行运行）
│   ├── router.py             # 三路路由：rag / sql / hybrid（规则优先 + 可选大模型兜底）
│   ├── sql_agent.py          # NL→SQL：固定模板 + 大模型生成 + 校验 + 只读执行 + tool_logs
│   └── agent.py              # 统一问答入口（含 hybrid 组合回答与日志）
├── deploy/                   # ECS 部署模板与访问配置检查
├── evaluation/
│   ├── eval.py               # 50 题离线验收，使用临时库
│   ├── qa_set.jsonl          # 50 题题库与标准答案
│   ├── results.csv           # 50 题逐题验收明细
│   ├── ablation.py           # 对照实验：分块大小、查询扩展、混合检索（可选）
│   ├── ablation_results.csv  # 对照实验汇总
│   ├── smoke_10.json         # 10 题冒烟集（8 题库内 + 2 题库外）
│   └── smoke.py              # 冒烟脚本（默认仅检索；--with-llm 调模型）
├── scripts/load_data.py      # 幂等装载 trials.json、Markdown 文档与 pipeline.csv
├── tests/
│   ├── test_database.py      # 19 项 unittest（建表、只读连接、日志、装载、pipeline）
│   ├── test_rag.py           # 20 项 unittest（分块、查询扩展、增量入库、检索与 RRF）
│   ├── test_vector_qa.py     # 32 项 unittest（环境、向量化、Chroma、向量同步、LLM、问答、冒烟）
│   └── test_router_sql_app.py# unittest（路由、SQL 模板/校验/执行、统一入口、页面 AppTest）
├── docs/                     # 技术方案、数据清洗报告、管线表说明、对照实验、开发规范、开发日志
├── .env.example              # 环境变量模板（不含真实密钥）
├── .gitignore
└── requirements.txt
```

后续工作包括：等 DashScope 额度恢复后补跑纯向量与混合 RRF 对照、在线模型生成与引用支撑的人工复核、把演示用的 8501 公网直连改为域名 + HTTPS（或至少限制来源 IP）。全量单元测试当前 143 项（`python -m unittest discover -s tests`）。

## 文档

- `docs/技术方案.docx`：完整技术方案（架构、数据源、表结构、检索与生成、部署、评测与排期）
- `docs/数据清洗报告.md`：实际抓取数量、查询式、清洗规则、已修正的问题与数据局限
- `docs/管线表说明.md`：40 行管线表的字段口径、数据来源、统计与局限
- `docs/对照实验.md`：分块大小、查询扩展与混合检索对照的方法、结果、结论与局限
- `docs/版本记录.md`：各版本标签、主要内容与在 GitHub / 本机查看旧版本的方法
- `docs/开发日志.md`：用非技术语言记录每次做了什么、怎么验证、下一步做什么
- `docs/开发规范.md`：Git 提交、开发日志、密钥与数据的管理规则

## 安全与数据说明

- 本仓库不提交 API 密钥、向量库与日志数据库文件；真实密钥只保存在本地或服务器上的 `.env` 中。
- 数据来自 NCBI PubMed（E-utilities）、ClinicalTrials.gov API v2、openFDA 等公开渠道；非开放获取文献只保存摘要与元数据。
- 监管文档的 `year` 字段是当前说明书版本的生效年份（openFDA `effective_time`），不是药物获批年份。
- 系统输出仅用于研发信息检索与整理，不构成任何疗效判断、用药或剂量建议。
