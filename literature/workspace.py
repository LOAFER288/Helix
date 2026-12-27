"""Streamlit views for public bibliographic records and the private local reader."""
import hmac
import os
import sqlite3

import streamlit as st

from literature.cards import CATEGORIES, DETAILS, FIELDS, LEVELS, find_cards
from literature.evidence import checksum, path_label
from literature.registry import OWNER
from literature.research import open_library


@st.cache_data(show_spinner=False)
def _fulltext_cards(root: str):
    """Load verified full-text topic cards from the active L-Expansion release."""
    from literature.lexpansion.store import LStore
    from literature.lexpansion.topic_cards import load_fulltext_cards

    store = LStore(root)
    try:
        return load_fulltext_cards(store)
    finally:
        store.close()


def _show_fulltext_card(card):
    with st.expander(f"{card['category']} · {card['title']}"):
        if card["link"]:
            st.markdown(f"**[{card['title']}]({card['link']})**")
        else:
            st.markdown(f"**{card['title']}**")
        meta = " · ".join(x for x in (card["authors"], card["year"], card["journal"]) if x)
        if meta:
            st.caption(meta)
        ids = " · ".join(f"{k.upper()} {card[k]}" for k in ("doi", "pmid", "pmcid") if card[k])
        if ids:
            st.caption(ids)
        st.caption("研究方向　" + ("、".join(card["direction_labels"]) or "未标注"))
        st.caption(card["evidence"])
        if card["excerpt"]:
            st.caption(f"原文摘录（{card['section'] or card['layer']}）")
            st.text(card["excerpt"])
        st.caption("发布代　" + card["release"])


