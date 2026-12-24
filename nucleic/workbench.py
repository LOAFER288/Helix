"""B6：Helix Streamlit 工作台的三个新页签。

小核酸数据库 / 专利提取工作台 / 人工审核工作台。
仅使用独立研究 SQLite；所有原文证据可反向定位；不覆盖现有问答、管线、试验和日志功能。
"""

from __future__ import annotations

import difflib
import json
import os
import tempfile
from pathlib import Path

import streamlit as st

from nucleic.db import connect, integrity_check, json_dump
from nucleic.extraction import extract_patent, persist_candidates
from nucleic.io_excel import export_from_store, export_rows, _export_rows
from nucleic.profiles import AVAILABLE_FIELDS, OUTPUT_FORMATS, PRESETS, REVIEW_POLICIES, make_profile, nl_to_profile
from nucleic.qc import training_admission
from nucleic.store import Store
from nucleic.tasks import TaskRunner, create_task, run_patent_extraction_task

DEFAULT_NUCLEIC_DB = str(Path(__file__).resolve().parent.parent.parent / "output" / "milestone-b-runtime" / "nucleic_db.sqlite3")


def _store() -> Store:
    db = (st.session_state.get("nucleic_db_path")
          or os.environ.get("HELIX_NUCLEIC_DB")
          or DEFAULT_NUCLEIC_DB)
    return Store(db)


def _evidence_for(store: Store, evidence_key: str) -> dict | None:
    try:
        return store.replay_evidence(evidence_key)
    except KeyError:
        return None


