# UI-0 仓库审计报告（Nucleo 品牌重塑专项）

- 审计时间：2026-12-25（GMT+8）
- 审计对象：`E:\云端RAG智能体系统\ui-rebranding`（独立 Git worktree，分支 `feature/ui-rebranding`）
- 基线提交：`92c8025e32356a0a436022d2571774295d35018f`（`main`，`v0.8.2`）
- 审计依据：`AGENTS.md`、`docs/开发规范.md`、`docs/HANDOFF.md`、`docs/TASKS.md`、`docs/ARCHITECTURE.md`，并以实际仓库文件与运行结果为准。

## 1. Git 与并行开发状态

| 项目 | 实际值 |
| --- | --- |
| 主工作树 | `E:\云端RAG智能体系统\my_agent`，`main` @ `92c8025`，干净 |
| 并行开发 | `E:\云端RAG智能体系统\ae-expansion`，`feature/a-expansion` @ `bd9535d`，未合并、未推送 |
| 本专项隔离 | `E:\云端RAG智能体系统\ui-rebranding`，`feature/ui-rebranding` @ `92c8025`，从 `main` 创建 |
| 最新已验收标签 | `v0.8.2`（`docs/HANDOFF.md`：Gold Standard Pipeline & Independent Annotation Checkpoint，暂停等待独立验收） |
| 未完成任务 | 负责人独立验收、第一批独立 AI C1 标注、BR-R2～BR-R5 与里程碑 C（均未批准） |

隔离方式选择独立 worktree，不使用 `git reset` / `git clean` / `stash`，不触碰 `my_agent` 主工作树与 `ae-expansion` 分支；主分支与云端生产环境均未改动。

## 2. 技术栈与实际前端结构

- 框架：Streamlit `1.68.0`（Python 3.13.9，依赖见 `requirements.txt`）；没有 React/Vue/构建工具/前端包管理器。
- 依赖：`PyYAML 6.0.4`、`chromadb 1.5.9`、`openai 3.69.1`、`python-dotenv 1.2.4`、`requests 2.34.2`、`sqlglot 30.40.0`、`plotly 7.2.0`、`pymupdf 2.3`、`openpyxl 3.1.5`。
- 页面入口：`app.py`（933 行），`main()` 中 `st.set_page_config`、`ui_style.apply_theme()`、`_require_password()`、`_check_database()`、`st.tabs(...)`；通过 `HELIX_MILESTONE_B_UI=1`、`HELIX_BR_BATCH_UI=1` 控制扩展页签。
- 样式与品牌资源：`ui_style.py`（71 行，注入 CSS + HTML 片段）、`ui_art.py`（74 行，SVG Logo 与装饰螺旋）、`workspace.css`（181 行，纯 CSS Variables 与 Streamlit 选择器覆盖）、`.streamlit/config.toml`（Streamlit 内置浅色主题配置）。
- 子页面模块：`literature/workspace.py`（159 行，普通知识问答/全文文献问答/AI 方法专题）、`nucleic/workbench.py`（655 行，小核酸数据库/专利提取工作台/人工审核工作台/BR 批量提取）。
- 状态管理：Streamlit `st.session_state`（对话、筛选、引用、审核表单）；主题当前由 `.streamlit/config.toml` 固定 `base = "light"`，**尚无 Light/Dark/System 切换机制**。
- 图表：`plotly.graph_objects` 水平条形图（`app.py::_bar_chart`），颜色当前硬编码 `#00685E` 等。
- 图标：Streamlit Material Symbols `:material/...:`；现有 `page_icon="🧬"`（Emoji）。
- 字体：系统字体栈 `"Segoe UI","Microsoft YaHei","PingFang SC",sans-serif`；无外部字体 CDN。
- 静态资产：`docs/screenshots/` 下 5 张 2026-12-17 历史截图；除 `workspace.css` 外无 `.svg`/`.html`/`.png` 运行时静态资源；Logo 为 `ui_art.LOGO` 内联 SVG（常见双螺旋造型）+ `helix()` 投影螺旋大幅装饰背景。

## 3. 品牌名称与旧标识使用位置（实测）

面向用户、属于本专项迁移范围：

| 位置 | 当前值 |
| --- | --- |
| `app.py:873` 浏览器 Tab 标题 | `Helix · 小核酸研究台` |
| `app.py:874` 浏览器图标 | `🧬` |
| `ui_style.py:21` 顶栏品牌 | `<b>Helix</b><span>小核酸研究台</span>` |
| `ui_style.py:27` 登录页品牌 | 同上 |
| `ui_style.py:24-34` 登录页文案 | `siRNA RESEARCH` / `小核酸药物研究助手` / 查阅文献证据… |
| `ui_style.py:38-44` 首页文案 | `RESEARCH ASSISTANT` / `探索小核酸药物研究` |
| `ui_style.py:13`、`workspace.css:1` | `--helix`、`--mark` 与 `/* Helix · layout and color */` 注释 |
| `.streamlit/config.toml` | `primaryColor = "#00796c"` 等旧品牌色 |
| `ui_art.py:13-19` | 旧双螺旋 Logo（禁止作为 Nucleo 最终 Logo） |

不属于本专项迁移范围（保持 Helix 以保证科研数据、评测与脚本兼容）：Python 包名 `nucleic`/`literature`/`rag`、数据库 `system_logs.db` 与 `nucleic_db.sqlite3`、表名与列名（如 `source_type='helix_candidate'`、`helix_generic` 导出格式）、环境变量 `HELIX_*`、脚本 `Start-Helix*.ps1`、GitHub 仓库 `Helix`、历史 Tag 与历史文档、独立标注任务包 `Helix_Independent_Annotation_Batch01_v0.8.2`、评测器与内部语义常量。详见 `BRAND_MIGRATION_MAP.md`。

