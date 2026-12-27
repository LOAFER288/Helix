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
import os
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
from rag.accounts import AccountError, AccountStore  # noqa: E402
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
    """支持自助注册账号登录与原有访问密码登录；未配置有效密码时默认关闭访问。"""
    expected = get_env("APP_PASSWORD")
    admin = get_env("ADMIN_PASSWORD")
    missing = expected in ("", "change-me")
    if missing and get_env("ALLOW_LOCAL_DEMO") == "1" and st.get_option("server.address") == "127.0.0.1":
        st.session_state["access_role"] = "demo"
        return True
    invalid_admin = admin and (admin == expected or admin == "change-me")
    role = st.session_state.get("access_role")
    if not missing and not invalid_admin and (role == "user" or (role == "admin" and admin)):
        return True

    registration_enabled = os.environ.get("HELIX_REGISTRATION", "1") != "0"
    with st.container(key="login_panel", gap=None):
        left, right = st.columns([1.15, 1], gap=None, vertical_alignment="center")
        with left:
            ui_style.login_art()
        with right, st.container(key="login_content"):
            with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
                st.html('<span class="status-chip plain" title="主题偏好">界面主题</span>')
                ui_style.theme_switch()
            st.subheader("访问验证", anchor=False)
            if missing or invalid_admin:
                if missing:
                    st.error("请在 .env 中设置独立的 APP_PASSWORD，替换示例密码后重启服务。")
                else:
                    st.error("管理员密码必须单独设置。请修改或清空 ADMIN_PASSWORD 后重启服务。")
                return False
            notice = st.session_state.pop("auth_notice", None)
            if notice:
                st.success(notice)
            modes = ["访问密码", "账号登录"] + (["注册新账号"] if registration_enabled else [])
            pending = st.session_state.pop("auth_pending_mode", None)
            if pending in modes or st.session_state.get("auth_mode") not in modes:
                st.session_state["auth_mode"] = pending if pending in modes else modes[0]
            mode = st.segmented_control("登录方式", modes, key="auth_mode", width="stretch")
            store = AccountStore() if mode != "访问密码" else None
            if mode == "访问密码":
                st.caption("输入访问密码，进入你的研究工作台。")
                with st.form("login_form", clear_on_submit=True, border=False):
                    password = st.text_input("访问密码", type="password", key="login_password",
                                             placeholder="请输入访问密码", icon=":material/lock:")
                    submitted = st.form_submit_button("进入系统", type="primary", width="stretch",
                                                      icon=":material/arrow_forward:", icon_position="right")
                if submitted:
                    is_user = hmac.compare_digest(password.encode(), expected.encode())
                    is_admin = bool(admin) and hmac.compare_digest(password.encode(), admin.encode())
                    if is_user or is_admin:
                        st.session_state["access_role"] = "admin" if is_admin else "user"
                        st.rerun()
                    else:
                        st.error("密码不正确，请重试。")
            elif mode == "账号登录":
                st.caption("使用注册时填写的用户名和密码登录。")
                with st.form("account_login_form", clear_on_submit=True, border=False):
                    username = st.text_input("用户名", key="login_username",
                                             placeholder="请输入用户名", icon=":material/person:")
                    password = st.text_input("密码", type="password", key="login_account_password",
                                             placeholder="请输入密码", icon=":material/lock:")
                    submitted = st.form_submit_button("登录", type="primary", width="stretch",
                                                      icon=":material/arrow_forward:", icon_position="right")
                if submitted:
                    try:
                        account = store.authenticate(username, password)
                    except AccountError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["access_role"] = "user"
                        st.session_state["access_username"] = account["username"]
                        st.rerun()
            else:
                st.caption("注册后即可使用自己的用户名和密码登录；密码以加盐哈希保存，不记录明文。")
                with st.form("register_form", clear_on_submit=True, border=False):
                    username = st.text_input("用户名", key="reg_username",
                                             placeholder="3–32 位字母、数字、下划线、点或连字符",
                                             icon=":material/person:")
                    password = st.text_input("密码", type="password", key="reg_password",
                                             placeholder="至少 8 个字符", icon=":material/lock:")
                    confirm = st.text_input("确认密码", type="password", key="reg_confirm",
                                            placeholder="再次输入密码", icon=":material/lock:")
                    submitted = st.form_submit_button("创建账号", type="primary", width="stretch",
                                                      icon=":material/person_add:", icon_position="right")
                if submitted:
                    try:
                        if password != confirm:
                            raise AccountError("两次输入的密码不一致。")
                        account = store.register(username, password)
                    except AccountError as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["auth_notice"] = f"账号 {account['username']} 已创建，请使用用户名和密码登录。"
                        st.session_state["auth_pending_mode"] = "账号登录"
                        st.rerun()
            st.caption("可自助注册账号，或使用项目访问密码；账号权限由管理员维护。")
    return False


