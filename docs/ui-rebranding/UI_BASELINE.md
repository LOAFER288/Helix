# UI-0 基线记录（改动前冻结）

- 记录时间：2026-12-25（GMT+8）
- 分支与提交：`feature/ui-rebranding` @ `92c8025e32356a0a436022d2571774295d35018f`（`main` / `v0.8.2`）
- 运行环境：Windows x64，Python 3.13.9（`E:\云端RAG智能体系统\my_agent\.venv`），Streamlit 1.68.0，Plotly 7.2.0，Node.js 22.23.4 + playwright-cli 1.66.1 + Google Chrome。
- 隔离措施：界面验收使用 `E:\云端RAG智能体系统\output\ui-rebranding-runtime\system_logs.db`（由 `my_agent/system_logs.db` 逐字节复制，SHA-256 `dbdfe7b3…75d0f`），以 `SIRNA_DB_PATH` 注入；专利库只读指向 `output/milestone-b-runtime/nucleic_db.sqlite3`。运行时显式置空 `DEEPSEEK_API_KEY`、`DASHSCOPE_API_KEY`，**付费 API 调用 0 次、费用 0 元**，云端生产（`121.43.121.187:8501`）未改动。

## 1. 工程基线（实际命令与结果）

| 项目 | 命令 | 结果 |
| --- | --- | --- |
| 自动化测试 | `python -m unittest discover -s tests -v` | `EXIT=0`，`Ran 431 tests in 163.395s`，**431/431 OK**，0 失败、0 跳过 |
| 历史 RAG 离线评测 | `python evaluation/eval.py` | `EXIT=0`，规则路由 50/50、文献题 BM25 Hit@5 18/20、查表 SQL 15/15、混合 SQL 15/15、混合 BM25 13/15、**整题通过 46/50** |
| 前端启动 | `python -m streamlit run app.py --server.address 127.0.0.1 --server.port 8514 --server.headless true` | `/_stcore/health` HTTP 200，登录及 7 个页签可访问 |
| 真实浏览器验收 | playwright-cli（Chrome，1440×900）登录并逐页签截图 | 9 张截图，`console error = 0`、`pageerror = 0` |

基线截图保存在 `docs/ui-rebranding/baseline/`：

- `01_login_light.png`：登录页（旧 Helix 品牌与双螺旋插画）
- `02_home_qa_light.png`：智能问答首页（含顶栏/页签重叠缺陷）
- `03_tab_0_light.png`～`09_tab_6_light.png`：智能问答、管线速查、试验复盘、小核酸数据库、专利提取工作台、人工审核工作台、BR 批量提取

静态科研数据与现有界面文件哈希记录在 `docs/ui-rebranding/baseline/integrity_baseline.json`，含 `data/`（500 个文件）聚合哈希与 `docs/screenshots/`（5 个文件）聚合哈希；复跑完整性核查时逐项对照。

## 2. 关键用户流程基线

| 流程 | 实测情况 |
| --- | --- |
| 登录（普通用户） | 通过，`access_role=user`，无管理员日志页签 |
| 登录（管理员） | 通过，`access_role=admin`，`st.tabs` 追加「系统日志」 |
| 页签切换（7 个） | 全部成功渲染，无控制台错误 |
| 首页统计数字（隔离库真实值） | 文献摘要 487 篇、药品说明书 8 份、药物管线 40 条、临床试验 220 项 |
| 管线筛选 / 试验筛选 | `tests/test_ui_stage5.py` 在基线套件内通过；保持原 `key=` 与行为 |
| 问答与反馈 | 基线套件 `test_example_prefills_without_submitting` 通过；无密钥时 RAG 回答走拒答/提示，不调用付费模型 |

## 3. 历史失败说明

本次基线套件与 RAG 评测无失败项。RAG 46/50 是项目历史已知结果（4 题文献 BM25 未命中），**不是本专项引入的退化**；本专项不修改检索或算法。

## 4. 性能基线（可测项）

- 完整自动化套件 431 项总耗时 163.395 s（含所有科研回归，非纯前端指标）。
- 50 题离线 RAG 评测 4 s。
- 静态前端资源：`workspace.css` 13,241 B + `ui_style.py` 2,321 B + `ui_art.py` 3,665 B（含生成的装饰 SVG 内联字符串）；无打包 JS/CSS。
- 浏览器加载：1440×900 下登录页与首页在 `networkidle` + 2.5～3.0 s 等待后完成渲染（Streamlit WebSocket 首屏）。

## 5. 冻结约束

- 本基线作为 UI-6 回归对照，不得改写基线数值或删减测试。
- 若后续测试环境出现外部服务波动，必须记录条件与差异，不以修改预期掩盖退化。