def render_database_workbench() -> None:
    st.subheader("小核酸结构化数据库")
    store = _store()
    info = integrity_check(store.path)
    c1, c2, c3, c4 = st.columns(4)
    counts = info["counts"]
    c1.metric("序列链", counts.get("strand", 0))
    c2.metric("实验", counts.get("experiment", 0))
    c3.metric("测量", counts.get("measurement", 0))
    c4.metric("原文证据", counts.get("evidence", 0))
    st.caption(f"独立 SQLite 版本 v{info['schema_version']} · 完整性 {info['integrity']} · 外键违规 {len(info['foreign_key_violations'])}")

    with connect(store.path) as conn:
        rows = [dict(r) for r in conn.execute("""
            SELECT s.id AS strand_id, s.role, s.seq_id_no, s.raw_sequence, s.normalized_sequence,
                   s.raw_mod_notation, s.normalized_direction, s.quality_grade,
                   cr.status, cr.qc_grade, c.source_compound_id, p.publication_number,
                   m.raw_value, m.raw_unit, m.metric_type, ex.cell_line_raw,
                   ex.concentration_raw, ex.time_raw, g.symbol AS target_gene
            FROM strand s
            JOIN compound_revision cr ON cr.id = s.compound_revision_id
            JOIN compound c ON c.id = cr.compound_id
            LEFT JOIN patent_publication p ON p.id = c.publication_id
            LEFT JOIN experiment ex ON ex.compound_revision_id = cr.id
            LEFT JOIN measurement m ON m.experiment_id = ex.id
            LEFT JOIN gene g ON g.id = ex.gene_id
            ORDER BY s.id DESC
        """)]

    f1, f2, f3 = st.columns(3)
    q_seq = f1.text_input("按序列检索（子串）", key="n_db_seq")
    q_gene = f2.text_input("按靶基因检索", key="n_db_gene")
    q_pat = f3.text_input("按专利号检索", key="n_db_pat")
    f4, f5 = st.columns(2)
    q_mod = f4.selectbox("按化学修饰筛选", ["全部", "有修饰记法", "无修饰记法"], key="n_db_mod")
    q_metric = f5.selectbox("按实验指标筛选", ["全部", "silencing_percent", "mrna_remaining_percent", "ic50"], key="n_db_metric")
    q_status = st.selectbox("审核状态", ["全部", "normalized", "pending_review", "approved", "published", "rejected"], key="n_db_status")

    filtered = rows
    if q_seq:
        filtered = [r for r in filtered if q_seq.upper() in (r["normalized_sequence"] or r["raw_sequence"]).upper()]
    if q_gene:
        filtered = [r for r in filtered if q_gene.upper() in (r["target_gene"] or "").upper()]
    if q_pat:
        filtered = [r for r in filtered if q_pat.upper() in (r["publication_number"] or "").upper()]
    if q_mod == "有修饰记法":
        filtered = [r for r in filtered if r["raw_mod_notation"]]
    elif q_mod == "无修饰记法":
        filtered = [r for r in filtered if not r["raw_mod_notation"]]
    if q_metric != "全部":
        filtered = [r for r in filtered if r["metric_type"] == q_metric]
    if q_status != "全部":
        filtered = [r for r in filtered if r["status"] == q_status]

    st.caption(f"符合条件 {len(filtered)} 条（原始字符串按文本展示，禁止科学计数法改写）")
    st.dataframe([{k: ("" if v is None else v) for k, v in r.items()} for r in filtered[:300]],
                 width="stretch", hide_index=True)
    if filtered:
        sel = st.selectbox("查看记录与证据", options=list(range(min(len(filtered), 300))),
                           format_func=lambda i: f"#{filtered[i]['strand_id']} {filtered[i]['publication_number'] or ''} {filtered[i]['source_compound_id'] or ''} {(filtered[i]['normalized_sequence'] or '')[:24]}",
                           key="n_db_sel")
        rec = filtered[sel]
        with st.expander("数据来源、审核状态与原文证据", expanded=True):
            st.json({k: ("" if v is None else v) for k, v in rec.items()})
            with connect(store.path) as conn:
                evs = [dict(r) for r in conn.execute("""
                    SELECT e.* FROM evidence e
                    JOIN observation_evidence oe ON oe.evidence_id = e.id
                    WHERE (oe.entity_type='strand' AND oe.entity_id=?) OR (oe.entity_type='measurement' AND oe.entity_id=?)
                    ORDER BY e.id LIMIT 5""", (rec["strand_id"], rec["strand_id"]))]
            for ev in evs:
                st.markdown(f"**证据 `{ev['evidence_key']}`** · 物理页 {ev['physical_page']} · 印刷页 {ev['printed_page']} · 表 {ev['table_id']} · 置信度 {ev['confidence']} · 校验 {'OK' if _evidence_for(store, ev['evidence_key'])['checksum_ok'] else 'FAIL'}")
                st.code(ev["raw_text"][:1200], language=None)
        adm = training_admission({**rec, "sequence": rec["normalized_sequence"] or rec["raw_sequence"],
                                  "mod_annotations": bool(rec["raw_mod_notation"]),
                                  "assay_definition": "RT-PCR" if rec["metric_type"] == "silencing_percent" else None,
                                  "review_status": rec["status"], "evidence_id": "present",
                                  "qc_grade": rec["qc_grade"]})
        st.caption(f"训练准入：{'通过' if adm['admitted'] else '未通过'} · 缺口 {adm['missing']}")

    st.divider()
    st.markdown("**数据导出**（导出范围与审核状态分离，未审核数据不会自动进入可信训练导出）")
    col = st.columns(4)
    kinds = ["raw", "normalized", "approved", "training", "exceptions", "evidence"]
    chosen = col[0].selectbox("导出类别", kinds, key="n_exp_kind")
    fmt = col[1].selectbox("格式", ["helix_generic", "cm_sirnadb_tsv"], key="n_exp_format")
    if col[2].button("生成导出文件"):
        out = Path(tempfile.gettempdir()) / f"helix_{chosen}_{fmt}.tsv"
        res = export_from_store(store, kind=chosen, out_path=out, format_name=fmt)
        st.session_state["n_export_result"] = res
    if st.session_state.get("n_export_result"):
        res = st.session_state["n_export_result"]
        st.success(f"已生成 {res['row_count']} 行，SHA-256 {res['sha256'][:16]}…")
        st.download_button("下载 TSV", data=Path(res["path"]).read_bytes(),
                           file_name=Path(res["path"]).name, key="n_exp_dl")