def _render_table(rows: list[dict], columns: list[tuple[str, str]], key: str) -> None:
    """首列固定，来源以可点击的短链接显示，下载仍使用原始字段。"""
    if not rows:
        st.info("没有符合条件的记录。请调整关键词或重置筛选。")
        return
    data = [{label: row.get(field) for field, label in columns} for row in rows]
    column_config = {}
    for field, label in columns:
        if field in ("url", "source_url"):
            column_config[label] = st.column_config.LinkColumn(label, display_text="查看 ↗", width=92)
        elif field in ("drug_name", "nct_id"):
            column_config[label] = st.column_config.TextColumn(label, pinned=True, width=142)
        elif field in ("why_stopped", "title", "indications"):
            column_config[label] = st.column_config.TextColumn(label, width=270)
        elif field in ("approved_year", "enrollment"):
            column_config[label] = st.column_config.NumberColumn(label, format="%d", width=96)
    st.dataframe(data, width="stretch", hide_index=True, key=key, row_height=40,
                 column_config=column_config, placeholder="—")


def _bar_chart(
    pairs: list[tuple[str, int]],
    x_title: str,
    y_title: str,
    key: str,
    semantic: bool = False,
) -> None:
    """水平条形图直接标数。短标签适应手机，悬停可看各项占比。"""
    with st.container(key=key + "_card", border=True):
        st.markdown(f"**{x_title}**")
        if not pairs:
            st.caption("当前没有可统计的记录。")
            return
        try:
            import plotly.graph_objects as go
        except ImportError:
            st.table([{x_title: name, y_title: value} for name, value in pairs])
            return

        labels = [label for label, _ in pairs]
        values = [count for _, count in pairs]
        total = sum(values)
        palette = ["#174C47", "#277565", "#328B78", "#5CA894", "#8DC5B6"]
        colors = [palette[min(i, len(palette) - 1)] for i in range(len(labels))] if semantic else "#328B78"
        figure = go.Figure(go.Bar(
            y=labels, x=values, orientation="h", marker_color=colors,
            text=values, textposition="outside", cliponaxis=False, constraintext="none",
            textfont=dict(size=12), width=min(.52, .065 * len(labels)),
            customdata=[count / total if total else 0 for count in values],
            hovertemplate="<b>%{y}</b><br>" + y_title + " %{x} · %{customdata:.1%}<extra></extra>",
        ))
        figure.update_layout(
            height=max(252, 24 * len(labels) + 12), margin=dict(l=0, r=36, t=4, b=4),
            showlegend=False, plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
            font=dict(family="Nucleo, Segoe UI, Microsoft YaHei, sans-serif"),
            barcornerradius=5,
            xaxis=dict(visible=False, fixedrange=True, range=[0, max(values) or 1]),
            yaxis=dict(type="category", autorange="reversed", automargin=True, fixedrange=True,
                       showgrid=False, tickfont=dict(size=12), ticklabelstandoff=8),
        )
        st.plotly_chart(figure, width="stretch", key=key, theme=None,
                        config={"displayModeBar": False, "scrollZoom": False})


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
    badge_items = [("待补充信息" if routing.get("method") == "clarify" else route_label, "route")]
    if result.get("sources"):
        badge_items.append((f"{len(result['sources'])} 条来源", "source"))
    if result.get("used_llm"):
        badge_items.append(("DeepSeek", "model"))
    badge_items.append((f"{result.get('latency_ms', 0) / 1000:.2f} 秒", "latency"))
    ui_style.render_badges(badge_items)

    if result.get("ok"):
        # SQL 已在可展开的明细中提供，正文保留结论和数据表。
        answer = result.get("answer", "")
        if result.get("sql"):
            answer = answer.removesuffix(f"\n\n> 以上结果由 SQLite 查询得到（SQL：`{result['sql']}`）。")
        st.markdown(answer)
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
            actions = st.container(horizontal=True, gap="small")
            if actions.button("有用", icon=":material/thumb_up:", key=f"fb_up_{index}_{log_id}"):
                try:
                    database.save_feedback(int(log_id), "up")
                    message["feedback"] = "up"
                except Exception as exc:
                    st.error(f"反馈写入失败：{exc}")
                st.rerun()
            if actions.button("没用", icon=":material/thumb_down:", key=f"fb_down_{index}_{log_id}"):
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


