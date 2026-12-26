# 页面与组件清单（基于真实仓库）

## 1. 路由与页签机制

本系统为 Streamlit 单页应用，`app.py::main()` 通过 `st.tabs(labels + ["系统日志"] if is_admin)` 组织视图，**没有 URL 路由系统**。所有深层链接以 `?` 查询参数或 Streamlit 会话态存在；没有 SPA 路由重写。页签顺序与 `extra[]` 索引绑定，改版必须保持顺序和 `key=` 不变。

启用开关（环境变量）：
- `HELIX_MILESTONE_B_UI=1` → 追加「小核酸数据库」「专利提取工作台」「人工审核工作台」
- `HELIX_BR_BATCH_UI=1` → 追加「BR批量提取」
- `ADMIN_PASSWORD` 且以管理员密码登录 → 追加「系统日志」

## 2. 页面清单（真实存在）

| # | 页面/视图 | 入口与文件 | 核心功能 | 现有原子与关键 `key` | 改版策略 |
| --- | --- | --- | --- | --- | --- |
| 0 | 登录与访问验证 | `app.py::_require_password`、`ui_style.login_art` | 密码校验、用户/管理员角色区分、错误与缺配置提示 | `login_panel`、`login_content`、`login_form`、`login_password` | 品牌重塑；双栏极简，移除大面积螺旋插画 |
| 1 | 全局应用框架（顶栏 + 页签 + 页脚） | `app.py::main`、`ui_style.brand/render_footer`、`workspace.css` | 品牌标识、角色提示、退出登录、页签导航、数据来源脚注 | `topbar`、`logout` | 修复宽屏页签重叠；引入主题切换入口；统一 Design Tokens |
| 2 | 智能问答（主） | `app.py::render_qa_tab`、`_render_qa_pair`、`_show_sources`、`_show_sql_details` | 提问、流式预览、示例问题、来源/原文节选/SQL 展开、反馈、新对话、知识概览 | `ask_hero`/`ask_compact`、`qa_form`、`qa_input`、`example_0..3`、`answer_panel`、`new_chat` | 保留全部交互与 `key`；强化引用层级与状态标签 |
| 2a | 文献工作台：普通知识问答 | `literature/workspace.py::render` | 返回 `False` 交由 `render_qa_tab` | `research_page` | 不改逻辑 |
| 2b | 文献工作台：全文文献问答 | `literature/workspace.py::unlock/reader/show_hit` | 本机负责人临时口令解锁、论文限定、证据范围/检索方式/回答范围、原文定位与 SHA-256 | `owner_gate`、`reader_token`、`reader_lock`、`reader_paper`、`reader_layer`、`reader_mode`、`reader_route`、`research_question`、`reader_question`、`reader_clear`、`reader_refs` | 仅视觉容器与状态标签优化 |
| 2c | 文献工作台：AI 方法专题 | `literature/workspace.py::topics` | 书目卡片按专题/字段/证据等级筛选与展开 | `topic_group`、`topic_query` | 仅视觉容器优化；明确 L0 书目与未存全文 |
| 3 | 管线速查 | `app.py::render_pipeline_tab` | 关键词/阶段/状态筛选、阶段与递送系统分布图、CSV 下载、明细表 | `pipeline_filters`、`pipeline_keyword`、`pipeline_phase_filter`、`pipeline_status_filter`、`pipeline_reset`、`chart_pipeline_*`、`pipeline_results`、`pipeline_download`、`pipeline_table` | 统一筛选栏、图表配色 Token 化、表格高密度样式 |
| 4 | 试验复盘 | `app.py::render_trials_tab` | 筛选、四项指标、状态与分期图、终止/撤回原因表、CSV 下载、明细表 | `trials_filters`、`trials_keyword`、`trials_status_filter`、`trials_phase_filter`、`trials_reset`、`trial_metrics`、`chart_trials_*`、`trials_results`、`trials_stopped_table`、`trials_table` | 同上；保持指标口径与原因原文 |
| 5 | 小核酸结构化数据库 | `nucleic/workbench.py::render_database_workbench` | 完整性指标、有效 revision 行检索、证据重放、训练准入、表格风险队列、官方参考分区、网页导入映射、数据导出 | `n_db_*`、`n_ref_*`、`n_exp_*`、`n_table_upload`、`n_map_*`、`n_import_candidates` | 统一容器/筛选栏/状态徽标；不改导出格式与 SQL |
| 6 | 专利提取工作台 | `nucleic/workbench.py::render_extraction_workbench` | 预设与自定义配置、PDF 导入、提取任务、任务日志、取消、低置信度提示 | `n_pre`、`n_fields`、`n_pages`、`n_ofmt`、`n_policy`、`n_ocr`、`n_ocr_pages`、`n_htmlfb`、`n_mode`、`n_nl`、`n_upload`、`n_html_up`、`n_start`、`n_task_sel`、`n_cancel` | 左右对照布局与状态卡；不触碰 OCR/解析算法 |
| 7 | 人工审核工作台 | `nucleic/workbench.py::render_review_workbench` | 原文证据 vs 候选对照、审核/拒绝/证据不足、人工修订、证据闸门、QC 解除、冻结发布、批量审核、审核历史 | `n_rev_*`、`n_reviewer`、`n_reason`、`n_approve`、`n_reject`、`n_insuff`、`n_revise`、`n_qc_*`、`n_formal_*`、`n_batch_*` | 高密度布局与语义色；**严禁**改审核事务/默认勾选/批量确认语义 |
| 8 | BR 批量提取 | `nucleic/workbench.py::render_br_batch_workbench` | 批量入队、任务进度、执行/暂停/恢复、审核队列说明 | `br_batch_*` | 统一状态与容器样式；无直接发布按钮保持不变 |
| 9 | 系统日志（管理员） | `app.py::render_logs_tab` | 表行数指标、最近问答/SQL 审计/反馈/入库批次、刷新 | `logs_refresh`、`logs_chat_table`、`logs_tool_table`、`logs_feedback_table`、`logs_ingest_table` | 统一表格样式；严禁泄露密钥或私有日志 |

## 3. 高保真原型覆盖范围（UI-2）

1. 全局应用框架（可折叠侧边栏 + 顶部导航 + 主题切换）
2. 工作台首页（真实数据摘要，标注来源）
3. 科研智能助手（问答 + 引用 + 拒答/无答案/错误状态）
4. 文献知识库（真实「全文文献问答 / AI 方法专题」视图，不虚构独立 CRUD）
5. 专利检索与解析 → 对应实际「管线速查 + 专利提取工作台」的检索/解析对照
6. 专利数据提取 → 对应实际「小核酸结构化数据库 + 专利提取工作台」
7. 科研数据审核 → 对应实际「人工审核工作台」
8. 序列与化学修饰展示 → 对应实际数据库/审核工作台内嵌的序列与修饰注释区
9. 数据集管理 → 对应实际数据库工作台的导出分区（独立一级页为未来概念）
10. 系统设置 → 仅主题偏好（真实可实现的设置项），API Key/数据库凭据不展示

原型中所有表格示例行均显著标注 `DEMO / MOCK`，首页统计数字如引用基线真实值则标注「来自隔离基线库」。
