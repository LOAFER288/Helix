"""Nucleo 前端样式与公共组件。静态 SVG 与本地样式不依赖外部 CDN。"""

from html import escape
from pathlib import Path

import streamlit as st

from ui_art import LOGO_DARK, LOGO_LIGHT, data_url, pattern, svg_url

_THEME_KEY = "nucleo-theme"

# 导航分组严格对应现有真实页签，不新增任何虚构业务入口。
NAV_GROUPS = [
    ("科研工作区", ["智能问答", "管线速查", "试验复盘", "文献中心"]),
    ("核酸数据", ["小核酸数据库", "专利提取工作台", "人工审核工作台", "BR批量提取"]),
    ("管理", ["系统日志"]),
]
NAV_ICONS = {
    "智能问答": '<path d="M3 5h18v11H8l-5 4z"/>',
    "管线速查": '<path d="M4 18V9m5 9V5m5 13v-7m5 7V7"/>',
    "试验复盘": '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 9h8M8 13h5"/>',
    "文献中心": '<path d="M4 4h11l5 5v11H4z"/><path d="M9 12h6M9 16h4"/>',
    "小核酸数据库": '<ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3"/>',
    "专利提取工作台": '<path d="M6 3h9l3 3v15H6z"/><path d="M9 10h6M9 14h6"/>',
    "人工审核工作台": '<path d="M9 11l2 2 4-5"/><rect x="3" y="3" width="18" height="18" rx="2"/>',
    "BR批量提取": '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/>',
    "系统日志": '<path d="M4 5h16M4 10h16M4 15h10M4 20h13"/>',
}


def _logo_img() -> str:
    light = data_url(LOGO_LIGHT)
    dark = data_url(LOGO_DARK)
    return (f'<img class="brand-mark" alt="Nucleo 标志" '
            f'data-nucleo-logo="1" data-nucleo-logo-light="{light}" data-nucleo-logo-dark="{dark}" '
            f'src="{light}">')


def _bootstrap_js() -> str:
    return """<script>
(function(){
  var KEY='nucleo-theme', timer=null;
  function pref(){try{return localStorage.getItem(KEY)||'light'}catch(e){return 'light'}}
  function resolve(p){return p==='system' ? (window.matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light') : p}
  function sync(){
    var p=pref(), t=resolve(p), root=document.documentElement;
    root.setAttribute('data-nucleo-theme',t);
    root.setAttribute('data-nucleo-theme-pref',p);
    document.body.setAttribute('data-nucleo-theme',t);
    document.querySelectorAll('[data-nucleo-theme-choice]').forEach(function(b){
      b.setAttribute('aria-pressed',String(b.getAttribute('data-nucleo-theme-choice')===p));
    });
    document.querySelectorAll('img[data-nucleo-logo]').forEach(function(img){
      var src=img.getAttribute('data-nucleo-logo-'+t);
      if(src && img.getAttribute('src')!==src){img.setAttribute('src',src)}
    });
    var active='';
    document.querySelectorAll('[data-testid="stTabs"] [role="tab"]').forEach(function(tab){
      if(tab.getAttribute('aria-selected')==='true'){active=tab.textContent.trim()}
    });
    document.querySelectorAll('[data-nucleo-nav]').forEach(function(n){
      if(n.getAttribute('data-nucleo-nav')===active){n.setAttribute('aria-current','page')}
      else{n.removeAttribute('aria-current')}
    });
    var bc=document.querySelector('[data-nucleo-breadcrumb-current]');
    if(bc && active){bc.textContent=active}
  }
  function schedule(){if(timer)return;timer=setTimeout(function(){timer=null;sync()},60)}
  window.__nucleoSyncTheme=sync;
  sync();
  document.addEventListener('click',function(e){
    var t=e.target.closest('[data-nucleo-theme-choice]');
    if(t){var p=t.getAttribute('data-nucleo-theme-choice');
      try{localStorage.setItem(KEY,p)}catch(err){}
      sync();return}
    var n=e.target.closest('[data-nucleo-nav]');
    if(n){var label=n.getAttribute('data-nucleo-nav');
      var tabs=Array.from(document.querySelectorAll('[data-testid="stTabs"] [role="tab"]'));
      var tab=tabs.filter(function(x){return x.textContent.trim()===label})[0];
      if(tab){tab.click();setTimeout(sync,80)}
    }
  });
  try{window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change',sync)}catch(e){}
  new MutationObserver(schedule).observe(document.body,{childList:true,subtree:true});
})();
</script>"""


