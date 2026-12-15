# 小核酸药物研发知识库与管线追踪智能体

面向小核酸药物（以 siRNA 为代表）研发的垂直领域问答与数据查询助手：把学术文献、临床试验和监管资料放进同一个知识库，既能回答“机制是什么、证据有哪些”，也能查询“某靶点有哪些在研管线、哪些试验终止了”。

本项目是《云端 RAG 智能体系统》课程大作业的实践项目，采用 `WorkBuddy 抓取 → ChromaDB 向量库 → SQLite → Streamlit → 阿里云 ECS` 的五阶段路线。

## 当前状态

**项目处于初始化阶段：系统功能尚未开始开发，当前还不能回答任何问题或查询数据。**

已完成：

- 选定题目并完成技术方案：`docs/技术方案.docx`
- 建立 GitHub 仓库与本地工程目录的关联
- 制定开发规范与开发日志制度：`docs/开发规范.md`、`docs/开发日志.md`

## 技术与模型分工

| 模块 | 选型 | 说明 |
|---|---|---|
| 对话、改写、路由、NL→SQL | DeepSeek `deepseek-chat` | 通过 OpenAI 兼容接口调用，`base_url` 为 `https://api.deepseek.com` |
| 文本向量化 | DashScope `text-embedding-v3` | DeepSeek 不提供 Embedding 接口，向量化使用 DashScope |
| 向量库 | ChromaDB | 保存文献片段向量与元数据 |
| 关系库 / 全文检索 | SQLite + FTS5 | 保存试验、管线、文档元数据、日志；FTS5 供 BM25 关键词召回 |
| Web 界面 | Streamlit | 四个页面：智能问答、管线速查、试验复盘、系统日志 |
| 部署 | 阿里云 ECS | 2 核 2 GB，Ubuntu，systemd 或 nohup 守护进程 |

## 目录结构（规划中，随开发逐步建立）

```text
my_agent/
├── crawler/            # 抓取脚本：Europe PMC、ClinicalTrials.gov、openFDA
├── data/               # 清洗后的文献、监管资料、试验与管线数据
├── rag/                # 改写、混合检索、路由、NL→SQL、提示词
├── evaluation/         # 50 题金标集、评测脚本与结果
├── ingest.py           # 分块、向量化与增量入库
├── database.py         # SQLite 连接、建表与日志
├── init_db.py          # 初始化数据库
├── app.py              # Streamlit 入口
├── docs/               # 技术方案、开发规范、开发日志
├── .env.example        # 环境变量模板（不含真实密钥）
├── .gitignore
└── requirements.txt
```

以上目录尚未全部创建，实际进度以 `docs/开发日志.md` 为准。

## 文档

- `docs/技术方案.docx`：完整技术方案（架构、数据源、表结构、检索与生成、部署、评测与排期）
- `docs/开发日志.md`：用非技术语言记录每次做了什么、怎么验证、下一步做什么
- `docs/开发规范.md`：Git 提交、开发日志、密钥与数据的管理规则

## 如何运行

尚未提供可运行代码。首次可运行版本完成后，会在这里补充环境准备、初始化数据库、构建索引和启动应用的命令。

## 安全与数据说明

- 本仓库不提交 API 密钥、向量库与日志数据库文件；真实密钥只保存在本地或服务器上的 `.env` 中。
- 数据来自 Europe PMC、ClinicalTrials.gov、openFDA 等公开渠道，页面与报告会注明来源与使用限制。
- 系统输出仅用于研发信息检索与整理，不构成任何疗效判断、用药或剂量建议。
