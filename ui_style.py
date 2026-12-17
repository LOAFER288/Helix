"""阶段 5 页面组件。静态样式与本地插画不依赖外部 CDN。"""

from html import escape
from pathlib import Path

import streamlit as st

from ui_art import LOGO, helix, svg_url


def _theme() -> str:
    css = Path(__file__).with_name("workspace.css").read_text(encoding="utf8")
    return f"<style>:root{{--helix:{helix()};--mark:{svg_url(LOGO)};}}{css}</style>"


def apply_theme() -> None:
    st.html(_theme())


def brand() -> None:
    st.html('<div class="brand"><b>Helix</b><span>小核酸研究台</span></div>')


def login_art() -> None:
    st.html("""
        <div class="cover">
          <div class="brand"><b>Helix</b><span>小核酸研究台</span></div>
          <div class="cover-copy">
            <div class="eyebrow">siRNA RESEARCH</div>
            <h1>小核酸药物研究助手</h1>
            <p>查阅文献证据，追踪药物管线与临床试验。</p>
          </div>
        </div>
    """)


def intro() -> None:
    st.html("""
        <div class="intro">
          <div class="eyebrow">RESEARCH ASSISTANT</div>
          <h1>探索小核酸药物研究</h1>
          <p>查阅文献，检索管线，追踪临床试验。</p>
        </div>
    """)


def section_title(title: str, subtitle: str = "") -> None:
    desc = f"<p>{escape(subtitle)}</p>" if subtitle else ""
    st.html(f'<div class="section-title"><h2>{escape(title)}</h2>{desc}</div>')


def overview(counts: dict) -> None:
    items = [("literature", "文献摘要", "篇"), ("labels", "药品说明书", "份"),
             ("pipeline", "药物管线", "条"), ("trials", "临床试验", "项")]
    cells = "".join(
        f'<div><span>{label}</span><b>{int(counts[key]):,}</b><small>{unit}</small></div>'
        for key, label, unit in items
    )
    st.html(f'<section class="overview" aria-label="知识库概览">{cells}</section>')


def render_footer() -> None:
    st.html("""
        <div class="footnote"><span>数据来源　PubMed　·　ClinicalTrials.gov　·　openFDA</span>
        <span>仅供科研信息检索，不构成用药建议</span></div>
    """)


def render_badges(badges: list[tuple[str, str]]) -> None:
    items = "".join(f'<span class="{escape(cls)}">{escape(label)}</span>' for label, cls in badges)
    st.html(f'<div class="answer-meta">{items}</div>')
