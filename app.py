#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Streamlit 页面：智能问答 / 管线速查 / 试验复盘 / 系统日志。

运行（仓库根目录）：
    streamlit run app.py

默认需配置 APP_PASSWORD，独立的 ADMIN_PASSWORD 才能查看日志。

四个页签：
1. 智能问答：调用 `rag.agent.answer_query`，显示路由、回答、来源编号与链接、SQL，
   可对每条回答点“有用/没用”（写入 `feedback` 表）；
2. 管线速查：按阶段/状态/关键词筛选 `pipeline` 表，画阶段与递送系统分布图，可下载 CSV；
3. 试验复盘：看状态统计、筛选试验、重点查看终止/撤回试验及原因；
4. 系统日志：各表行数、最近问答、路由分布、最近 SQL 审计（tool_logs）、收到反馈与
   最近入库批次（仅管理员页面，整个页面已做密码保护）。
"""

from __future__ import annotations

import csv
import hmac
import io
import json
import sqlite3
import sys
from uuid import uuid4
from pathlib import Path
from typing import Any, Optional

import streamlit as st

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import database  # noqa: E402
import ui_style  # noqa: E402
from rag.env import get_env  # noqa: E402

ALL = "全部"
PHASE_ORDER = ["Approved", "Phase 3", "Phase 2", "Phase 1/2", "Phase 1"]
PIPELINE_COLUMNS = [
    ("drug_name", "药物"),
    ("target_gene", "靶基因"),
    ("indications", "适应症"),
    ("delivery_system", "递送系统"),
    ("company", "公司"),
    ("highest_phase", "最高阶段"),
    ("status", "状态"),
    ("approved_year", "获批年份"),
    ("nct_ids", "代表试验"),
    ("source_url", "来源链接"),
]
TRIAL_COLUMNS = [
    ("nct_id", "NCT 号"),
    ("title", "标题"),
    ("status", "状态"),
    ("phase", "分期"),
    ("sponsor", "申办方"),
    ("enrollment", "入组数"),
    ("start_date", "开始日期"),
    ("completion_date", "完成日期"),
    ("why_stopped", "终止/撤回原因"),
    ("url", "链接"),
]


# ---------------------------------------------------------------------------
# 纯函数（可在测试中直接调用）
# ---------------------------------------------------------------------------


def filter_pipeline(
    rows: list[dict],
    phase: str = ALL,
    status: str = ALL,
    keyword: str = "",
) -> list[dict]:
    """按最高阶段、状态与关键词（药物名/靶点/适应症/公司/递送系统）筛选管线行。"""
    text = (keyword or "").strip().lower()
    result = []
    for row in rows:
        if phase != ALL and (row.get("highest_phase") or "") != phase:
            continue
        if status != ALL and (row.get("status") or "") != status:
            continue
        if text:
            haystack = " ".join(
                str(row.get(key) or "")
                for key in ("drug_name", "target_gene", "indications", "company", "delivery_system", "nct_ids")
            ).lower()
            if text not in haystack:
                continue
        result.append(row)
    return result


def filter_trials(
    rows: list[dict],
    status: str = ALL,
    phase: str = ALL,
    keyword: str = "",
) -> list[dict]:
    """按状态、分期与关键词（NCT 号/标题/申办方/适应症/干预措施）筛选试验行。"""
    text = (keyword or "").strip().lower()
    result = []
    for row in rows:
        if status != ALL and (row.get("status") or "") != status:
            continue
        if phase != ALL and (row.get("phase") or "") != phase:
            continue
        if text:
            haystack = " ".join(
                str(row.get(key) or "")
                for key in ("nct_id", "title", "sponsor", "conditions", "interventions", "why_stopped")
            ).lower()
            if text not in haystack:
                continue
        result.append(row)
    return result


def table_counts(rows: list[dict], key: str, order: Optional[list[str]] = None, top: Optional[int] = None) -> list[tuple[str, int]]:
    """按某列统计数量，返回 [(取值, 数量), ...] 降序；可按给定顺序排序或只取前 top 个。"""
    counts: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key) or "").strip() or "（空）"
        counts[value] = counts.get(value, 0) + 1
    if order:
        ordered = [(value, counts.get(value, 0)) for value in order if counts.get(value, 0) > 0]
        extra = sorted(((k, v) for k, v in counts.items() if k not in order), key=lambda item: -item[1])
        items = ordered + extra
    else:
        items = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return items[:top] if top is not None else items


def rows_to_csv(rows: list[dict], columns: list[tuple[str, str]]) -> str:
    """把行列表导出为 CSV 字符串（UTF-8 带 BOM 便于 Excel 打开中文）。"""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([label for _, label in columns])
    for row in rows:
        writer.writerow(["" if row.get(key) is None else row.get(key) for key, _ in columns])
    return "\ufeff" + buffer.getvalue()


# ---------------------------------------------------------------------------
# 数据库读取（只读连接；表不存在或库缺失时抛出可读错误）
# ---------------------------------------------------------------------------


def _fetch(sql: str, params: tuple = (), db_path: Optional[str] = None) -> list[dict]:
    conn = database.connect(db_path, readonly=True)
    try:
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def load_pipeline_rows(db_path: Optional[str]) -> list[dict]:
    return _fetch(
        "SELECT drug_name, target_gene, indications, delivery_system, company, highest_phase, status, "
        "approved_year, nct_ids, source_url FROM pipeline "
        "ORDER BY CASE highest_phase WHEN 'Approved' THEN 0 WHEN 'Phase 3' THEN 1 WHEN 'Phase 2' THEN 2 "
        "WHEN 'Phase 1/2' THEN 3 WHEN 'Phase 1' THEN 4 ELSE 5 END, drug_name",
        db_path=db_path,
    )


def load_trials_rows(db_path: Optional[str]) -> list[dict]:
    return _fetch(
        "SELECT nct_id, title, status, phase, why_stopped, conditions, interventions, sponsor, enrollment, "
        "start_date, completion_date, url FROM trials ORDER BY nct_id",
        db_path=db_path,
    )


def load_table_counts(db_path: Optional[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in ("trials", "pipeline", "documents", "chunks_fts", "chat_logs", "tool_logs", "feedback", "ingest_log"):
        try:
            counts[table] = int(_fetch(f"SELECT COUNT(*) AS n FROM {table}", db_path=db_path)[0]["n"])
        except sqlite3.Error:
            counts[table] = -1
    return counts


def load_recent_logs(db_path: Optional[str], limit: int = 20) -> dict[str, list[dict]]:
    """读取最近的问答、SQL 审计、反馈、路由分布与入库批次。"""
    data: dict[str, list[dict]] = {}
    for key, sql in (
        (
            "chat_logs",
            "SELECT id, ts, session_id, route, user_query, bot_response, latency_ms FROM chat_logs ORDER BY id DESC LIMIT ?",
        ),
        (
            "tool_logs",
            "SELECT id, log_id, ts, nl_query, sql_text, sql_ok, row_count, error FROM tool_logs ORDER BY id DESC LIMIT ?",
        ),
        (
            "feedback",
            "SELECT id, log_id, rating, comment, ts FROM feedback ORDER BY id DESC LIMIT ?",
        ),
    ):
        try:
            data[key] = _fetch(sql, (limit,), db_path=db_path)
        except sqlite3.Error:
            data[key] = []
    try:
        data["route_dist"] = _fetch(
            "SELECT route, COUNT(*) AS n FROM chat_logs GROUP BY route ORDER BY n DESC", db_path=db_path
        )
    except sqlite3.Error:
        data["route_dist"] = []
    try:
        data["ingest_batches"] = _fetch(
            "SELECT batch_id, MIN(ts) AS started_at, MAX(ts) AS finished_at, COUNT(*) AS docs, "
            "SUM(chunks) AS chunks, SUM(CASE WHEN action = 'insert' THEN 1 ELSE 0 END) AS inserted, "
            "SUM(CASE WHEN action = 'update' THEN 1 ELSE 0 END) AS updated, "
            "SUM(CASE WHEN action = 'delete' THEN 1 ELSE 0 END) AS deleted "
            "FROM ingest_log GROUP BY batch_id ORDER BY MAX(ts) DESC, MAX(id) DESC LIMIT 5",
            db_path=db_path,
        )
    except sqlite3.Error:
        data["ingest_batches"] = []
    return data


# ---------------------------------------------------------------------------
# 页面辅助
# ---------------------------------------------------------------------------


def _db_path() -> str:
    return database.resolve_db_path(None)


def _check_database() -> bool:
    """检查数据库文件与核心表是否存在；不存在时提示如何生成。"""
    path = Path(_db_path())
    if not path.exists():
        st.error(
            f"找不到数据库文件：{path}。请先在仓库根目录运行：`python init_db.py`、`python scripts/load_data.py`、"
            "`python ingest.py`。"
        )
        return False
    try:
        tables = set(database.list_tables(None))
    except Exception as exc:
        st.error(f"无法读取数据库：{exc}")
        return False
    missing = {"trials", "pipeline", "documents", "chat_logs"} - tables
    if missing:
        st.error(f"数据库缺少数据表：{', '.join(sorted(missing))}。请先运行 `python init_db.py` 与 `python scripts/load_data.py`。")
        return False
    return True


def _logout() -> None:
    st.session_state.clear()


def _require_password() -> bool:
    """登录后仅保存当前会话的角色，未配置有效密码时默认关闭访问。"""
    expected = get_env("APP_PASSWORD")
    admin = get_env("ADMIN_PASSWORD")
    if expected in ("", "change-me"):
        if get_env("ALLOW_LOCAL_DEMO") == "1" and st.get_option("server.address") == "127.0.0.1":
            st.warning("本机免密码演示，仅开放普通用户功能。请勿通过代理对外发布。")
            st.session_state["access_role"] = "demo"
            return True
        st.error("请在 .env 中设置独立的 APP_PASSWORD，替换示例密码后重启服务。")
        return False
    if admin and (admin == expected or admin == "change-me"):
        st.error("管理员密码必须单独设置。请修改或清空 ADMIN_PASSWORD 后重启服务。")
        return False
    role = st.session_state.get("access_role")
    if role == "user" or (role == "admin" and admin):
        st.sidebar.caption("管理员" if role == "admin" else "普通用户")
        st.sidebar.button("退出登录", key="logout", on_click=_logout)
        return True
    st.subheader("访问验证")
    st.caption("请输入访问密码后使用系统。")
    with st.form("login_form", clear_on_submit=True):
        password = st.text_input("访问密码", type="password", key="login_password")
        submitted = st.form_submit_button("进入系统")
    if submitted:
        is_user = hmac.compare_digest(password.encode(), expected.encode())
        is_admin = bool(admin) and hmac.compare_digest(password.encode(), admin.encode())
        if is_user or is_admin:
            st.session_state["access_role"] = "admin" if is_admin else "user"
            st.rerun()
        else:
            st.error("密码不正确，请重试。")
    return False


def _render_table(rows: list[dict], columns: list[tuple[str, str]], key: str) -> None:
    if not rows:
        st.info("没有符合条件的记录。")
        return
    data = [
        {
            label: ("" if row.get(key_name) is None else str(row.get(key_name)))
            for key_name, label in columns
        }
        for row in rows
    ]
    st.dataframe(data, width="stretch", hide_index=True, key=key)


def _bar_chart(
    pairs: list[tuple[str, int]],
    x_title: str,
    y_title: str,
    key: str,
    semantic: bool = False,
) -> None:
    """横向柱状图：semantic=True 时按阶段语义配色，否则用统一主色渐变。"""
    if not pairs:
        st.info("暂无数据可画图。")
        return
    try:
        import plotly.graph_objects as go

        labels = [str(label) for label, _ in pairs]
        values = [int(value) for _, value in pairs]
        if semantic:
            colors = [ui_style.PHASE_COLORS.get(label, ui_style.PRIMARY) for label in labels]
        else:
            colors = [ui_style.BAR_PALETTE[i % len(ui_style.BAR_PALETTE)] for i in range(len(labels))]
        figure = go.Figure(
            data=[
                go.Bar(
                    x=labels,
                    y=values,
                    text=values,
                    textposition="outside",
                    cliponaxis=False,
                    marker=dict(color=colors, line=dict(color="#ffffff", width=0.5)),
                    textfont=dict(color=ui_style.INK, size=12),
                    hovertemplate="%{x}<br>数量：%{y}<extra></extra>",
                )
            ]
        )
        figure.update_layout(
            margin=dict(l=16, r=16, t=26, b=60),
            height=330,
            xaxis_title=x_title,
            yaxis_title=y_title,
            showlegend=False,
            plot_bgcolor="rgba(0,0,0,0)",
            paper_bgcolor="rgba(0,0,0,0)",
            xaxis=dict(tickangle=-30, tickfont=dict(size=11, color=ui_style.MUTED), title_font=dict(size=12, color=ui_style.MUTED)),
            yaxis=dict(gridcolor="#eef2f3", zeroline=False, tickfont=dict(size=11, color=ui_style.MUTED), title_font=dict(size=12, color=ui_style.MUTED)),
        )
        st.plotly_chart(figure, width="stretch", key=key)
    except Exception as exc:  # plotly 未安装时退化为表格
        st.caption(f"图表组件不可用（{type(exc).__name__}），以下为数据明细：")
        st.table([{"分类": label, "数量": value} for label, value in pairs])


def _show_sources(sources: list[dict]) -> None:
    if not sources:
        return
    with st.expander(f"查看引用来源（{len(sources)} 条）", expanded=False):
        for entry in sources:
            mark = "已引用" if entry.get("cited") else "未被引用"
            year = entry.get("year") if entry.get("year") not in (None, "") else "年份不详"
            title = entry.get("title") or entry.get("doc_id") or ""
            url = entry.get("url") or ""
            line = f"**[{entry.get('ref')}]** {title}（{year}，{entry.get('source_type') or '资料'}，{mark}）"
            if url:
                line += f"  \n<{url}>"
            st.markdown(line)
            if entry.get("excerpt"):
                st.caption("检索到的原文节选")
                st.text(entry["excerpt"])


def _show_sql_details(result: dict) -> None:
    sql = result.get("sql") or ""
    if not sql:
        return
    template = result.get("template") or ""
    with st.expander("查看 SQL 与查询结果", expanded=False):
        if template:
            st.caption(f"查询方式：固定模板 `{template}`" if template != "llm_generated" else "查询方式：DeepSeek 生成 SQL（已通过校验）")
        st.code(sql, language="sql")
        rows = result.get("rows") or []
        if rows:
            total = result.get("total_count")
            prefix = f"共匹配 {total} 条，" if total is not None else ""
            st.caption(prefix + f"返回 {len(rows)} 行" + ("（结果已截断）" if result.get("truncated") else ""))
            st.dataframe(rows, width="stretch", hide_index=True)
        if not result.get("ok") and result.get("error"):
            st.error(f"查询错误：{result['error']}")


# ---------------------------------------------------------------------------
# 四个页签
# ---------------------------------------------------------------------------


def _pair_messages(messages: list[dict]) -> list[dict]:
    """把 session_state 里一问一答的扁平消息列表整理成问答对。

    返回按提问先后顺序排列的列表，每项 {"query": str, "message": dict | None}；
    没有配到回答的提问（异常或未完成）message 为 None，渲染时给出提示。
    """
    pairs: list[dict] = []
    pending_query: Optional[str] = None
    for message in messages or []:
        role = message.get("role")
        if role == "user":
            if pending_query is not None:
                pairs.append({"query": pending_query, "message": None})
            pending_query = message.get("content", "")
        elif role == "assistant":
            pairs.append({"query": pending_query or "", "message": message})
            pending_query = None
    if pending_query is not None:
        pairs.append({"query": pending_query, "message": None})
    return pairs


def _render_qa_pair(pair: dict, index: int) -> None:
    """渲染一组问答（问题 + 路线标签 + 回答 + 引用/SQL 明细 + 反馈）。"""
    st.markdown(f"**问：** {pair.get('query', '')}")
    message = pair.get("message")
    if not message:
        st.caption("该问题没有生成回答。")
        return
    result = message.get("result", {})
    resolved = result.get("resolved_query")
    if resolved and resolved != pair.get("query"):
        st.caption(f"结合上文，本次按“{resolved}”查询")
    route = result.get("route", "rag")
    route_label = {"rag": "文献问答", "sql": "结构化查询（SQL）", "hybrid": "混合：SQL + 文献解释"}.get(route, route)
    routing = result.get("routing", {})
    badge_items: list[tuple[str, str]] = [(f"路线：{route_label}", "badge-route")]
    if routing.get("method"):
        badge_items.append((f"判定：{routing['method']}", "badge-method"))
    if result.get("template") and result.get("template") != "llm_generated":
        badge_items.append((f"模板：{result['template']}", "badge-method"))
    if result.get("used_llm"):
        badge_items.append(("模型：DeepSeek", "badge-model"))
    elif result.get("ok"):
        badge_items.append(("未调用大模型", "badge-ok"))
    badge_items.append((f"耗时 {result.get('latency_ms', 0)} ms", "badge-latency"))
    ui_style.render_badges(badge_items)

    if result.get("ok"):
        st.markdown(result.get("answer", ""))
    else:
        st.warning(result.get("answer", "回答失败"))
        if result.get("error"):
            st.caption(f"失败原因：{result['error']}")
        if "DEEPSEEK_API_KEY" in str(result.get("error", "")) and route in ("rag", "hybrid"):
            st.caption("提示：配置 `.env` 中的 DEEPSEEK_API_KEY 后可获得带引用的文献回答；结构化查询类问题（如“已获批的 siRNA 药物有哪些？”）不需要密钥即可使用。")

    if result.get("invalid_citations"):
        st.warning("回答包含无法对应到资料的引用编号，请核对原文。")
    _show_sources(result.get("sources") or [])
    _show_sql_details(result)

    log_id = result.get("log_id")
    if log_id:
        feedback_state = message.get("feedback")
        if feedback_state:
            st.caption(f"已反馈：{'有用' if feedback_state == 'up' else '没用'}")
        else:
            col_up, col_down, _ = st.columns([1, 1, 6])
            if col_up.button("有用", key=f"fb_up_{index}_{log_id}"):
                try:
                    database.save_feedback(int(log_id), "up")
                    message["feedback"] = "up"
                except Exception as exc:
                    st.error(f"反馈写入失败：{exc}")
                st.rerun()
            if col_down.button("没用", key=f"fb_down_{index}_{log_id}"):
                try:
                    database.save_feedback(int(log_id), "down")
                    message["feedback"] = "down"
                except Exception as exc:
                    st.error(f"反馈写入失败：{exc}")
                st.rerun()


EXAMPLE_QUESTIONS = [
    "已获批的 siRNA 药物有哪些？",
    "靶向 LPA 的在研管线有哪些？",
    "哪些 siRNA 临床试验被终止了，原因是什么？",
    "GalNAc-siRNA 的肝毒性机制是什么？",
]


def _recent_history(messages: list[dict]) -> list[dict]:
    """只保留最近连续成功的三轮，避免失败后回指到更早的无关话题。"""
    history = []
    for pair in reversed(_pair_messages(messages[-6:])):
        result = (pair["message"] or {}).get("result", {})
        if not result.get("ok") or result.get("stream_error") or result.get("routing", {}).get("method") == "clarify":
            break
        history[:0] = [
            {"role": "user", "content": result.get("resolved_query") or pair["query"]},
            {"role": "assistant", "content": result.get("answer", "")},
        ]
    return history


def render_qa_tab() -> None:
    st.subheader("智能问答")
    st.caption(
        "系统会自动判断问题该查数据库还是查文献：清单/统计类问题查 SQLite（稳定、可核对），"
        "机制/证据类问题检索文献与说明书并标注 [S1] 来源；需要“清单 + 原因解释”时两者都做。"
    )

    if "qa_messages" not in st.session_state:
        st.session_state["qa_messages"] = []
    if "qa_session_id" not in st.session_state:
        st.session_state["qa_session_id"] = "web-" + uuid4().hex
    if st.session_state["qa_messages"]:
        if st.button("开始新对话", key="new_chat", help="清空本页对话，已保存的问答日志仍保留。"):
            st.session_state["qa_messages"] = []
            st.session_state["qa_session_id"] = "web-" + uuid4().hex
            st.session_state.pop("qa_input", None)
            st.rerun()

    # 示例问题快捷按钮：点击后把问题填进输入框（通过 session_state 传递，兼容 AppTest）
    st.caption("可以试试这些示例问题（点击填入）：")
    chip_cols = st.columns(len(EXAMPLE_QUESTIONS))
    for col, question in zip(chip_cols, EXAMPLE_QUESTIONS):
        with col:
            if st.button(question, key=f"example_{EXAMPLE_QUESTIONS.index(question)}", width="stretch"):
                st.session_state["qa_input"] = question
                st.rerun()

    with st.form("qa_form", clear_on_submit=True):
        query = st.text_input("请输入问题", placeholder="例如：已获批的 siRNA 药物有哪些？", key="qa_input")
        submitted = st.form_submit_button("提问")

    if submitted:
        clean = (query or "").strip()
        if not clean:
            st.warning("请输入问题后再提交。")
        else:
            from rag.agent import answer_query

            messages = st.session_state["qa_messages"]
            prior = _recent_history(messages)
            messages.append({"role": "user", "content": clean})
            preview = st.empty()
            chunks: list[str] = []

            def show_delta(text: str) -> None:
                chunks.append(text)
                preview.markdown("".join(chunks) + " ▌")

            with st.spinner("正在检索与生成回答…"):
                result = answer_query(clean, session_id=st.session_state["qa_session_id"],
                                      history=prior, on_delta=show_delta)
            preview.empty()
            st.session_state["qa_messages"].append({"role": "assistant", "result": result})
            st.rerun()

    messages = st.session_state.get("qa_messages", [])
    pairs = _pair_messages(messages)
    if not pairs:
        st.info("还没有提问。可以先试试上面的示例问题，或从“管线速查”“试验复盘”页签浏览数据。")
        return

    # 最新一问一答置顶显示，历史记录收进折叠面板，避免长对话把新回答挤到屏幕下方
    latest_index = len(pairs) - 1
    _render_qa_pair(pairs[latest_index], latest_index)

    history = pairs[:latest_index]
    if history:
        st.divider()
        with st.expander(f"历史问答（{len(history)} 条，点击展开）", expanded=False):
            for index in range(len(history) - 1, -1, -1):
                _render_qa_pair(history[index], index)
                if index > 0:
                    st.divider()


def render_pipeline_tab(db_path: Optional[str]) -> None:
    st.subheader("管线速查")
    try:
        rows = load_pipeline_rows(db_path)
    except sqlite3.Error as exc:
        st.error(f"读取 pipeline 表失败：{exc}")
        return
    if not rows:
        st.info("pipeline 表为空，请先运行 `python scripts/load_data.py`。")
        return

    approved = sum(row.get("status") == "Approved" for row in rows)
    st.caption(f"共 {len(rows)} 条人工核对的 siRNA 药物管线记录，其中已获批 {approved} 个。筛选不会改动数据库。")
    phases = sorted({row.get("highest_phase") or "（空）" for row in rows}, key=lambda p: PHASE_ORDER.index(p) if p in PHASE_ORDER else 99)
    statuses = sorted({row.get("status") or "（空）" for row in rows})
    col1, col2, col3 = st.columns([1, 1, 2])
    with col1:
        phase = st.selectbox("最高阶段", [ALL] + phases, key="pipeline_phase_filter")
    with col2:
        status = st.selectbox("状态", [ALL] + statuses, key="pipeline_status_filter")
    with col3:
        keyword = st.text_input("关键词（药物名 / 靶点 / 适应症 / 公司）", key="pipeline_keyword")

    filtered = filter_pipeline(rows, phase=phase, status=status, keyword=keyword)
    st.markdown(f"筛选结果：**{len(filtered)}** / {len(rows)} 条")

    left, right = st.columns(2)
    with left:
        st.caption("最高阶段分布（当前筛选结果）")
        _bar_chart(
            table_counts(filtered, "highest_phase", order=PHASE_ORDER),
            "最高阶段",
            "药物数",
            key="chart_pipeline_phase",
            semantic=True,
        )
    with right:
        st.caption("递送系统分布（当前筛选结果）")
        _bar_chart(table_counts(filtered, "delivery_system", top=8), "递送系统", "药物数", key="chart_pipeline_delivery")

    _render_table(filtered, PIPELINE_COLUMNS, key="pipeline_table")
    st.download_button(
        "下载当前筛选结果（CSV）",
        data=rows_to_csv(filtered, PIPELINE_COLUMNS),
        file_name="sirna_pipeline_filtered.csv",
        mime="text/csv",
        key="pipeline_download",
    )


def render_trials_tab(db_path: Optional[str]) -> None:
    st.subheader("试验复盘")
    try:
        rows = load_trials_rows(db_path)
    except sqlite3.Error as exc:
        st.error(f"读取 trials 表失败：{exc}")
        return
    if not rows:
        st.info("trials 表为空，请先运行 `python scripts/load_data.py`。")
        return

    status_counts = table_counts(rows, "status")
    total = len(rows)
    terminated = sum(count for label, count in status_counts if label in ("TERMINATED", "WITHDRAWN"))
    completed = sum(count for label, count in status_counts if label == "COMPLETED")
    recruiting = sum(count for label, count in status_counts if label == "RECRUITING")
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("试验总数", total)
    col2.metric("已终止 + 已撤回", terminated)
    col3.metric("已完成", completed)
    col4.metric("招募中", recruiting)

    left, right = st.columns(2)
    with left:
        st.caption("各状态试验数量")
        _bar_chart(status_counts, "状态", "试验数", key="chart_trials_status")
    with right:
        st.caption("各分期试验数量")
        _bar_chart(table_counts(rows, "phase"), "分期", "试验数", key="chart_trials_phase")

    st.markdown("**筛选试验**")
    phases = sorted({row.get("phase") or "（空）" for row in rows})
    col1, col2, col3 = st.columns([1, 1, 2])
    with col1:
        status = st.selectbox("状态", [ALL] + [label for label, _ in status_counts], key="trials_status_filter")
    with col2:
        phase = st.selectbox("分期", [ALL] + phases, key="trials_phase_filter")
    with col3:
        keyword = st.text_input("关键词（NCT 号 / 标题 / 申办方 / 适应症）", key="trials_keyword")

    filtered = filter_trials(rows, status=status, phase=phase, keyword=keyword)
    st.markdown(f"筛选结果：**{len(filtered)}** / {total} 条")

    if status in ("TERMINATED", "WITHDRAWN") or (status == ALL and keyword.strip() == ""):
        stopped = [row for row in filtered if row.get("status") in ("TERMINATED", "WITHDRAWN")]
        if stopped:
            with_reason = sum(1 for row in stopped if (row.get("why_stopped") or "").strip())
            st.caption(f"终止/撤回试验 {len(stopped)} 条，其中 {with_reason} 条在注册表里填写了原因（英文原文）。")
            focus = [
                {
                    "NCT 号": row.get("nct_id", ""),
                    "标题": row.get("title", ""),
                    "分期": row.get("phase", ""),
                    "终止/撤回原因（原文）": row.get("why_stopped", "") or "（未填写）",
                    "链接": row.get("url", ""),
                }
                for row in stopped
            ]
            st.dataframe(focus, width="stretch", hide_index=True, key="trials_stopped_table")
            st.caption("说明：原因文本来自 ClinicalTrials.gov 注册信息，系统只做展示与计数，不做语义判定。")

    _render_table(filtered, TRIAL_COLUMNS, key="trials_table")
    st.download_button(
        "下载当前筛选结果（CSV）",
        data=rows_to_csv(filtered, TRIAL_COLUMNS),
        file_name="sirna_trials_filtered.csv",
        mime="text/csv",
        key="trials_download",
    )


def render_logs_tab(db_path: Optional[str]) -> None:
    st.subheader("系统日志")
    st.caption("展示数据库各表行数、最近问答与反馈、SQL 审计记录和最近入库批次，用于答辩演示与排查问题。")
    if st.button("刷新", key="logs_refresh"):
        st.rerun()

    counts = load_table_counts(db_path)
    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("临床试验", counts.get("trials", 0))
    col2.metric("管线记录", counts.get("pipeline", 0))
    col3.metric("文档", counts.get("documents", 0))
    col4.metric("索引片段", counts.get("chunks_fts", 0))
    col5.metric("问答日志", counts.get("chat_logs", 0))
    st.caption(
        f"SQL 审计记录 {max(counts.get('tool_logs', 0), 0)} 条；反馈 {max(counts.get('feedback', 0), 0)} 条；"
        f"入库日志 {max(counts.get('ingest_log', 0), 0)} 条。"
    )

    logs = load_recent_logs(db_path, limit=20)

    st.markdown("**最近问答记录（chat_logs，最多 20 条）**")
    if not logs["chat_logs"]:
        st.info("暂无问答记录。到“智能问答”提一个问题后，这里会出现日志。")
    else:
        table = [
            {
                "编号": row.get("id"),
                "时间(UTC)": row.get("ts"),
                "路线": row.get("route"),
                "问题": row.get("user_query"),
                "回答(截断)": (row.get("bot_response") or "").replace("\n", " ")[:80],
                "耗时(ms)": row.get("latency_ms"),
            }
            for row in logs["chat_logs"]
        ]
        st.dataframe(table, width="stretch", hide_index=True, key="logs_chat_table")
        st.caption("路线分布：" + "；".join(f"{row.get('route')} {row.get('n')} 条" for row in logs["route_dist"]))

    st.markdown("**最近 SQL 审计（tool_logs，最多 20 条）**")
    if not logs["tool_logs"]:
        st.info("暂无 SQL 审计记录。")
    else:
        st.dataframe(
            [
                {
                    "编号": row.get("id"),
                    "问答编号": row.get("log_id"),
                    "时间(UTC)": row.get("ts"),
                    "问题": row.get("nl_query"),
                    "SQL(截断)": (row.get("sql_text") or "").replace("\n", " ")[:100],
                    "成功": "是" if row.get("sql_ok") else "否",
                    "返回行数": row.get("row_count"),
                    "错误": row.get("error") or "",
                }
                for row in logs["tool_logs"]
            ],
            width="stretch",
            hide_index=True,
            key="logs_tool_table",
        )

    st.markdown("**最近反馈（feedback，最多 20 条）**")
    if not logs["feedback"]:
        st.info("暂无反馈记录。可在“智能问答”对回答点“有用/没用”。")
    else:
        st.dataframe(
            [
                {
                    "编号": row.get("id"),
                    "问答编号": row.get("log_id"),
                    "评价": "有用" if row.get("rating") == "up" else "没用",
                    "备注": row.get("comment") or "",
                    "时间(UTC)": row.get("ts"),
                }
                for row in logs["feedback"]
            ],
            width="stretch",
            hide_index=True,
            key="logs_feedback_table",
        )

    st.markdown("**最近入库批次（ingest_log，最多 5 批）**")
    if not logs["ingest_batches"]:
        st.info("暂无入库批次记录，请先运行 `python ingest.py`。")
    else:
        st.dataframe(
            [
                {
                    "批次号": row.get("batch_id"),
                    "开始(UTC)": row.get("started_at"),
                    "结束(UTC)": row.get("finished_at"),
                    "文档数": row.get("docs"),
                    "片段数": row.get("chunks"),
                    "新增": row.get("inserted"),
                    "更新": row.get("updated"),
                    "删除": row.get("deleted"),
                }
                for row in logs["ingest_batches"]
            ],
            width="stretch",
            hide_index=True,
            key="logs_ingest_table",
        )


def main() -> None:
    st.set_page_config(
        page_title="小核酸药物研发知识库与管线追踪助手",
        page_icon="🧬",
        layout="wide",
    )
    ui_style.apply_theme()
    ui_style.render_hero(
        title="小核酸药物研发知识库与管线追踪助手",
        description=(
            "融合文献检索与结构化数据查询：清单/统计类问题直达数据库，机制/证据类问题检索文献并标注来源，"
            "复杂问题两者结合。数据来自公开来源并经过人工核对，回答可追溯。"
        ),
        tags=["课程项目演示", "NCBI PubMed", "ClinicalTrials.gov", "openFDA", "DeepSeek + DashScope"],
    )

    if not _require_password():
        return
    if not _check_database():
        return

    db_path = _db_path()
    is_admin = st.session_state.get("access_role") == "admin"
    labels = ["智能问答", "管线速查", "试验复盘"]
    tab_qa, tab_pipeline, tab_trials, *extra = st.tabs(labels + (["系统日志"] if is_admin else []))
    with tab_qa:
        render_qa_tab()
    with tab_pipeline:
        render_pipeline_tab(db_path)
    with tab_trials:
        render_trials_tab(db_path)
    if is_admin:
        with extra[0]:
            render_logs_tab(db_path)

    ui_style.render_footer(
        "数据来源：NCBI PubMed、ClinicalTrials.gov、openFDA。回答仅用于研发信息检索与整理，"
        "不构成疗效或用药建议。"
    )


if __name__ == "__main__":
    main()
