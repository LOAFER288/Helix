# Nucleo Design Tokens

单一事实来源：`workspace.css` 的 CSS Variables（UI-3 落地）。本文档定义语义令牌与数值，所有页面与组件通过语义变量引用颜色，禁止在页面内重复硬编码品牌 hex（图表等第三方渲染需从同一组令牌读取）。

## 1. 颜色令牌

### 1.1 浅色主题（默认）

| 令牌 | 值 | 用途 |
| --- | --- | --- |
| `--n-brand-primary` | `#174C47` | 品牌主色、主要按钮背景、关键强调 |
| `--n-brand-accent` | `#328B78` | 图形点缀、图标高亮、大幅强调文本（≥18.66px 粗体或 ≥24px） |
| `--n-accent-text` | `#277565` | **可访问性微调**：常规字号强调文字与链接（白底 5.50:1） |
| `--n-bg` | `#F7F8F6` | 应用背景 |
| `--n-surface` | `#FFFFFF` | 卡片、表格、弹层表面 |
| `--n-surface-subtle` | `#F1F4F1` | 次级表面、表头、代码块 |
| `--n-text-primary` | `#202B29` | 正文与标题（白底 14.59:1） |
| `--n-text-secondary` | `#66756F` | 说明文字（白底 4.84:1；背景上 4.54:1） |
| `--n-border` | `#DFE5E1` | 常规描边 |
| `--n-border-strong` | `#C6D2CC` | 悬停/聚焦描边 |
| `--n-selected` | `#E5F0EB` | 选中态背景 |
| `--n-on-primary` | `#FFFFFF` | 主色上的文字（9.72:1） |
| `--n-focus-ring` | `#328B78` | 键盘焦点环 |

### 1.2 深色主题

| 令牌 | 值 | 用途 |
| --- | --- | --- |
| `--n-brand-primary` | `#86CCB6` | 品牌主色、文字强调（表面 8.88:1） |
| `--n-brand-accent` | `#4BA58E` | 图形点缀（表面 5.55:1） |
| `--n-accent-text` | `#86CCB6` | 常规字号强调文字与链接 |
| `--n-bg` | `#101715` | 应用背景 |
| `--n-surface` | `#18211E` | 卡片、表格、弹层表面 |
| `--n-surface-subtle` | `#1E2925` | 次级表面、表头、代码块 |
| `--n-text-primary` | `#E6EEEA` | 正文与标题（表面 13.95:1） |
| `--n-text-secondary` | `#9AAEA5` | 说明文字（表面 7.04:1） |
| `--n-border` | `#2D3C35` | 常规描边 |
| `--n-border-strong` | `#41564C` | 悬停/聚焦描边 |
| `--n-selected` | `#223D34` | 选中态背景 |
| `--n-on-primary` | `#101715` | 主色按钮上的文字（9.80:1） |
| `--n-focus-ring` | `#86CCB6` | 键盘焦点环 |

### 1.3 可访问性核验与调整理由

使用 WCAG 2.1/2.2 相对亮度公式逐对实测（记录于本文件）：

- 指定浅色 `Brand Accent #328B78` 在 `#FFFFFF` 上为 **4.12:1**、在 `#F7F8F6` 上为 **3.87:1**，满足大号文本与 UI 图形（≥3:1），**不满足**常规字号正文（≥4.5:1）。
- 因此保留 `#328B78` 作为 `Brand Accent`（图形、边框、大标题），**新增** `--n-accent-text: #277565`（白底 5.50:1 / 背景 5.16:1 / 其上白字 5.50:1）用于常规字号强调文字和链接；原色值未被替换，仅补充语义令牌。
- 深色主题全部指定色值均通过对应场景 AA 要求，无需调整。
- 其他核心对：浅色正文/表面 14.59:1、次级文字/背景 4.54:1、主色/白字 9.72:1；深色正文/表面 13.95:1、次级文字/表面 7.04:1、主色/表面 8.88:1。

### 1.4 独立语义色（与品牌色分离）

语义状态**不得仅靠颜色**，必须配合文字标签和/或图标；科研置信度、提取成功、证据已定位、人工审核通过是四种不同概念，使用不同令牌与不同文案。