def _choose_example(question: str) -> None:
    st.session_state["qa_input"] = question


def _new_chat() -> None:
    st.session_state["qa_messages"] = []
    st.session_state["qa_session_id"] = "web-" + uuid4().hex
    st.session_state.pop("qa_input", None)


def _examples() -> None:
    icons = ["verified", "account_tree", "science", "biotech"]
    with st.container(key="examples", gap="small"):
        st.html('<div class="example-title"><strong>试试这些问题</strong><span>点击填入提问框</span></div>')
        for i in (0, 2):
            for j, col in enumerate(st.columns(2), start=i):
                question = EXAMPLE_QUESTIONS[j]
                col.button(question, key=f"example_{j}", width="stretch", wrap=True, icon=f":material/{icons[j]}:",
                           on_click=_choose_example, args=(question,))


def render_qa_tab() -> None:
    if "qa_messages" not in st.session_state:
        _new_chat()
    active = bool(st.session_state["qa_messages"])
    if active:
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.html('<div class="conversation-title">智能问答</div>', width="content")
            st.button("开始新对话", key="new_chat", icon=":material/add:", on_click=_new_chat,
                      help="清空本页对话，已保存的问答日志仍保留。")

    with st.container(key="ask_compact" if active else "ask_hero"):
        if not active:
            ui_style.intro()
        with st.form("qa_form", clear_on_submit=True, border=False):
            with st.container(horizontal=True, vertical_alignment="center", wrap=False, gap="small"):
                query = st.text_input("请输入问题", key="qa_input", icon=":material/search:",
                                      label_visibility="collapsed",
                                      placeholder="继续追问，或输入新问题" if active else "输入药物名、靶点或问题")
                submitted = st.form_submit_button("提问", type="primary", icon=":material/arrow_upward:",
                                                  icon_position="right", wrap=False)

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
        _examples()
        # 只统计公开资料，普通用户无需访问任何日志表。
        totals = _fetch(
            "SELECT (SELECT count(*) FROM documents WHERE source_type='literature') AS literature, "
            "(SELECT count(*) FROM documents WHERE source_type='label') AS labels, "
            "(SELECT count(*) FROM pipeline) AS pipeline, (SELECT count(*) FROM trials) AS trials",
            db_path=_db_path(),
        )[0]
        if (os.environ.get("HELIX_LITERATURE_HUB") == "1"
                and os.environ.get("HELIX_LITERATURE_ROOT")):
            try:
                from literature.lexpansion.store import LStore

                _store = LStore(os.environ["HELIX_LITERATURE_ROOT"], access_check=None)
                try:
                    totals["fulltext"] = _store.db.execute("SELECT count(*) FROM works").fetchone()[0]
                finally:
                    _store.close()
            except Exception:  # 文献库不可用时仅隐藏该项，不影响主问答
                pass
        ui_style.overview(totals)
        return

    latest_index = len(pairs) - 1
    with st.container(key="answer_panel", border=True):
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
    ui_style.section_title("管线速查", "按靶点、研发阶段或公司检索 siRNA 药物，查看每条管线的公开来源。")
    try:
        rows = load_pipeline_rows(db_path)
    except sqlite3.Error as exc:
        st.error(f"读取管线数据失败：{exc}")
        return
    if not rows:
        st.info("暂无管线数据。请先运行 `python scripts/load_data.py`。")
        return

    stages = {"Approved": "已获批", "Phase 3": "Ⅲ 期", "Phase 2": "Ⅱ 期",
              "Phase 1/2": "Ⅰ / Ⅱ 期", "Phase 1": "Ⅰ 期", "": "未标注"}
    states = {"Approved": "已获批", "Active": "在研", "Completed": "已完成",
              "Terminated": "已终止", "": "未标注"}
    deliveries = {
        "GalNAc conjugate": "GalNAc 偶联",
        "Intrathecal injection (CNS)": "鞘内注射",
        "Polypeptide nanoparticle (PNP)": "多肽纳米颗粒",
        "Naked siRNA eye drops": "裸 siRNA 滴眼",
        "Lipid nanoparticle (LNP)": "脂质纳米颗粒",
        "Dynamic PolyConjugate (GalNAc-targeted)": "动态聚合偶联",
        "Naked siRNA (intravitreal)": "玻璃体内注射",
        "Lipid nanoparticle (AtuPLEX)": "AtuPLEX",
        "Cyclodextrin nanoparticle (transferrin-targeted)": "环糊精纳米颗粒",
        "Vitamin A-coupled lipid nanoparticle": "维生素 A 偶联",
    }
    phases = list(dict.fromkeys(row.get("highest_phase") or "" for row in rows))
    statuses = sorted({row.get("status") or "" for row in rows})

    def reset_pipeline() -> None:
        st.session_state.update(pipeline_phase_filter=ALL, pipeline_status_filter=ALL, pipeline_keyword="")

    with st.container(key="pipeline_filters", border=True):
        search, stage, state, reset = st.columns([3, 1.55, 1.55, 1.15], vertical_alignment="bottom")
        keyword = search.text_input("检索管线", key="pipeline_keyword", icon=":material/search:",
                                    placeholder="药物名、靶点、适应症或公司")
        phase = stage.selectbox("最高阶段", [ALL] + phases, key="pipeline_phase_filter",
                                format_func=lambda x: stages.get(x, x))
        status = state.selectbox("状态", [ALL] + statuses, key="pipeline_status_filter",
                                 format_func=lambda x: states.get(x, x))
        reset.button("重置", key="pipeline_reset", icon=":material/restart_alt:", width="stretch",
                     on_click=reset_pipeline)
        filtered = filter_pipeline(rows, phase=phase, status=status, keyword=keyword)
        approved = sum(row.get("status") == "Approved" for row in filtered)
        st.caption(f"共 {len(rows)} 条管线　·　当前匹配 {len(filtered)} 条，其中已获批 {approved} 条")

    if not filtered:
        st.info("没有符合条件的记录。请调整关键词或重置筛选。")
        return
    left, right = st.columns(2)
    with left:
        pairs = table_counts(filtered, "highest_phase", order=PHASE_ORDER)
        _bar_chart([(stages.get(k, k), n) for k, n in pairs], "最高研发阶段", "管线数",
                   key="chart_pipeline_phase", semantic=True)
    with right:
        pairs = table_counts(filtered, "delivery_system")
        _bar_chart([(deliveries.get(k, k), n) for k, n in pairs], "递送系统", "管线数",
                   key="chart_pipeline_delivery")

    with st.container(key="pipeline_results", border=True):
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.markdown(f"**管线明细 · {len(filtered)} 条**", width="content")
            st.download_button("下载 CSV", data=rows_to_csv(filtered, PIPELINE_COLUMNS),
                               file_name="sirna_pipeline_filtered.csv", mime="text/csv",
                               key="pipeline_download", icon=":material/download:", on_click="ignore")
        _render_table(filtered, PIPELINE_COLUMNS, key="pipeline_table")


