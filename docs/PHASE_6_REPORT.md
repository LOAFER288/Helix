# Helix Phase 6 负责人验收报告

2026-12-22。审计基准为 `main` 的 `33812be`，标签 `v0.5.1`。开工时跟踪工作区干净，本地与已记录的 `origin/main` 各自领先 0 个提交。远端此刻的状态未重新拉取。

## 可核实的现有能力

| 模块 | 当前实现及数据流 | 首次验收证据与复用方向 |
| --- | --- | --- |
| 数据获取与装载 | `crawler/fetch_ctgov.py`、`fetch_labels.py`、`fetch_literature.py` 产生试验 JSON、说明书 Markdown 和 PubMed 摘要 Markdown。管线来自维护的 CSV。 `init_db.py` 和 `scripts/load_data.py` 建库、读取 front matter、装载 SQLite | 审阅源码并在评测的临时库实际装载。沿用 JSON/CSV/Markdown 入口与公开资料的来源字段 |
| 数据库 | `database.py` 管 `trials`、`pipeline`、`documents`、`chunks_fts`、`chat_logs`、`tool_logs`、`feedback`、`ingest_log` | 离线测试覆盖建库、装载及部分查询契约。研究数据计划独立建库，对现有真实库只做隔离 |
| 分块与检索 | `ingest.py` 收集文档并按内容哈希增量更新，`rag/chunking.py` 切片，SQLite FTS5 跑 BM25。 `rag/vector_sync.py` 经 DashScope 生成向量，写入 `rag/vector_store.py` 管理的 Chroma。 `rag/retrieve.py` 处理查询扩展、RRF 混合及降级 | BM25 与分块对照本轮实测。Chroma 用例因缺依赖跳过，真实向量未复跑。哈希、分块入口和召回层可复用，后续补版本和证据锚点 |
| 问答与路由 | `rag/agent.py::answer_query` 先处理会话追问，再由 Router 走 RAG、SQL 或混合。 `rag/qa.py` 组织证据、生成回答与引用，`rag/sql_agent.py` 优先参数化模板、必要时由 LLM 生成 SQL，再校验并在业务白名单上只读执行 | 规则路由 50/50。SQL 代码已有实现，当前缺校验依赖。LLM 生成、向量和引用支撑质量仍有验证缺口 |
| 页面与运维 | `app.py` 有密码与管理员角色，普通页签为问答、研发管线、临床试验，管理员附系统日志。页面查询 SQLite，问答接统一入口 | 本轮核对页面路由与数据源，AppTest 遇到 Streamlit 版本差异。Phase 7–12 要求正常入口回归 |
| 评测 | `tests/` 的 unittest、`evaluation/eval.py` 的 50 题离线题库、`ablation.py` 的检索对照、`smoke.py` 的可选在线生成检查 | 存量测试框架可复用。增加文献级和专利族级留出集、字段证据标注、任务恢复与真实成本计量 |

## 首次离线基线

使用 `git archive HEAD` 生成隔离副本，运行时屏蔽 Python socket 连接，不加载真实配置或现成数据缓存。可公开的跟踪资料用于重建临时库。测试环境为 Python 3.13.9、SQLite 3.51.0、Streamlit 1.51.0。按仓库固定版本安装依赖时，公开 PyPI 与项目部署文档使用的镜像均出现 TLS 提前断开。

| 入口 | 本轮真实结果 | 判定 |
| --- | --- | --- |
| `python -m unittest discover -s tests -v` | 143 个测试方法，日志明确标记 100 个通过，16 个因缺 Chroma 跳过。unittest 报 25 个失败事件、7 个错误，含多个子测试失败。用时 12.590 秒，退出码 1 | SQL 缺少 sqlglot；页面环境的 Streamlit 版本低于固定的 1.68.0，部分组件参数不兼容 |
| `python evaluation/eval.py` | 路由 50/50，纯文献 BM25 Hit@5 18/20，混合文献 Hit@5 13/15。SQL 题 0/15，混合题的 SQL 0/15，整题 18/50，退出码 0 | SQL 分数受缺依赖影响。脚本退出成功表示跑完计分 |
| `python evaluation/ablation.py` | 默认分块 553 块。35 题 Hit@5 31/35，Hit@10 33/35，MRR@10 0.766。关中文术语扩展后分别为 29/35、30/35、0.727，退出码 0 | 复现既有离线关键词对照。纯向量及混合向量组未运行 |