def render_extraction_workbench() -> None:
    st.subheader("专利提取工作台")
    store = _store()
    left, right = st.columns([1, 1])
    with left:
        preset = st.selectbox("提取预设配置", list(PRESETS.keys()),
                              format_func=lambda k: f"{k} · {PRESETS[k]['name']}", key="n_pre")
        with st.expander("自定义提取配置（无需改代码）"):
            fields = st.multiselect("目标字段", AVAILABLE_FIELDS, default=make_profile(preset)["target_fields"], key="n_fields")
            page_txt = st.text_input("页码范围（如 1-20，留空为全部）", key="n_pages")
            fmt = st.selectbox("输出格式", OUTPUT_FORMATS, key="n_ofmt")
            policy = st.selectbox("审核策略", REVIEW_POLICIES, key="n_policy")
            use_ocr = st.checkbox("启用局部 OCR（当前环境无 OCR 引擎时输出低置信度标记）", key="n_ocr")
            html_fallback = st.checkbox("允许出版方辅助文本层（扫描件）", value=True, key="n_htmlfb")
        nl = st.text_area("自然语言任务描述（生成配置草案，本阶段不调用 LLM）", key="n_nl")
        if st.button("生成配置草案") and nl.strip():
            st.json(nl_to_profile(nl))
        uploaded = st.file_uploader("导入专利原件（PDF / ST.25 txt / ST.26 XML）",
                                    type=["pdf", "txt", "xml"], key="n_upload")
        html_up = st.file_uploader("可选：出版方辅助 HTML 文本层", type=["html", "htm"], key="n_html_up")
        if st.button("启动提取任务", type="primary", key="n_start"):
            if not uploaded:
                st.error("请先上传专利原件")
            else:
                suffix = Path(uploaded.name).suffix.lower()
                tmpdir = Path(tempfile.mkdtemp(prefix="helix_patent_"))
                pdf_path = tmpdir / uploaded.name
                pdf_path.write_bytes(uploaded.getvalue())
                html_path = None
                if html_up is not None:
                    html_path = tmpdir / html_up.name
                    html_path.write_bytes(html_up.getvalue())
                profile = make_profile(preset, overrides={
                    "target_fields": fields or make_profile(preset)["target_fields"],
                    "output_format": fmt, "review_policy": policy,
                    "use_local_ocr": use_ocr, "publisher_html_fallback": html_fallback,
                })
                if page_txt.strip() and "-" in page_txt:
                    a, b = page_txt.split("-", 1)
                    profile["page_range"] = [int(a.strip()), int(b.strip())]
                task_id = f"extract_{pdf_path.stem}_{len(store.find('extraction_task')) + 1}"
                try:
                    if suffix == ".pdf":
                        created = create_task(store, task_id=task_id, profile_key=preset,
                                              profile_overrides=profile, input_paths=[pdf_path])
                        bundle = extract_patent(store, pdf_path=pdf_path, profile=profile,
                                                publisher_html_path=html_path)
                        counts = persist_candidates(store, bundle)
                        st.session_state["n_last_bundle"] = {
                            "task_id": created["task"]["task_id"],
                            "metadata": bundle["metadata"], "counts": counts,
                            "document_type": bundle["document_inspection"]["document_type"],
                            "low_confidence_pages": bundle["low_confidence_pages"],
                            "evidence_keys": len(bundle["evidence_keys"]),
                            "sequence_candidates": len(bundle["sequences"]),
                            "measurement_candidates": len(bundle["measurements"]),
                        }
                    else:
                        st.warning("独立 ST.25/ST.26 文件请通过命令行或 ST.26 附件配合 PDF 导入")
                except Exception as exc:
                    st.error(f"提取失败：{type(exc).__name__}: {exc}")
    with right:
        st.markdown("**任务状态与检查结果**")
        tasks = store.find("extraction_task", "1=1 ORDER BY id DESC LIMIT 10")
        if tasks:
            st.dataframe([{k: t[k] for k in ("task_id", "status", "stage", "attempts", "error")} for t in tasks],
                         width="stretch", hide_index=True)
            sel_t = st.selectbox("查看任务日志", [t["task_id"] for t in tasks], key="n_task_sel")
            trow = next(t for t in tasks if t["task_id"] == sel_t)
            st.json({"progress": trow["progress_json"], "limits": trow["limits_json"]})
            logs = store.find("task_log", "task_id=? ORDER BY id DESC LIMIT 20", (trow["id"],))
            for lg in logs:
                st.caption(f"[{lg['level']}] {lg['step']}: {lg['message']}")
            if st.button("中断该任务", key="n_cancel"):
                TaskRunner(store, sel_t).cancel()
                st.warning("已标记取消")
        if st.session_state.get("n_last_bundle"):
            st.success("本次提取完成")
            st.json(st.session_state["n_last_bundle"])
        st.caption("提示：扫描型 PDF 未安装本地 OCR 引擎时会标记低置信度并进入人工审核，不会作为可信科研数据发布。")