## 4. 接口契约与数据边界

- 数据读取：`database.connect(db_path, readonly=True)` 只读查询 `trials`、`pipeline`、`documents`、`chunks_fts`、`chat_logs`、`tool_logs`、`feedback`、`ingest_log`；默认路径 `SIRNA_DB_PATH` 或仓库根 `system_logs.db`。
- 问答：`rag.agent.answer_query(...)` 返回 `ok/route/answer/sources/sql/rows/log_id/latency_ms/routing/used_llm/invalid_citations/...`；`app.py::_render_qa_pair` 消费这些字段。
- 文献子工作台：`literature.workspace.render(db_path)` 返回 `bool`，`True` 表示已接管智能问答页签；受 `HELIX_READER_DIGEST` 本机负责人解锁保护。
- 专利子工作台：`nucleic.workbench` 使用独立 SQLite（`HELIX_NUCLEIC_DB` 或 `output/milestone-b-runtime/nucleic_db.sqlite3`），提供候选/审核/证据重放/导出，禁止视觉改版触碰审核事务、证据闸门、内容哈希与各导出格式。
- **独立标注隔离**：`output/Helix_Independent_Annotation_Batch01_v0.8.2/`、`Helix_Independent_Annotation_Workbook_v0.8.2.xlsx`、`Helix_Annotation_Schema_v0.8.2.json` 属负责人与独立标注方边界；本专项只登记路径与存在性，不读取其中答案内容，不在预览页使用其内容。

## 5. 现有功能 vs 未来设计建议（严格区分）

### 5.1 现有功能（必须全部保留、不得虚构扩展）

1. 密码登录（普通用户 / 管理员角色分离）与退出登录。
2. 智能问答（含文献工作台三档切换：普通知识问答 / 全文文献问答 / AI 方法专题）、流式预览、示例问题、来源展开、SQL 明细展开、有用/没用反馈、新对话。
3. 管线速查：关键词/最高阶段/状态筛选、分布条形图、CSV 下载、明细表。
4. 试验复盘：关键词/状态/分期筛选、四项指标、状态与分期条形图、终止/撤回原因表、CSV 下载、明细表。
5. 系统日志（仅管理员）：表行数指标、最近问答/SQL 审计/反馈/入库批次表、刷新。
6. 里程碑 B 扩展（`HELIX_MILESTONE_B_UI=1`）：小核酸结构化数据库（检索/证据重放/训练准入/表格风险/官方参考分区/导出）、专利提取工作台（网页导入映射、PDF 上传提取、任务状态）、人工审核工作台（原文证据对照、审核/拒绝/证据不足/修订、证据闸门、QC 解除、冻结发布、批量审核、审核历史）。
7. BR 批量提取（`HELIX_BR_BATCH_UI=1`）：入队、任务进度、执行下一条/暂停/恢复、审核队列说明。

### 5.2 未来设计建议（仅文档登记，不进入正式导航与功能）

- 独立「文献知识库」一级页面：当前真实形态是智能问答页内的三个 radio 视图以及问答来源展开，没有独立文献 CRUD 页面。
- 独立「序列与化学修饰浏览器」：当前真实形态是数据库/审核工作台内的只读序列输入与修饰解析表，没有独立浏览器页。
- 独立「数据集管理」与「系统设置」一级页面：当前数据集导出在数据库工作台内，系统设置仅有`.env`/`config.toml`，**没有用户可见设置页**；本期仅在原型文档中标注为未来概念，不新增假功能入口。主题切换则通过全局页眉控件实现（UI-3 阶段新增的真实可用偏好设置，不涉及科研数据）。
- 可折叠侧边栏：Streamlit 现有原生侧边栏未启用；UI-3 可在不破坏现有全部 `st.tabs` 与深层交互的前提下，以纯前端 CSS + 顶部导航实现折叠式导航与信息层级升级，不重写路由。

## 6. 当前界面已observable的客观问题（基线实测）

1. 顶栏与页签在宽屏（1440px）启用 7 个页签时发生重叠：`[role="tablist"]` 用负 margin 上提到 74px 顶栏内，遮挡品牌描述「小核酸研究台」并裁切「人工审核工作台」（见 `baseline/02_home_qa_light.png`）。
2. 旧 Logo 是常见 DNA 双螺旋 + 圆角绿方块，登录页与问答首页使用大面积螺旋装饰插画，不符合 Nucleo「科研极简融合风」与原创抽象标志要求。
3. 深色主题缺失：`.streamlit/config.toml` 固定 `base = "light"`，`workspace.css` 大量硬编码浅色 hex。
4. Plotly 条形图颜色硬编码（`app.py:352-364`），与 Design Tokens 不联动。
5. 语义色未体系化：成功/警告/错误/待审核/未知/未验证/禁用在 Streamlit 默认组件中仅靠颜色与文案，缺少统一规范。

## 7. 风险与约束清单

- 任何对 `app.py` 页签标签文字的改动不得改变 `st.tabs` 顺序与 `extra[index]` 对应关系，不得改动所有 `key=` 参数（测试与用户会话依赖）。
- `workspace.css` 对 Streamlit 1.68 DOM 选择器（`st-key-*`、`stApp`、`stTabs`）强耦合；改版后必须实测所有 7～8 个页签及登录态。
- 主题切换如果用 `st.html` 注入 CSS 变量并写入 `localStorage`，需防止刷新闪烁；不得触碰科研数据或任何密钥。
- 禁止读取独立标注答案；禁止修改科研算法、审核语义与导出格式。
