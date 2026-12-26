"""L5 Literature Hub Streamlit interface (real backend data only)."""
from __future__ import annotations

import os
import pandas as pd
import streamlit as st

from . import hub
from .retrieval import Retriever
from .store import LStore
from .taxonomy import DIRECTIONS


def _store():
    root = os.environ.get("HELIX_LITERATURE_ROOT")
    return LStore(root)


def render_literature_hub():
    st.subheader("Nucleo 文献中心 · Literature Hub")
    st.caption("数据来自 L-Expansion 隔离文献库；仅统计真实去重文献与已核验开放全文。")
    try:
        store = _store()
    except Exception as exc:  # noqa: BLE001 - UI must not crash if private store unavailable
        st.warning(f"文献中心存储不可用：{type(exc).__name__}: {exc}")
        return
    try:
        ov = hub.overview(store)
        t_over, t_list, t_detail, t_task, t_search = st.tabs(
            ["文献总览", "文献列表", "文献详情", "采集任务", "检索试验"])
        with t_over:
            _overview(ov)
        with t_list:
            _list(store)
        with t_detail:
            _detail(store)
        with t_task:
            _tasks(store, ov)
        with t_search:
            _search(store)
    finally:
        store.close()


def _overview(ov):
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("唯一文献（候选去重）", ov["unique_candidates"])
    c2.metric("真实全文原件", ov["fulltext_artifacts"])
    c3.metric("活动索引切片", ov["active_release"]["chunks"] if ov["active_release"] else 0)
    c4.metric("待人工审核", ov["needs_review"])
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("仅摘要候选", ov["candidate_states"].get("abstract_only", 0))
    c2.metric("元数据候选", ov["candidate_states"].get("metadata_only", 0))
    c3.metric("解析失败/隔离", ov["candidate_states"].get("quarantined", 0)
              + ov["candidate_states"].get("failed", 0))
    c4.metric("证据重放", f"{ov['evidence_replay']['ok']}/{ov['evidence_replay']['checked']}")
    if ov["active_release"]:
        a = ov["active_release"]
        st.caption(f"活动发布：{a['gen']} · {a['mode']} · {a['members']} 篇全文 · 创建于 {a['created']}")
    col1, col2 = st.columns(2)
    with col1:
        st.markdown("**研究方向分布（多标签，不重复计入唯一文献）**")
        if ov["directions"]:
            st.bar_chart(pd.DataFrame({"文献数": {f"{k} {DIRECTIONS.get(k, '')}": v
                                                  for k, v in ov["directions"].items()}}))
        else:
            st.info("暂无已筛选文献。")
    with col2:
        st.markdown("**发表年份分布**")
        if ov["years"]:
            st.bar_chart(pd.DataFrame({"文献数": ov["years"]}))
        else:
            st.info("暂无年份统计。")
    st.markdown("**文献状态分布**")
    st.json(ov["candidate_states"])


def _list(store):
    with st.form("hub_filters", clear_on_submit=False):
        c1, c2, c3, c4 = st.columns(4)
        q = c1.text_input("题名 / 作者 / DOI / PMID / PMCID")
        direction = c2.selectbox("研究方向", ["全部", *DIRECTIONS.keys()], format_func=lambda x:
                                 "全部" if x == "全部" else f"{x} {DIRECTIONS[x]}")
        year_from = c3.number_input("起始年份", min_value=0, max_value=2030, value=0)
        year_to = c4.number_input("截止年份", min_value=0, max_value=2030, value=0)
        c1, c2, c3, c4 = st.columns(4)
        fulltext_status = c2.selectbox("文献状态", ["全部", "fulltext_candidate", "abstract_only",
                                                   "metadata_only", "parsed", "indexed", "verified",
                                                   "quarantined", "failed"])
        review_status = c3.selectbox("审核状态", ["全部", "needs_review", "reviewed"])
        sort = c4.selectbox("排序", ["relevance", "year", "title"])
        page = c1.number_input("页码", min_value=1, max_value=1000, value=1)
        submitted = st.form_submit_button("筛选")
    res = hub.list_literature(
        store, q=q, direction="" if direction == "全部" else direction,
        year_from=year_from or None, year_to=year_to or None,
        fulltext_status="" if fulltext_status == "全部" else fulltext_status,
        review_status="" if review_status == "全部" else review_status,
        sort=sort, page=int(page), page_size=20)
    st.caption(f"命中 {res['total']} 条 · 第 {res['page']} 页")
    if res["items"]:
        df = pd.DataFrame([{
            "题名": i["title"][:110], "年份": i["year"], "DOI": i["doi"] or "",
            "PMID": i["pmid"] or "", "PMCID": i["pmcid"] or "",
            "状态": i["state"], "相关性": i["relevance_score"],
            "方向": ", ".join(i["direction_tags"]), "ID": i["candidate_id"],
            "来源": i["source_url"],
        } for i in res["items"]])
        st.dataframe(df, hide_index=True, use_container_width=True,
                     column_config={"来源": st.column_config.LinkColumn("来源")})
        selected = st.selectbox("查看文献详情", df["ID"].tolist(),
                                format_func=lambda cid: next(
                                    (i["title"][:90] for i in res["items"] if i["candidate_id"] == cid), cid))
        if st.button("打开详情", key="open_detail"):
            st.session_state["hub_selected"] = selected
            st.rerun()
    else:
        st.info("当前筛选条件下无文献。")