def apply_theme() -> None:
    css = Path(__file__).with_name("workspace.css").read_text(encoding="utf8")
    head = f"<style>:root{{--n-pattern:{pattern()};}}{css}</style>"
    st.html(head + _bootstrap_js(), unsafe_allow_javascript=True)


def theme_switch() -> None:
    st.html(
        '<div class="theme-switch" role="group" aria-label="界面主题选择">'
        '<button type="button" data-nucleo-theme-choice="light" aria-pressed="true" title="浅色主题（默认）">浅色</button>'
        '<button type="button" data-nucleo-theme-choice="dark" aria-pressed="false" title="深色主题">深色</button>'
        '<button type="button" data-nucleo-theme-choice="system" aria-pressed="false" title="跟随系统主题">跟随系统</button>'
        '</div>'
    )


def brand() -> None:
    st.html(f'<div class="brand">{_logo_img()}<b>Nucleo</b><span class="brand-sub">核酸科研智能工作台</span></div>')


def sidebar_nav(labels: list[str], status_text: str = "本地工作区 · 数据来源见各页签") -> None:
    """可折叠侧边栏：导航项直接触发现有 st.tabs，不改变路由或状态语义。"""
    rows = []
    for group, items in NAV_GROUPS:
        visible = [item for item in items if item in labels]
        if not visible:
            continue
        rows.append(f'<div class="n-nav-group">{escape(group)}</div><nav class="n-nav" aria-label="{escape(group)}">')
        for item in visible:
            icon = NAV_ICONS.get(item, '<circle cx="12" cy="12" r="7"/>')
            rows.append(
                f'<button type="button" data-nucleo-nav="{escape(item)}" title="切换到{escape(item)}">'
                f'<svg class="n-nav-icon" viewBox="0 0 24 24" aria-hidden="true">{icon}</svg>'
                f'<span>{escape(item)}</span></button>'
            )
        rows.append("</nav>")
    status = (
        '<div class="n-nav-note"><strong>全局状态</strong>'
        f'{escape(status_text)}<br>原始证据与科研字段保持原样显示，'
        '模型输出不代表人工审核结论。'
        '<span class="n-dark-note">深色模式下，Canvas 数据表沿用 Streamlit 1.68 内置浅色渲染。</span></div>'
    )
    st.sidebar.html("".join(rows) + status)


def breadcrumb(section: str = "Nucleo") -> None:
    st.html(
        f'<div class="n-breadcrumb">{escape(section)}　›　'
        '<strong data-nucleo-breadcrumb-current>智能问答</strong></div>'
    )


def login_art() -> None:
    st.html(f"""
        <div class="cover">
          <div class="brand">{_logo_img()}<b>Nucleo</b><span class="brand-sub">核酸科研智能工作台</span></div>
          <div class="cover-copy">
            <div class="eyebrow">NUCLEIC ACID RESEARCH INTELLIGENCE</div>
            <h1>从证据到发现</h1>
            <p>查阅文献证据，追踪药物管线与临床试验。From evidence to discovery.</p>
          </div>
        </div>
    """)


def intro() -> None:
    st.html("""
        <div class="intro">
          <div class="eyebrow">RESEARCH ASSISTANT</div>
          <h1>探索小核酸药物研究</h1>
          <p>From evidence to discovery.　查阅文献、检索管线、追踪临床试验，所有回答保留来源与原始证据。</p>
        </div>
    """)


def section_title(title: str, subtitle: str = "") -> None:
    desc = f"<p>{escape(subtitle)}</p>" if subtitle else ""
    st.html(f'<div class="section-title"><h2>{escape(title)}</h2>{desc}</div>')


def overview(counts: dict) -> None:
    items = [("literature", "文献摘要", "篇"), ("labels", "药品说明书", "份"),
             ("pipeline", "药物管线", "条"), ("trials", "临床试验", "项")]
    if counts.get("fulltext"):
        items.append(("fulltext", "开放获取全文", "篇"))
    cells = "".join(
        f'<div><span>{label}</span><b>{int(counts[key]):,}</b><small>{unit}</small></div>'
        for key, label, unit in items
    )
    st.html(f'<section class="overview" aria-label="知识库概览">{cells}</section>')


def render_footer() -> None:
    st.html("""
        <div class="footnote"><span>数据来源　PubMed　·　ClinicalTrials.gov　·　openFDA</span>
        <span>Nucleo · 仅供科研信息检索，不构成用药建议</span></div>
    """)


def render_badges(badges: list[tuple[str, str]]) -> None:
    items = "".join(f'<span class="{escape(cls)}">{escape(label)}</span>' for label, cls in badges)
    st.html(f'<div class="answer-meta">{items}</div>')