对照使用的底层命令由外部离线包装器执行。首次验收日志在仓库外 `output/phase6-baseline-33812be/`，其中 `tests.txt`、`eval.txt`、`ablation.txt` 可查看逐项输出。历史 v0.5.1 在项目记录中为 143 项通过及 46/50，参见 [版本记录](版本记录.md)。依赖缺口与首次测试失败已在补充验收中排查并解决。

## 2026-12-22 补充验收

核对 `e518b0b` 完整保留在本地 `main`，Python 代码与 `requirements.txt` 相对 `v0.5.1` 无差异。检查了本机 Python、Conda 环境及相关缓存，未找到可确认的旧验收解释器环境。用本机 pip 缓存中的兼容 wheel 离线重建仓库外 `output/phase6-supplement-e518b0b/venv`。环境为 Windows x64、Python 3.13.9、pip 25.2、SQLite 3.51.0。8 个固定直接依赖均逐项验证版本和导入，包括 sqlglot 30.40.0、ChromaDB 1.5.9 和 Streamlit 1.68.0。`pip check` 无依赖冲突。依赖安装未访问网络，本次未复测之前的 TLS 问题。

| 验收项 | 补充实测 | 与历史基线比较 |
| --- | --- | --- |
| 全量 unittest | **143 项通过，0 失败、0 错误、0 跳过**。退出码 0，用时 33.845 秒 | 一致，原先因缺 Chroma 跳过的用例均已执行 |
| 50 题离线评测 | **46/50**。规则路由 50/50，纯 SQL 与混合题 SQL 均为 15/15，纯文献 Hit@5 18/20，混合文献 Hit@5 13/15 | 一致，E05、E06、E47、E49 的指定来源仍未进前五。逐题与 v0.5.1 的 `evaluation/results.csv` 对照，四题均为既有召回缺口 |
| 默认 BM25 对照 | **Hit@5 31/35，Hit@10 33/35，MRR@10 0.766**，553 块 | 一致 |
| 本地向量与索引保护 | 单独复跑 `test_vector_qa.py` 32/32、`test_index_safety.py` 3/3，0 跳过，均已包含在全量统计 | 本地 Chroma、哈希向量、模拟客户端与失败保护已验证 |

从 `git archive e518b0b` 的隔离副本运行 `python -m unittest discover -s tests -v`、`python evaluation/eval.py` 和 `python evaluation/ablation.py`，以外部脚本限制网络。依赖恢复后的首跑有 10 个页面测试错误，均由脚本拦截 Windows `asyncio` 使用的 `socketpair()` 回环通信引起。修正外部脚本，仅允许该本地通信，再在同一环境全量复跑通过。业务代码与测试用例未改动。真实 LLM、Embedding API 和在线向量对照未运行。

补充验收证据在仓库外 `output/phase6-supplement-e518b0b/`。查看 `environment.txt`、`install-report.json`、`installed-freeze.txt`、`tests-local-ipc.txt`、`eval-details.csv`、`ablation.txt`、`vector-tests.txt` 和 `index-safety.txt`。首跑的错误记录保留在 `tests.txt`。

普通 `git push origin main` 因本机代理无法连通 GitHub 443 端口失败，退出码 128。保留本地提交。负责人可在已配置代理恢复连通后正常推送。此问题不阻塞离线基线，Phase 7 工程基线已满足。负责人仍需决定是否安排 Astra 独立审查并批准下一阶段。

## 云端与技术债

- **历史已确认**。2026-12-17 的部署记录为阿里云 ECS、Ubuntu 24.04.5、2 核、1.7 GB 内存、40 GB 盘与 2 GB swap。记录显示 systemd 守护 Streamlit，在 8501 演示直连，公网健康检查和登录页通过，部署时上传 553 条向量索引。模板提供回环地址监听与 Nginx/HTTPS 配置。 [仓库部署记录](../deploy/README.md)。
- **本轮待验证**。当前服务器可达性、实际运行提交、证书与安全组、备份恢复、DashScope 配额、最新数据和索引未做在线核验。小规格 ECS 的全文索引峰值和 OCR 资源占用也待实测。
- **工程债务**。本机离线环境已恢复，跨机器重建尚未验证。全文新增资产、章节和权限模型前，应补索引撤回、失败恢复和两个存储间版本一致性验证。现有词表与摘要级题库难以衡量全文引用支撑。演示时的 HTTP 直连、真实模型检索/引用及生产资源门槛留待获批阶段处理。
- **资料与数据风险**。专利跨页错行、相似编号、化学修饰歧义、实验指标混淆和同族重复均需保留原始证据及人工复核。PatentMiner 的公开可用性未证实，已把它排除为项目依赖。全文许可、可索引范围和对外展示分别核验。

