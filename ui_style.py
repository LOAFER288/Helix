#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""页面美化样式集中管理。

只用 st.html 注入 CSS 与 HTML 片段，不产生 st.markdown 元素，因此不会干扰
``tests/test_router_sql_app.py`` 里对问答 markdown 顺序的断言。

配色：以科研青蓝（teal）为主色，辅以中性灰与少量语义色（强调、成功、警示），
整体克制、专业，适合课程答辩演示。
"""

from __future__ import annotations

from typing import Optional

import streamlit as st

# 主色板
PRIMARY = "#0e7c86"
PRIMARY_DARK = "#0a5f68"
PRIMARY_LIGHT = "#e6f4f5"
INK = "#1c2b30"
MUTED = "#5b6b70"
BORDER = "#e2eaec"

# 图表配色：按阶段语义从深到浅，语义一致
PHASE_COLORS = {
    "Approved": "#0a5f68",
    "Phase 3": "#0e7c86",
    "Phase 2": "#2a9aa3",
    "Phase 1/2": "#5cb8be",
    "Phase 1": "#96d2d6",
}
BAR_PALETTE = ["#0e7c86", "#2a9aa3", "#0a5f68", "#5cb8be", "#1f7f8c", "#7ec8cd", "#14606a", "#a3dadd"]

# ---------------------------------------------------------------------------
# CSS：隐藏装饰、统一字体、美化 tabs / metric / dataframe / input / button / 徽章
# ---------------------------------------------------------------------------

_CSS = """
<style>
/* 隐藏 Streamlit 右上角的 Deploy 按钮与默认菜单，本地演示更干净 */
[data-testid="stAppDeployButton"] { display: none !important; }
#MainMenu { display: none !important; }
footer[data-testid="stFooter"] { display: none !important; }

/* 页面容器：收紧顶部留白，内容更有呼吸感 */
.block-container { padding-top: 2.2rem; padding-bottom: 4rem; }

/* 全局字体：中文优先无衬线，数字等宽感 */
html, body, [class*="css"] {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei",
                 "PingFang SC", "Hiragino Sans GB", "Source Han Sans SC", sans-serif;
}

