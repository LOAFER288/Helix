# Nucleo 图标系统

## 1. 体系与约束

- 现有项目使用 Streamlit Material Symbols（`:material/...:`）。沿用该体系以保证零新增依赖、零外部 CDN、与 Streamlit 1.68 兼容；**不引入 Lucide 前端包**。
- 统一线宽观感（Material Symbols 默认 1.75–2 视觉线宽）、统一尺寸（16 / 18 / 20 px）、统一基线对齐（`vertical-align: middle`）。
- 图标仅辅助文字，重要科研操作（审核、发布、导出、修订、导入、解除 QC）必须有明确文字标签；不明确图标按钮必须提供 `help`（tooltip）与可访问名称。
- 禁止 Emoji 作为正式功能图标（现有 `page_icon="🧬"` 随品牌迁移改为 SVG favicon）。

## 2. 语义映射（真实功能覆盖）

| 功能 | Material 图标名 | 文字标签要求 |
| --- | --- | --- |
| 工作台首页 / 概览 | `dashboard` | 工作台 |
| 科研智能助手 | `chat_bubble_outline` / `science` | 智能问答 |
| 文献知识库（现有全文问答与专题） | `menu_book` | 全文文献问答 / AI 方法专题 |
| 专利检索 | `search` | 检索管线 / 检索试验 / 参考库检索 |
| 专利解析 | `description` | 专利提取工作台 |
| 数据提取 | `table_view` / `content_paste_go` | 启动提取任务 |
| OCR | `scan_text` | 局部 OCR（勾选标签） |
| 核酸序列 | `biotech` | 序列 / 原始序列 / 标准化序列 |
| 化学修饰 | `chemistry` | 修饰记法 / 修饰注释 |
| 数据审核 | `fact_check` / `rate_review` | 人工审核工作台 / 审核通过 |
| 数据集 | `database` / `dataset` | 小核酸结构化数据库 / 下载 |
| 原始证据 | `find_in_page` / `article` | 查看原文证据 / 证据重放 |
| 搜索 | `search` | 通用 |
| 筛选 | `filter_list` | 筛选区 |
| 导入 | `upload_file` / `file_upload` | 导入原件 / 表格导入 |
| 导出 | `download` | 下载 CSV / 生成导出文件 |
| 设置（仅主题偏好） | `dark_mode` / `light_mode` / `settings_brightness` | 主题：浅色 / 深色 / 跟随系统 |
| 系统状态 | `monitor_heart` / `verified` / `warning` / `error` | 健康状态、异常与未验证必须配文字 |

## 3. 状态图标与语义色配合

| 状态 | 图标 | 语义色令牌 | 文案示例 |
| --- | --- | --- | --- |
| 人工审核通过 | `verified` | `--n-sem-success-fg/bg` | 人工审核通过 |
| 提取候选待审 | `schedule` | `--n-sem-pending-fg/bg` | 候选·待审核 |
| 证据已定位/可重放 | `find_in_page` | `--n-sem-info-fg/bg` | 证据已定位 |
| 未验证/证据不足 | `help_center` | `--n-sem-unverified-fg/bg` | 未验证 |
| 未知/不可估计 | `remove_outline` | `--n-sem-unknown-fg/bg` | 不可估计 |
| 失败/阻断 | `error_outline` | `--n-sem-error-fg/bg` | 失败 |
| 注意/告警 | `warning_amber` | `--n-sem-warning-fg/bg` | 注意 |
| 禁用 | `block` | `--n-sem-disabled-fg/bg` | 不可用 |

图标与语义色**不得**单独表达「科研正确」：例如 `verified` 只用于后端审核事务真实通过的记录，不用于模型高置信度预测。