| 语义 | 浅色 fg / bg | 对比度 | 深色 fg / bg | 对比度 | 强制文字标签 |
| --- | --- | --- | --- | --- | --- |
| Success（操作成功） | `#1E6B46` / `#E8F4EC` | 5.72:1 | `#7ED3A6` / `#1B3228` | 7.67:1 | 成功 |
| Warning（风险提示） | `#8A5A15` / `#FBF2E2` | 5.32:1 | `#E8BE7B` / `#322817` | 8.32:1 | 注意 |
| Error（失败/阻断） | `#A63A36` / `#FBECEA` | 5.58:1 | `#F29B95` / `#3A2220` | 6.92:1 | 失败 |
| Information（说明） | `#225E8C` / `#E9F2F9` | 6.08:1 | `#8EC3E8` / `#1A2C3A` | 7.59:1 | 说明 |
| Pending（待人工审核） | `#7A5B1E` / `#FAF2DF` | 5.63:1 | `#E4C989` / `#312A19` | 8.82:1 | 候选·待审核 |
| Unknown（未知/不可估计） | `#5C6670` / `#EEF1F3` | 5.16:1 | `#B3C0C6` / `#252E32` | 7.44:1 | 未知/不可估计 |
| Unverified（未验证/证据不足） | `#6B4D86` / `#F2EDF8` | 6.02:1 | `#C9B3E4` / `#2C2438` | 7.80:1 | 未验证 |
| Disabled（禁用） | `#5A6662` / `#EFF2F0` | 5.30:1 | `#8FA09A` / `#242E2B` | 5.11:1 | 不可用 |

严格区分规则：
- 「模型/规则提取成功」→ `Pending` + 文案「候选·待审核」，**不得**使用 `Success`。
- 「证据可重放/原文已定位」→ `Information` + 文案「证据已定位」，只陈述定位事实，不等于结论正确。
- 「人工审核通过」→ `Success` + 文案「人工审核通过」（仅后端审核事务确实通过时）。
- 「证据不足/不可估计/低置信度」→ `Unverified` / `Unknown`，保留异常与歧义，不隐藏。

## 2. 排版令牌

- 字体栈：
  - `--n-font-sans: "Inter", "Segoe UI", "Microsoft YaHei", "PingFang SC", -apple-system, sans-serif`
  - `--n-font-mono: "JetBrains Mono", "Cascadia Mono", "Consolas", "SFMono-Regular", monospace`（仅本地/系统字体，无 CDN）
- 字号/行高：`--n-text-xs: 12px/1.5`、`--n-text-sm: 13px/1.55`、`--n-text-base: 14px/1.6`、`--n-text-md: 16px/1.6`、`--n-text-lg: 20px/1.4`、`--n-text-xl: 26px/1.3`、`--n-text-display: 34px/1.25`。
- 字重：常规 400、中等 500、半粗 600、粗 700；中文避免过细字重。
- 数字：统计与表格数值使用 `font-variant-numeric: tabular-nums`。
- 科研序列与原始修饰记法：强制 `--n-font-mono`，不自动大小写转换，不截断隐藏，允许横向滚动与完整复制。

## 3. 间距、圆角、边框、阴影、动效

| 令牌 | 浅色/深色共用值 |
| --- | --- |
| `--n-space-1` ～ `--n-space-8` | 4 / 8 / 12 / 16 / 20 / 24 / 32 / 40 px |
| `--n-radius-sm` / `md` / `lg` | 6 / 10 / 14 px（克制圆角，不使用大胶囊） |
| `--n-border-width` | 1 px |
| `--n-shadow-sm` | `0 1px 2px rgba(16, 23, 21, .05)` |
| `--n-shadow-md` | `0 6px 20px rgba(16, 23, 21, .07)` |
| `--n-motion-fast` / `normal` | 120 ms / 180 ms，`cubic-bezier(.2,.8,.2,1)` |
| `--n-focus-outline` | `2px solid var(--n-focus-ring); outline-offset: 2px` |
| `--n-icon-sm` / `md` / `lg` | 16 / 18 / 20 px（线宽统一 1.75） |
| `--n-sidebar-w` / `--n-sidebar-w-collapsed` | 232 px / 60 px |

`@media (prefers-reduced-motion: reduce)` 下所有过渡与动画归零。

## 4. 主题切换语义

- `data-nucleo-theme="light" | "dark" | "system"` 挂在根容器；`system` 由 `matchMedia('(prefers-color-scheme: dark)')` 解析。
- 用户主动选择写入 `localStorage['nucleo-theme']`（非科研数据、非凭据）；未选择时默认 `light`。
- 首帧前短内联脚本读取偏好并写入 `data-nucleo-theme`，避免刷新闪烁。
