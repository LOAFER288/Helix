# UI-6 回归测试与数据完整性核查报告（Nucleo）

- 日期：2026-12-25
- 分支：`feature/ui-rebranding`（基于 `main 92c8025` / `v0.8.2`，独立 worktree `E:/云端RAG智能体系统/ui-rebranding`）
- 运行环境：Windows，Python 虚拟环境 `E:/云端RAG智能体系统/my_agent/.venv`（Streamlit 1.68.0），Chrome（真实浏览器）
- 验收使用隔离副本 `output/ui-rebranding-runtime/system_logs.db`，未连接生产云端，未调用付费 API

## 1. 自动化测试对照

| 项目 | 改版前基线（UI-0） | 改版后（UI-6） | 结论 |
| --- | --- | --- | --- |
| `python -m unittest discover -s tests -v` | 431/431 OK，163.395 s | **440/440 OK**，178.688 s（含新增 9 项 Nucleo UI 测试） | 无退化，新增测试全通过 |
| `python evaluation/eval.py`（50 题离线 RAG） | 整题 46/50；规则路由 50/50；文献 BM25 Hit@5 18/20；查表 SQL 15/15；混合 SQL 15/15；混合 BM25 13/15；混合全部环节 13/15 | **整题 46/50**，各分项与基线完全一致 | 无退化（4 题历史失败非本专项引入） |
| 阶段 5 页面交互回归 `tests/test_ui_stage5.py` | 5/5 OK | 5/5 OK（按钮 key、标签、表格列、筛选重置与登出均保持） | 无退化 |
| 新增 `tests/test_ui_rebranding.py` | — | 9/9 OK（Logo 资产安全、Tokens、主题脚本、品牌文案、导航真实性、无外部 CDN、文档齐备、WCAG 对比度） | 通过 |

## 2. 真实浏览器验收

使用 Playwright Chrome 实际启动 `http://127.0.0.1:8514`，登录并逐一访问 7 个真实页签（`智能问答`、`管线速查`、`试验复盘`、`小核酸数据库`、`专利提取工作台`、`人工审核工作台`、`BR批量提取`）。

- 页面渲染：7/7 页签均正常打开；侧边栏导航项点击后真实切换对应页签，面包屑同步更新。
- 控制台：0 Errors、0 Warnings（仅 1 条 Streamlit 自身 `[VERBOSE] Password field is not contained in a form` 提示，基线同样存在）。
- 主题：浅色默认；深色与跟随系统可切换；`localStorage["nucleo-theme"]` 刷新后保持（实测选择深色→刷新→仍为深色）；跟随系统实测 OS 浅色→light、OS 深色→dark。
- 关键流程：登录、登出、筛选与重置、问题示例填入、侧边栏展开/收起、主题切换、引用与证据区均验证可用。
- 截图：`docs/ui-rebranding/after/` 下保存登录浅/深、首页浅色、全部 7 页签浅色、3 页签深色、1920/1440/1366/1024/390 响应式共 20+ 张真实截图；基线对照位于 `docs/ui-rebranding/baseline/`（9 张）。

### 响应式与可访问性实测

| 宽度 | 文档横向溢出(px) | 顶栏/页签重叠 | 主题控件可见 | 无名称图标按钮 |
| --- | --- | --- | --- | --- |
| 1920 | 0 | 否 | 是 | 0 |
| 1440 | 0 | 否 | 是 | 0 |
| 1366 | 0 | 否 | 是 | 0 |
| 1024 | 0 | 否 | 是 | 0 |
| 390 | 0 | 否 | 是 | 0 |

- 改版前 1440px 客观缺陷「顶栏与 7 个页签重叠并裁切页签」已消除（顶栏底 64px、页签顶 93px）。
- WCAG 2.2 AA 对比度：浅色与深色全部主色/文本/语义色组合经计算均 ≥ 4.5:1；`Brand Accent #328B78` 在浅色白底仅 4.12:1，按 UI-1 规范仅用于图形与大字号，正文强调使用 `--n-accent-text:#277565`（5.50:1）。
- 键盘 Tab 焦点可见性实测 `outline-width: 2px`；`prefers-reduced-motion` 已加入全局动效降级规则；图标按钮均带文字或 `aria-label`/`title`；科研状态不单靠颜色表达。

## 3. 性能与资源体积

| 指标 | 改版前 | 改版后 |
| --- | --- | --- |
| `workspace.css` | 13,241 B | 25,930 B（+12,689 B，含浅/深主题与响应式覆盖） |
| `ui_style.py` | 2,321 B | 8,504 B |
| `ui_art.py` | 3,665 B | 2,155 B（移除双螺旋生成代码） |
| 新增静态 SVG 与 Tokens | 0 | 6,829 B（方案 A 6 个 SVG + `nucleo-tokens.css`） |
| 新增前端依赖 | 0 | **0**（仍为 Streamlit 1.68 + Material Symbols，无外部 CDN） |
| 实测加载（Chrome 本地） | 未单独采集绝对耗时 | 登录页就绪约 1.72 s；登录到页签呈现约 0.41 s（131 个静态资源请求，0 错误） |

说明：改版前未采集浏览器绝对耗时，故不声明量化时间变化；仅记录静态资源体积增量与改版后实测值。

## 4. 科研数据与证据完整性核查

与 `docs/ui-rebranding/baseline/integrity_baseline.json` 对照明细：

| 目标 | 结论 |
| --- | --- |
| `data/`（500 个文件）聚合哈希 | **一致**（`08f97c991dd5…`） |
| `docs/screenshots/`（5 个历史截图）聚合哈希 | **一致**（`25e8c565047f…`） |
| `literature/workspace.py` | **一致**（`244ea8d5c67d…`） |
| `app.py`、`ui_style.py`、`ui_art.py`、`workspace.css`、`.streamlit/config.toml`、`nucleic/workbench.py` | 按预期变更（仅 UI/品牌与 3 处显示文字） |
| 生产库 `my_agent/system_logs.db` 与隔离副本哈希 | **一致**（`dbdfe7b3a7b9…`），本专项未写入任何科研数据库 |
| 独立标注任务包、Gold 数据、评测答案、历史冻结版本 | 未读取、未修改 |
| 云端 ECS 生产 | 未改动 |
| 付费 API | 0 元 |

## 5. 已知限制（如实披露）

1. **深色模式下 Canvas 数据表配色**：Streamlit 1.68 的 `st.dataframe` 使用 Glide Data Grid Canvas 绘制，单元格颜色由前端主题对象决定，不受页面 CSS 覆盖。实测在浏览器切换深色、临时将 `.streamlit/config.toml` 设为 `base="dark"`、以及独立暗色配置启动三种条件下，Canvas 表格仍呈浅色；而所有 DOM 组件（按钮、输入、下拉、上传、代码块、侧边栏、图表、卡片）均正确深色。受「不更换前端框架、不重写路由、不修改后端与降低功能」约束，未用 CSS 反色或改用 `st.table` 规避（会损害科研字段可读性或删除排序/列配置能力）。侧边栏在深色模式下以文字明确披露此限制。
2. 深色/浅色主题切换仅改变本机浏览器 `localStorage` 偏好，不改变服务端 `config.toml`；其他用户或新浏览器仍默认浅色，符合默认主题要求。