def render_trials_tab(db_path: Optional[str]) -> None:
    ui_style.section_title("试验复盘", "追踪 ClinicalTrials.gov 登记的试验进度，查阅终止和撤回原因。")
    try:
        rows = load_trials_rows(db_path)
    except sqlite3.Error as exc:
        st.error(f"读取试验数据失败：{exc}")
        return
    if not rows:
        st.info("暂无试验数据。请先运行 `python scripts/load_data.py`。")
        return

    states = {
        "COMPLETED": "已完成", "RECRUITING": "招募中", "ACTIVE_NOT_RECRUITING": "进行中，停止招募",
        "NOT_YET_RECRUITING": "尚未招募", "TERMINATED": "已终止", "WITHDRAWN": "已撤回",
        "UNKNOWN": "状态未知", "ENROLLING_BY_INVITATION": "邀请入组",
        "APPROVED_FOR_MARKETING": "已批准上市", "SUSPENDED": "已暂停", "": "未标注", "（空）": "未标注",
    }
    stages = {
        "EARLY_PHASE1": "早期 Ⅰ 期", "PHASE1": "Ⅰ 期", "PHASE1/PHASE2": "Ⅰ / Ⅱ 期",
        "PHASE2": "Ⅱ 期", "PHASE2/PHASE3": "Ⅱ / Ⅲ 期", "PHASE3": "Ⅲ 期",
        "PHASE4": "Ⅳ 期", "NA": "不适用", "": "未标注", "（空）": "未标注",
    }
    phases = sorted({row.get("phase") or "" for row in rows},
                    key=lambda x: list(stages).index(x) if x in stages else len(stages))
    statuses = [label if label != "（空）" else "" for label, _ in table_counts(rows, "status")]

    def reset_trials() -> None:
        st.session_state.update(trials_status_filter=ALL, trials_phase_filter=ALL, trials_keyword="")

    with st.container(key="trials_filters", border=True):
        search, state, stage, reset = st.columns([3, 1.55, 1.55, 1.15], vertical_alignment="bottom")
        keyword = search.text_input("检索试验", key="trials_keyword", icon=":material/search:",
                                    placeholder="NCT 号、标题、申办方或适应症")
        status = state.selectbox("状态", [ALL] + statuses, key="trials_status_filter",
                                 format_func=lambda x: states.get(x, x))
        phase = stage.selectbox("分期", [ALL] + phases, key="trials_phase_filter",
                                format_func=lambda x: stages.get(x, x))
        reset.button("重置", key="trials_reset", icon=":material/restart_alt:", width="stretch",
                     on_click=reset_trials)
        filtered = filter_trials(rows, status=status, phase=phase, keyword=keyword)
        st.caption(f"共 {len(rows)} 项试验　·　当前匹配 {len(filtered)} 项，以下统计随筛选更新")

    if not filtered:
        st.info("没有符合条件的记录。请调整关键词或重置筛选。")
        return
    status_counts = table_counts(filtered, "status")
    counts = dict(status_counts)
    stopped = [row for row in filtered if row.get("status") in ("TERMINATED", "WITHDRAWN")]
    with st.container(key="trial_metrics"):
        total, completed, recruiting, ended = st.columns(4)
        total.metric("试验总数", len(filtered))
        completed.metric("已完成", counts.get("COMPLETED", 0))
        recruiting.metric("招募中", counts.get("RECRUITING", 0))
        ended.metric("已终止 + 已撤回", len(stopped))

    left, right = st.columns(2)
    with left:
        _bar_chart([(states.get(k, k), n) for k, n in status_counts], "试验状态", "试验数",
                   key="chart_trials_status")
    with right:
        pairs = table_counts(filtered, "phase", order=list(stages))
        _bar_chart([(stages.get(k, k), n) for k, n in pairs], "临床分期", "试验数",
                   key="chart_trials_phase")

    if stopped:
        with_reason = sum(1 for row in stopped if (row.get("why_stopped") or "").strip())
        with st.expander(f"终止与撤回原因 · {len(stopped)} 项中有 {with_reason} 项填写了原因"):
            st.caption("以下为 ClinicalTrials.gov 登记原文，空白表示未填写。")
            focus_columns = [("nct_id", "NCT 号"), ("why_stopped", "登记原因"), ("status", "状态"),
                             ("phase", "分期"), ("title", "标题"), ("url", "链接")]
            _render_table(stopped, focus_columns, key="trials_stopped_table")

    with st.container(key="trials_results", border=True):
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.markdown(f"**试验明细 · {len(filtered)} 项**", width="content")
            st.download_button("下载 CSV", data=rows_to_csv(filtered, TRIAL_COLUMNS),
                               file_name="sirna_trials_filtered.csv", mime="text/csv",
                               key="trials_download", icon=":material/download:", on_click="ignore")
        _render_table(filtered, TRIAL_COLUMNS, key="trials_table")