def _detail(store):
    cid = st.session_state.get("hub_selected") or st.text_input("输入文献 ID（candidate_id）")
    if not cid:
        st.info("从文献列表选择一篇文献查看原文定位与证据锚点。")
        return
    d = hub.detail(store, cid)
    if not d:
        st.warning("未找到该文献。")
        return
    st.markdown(f"### {d['title']}")
    st.caption(f"作者：{d['authors'] or '未登记'} · 年份：{d['year'] or '未登记'} · 期刊：{d['journal'] or '未登记'}")
    c1, c2, c3 = st.columns(3)
    c1.metric("状态", d["state"])
    c2.metric("相关性评分", d["relevance_score"])
    c3.metric("证据锚点数", d["anchors_count"])
    st.write("**标识符**：", " · ".join(f"{k.upper()}:{d[k]}" for k in ("doi", "pmid", "pmcid") if d.get(k)) or "无")
    st.write("**研究方向**：", ", ".join(f"{x} {DIRECTIONS.get(x, '')}" for x in d["direction_tags"]) or "未分类")
    st.write("**许可声明**：", d["license_declared"] or "未声明")
    if d["source_url"]:
        st.markdown(f"[原始来源跳转]({d['source_url']})")
    with st.expander("摘要", expanded=True):
        st.write(d["abstract"] or "无摘要")
    if d["artifact"]:
        a = d["artifact"]
        st.markdown("**原件与授权**")
        st.json(a)
        st.caption("原件 SHA-256 已登记；仅限负责人本机解析、索引与证据重放，禁止外发与再分发。")
    if d["sections"]:
        with st.expander(f"章节导航（{len(d['sections'])}）"):
            st.dataframe(pd.DataFrame(d["sections"]), hide_index=True, use_container_width=True)
    if d["tables"]:
        with st.expander(f"结构化表格（{len(d['tables'])}）"):
            st.dataframe(pd.DataFrame(d["tables"]), hide_index=True, use_container_width=True)
    if d["versions"]:
        with st.expander("版本信息"):
            st.dataframe(pd.DataFrame(d["versions"]), hide_index=True, use_container_width=True)


def _tasks(store, ov):
    st.markdown("**采集任务管理**")
    st.caption("任务状态持久化在检查点库中；长时间采集在独立进程执行，不阻塞科研问答。")
    with st.form("hub_task_form"):
        query = st.text_input("检索式（Europe PMC 语法）", 'TITLE:siRNA AND (TITLE:prediction OR TITLE:delivery)')
        max_records = st.number_input("最大候选数", min_value=10, max_value=5000, value=100)
        if st.form_submit_button("登记采集任务"):
            tid = hub.create_collection_task(store, query=query, max_records=int(max_records))
            st.success(f"任务已登记：{tid}（执行：python scripts/l_expansion_run.py discover）")
    rows = ov["tasks"]
    if rows:
        df = pd.DataFrame([{"任务ID": r["task_id"], "类型": r["kind"], "状态": r["state"],
                            "总数": r["total"], "已处理": r["processed"], "成功": r["succeeded"],
                            "失败": r["failed"], "最近更新": r["updated_at"],
                            "错误": r["error_summary"] or ""} for r in rows])
        st.dataframe(df, hide_index=True, use_container_width=True)
        tid = st.selectbox("操作任务", df["任务ID"].tolist())
        c1, c2, c3, c4 = st.columns(4)
        if c1.button("暂停"):
            hub.set_task_state(store, tid, "paused")
            st.rerun()
        if c2.button("恢复"):
            hub.set_task_state(store, tid, "running")
            st.rerun()
        if c3.button("失败重试"):
            hub.set_task_state(store, tid, "retry")
            st.rerun()
        if c4.button("取消"):
            hub.set_task_state(store, tid, "cancelled")
            st.rerun()


def _search(store):
    st.markdown("**检索策略试验（同快照、可重放证据）**")
    q = st.text_input("检索问题", "siRNA chemical modification efficacy")
    strategy = st.selectbox("策略", ["hybrid", "hybrid_reranker", "hybrid_hierarchical",
                                     "bm25_only", "dense_only"])
    k = st.slider("返回条数", 1, 10, 5)
    if q and st.button("执行检索"):
        out = Retriever(store).run(q, strategy=strategy, k=k)
        st.caption(f"策略 {out['strategy']} · {out['latency_ms']} ms · 命中 {len(out['hits'])} 条")
        for i, h in enumerate(out["hits"], 1):
            with st.expander(f"{i}. [{h['layer']}] {h['title'][:90]} · {h['section'][-1] if h['section'] else ''}"):
                st.write(h["text"][:1200])
                st.caption(f"work={h['work_id']} artifact={h['artifact_id']} chunk={h['chunk_id'][:16]}")