def topics():
    st.subheader("AI 方法专题")
    st.caption("真实全文卡片来自已核验开放获取原件（L-Expansion 活动发布）；人工整理卡片为 L0 书目，仅链接来源。")
    root = os.environ.get("HELIX_LITERATURE_ROOT", "")
    full_cards = []
    if root:
        try:
            full_cards = _fulltext_cards(root)
        except Exception as exc:  # noqa: BLE001 - UI must not crash on private store errors
            st.warning(f"真实全文卡片暂不可用：{type(exc).__name__}: {exc}")
    options = (["真实全文卡片", "全部卡片", "人工整理卡片"] if full_cards
               else ["全部卡片", "人工整理卡片"])
    source = st.selectbox("卡片来源", options, key="topic_source")
    a, b, c = st.columns(3)
    group = a.selectbox("专题", ["全部", *CATEGORIES], format_func=lambda k: (
        k if k == "全部" else f"{k} · {CATEGORIES[k]}"), key="topic_group")
    field = b.selectbox("检索字段", ["全部", *FIELDS], format_func=lambda k: FIELDS.get(k, k))
    level = c.selectbox("证据等级", ["全部", *LEVELS], format_func=lambda k: (
        k if k == "全部" else f"{k} · {LEVELS[k]}"))
    query = st.text_input("专题关键词", placeholder="例如 RNA-FM、ArchiveII、GalNAc 或主动学习", key="topic_query")
    cat = None if group == "全部" else group
    curated = find_cards(query, cat, field, None if level == "全部" else level) if source != "真实全文卡片" else []
    if source != "人工整理卡片" and full_cards:
        from literature.lexpansion.topic_cards import filter_fulltext_cards
        expanded = filter_fulltext_cards(full_cards, query, group)
    else:
        expanded = []
    st.caption(f"匹配 {len(curated) + len(expanded)} 张卡片"
               f"（人工整理 {len(curated)} · 真实全文 {len(expanded)}）")
    if source != "人工整理卡片":
        st.caption("分类规则：D6→D 数据与可靠性；D7→B 基础模型（语言/基础模型）或 C 跨领域方法；其余→A 小核酸应用。")
    for record in curated:
        with st.expander(f"{record['category']} · {record['model']}　{record['task']}"):
            st.markdown(f"**[{record['title']}]({record['paper']})**")
            st.caption(f"{record['version']} · L0 书目 · 卡片修订 {record['revision']}")
            for k in ("algorithm", "io", "dataset", "metric", "result", "limit", "transfer"):
                st.markdown(f"**{(DETAILS | FIELDS)[k]}**　{record[k]}")
            st.info(f"{record['level']} · {LEVELS[record['level']]}")
            st.caption("来源定位　" + record["locator"])
            if record["code"]:
                st.markdown(f"[作者代码]({record['code']})　{record['code_license']}")
            else:
                st.caption(record["code_license"])
            st.caption("论文许可　" + record["license"])
    if expanded:
        page_size = 25
        total_pages = max(1, (len(expanded) + page_size - 1) // page_size)
        page = st.number_input("全文卡片分页", min_value=1, max_value=total_pages, value=1,
                               key="topic_fulltext_page")
        for card in expanded[(page - 1) * page_size:page * page_size]:
            _show_fulltext_card(card)


def local_digest():
    # Owner-only local mode is the milestone A default. A deployed instance may opt in
    # to a password-gated remote reader without weakening the local ACL check.
    if os.environ.get("HELIX_READER_REMOTE") == "1":
        return os.environ.get("HELIX_READER_DIGEST", "")
    if st.get_option("server.address") == "127.0.0.1" and st.context.ip_address in ("127.0.0.1", "::1"):
        return os.environ.get("HELIX_READER_DIGEST", "")
    return ""


def unlock():
    digest = local_digest()
    if not digest or st.session_state.get("access_role") not in {"user", "admin"}:
        st.info("全文仅限负责人在本机登录后使用。启动方式见里程碑 A 验收报告。")
        return False
    if not hmac.compare_digest(st.session_state.get("reader_verified", ""), digest):
        with st.form("owner_gate", clear_on_submit=True):
            token = st.text_input("本机负责人临时口令", type="password", key="reader_token")
            if st.form_submit_button("解锁本地文献"):
                if hmac.compare_digest(checksum(token), digest):
                    st.session_state["reader_verified"] = digest
                    st.rerun()
                else:
                    st.warning("口令无效。")
        return False
    if st.button("锁定文献", key="reader_lock"):
        for key in list(st.session_state):
            if key.startswith("reader_") and key != "reader_lock":
                del st.session_state[key]
        st.rerun()
    return True


def show_hit(lib, hit, number):
    lib.check(hit["artifact_id"], "local_read", OWNER)
    heading = " › ".join(hit["section"]) or ("摘要" if hit["layer"] == "L1" else "正文")
    st.text(f"[S{number}] {hit['layer']} · {hit['identifiers'].get('pmcid', '')} · {heading}")
    if hit["gaps"]:
        st.warning("上下文缺失，不能单凭该格解释数值。 " + "、".join(hit["gaps"]))
    if hit["grid"]:
        grid = hit["grid"]
        st.caption(f"{grid['label']} · 行 {grid['row']}–{grid['row_end']} · 列 {grid['column']}–{grid['column_end']}")
    st.text(hit["text"])
    with st.expander(f"S{number} · 原文定位与校验"):
        st.text(hit["title"])
        st.text(f"DOI {hit['identifiers'].get('doi', '未登记')}\n解析 {hit['parse_id']}\n片段 {hit['chunk_id']}")
        for r in hit["ranges"]:
            start, end = r["range"]
            st.text(f"{r['role']} · {path_label(r['location']['path'])} [{start}, {end})\n"
                    f"锚点 {r['anchor_id']}\nSHA-256 {r['sha256']}")


def reader(lib, db_path):
    from rag.agent import answer_query
    docs = lib.catalog(OWNER)
    if not docs:
        st.session_state.pop("reader_refs", None)
        st.info("当前没有获准阅读的全文。")
        return
    st.caption(f"本地文献库 · {len(docs)} 篇已发布 · 提问与摘录不写入问答日志")
    mapping = {d["artifact_id"]: d for d in docs}
    choice = st.selectbox("限定论文", ["全部", *mapping], key="reader_paper",
                          format_func=lambda k: "全部论文" if k == "全部" else mapping[k]["title"])
    with st.expander("文献库与原件状态"):
        for doc in docs:
            if choice not in ("全部", doc["artifact_id"]):
                continue
            lib.check(doc["artifact_id"], "local_read", OWNER)
            st.text(doc["title"])
            st.caption(f"{doc['identifiers'].get('pmcid', '')} · {doc['version']} · "
                       f"{doc['license_type']} · L2 全文 · {doc['count']} 个片段")
    a, b, c = st.columns(3)
    layer = a.selectbox("证据范围", ["摘要与正文", "仅正文", "仅摘要"], key="reader_layer")
    mode = b.selectbox("检索方式", ["混合检索", "关键词"], key="reader_mode")
    route = c.selectbox("回答范围", ["论文原文", "论文与 SQL"], key="reader_route")
    with st.form("research_question", clear_on_submit=True):
        question = st.text_input("全文提问", key="reader_question", placeholder="例如 统计分析、nanogel 或 endometriosis")
        submit = st.form_submit_button("检索原文", type="primary")
    if submit and question.strip():
        st.session_state.pop("reader_refs", None)
        result = answer_query(question, db_path=db_path, library=lib, principal=OWNER,
                              artifact=None if choice == "全部" else choice,
                              layer={"仅正文":"L2", "仅摘要":"L1"}.get(layer), use_vector=mode == "混合检索",
                              literature_route="rag" if route == "论文原文" else "hybrid")
        if route == "论文与 SQL":
            st.text(result["sql_answer"] or "没有匹配的本地 SQL 模板。")
        if not result["sources"]:
            st.info("证据不足。请尝试论文原文中的关键词。")
            return
        r = result["retrieval"]
        if r["reason"] == "vector_unavailable_or_mismatched":
            st.warning("本次仅用同代关键词结果 · " + r["reason"])
        st.caption("检索方式　" + ("FTS5 + Chroma 本地词项向量" if r["mode"] == "hybrid" else "FTS5 关键词"))
        st.session_state["reader_refs"] = [(s["generation"], s["chunk_id"], s["evidence_status"])
                                           for s in result["sources"]]
    refs = st.session_state.get("reader_refs", [])
    if refs:
        st.caption(f"最近一次引用 · 索引代 {refs[0][0][:10]} · 已核对原文位置，科研含义待核对")
        if st.button("清除引用", key="reader_clear"):
            del st.session_state["reader_refs"]
            st.rerun()
        for n, (gen, cid, status) in enumerate(refs, 1):
            with st.container(border=True):
                if status == "insufficient_evidence":
                    st.warning("摘要不能支持所问正文细节。")
                show_hit(lib, lib.replay(gen, cid, OWNER), n)


def render(db_path):
    page = st.radio("文献工作台", ["普通知识问答", "全文文献问答", "AI 方法专题"], horizontal=True,
                    label_visibility="collapsed", key="research_page")
    if page == "普通知识问答":
        return False
    if page == "AI 方法专题":
        topics()
    elif unlock():
        try:
            with open_library() as lib:
                reader(lib, db_path)
        except (ValueError, RuntimeError, OSError, sqlite3.Error, KeyError):
            st.session_state.pop("reader_refs", None)
            st.warning("文献或历史引用不可用。请核对当前授权、原件与发布状态。")
    return True