def render_logs_tab(db_path: Optional[str]) -> None:
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        ui_style.section_title("系统日志", "仅管理员可见。查看最近的问答、反馈、查询记录及入库批次。")
        st.button("刷新", key="logs_refresh", icon=":material/refresh:")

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

    st.markdown("**注册账号管理**")
    store = AccountStore()
    accounts = store.list_accounts()
    if not accounts:
        st.info("暂无自助注册账号。")
    else:
        st.caption(f"共 {len(accounts)} 个账号；密码只保存加盐哈希，无法查看明文。")
        st.dataframe(
            [
                {
                    "编号": row["id"],
                    "用户名": row["username"],
                    "注册时间(UTC)": row["created_at"],
                    "最近登录(UTC)": row["last_login_at"] or "",
                    "状态": "启用" if row["enabled"] else "已停用",
                    "连续失败": row["failed_attempts"],
                    "锁定至(UTC)": row["locked_until"] or "",
                }
                for row in accounts
            ],
            width="stretch", hide_index=True, key="logs_accounts_table",
        )
        cols = st.columns(min(4, len(accounts)))
        for idx, row in enumerate(accounts):
            with cols[idx % len(cols)]:
                label = "停用" if row["enabled"] else "启用"
                st.button(
                    f"{label} {row['username']}", key=f"account_toggle_{row['id']}",
                    on_click=store.set_enabled, args=(row["username"], not bool(row["enabled"])),
                )