/* 顶部品牌横幅 */
.hero-banner {
    background: linear-gradient(120deg, #0a5f68 0%, #0e7c86 62%, #1f9aa3 100%);
    border-radius: 16px;
    padding: 26px 30px 22px 30px;
    color: #ffffff;
    margin-bottom: 8px;
    box-shadow: 0 8px 24px rgba(10, 95, 104, 0.18);
}
.hero-banner .hero-kicker {
    font-size: 12px; letter-spacing: 2px; font-weight: 600;
    text-transform: uppercase; opacity: 0.85; margin: 0 0 8px 0;
}
.hero-banner h1 {
    font-size: 28px; font-weight: 700; margin: 0 0 8px 0; line-height: 1.3;
    color: #ffffff;
}
.hero-banner .hero-desc {
    font-size: 13.5px; line-height: 1.7; margin: 0; opacity: 0.92;
    max-width: 1000px;
}
.hero-tags { margin-top: 14px; }
.hero-tags span {
    display: inline-block; font-size: 11.5px; font-weight: 500;
    background: rgba(255,255,255,0.16); border: 1px solid rgba(255,255,255,0.28);
    padding: 3px 11px; border-radius: 999px; margin: 0 8px 4px 0;
}

/* 页签：更清晰的选中态 */
[data-testid="stTabs"] [role="tablist"] { gap: 6px; border-bottom: 1px solid #e2eaec; }
[data-testid="stTabs"] [data-baseweb="tab"] {
    font-size: 14.5px; font-weight: 600; padding: 10px 18px 12px 18px;
    color: #5b6b70; border-radius: 8px 8px 0 0;
}
[data-testid="stTabs"] [data-baseweb="tab"][aria-selected="true"] {
    color: #0a5f68;
}
[data-testid="stTabs"] [data-baseweb="tab-highlight"] {
    background-color: #0e7c86 !important; height: 3px; border-radius: 3px;
}

/* 指标卡：描边 + 顶部色条 + 大号数字 */
[data-testid="stMetric"] {
    background: #ffffff; border: 1px solid #e2eaec; border-top: 3px solid #0e7c86;
    border-radius: 12px; padding: 14px 16px 12px 16px;
    box-shadow: 0 2px 10px rgba(28,43,48,0.04);
}
[data-testid="stMetricLabel"] p { color: #5b6b70 !important; font-size: 13px; font-weight: 600; }
[data-testid="stMetricValue"] div { color: #0a5f68 !important; font-size: 30px; font-weight: 700; }

/* 数据表格：更细的边框与表头底色 */
[data-testid="stDataFrame"] { border: 1px solid #e2eaec; border-radius: 10px; overflow: hidden; }

/* 信息提示条：淡青底、青色边框 */
[data-testid="stAlert"] { border-radius: 10px; }

/* 主按钮（提问 / 进入系统）：实心主色 */
[data-testid="stBaseButton-secondaryFormSubmit"],
button[kind="primaryFormSubmit"], button[kind="primary"] {
    background: #0e7c86 !important; border: 1px solid #0e7c86 !important;
    border-radius: 8px !important; font-weight: 600 !important;
    color: #ffffff !important; padding: 6px 18px !important;
}
[data-testid="stBaseButton-secondaryFormSubmit"]:hover,
button[kind="primaryFormSubmit"]:hover, button[kind="primary"]:hover {
    background: #0a5f68 !important; border-color: #0a5f68 !important;
    color: #ffffff !important;
}
[data-testid="stBaseButton-secondaryFormSubmit"] p,
button[kind="primaryFormSubmit"] p { color: #ffffff !important; }

/* 输入框 / 下拉框：聚焦时青色描边 */
[data-testid="stTextInput"] input:focus,
[data-testid="stSelectbox"] [data-baseweb="select"]:focus-within {
    border-color: #0e7c86 !important; box-shadow: 0 0 0 2px rgba(14,124,134,0.15) !important;
}

/* 路线徽章 */
.badge {
    display: inline-block; font-size: 12px; font-weight: 600; line-height: 1;
    padding: 5px 10px; border-radius: 999px; margin: 0 6px 6px 0;
}
.badge-route   { background: #e6f4f5; color: #0a5f68; border: 1px solid #bfe0e2; }
.badge-method  { background: #eef3f5; color: #3d5259; border: 1px solid #dbe5e8; }
.badge-model   { background: #fdf1e3; color: #9a5b12; border: 1px solid #f3ddbd; }
.badge-ok      { background: #e8f5ee; color: #1c7a46; border: 1px solid #c4e6d2; }
.badge-latency { background: #f2f5f6; color: #5b6b70; border: 1px solid #e2eaec; }

/* 示例问题快捷按钮 */
.stChip { margin: 2px 0; }
div[data-testid="stHorizontalBlock"] button { border-radius: 999px !important; }

/* 问答分隔线更柔和 */
hr { border: 0; border-top: 1px solid #eef2f3; margin: 1.4rem 0; }

/* 页脚 */
.app-footer {
    margin-top: 2.5rem; padding-top: 14px; border-top: 1px solid #e2eaec;
    font-size: 12px; color: #8a999e; line-height: 1.8;
}
.app-footer strong { color: #5b6b70; }
</style>
"""


def apply_theme() -> None:
    """注入全局 CSS。放在 main() 最前面调用。"""
    st.html(_CSS)


def render_hero(
    title: str,
    description: str,
    tags: Optional[list[str]] = None,
    kicker: str = "SIRNA KNOWLEDGE ASSISTANT",
) -> None:
    """渲染顶部品牌横幅（用 st.html，不产生 markdown 元素）。"""
    tag_html = ""
    if tags:
        items = "".join(f"<span>{_esc(t)}</span>" for t in tags)
        tag_html = f'<div class="hero-tags">{items}</div>'
    st.html(
        f"""
        <div class="hero-banner">
            <p class="hero-kicker">{_esc(kicker)}</p>
            <h1>{_esc(title)}</h1>
            <p class="hero-desc">{_esc(description)}</p>
            {tag_html}
        </div>
        """
    )


def render_footer(note: str) -> None:
    """渲染页脚说明（用 st.html，不产生 markdown 元素）。"""
    st.html(
        f"""
        <div class="app-footer">
            <strong>小核酸药物研发知识库与管线追踪助手</strong> · 课程项目演示<br>
            {_esc(note)}
        </div>
        """
    )


def render_badges(badges: list[tuple[str, str]]) -> None:
    """渲染一行彩色徽章。每项为 (文本, 样式类)。"""
    if not badges:
        return
    items = "".join(
        f'<span class="badge {_esc(cls)}">{_esc(text)}</span>' for text, cls in badges
    )
    st.html(f'<div style="margin:2px 0 8px 0">{items}</div>')


def _esc(text: object) -> str:
    """转义 HTML 特殊字符，避免内容里的尖括号破坏结构。"""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