def render_review_workbench() -> None:
    st.subheader("人工审核工作台")
    store = _store()
    with connect(store.path) as conn:
        revs = [dict(r) for r in conn.execute("""
            SELECT cr.id AS revision_id, cr.status, cr.qc_grade, cr.risk_tags_json,
                   c.source_compound_id, p.publication_number, s.id AS strand_id,
                   s.raw_sequence, s.normalized_sequence, s.raw_mod_notation,
                   s.normalized_direction, e.evidence_key, e.raw_text, e.physical_page, e.printed_page,
                   e.table_id, e.confidence
            FROM compound_revision cr
            JOIN compound c ON c.id = cr.compound_id
            LEFT JOIN patent_publication p ON p.id = c.publication_id
            LEFT JOIN strand s ON s.compound_revision_id = cr.id
            LEFT JOIN observation_evidence oe ON oe.entity_type='strand' AND oe.entity_id=s.id
            LEFT JOIN evidence e ON e.id = oe.evidence_id
            ORDER BY cr.id DESC LIMIT 200""")]
    if not revs:
        st.info("暂无审核候选。先在“专利提取工作台”导入并提取真实专利。")
        return
    mode = st.radio("审核范围", ["全部待审", "仅异常与冲突", "已审核"], horizontal=True, key="n_rev_mode")
    if mode == "全部待审":
        revs = [r for r in revs if r["status"] in ("normalized", "pending_review")]
    elif mode == "仅异常与冲突":
        revs = [r for r in revs if r["status"] in ("pending_review", "conflict", "insufficient_evidence")
                or (r["qc_grade"] or "").startswith(("C_", "D_"))]
    else:
        revs = [r for r in revs if r["status"] in ("approved", "published", "rejected")]
    if not revs:
        st.info("当前范围无记录")
        return
    idx = st.selectbox("选择审核记录", list(range(len(revs))),
                       format_func=lambda i: f"#{revs[i]['revision_id']} {revs[i]['publication_number'] or ''} {revs[i]['source_compound_id'] or ''} {(revs[i]['raw_sequence'] or '')[:22]}",
                       key="n_rev_sel")
    rec = revs[idx]
    left, right = st.columns(2)
    with left:
        st.markdown("**原文证据（可反查）**")
        ev = _evidence_for(store, rec["evidence_key"]) if rec["evidence_key"] else None
        st.caption(f"证据 {rec['evidence_key']} · 物理页 {rec['physical_page']} · 印刷页 {rec['printed_page']} · 表 {rec['table_id']} · 置信度 {rec['confidence']}")
        if ev:
            st.caption(f"原件哈希 {ev['source_version']['sha256'][:16]}… · 校验 {'通过' if ev['checksum_ok'] else '失败'}")
        st.code((ev["raw_text"] if ev else rec["raw_text"] or "")[:2500])
    with right:
        st.markdown("**提取结果与核对**")
        st.text_input("原始序列（只读）", value=rec["raw_sequence"] or "", disabled=True)
        st.text_input("标准化序列", value=rec["normalized_sequence"] or "", key="n_rev_seq")
        st.text_input("原始修饰记法（只读）", value=rec["raw_mod_notation"] or "", disabled=True)
        st.caption(f"方向 {rec['normalized_direction']} · QC {rec['qc_grade']} · 风险 {rec['risk_tags_json']}")
        if rec["raw_mod_notation"] and rec["normalized_sequence"]:
            from nucleic.modifications import ModificationParser
            from nucleic.sequence import strip_modification_notation
            parsed = ModificationParser().parse_notation(rec["raw_mod_notation"], rec["normalized_sequence"])
            st.caption(f"修饰注释 {len(parsed['annotations'])} 条 · 未知 {len(parsed['unknowns'])} · 覆盖 {parsed['coverage']} · 词典 {parsed['dict_version']}")
            for a in parsed["annotations"][:15]:
                st.caption(f"位置 {a['position']} · {a['raw_token']} → {a['standard_code']} ({a['category']})")
        diff = list(difflib.ndiff((rec["raw_sequence"] or "").upper(), (st.session_state.get("n_rev_seq") or "").upper()))
        changes = [d for d in diff if d.startswith(("+ ", "- "))]
        st.caption(f"逐字符差异：{len(changes)} 处")
        if changes:
            st.code("".join(changes[:60]))
        reviewer = st.text_input("审核人", value="owner", key="n_reviewer")
        reason = st.text_area("审核依据 / 修改理由", key="n_reason")
        c1, c2, c3 = st.columns(3)
        if c1.button("审核通过", key="n_approve"):
            try:
                store.review(entity_type="compound_revision", entity_id=rec["revision_id"],
                             reviewer=reviewer, decision="approve", reason=reason,
                             evidence_keys=[rec["evidence_key"]] if rec["evidence_key"] else [])
                st.success("已通过")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
        if c2.button("拒绝", key="n_reject"):
            store.review(entity_type="compound_revision", entity_id=rec["revision_id"],
                         reviewer=reviewer, decision="reject", reason=reason)
            st.warning("已拒绝")
            st.rerun()
        if c3.button("标记证据不足", key="n_insuff"):
            store.review(entity_type="compound_revision", entity_id=rec["revision_id"],
                         reviewer=reviewer, decision="insufficient_evidence", reason=reason)
            st.warning("已标记证据不足")
            st.rerun()
    st.divider()
    st.markdown("**批量审核（明确范围与条件，不绕过阻塞性 QC）**")
    bc1, bc2 = st.columns(2)
    batch_scope = bc1.selectbox("范围", ["仅 A_clean 且证据完整", "仅无 blocker 的待审记录"], key="n_batch_scope")
    limit = bc2.number_input("最多处理条数", min_value=1, max_value=50, value=10, key="n_batch_limit")
    if st.button("按条件批量通过", key="n_batch_approve"):
        with connect(store.path) as conn:
            candidates = [dict(r) for r in conn.execute("""
                SELECT cr.id FROM compound_revision cr
                WHERE cr.status IN ('normalized','pending_review')
                  AND NOT EXISTS (SELECT 1 FROM strand s2
                                  JOIN qc_issue q ON q.entity_type='strand' AND q.entity_id=s2.id
                                  WHERE s2.compound_revision_id=cr.id AND q.status='open' AND q.severity='blocker')
                  AND EXISTS (SELECT 1 FROM strand s JOIN observation_evidence oe
                              ON oe.entity_type='strand' AND oe.entity_id=s.id
                              WHERE s.compound_revision_id=cr.id)
                LIMIT ?""", (limit,))]
            if batch_scope == "仅 A_clean 且证据完整":
                candidates = [c for c in candidates if conn.execute(
                    "SELECT qc_grade FROM compound_revision WHERE id=?", (c["id"],)).fetchone()["qc_grade"] == "A_clean"]
        done = 0
        for c in candidates:
            try:
                store.review(entity_type="compound_revision", entity_id=c["id"],
                             reviewer=st.session_state.get("n_reviewer", "owner"),
                             decision="approve", reason="批量审核：明确范围内且通过阻塞性 QC")
                done += 1
            except ValueError:
                continue
        st.success(f"批量通过 {done} 条")
    st.caption("审核历史")
    history = store.find("review_event", "1=1 ORDER BY id DESC LIMIT 20")
    st.dataframe([{k: h[k] for k in ("entity_type", "entity_id", "reviewer", "decision", "reviewed_at", "reason")}
                  for h in history], width="stretch", hide_index=True)