def main() -> None:
    st.set_page_config(
        page_title="Nucleo · 核酸科研智能工作台",
        page_icon=str(REPO_ROOT / "assets" / "nucleo" / "favicon-a.svg"),
        layout="wide",
        initial_sidebar_state="collapsed",
        menu_items={"About": "Nucleo · 核酸科研智能工作台（Nucleic Acid Research Intelligence）\n\nFrom evidence to discovery."},
    )
    ui_style.apply_theme()
    if not _require_password():
        return
    role = st.session_state["access_role"]
    with st.container(key="topbar", horizontal=True, horizontal_alignment="distribute",
                      vertical_alignment="center", wrap=False):
        ui_style.brand()
        ui_style.theme_switch()
        st.html('<span class="status-chip" title="当前工作区状态">本地工作区</span>')
        if role == "demo":
            st.caption("本机免密码演示")
        else:
            username = st.session_state.get("access_username")
            if username:
                st.html(f'<span class="status-chip plain" title="当前登录账号">{username}</span>')
            st.button("退出登录", key="logout", type="tertiary", icon=":material/logout:",
                      on_click=_logout,
                      help=f"当前账号：{username}" if username else ("管理员" if role == "admin" else "普通用户"))
    if not _check_database():
        return

    db_path = _db_path()
    is_admin = st.session_state.get("access_role") == "admin"
    # 里程碑 B 页签通过 HELIX_MILESTONE_B_UI=1 显式开启，默认入口保持原有页签不变
    show_milestone_b = os.environ.get("HELIX_MILESTONE_B_UI") == "1"
    show_br_batch = os.environ.get("HELIX_BR_BATCH_UI") == "1"
    show_lit_hub = os.environ.get("HELIX_LITERATURE_HUB") == "1"
    labels = ["智能问答", "管线速查", "试验复盘"]
    if show_milestone_b:
        labels += ["小核酸数据库", "专利提取工作台", "人工审核工作台"]
    if show_br_batch:
        labels += ["BR批量提取"]
    if show_lit_hub:
        labels += ["文献中心"]
    all_labels = labels + (["系统日志"] if is_admin else [])
    ui_style.sidebar_nav(all_labels)
    ui_style.breadcrumb()
    tab_qa, tab_pipeline, tab_trials, *extra = st.tabs(all_labels)
    with tab_qa:
        from literature.workspace import render
        if not render(db_path):
            render_qa_tab()
    with tab_pipeline:
        render_pipeline_tab(db_path)
    with tab_trials:
        render_trials_tab(db_path)
    offset = 0
    if show_milestone_b:
        with extra[offset]:
            from nucleic.workbench import render_database_workbench
            render_database_workbench()
        with extra[offset + 1]:
            from nucleic.workbench import render_extraction_workbench
            render_extraction_workbench()
        with extra[offset + 2]:
            from nucleic.workbench import render_review_workbench
            render_review_workbench()
        offset += 3
    if show_br_batch:
        with extra[offset]:
            from nucleic.workbench import render_br_batch_workbench
            render_br_batch_workbench()
        offset += 1
    if show_lit_hub:
        with extra[offset]:
            from literature.lexpansion.hub_ui import render_literature_hub
            render_literature_hub()
        offset += 1
    if is_admin:
        with extra[offset]:
            render_logs_tab(db_path)

    ui_style.render_footer()


if __name__ == "__main__":
    main()
