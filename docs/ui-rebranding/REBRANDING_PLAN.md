# Nucleo 品牌重塑执行计划

## 1. 品牌定位（负责人已确认）

- 品牌名：`Nucleo`
- 中文描述：`核酸科研智能工作台`
- 英文描述：`Nucleic Acid Research Intelligence`
- 标语：`From evidence to discovery.`
- 美术风格：科研极简融合风；默认浅色主题，支持深色与跟随系统
- 设计参考原则：Linear（信息层级与效率）、Vercel/Geist（现代工程语言）、Benchling（专业科研数据展示）、Perplexity（研究问答与引用）——仅借鉴原则，不复制品牌与专有素材

## 2. 优先级与红线

科研数据正确性 > 原始证据完整性 > 现有功能可靠性 > 用户操作效率 > 视觉设计质量 > 实现成本。

严守 `UI_AUDIT.md` 与任务授权 §1.1 全部禁止事项：不改科研算法/数据库结构/审核事务/Gold 数据/评测答案/独立标注隔离/历史冻结版本/正式版本号；不调付费 API；不改云端生产；不合并主分支；不创建正式发布 Tag。

## 3. 阶段划分与门禁

| 阶段 | 内容 | 产物 | 门禁 |
| --- | --- | --- | --- |
| UI-0 | 审计、隔离 worktree、基线冻结 | `UI_AUDIT.md`、`UI_BASELINE.md`、`PAGE_INVENTORY.md`、`REBRANDING_PLAN.md`、基线哈希与截图 | 已完成 |
| UI-1 | 三套原创 Logo、品牌规范、Design Tokens、图标系统、迁移映射 | `BRAND_GUIDELINES.md`、`DESIGN_TOKENS.md`、`ICON_SYSTEM.md`、`LOGO_CONCEPTS.md`、`BRAND_MIGRATION_MAP.md`、SVG 资产与品牌展示页 | 完成并可视化提交 |
| UI-2 | 关键页面高保真原型（浅/深、三套 Logo、多分辨率与状态） | `docs/ui-rebranding/preview/` 本地 HTML 预览页与截图 | **第一验收节点：暂停，等待负责人确认最终 Logo 与视觉方案** |
| UI-3 | 设计系统与全局框架落地（CSS Variables、公共样式与主题切换） | `workspace.css`、`ui_style.py`、主题偏好逻辑、品牌资源 | 负责人确认后连续执行 |
| UI-4 | 科研页面专项重构（保持全部 `st.key`、查询与审核语义） | `app.py`、`literature/workspace.py`、`nucleic/workbench.py` 的纯表现层改动 | 逐页浏览器核对 |
| UI-5 | 响应式、WCAG 2.2 AA 适用项、性能对照 | 可访问性与性能记录 | 无退化或如实披露 |
| UI-6 | 完整回归、新增 UI 测试、真实浏览器验收、完整性核查 | `UI_REGRESSION_REPORT.md`、`UI_ACCEPTANCE_REPORT.md`、前后对照截图 | 与 `UI_BASELINE.md` 对照，全部如实记录 |

## 4. 技术路线（沿用 Streamlit）

- 不更换框架/构建工具/路由/状态管理；不引入大型 UI 框架与外部字体 CDN。
- 以 `workspace.css` 为 Design Tokens 单一来源，通过 `:root`（浅色）与 `[data-nucleo-theme="dark"]` / `@media (prefers-color-scheme: dark)`（深色）驱动全部语义变量；页面组件只使用 `var(--n-...)` 语义变量。
- 主题切换：`Light` / `Dark` / `System` 三态，用户主动选择写入浏览器 `localStorage`（不涉及科研数据）；通过短内联脚本在首帧前应用主题以避免闪烁；Streamlit 原生主题色同步通过 `st.get_option` 不可运行时改写，故组件层由 CSS 变量统一覆盖。
- 全局框架：保留 `st.tabs` 与全部现有 `key`，通过 CSS 重构顶栏与页签布局解决宽屏重叠，并新增真实可用的主题控件与可折叠侧边栏视觉层级；不伪造新业务模块。
- Logo：原创 SVG 文件放 `docs/ui-rebranding/assets/`（供设计与预览使用）与原样内联到 `ui_art.py`（运行时零外部依赖）。

## 5. 验收与提交策略

按「审计与设计规范 → 品牌资源与 Tokens → 原型预览 →（负责人确认后）全局框架 → 页面重构 → 主题与响应式 → 测试与报告」顺序以 Conventional Commits 小步提交到 `feature/ui-rebranding`；不推送主分支，不创建正式 Tag，不部署生产。第一验收节点后等待负责人明确确认。