## 设计与本轮交付

| 实际文件 | 验收内容 |
| --- | --- |
| [AGENTS.md](../AGENTS.md) | 项目 Agent 入口，与现有《开发规范》并用 |
| [ARCHITECTURE.md](ARCHITECTURE.md) | **系统架构图**与读、写、批处理边界，保留原有入口 |
| [DATA_SCHEMA.md](DATA_SCHEMA.md) | **小核酸数据 ER 图**、测量粒度、来源及审核 |
| [PATENT_WORKFLOW.md](PATENT_WORKFLOW.md) | **专利提取流程图**、原论文依据、跨页表格与审核 |
| [LITERATURE_WORKFLOW.md](LITERATURE_WORKFLOW.md) | L0–L3、全文证据、权限及 AI 论文卡片 |
| [ROADMAP.md](ROADMAP.md) · [TASKS.md](TASKS.md) | Phase 6–12 及子阶段、负责人验收与 Phase 7 开工条件 |
| [EVALUATION.md](EVALUATION.md) | 标注方案、指标分母、故障注入和质量阈值确定方法 |
| [DECISIONS.md](DECISIONS.md) · [HANDOFF.md](HANDOFF.md) | 设计选择、模型分工与交接 |
| [开发日志.md](开发日志.md) · `docs/PHASE_6_REPORT.md` | 本轮记录与验收报告 |

全文与专利方案依据的原始资料链接见对应设计。FENNEC v1 可核对到方法段落，补充表和内部工具仍待独立核验。CMsiRNAdb 的 ModMapper 方法已在正式论文核对。 [FENNEC v1](https://www.biorxiv.org/content/10.64898/2026.06.13.732049v1.full) · [CMsiRNAdb](https://link.springer.com/article/10.1186/s12859-025-06359-y)。

## 负责人待确认事项

1. **架构**。确认独立研究 SQLite、现有业务入口的兼容边界、冻结发布和证据版本方案。
2. **文献试点**。确认优先许可来源、内部查阅人群、小批次文献范围及许可核对责任。保留集是否包含受限、撤回和版本冲突案例。
3. **审核与评测**。确认原件存放位置和复核责任、实验指标转换与同族等价合并规则、后续标注集规模及如何签收阈值。
4. **模型**。Sol 承担常规实现、脚本、文献入库、SQL、前端、测试与维护。Astra 可独立评审原件到引用的权限链、证据和发布一致性、Schema 去重及修订粒度、专利关联难例，以及审批/重试的幂等与预算边界。模型切换由负责人决定。额度采用离线优先、增量缓存、单任务边界和多层预算。

**已实现并验证**的范围以补充验收结果为准，固定依赖下的完整离线基线已恢复。**已完成设计**覆盖 Phase 7–12 的模块、标准、流程与验收。**尚待验证**包括真实模型与向量调用及云端状态。**尚未实现**的是 Phase 7–12 新业务模块。Phase 7 开工以 [开工清单](TASKS.md) 为准，Phase 6 在负责人验收处暂停。

## 独立审查整改验收

2026-12-22。负责人认可 Astra 的有条件通过结论，并授权 Sol 修订 R01–R03。此次完成设计整改与纸面验例走查，保留 [独立审查报告](PHASE_6_ARCHITECTURE_REVIEW.md) 原文。

| 项目 | 文档和走查结论 |
| --- | --- |
| R01 授权隔离 | 文献甲仅在获准范围内登记及本地处理。外发、公开展示、正文留存与导出受各自许可控制，撤权后的旧索引回滚不恢复访问。[架构隔离](ARCHITECTURE.md#文献授权与隔离r01) · [授权与纸面验例](LITERATURE_WORKFLOW.md#授权与撤回r01) |
| R02 引用追溯 | 同版多格式、预印本升级、PDF 替换和解析器升级分别保留身份。撤权后历史引用只显示获准状态。[身份协议与五个验例](LITERATURE_WORKFLOW.md#原件与引用r02) |
| R03 增量登记 | 单篇增量和部分失败保留既有成员，重复运行复用现有记录，显式撤销仅影响指定成员。[批次协议与四个验例](LITERATURE_WORKFLOW.md#增量入库r03) |

文档验收以协议、验例和 Git 差异为依据。既有工程基线继续采用补充验收的 143/143、46/50、Hit@5 31/35、MRR@10 0.766。隔离、授权和入库协议仍待实施，实际安全验证留到对应子阶段。其余 15 项和开工待决事项见 [任务清单与试点建议](TASKS.md)。
