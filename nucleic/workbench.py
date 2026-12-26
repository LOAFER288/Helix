"""B6/B+：Helix Streamlit 工作台的三个新页签。

小核酸数据库 / 专利提取工作台 / 人工审核工作台。
仅使用独立研究 SQLite；所有原文证据可反向定位；不覆盖现有问答、管线、试验和日志功能。
B+ 增强：有效修订版本展示与提交、候选与正式数据分区标识、官方参考数据独立分区、
Excel/CSV 导入映射预览、证据重放状态、表格审查队列与 OCR 低置信度提示。
"""

from __future__ import annotations

import difflib
import os
import tempfile
import time
from pathlib import Path

import streamlit as st

from nucleic.db import connect, integrity_check
from nucleic.extraction import extract_patent, persist_candidates
from nucleic.io_excel import export_from_store, preview_import
from nucleic.profiles import AVAILABLE_FIELDS, OUTPUT_FORMATS, PRESETS, REVIEW_POLICIES, make_profile, nl_to_profile
from nucleic.qc import training_admission
from nucleic.reference import (SOURCE_OFFICIAL, SOURCE_WEB_IMPORT, import_helix_rows,
                              reference_summary, search_reference)
from nucleic.store import Store
from nucleic.tasks import TaskRunner, create_task

DEFAULT_NUCLEIC_DB = str(Path(__file__).resolve().parent.parent.parent / "output" / "milestone-b-runtime" / "nucleic_db.sqlite3")

# 网页导入字段映射的候选目标字段
IMPORT_TARGET_FIELDS = ("raw_sequence", "raw_mod_notation", "target_gene", "raw_value",
                        "cell_line", "concentration_raw", "time_raw", "patent_publication",
                        "compound_id", "modification_summary")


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


def _origin_label(status: str | None) -> str:
    if status in ("approved", "published"):
        return "正式（已审核）"
    if status in ("rejected", "conflict", "insufficient_evidence"):
        return f"已处置（{status}）"
    return "候选（未审核）"


def render_database_workbench() -> None:
    st.subheader("小核酸结构化数据库")
    store = _store()
    info = integrity_check(store.path)
    c1, c2, c3, c4 = st.columns(4)
    counts = info["counts"]
    c1.metric("序列链（含历史版本）", counts.get("strand", 0))
    c2.metric("实验", counts.get("experiment", 0))
    c3.metric("测量", counts.get("measurement", 0))
    c4.metric("原文证据", counts.get("evidence", 0))
    st.caption(f"独立 SQLite 版本 v{info['schema_version']} · 完整性 {info['integrity']} · 外键违规 {len(info['foreign_key_violations'])}")

    with connect(store.path) as conn:
        rows = [dict(r) for r in conn.execute("""
            SELECT s.id AS strand_id, s.role, s.seq_id_no, s.raw_sequence, s.normalized_sequence,
                   COALESCE(s.effective_mod_notation, s.raw_mod_notation) AS effective_mod_notation,
                   s.raw_mod_notation, s.normalized_direction, s.quality_grade,
                   cr.id AS revision_id, cr.revision_no, cr.status, cr.qc_grade,
                   c.source_compound_id, p.publication_number,
                   m.id AS measurement_id,
                   COALESCE(m.effective_raw_value, m.raw_value) AS effective_raw_value,
                   COALESCE(m.effective_raw_unit, m.raw_unit) AS effective_raw_unit,
                   m.metric_type, ex.cell_line_raw, ex.concentration_raw, ex.time_raw,
                   g.symbol AS target_gene
            FROM strand s
            JOIN compound_revision cr ON cr.id = s.compound_revision_id
            JOIN compound c ON c.id = cr.compound_id
            LEFT JOIN patent_publication p ON p.id = c.publication_id
            LEFT JOIN experiment ex ON ex.compound_revision_id = cr.id
            LEFT JOIN measurement m ON m.experiment_id = ex.id
            LEFT JOIN gene g ON g.id = ex.gene_id
            WHERE cr.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2
                                    WHERE cr2.compound_id = cr.compound_id)
            ORDER BY s.id DESC
        """)]
    rows = [{**r, "数据性质": _origin_label(r["status"])} for r in rows]

    st.markdown("**Nucleo 提取候选与人工审核数据（仅显示当前有效 revision）**")
    f1, f2, f3 = st.columns(3)
    q_seq = f1.text_input("按序列检索（子串）", key="n_db_seq")
    q_gene = f2.text_input("按靶基因检索", key="n_db_gene")
    q_pat = f3.text_input("按专利号检索", key="n_db_pat")
    f4, f5, f6 = st.columns(3)
    q_mod = f4.selectbox("按化学修饰筛选", ["全部", "有修饰记法", "无修饰记法"], key="n_db_mod")
    q_metric = f5.selectbox("按实验指标筛选", ["全部", "silencing_percent", "mrna_remaining_percent", "ic50"], key="n_db_metric")
    q_status = f6.selectbox("数据性质", ["全部", "正式（已审核）", "候选（未审核）"], key="n_db_status")

    filtered = rows
    if q_seq:
        filtered = [r for r in filtered if q_seq.upper() in (r["normalized_sequence"] or r["raw_sequence"]).upper()]
    if q_gene:
        filtered = [r for r in filtered if q_gene.upper() in (r["target_gene"] or "").upper()]
    if q_pat:
        filtered = [r for r in filtered if q_pat.upper() in (r["publication_number"] or "").upper()]
    if q_mod == "有修饰记法":
        filtered = [r for r in filtered if r["effective_mod_notation"]]
    elif q_mod == "无修饰记法":
        filtered = [r for r in filtered if not r["effective_mod_notation"]]
    if q_metric != "全部":
        filtered = [r for r in filtered if r["metric_type"] == q_metric]
    if q_status != "全部":
        filtered = [r for r in filtered if r["数据性质"] == q_status]

    st.caption(f"符合条件 {len(filtered)} 条（原始字符串按文本展示，禁止科学计数法改写）")
    st.dataframe([{k: ("" if v is None else v) for k, v in r.items()} for r in filtered[:300]],
                 width="stretch", hide_index=True)
    if filtered:
        sel = st.selectbox("查看记录与证据", options=list(range(min(len(filtered), 300))),
                           format_func=lambda i: f"#{filtered[i]['strand_id']} {filtered[i]['publication_number'] or ''} {filtered[i]['source_compound_id'] or ''} [{filtered[i]['数据性质']}] {(filtered[i]['normalized_sequence'] or '')[:24]}",
                           key="n_db_sel")
        rec = filtered[sel]
        with st.expander("数据来源、审核状态与原文证据", expanded=True):
            st.json({k: ("" if v is None else v) for k, v in rec.items()})
            with connect(store.path) as conn:
                evs = [dict(r) for r in conn.execute("""
                    SELECT e.* FROM evidence e
                    JOIN observation_evidence oe ON oe.evidence_id = e.id
                    WHERE (oe.entity_type='strand' AND oe.entity_id=?)
                    ORDER BY e.id LIMIT 5""", (rec["strand_id"],))]
            for ev in evs:
                replay = _evidence_for(store, ev["evidence_key"])
                st.markdown(f"**证据 `{ev['evidence_key']}`** · 物理页 {ev['physical_page']} · 印刷页 {ev['printed_page']} · 表 {ev['table_id']} · 置信度 {ev['confidence']} · 重放状态 {replay['status'] if replay else 'N/A'}")
                st.code(ev["raw_text"][:1200], language=None)
        # 不使用虚构实验方法或证据占位值：仅以库中真实字段与重放通过的证据键判定
        real_ev_key = evs[0]["evidence_key"] if evs else None
        replay_info = _evidence_for(store, real_ev_key) if real_ev_key else None
        replay_ok = bool(replay_info and replay_info.get("replayed_ok"))
        adm = training_admission({**rec, "sequence": rec["normalized_sequence"] or rec["raw_sequence"],
                                  "mod_annotations": bool(rec["raw_mod_notation"]),
                                  "assay_definition": rec.get("assay_method_raw"),
                                  "review_status": rec["status"],
                                  "evidence_id": real_ev_key if replay_ok else None,
                                  "qc_grade": rec["qc_grade"]})
        st.caption(f"训练准入：{'通过' if adm['admitted'] else '未通过'} · 缺口 {adm['missing']}"
                   "（已移除虚构实验方法与证据占位值；正式训练导出还需经证据闸门与审核事件核验）")

    st.divider()
    st.markdown("**表格风险审查队列（缺格/错行等异常表格不进入正式测量数据）**")
    audits = store.find("table_audit", "1=1 ORDER BY id DESC LIMIT 50")
    if audits:
        st.dataframe([{k: a[k] for k in ("id", "table_id", "physical_page", "reason", "status", "created_at")}
                      for a in audits], width="stretch", hide_index=True)
    else:
        st.caption("暂无表格风险记录")

    st.divider()
    st.markdown("**官方参考数据库（独立分区，不自动进入审核或训练集）**")
    ref = reference_summary(store.path)
    rc = ref["reference_by_source_type"]
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("官方参考记录", rc.get(SOURCE_OFFICIAL, 0))
    k2.metric("网页导入候选", rc.get(SOURCE_WEB_IMPORT, 0))
    k3.metric("Nucleo 提取候选分区", rc.get("helix_candidate", 0))
    k4.metric("正式库已审核链", ref["owner_reviewed_strands"])
    st.caption(f"官方参考记录已审核数 {ref['official_auto_approved']}（应为 0）· 正式库序列链总数（含历史）{ref['formal_strand_total']} · 当前有效版本状态 {ref['formal_strands_by_revision_status']}")
    r1, r2, r3 = st.columns(3)
    ref_gene = r1.text_input("参考库：按靶基因检索", key="n_ref_gene")
    ref_seq = r2.text_input("参考库：按序列子串检索", key="n_ref_seq")
    ref_mod = r3.text_input("参考库：按修饰记法检索", key="n_ref_mod")
    if st.button("检索官方参考数据", key="n_ref_search"):
        hits = search_reference(store.path, source_type=SOURCE_OFFICIAL, target_gene=ref_gene or None,
                                sequence=ref_seq or None, modification=ref_mod or None, limit=50)
        st.session_state["n_ref_hits"] = hits
    if st.session_state.get("n_ref_hits") is not None:
        hits = st.session_state["n_ref_hits"]
        st.caption(f"命中 {len(hits)} 条（最多显示 50 条；来源 official_reference，状态 unreviewed）")
        st.dataframe(hits[:50], width="stretch", hide_index=True)

    st.divider()
    st.markdown("**数据导出**（导出范围与审核状态分离，未审核数据不会自动进入可信训练导出）")
    col = st.columns(4)
    kinds = ["raw", "normalized", "approved", "training", "exceptions", "evidence"]
    chosen = col[0].selectbox("导出类别", kinds, key="n_exp_kind")
    fmt = col[1].selectbox("格式", ["helix_generic", "cm_sirnadb_tsv"], key="n_exp_format")
    with connect(store.path) as _rc:
        release_tags = [r["release_tag"] for r in _rc.execute("SELECT release_tag FROM release ORDER BY id DESC")]
    rel_tag = None
    if chosen in ("published", "training") and release_tags:
        rel_tag = col[2].selectbox("指定发布版本 release_tag（published 必填，禁止静默选旧版）",
                                   release_tags, key="n_exp_release_tag")
    if col[3].button("生成导出文件"):
        out = Path(tempfile.gettempdir()) / f"helix_{chosen}_{rel_tag or 'current'}_{fmt}.tsv"
        try:
            res = export_from_store(store, kind=chosen, out_path=out, format_name=fmt, release_tag=rel_tag)
        except ValueError as exc:
            st.error(f"导出被拒绝：{exc}")
            res = None
        st.session_state["n_export_result"] = res
    if st.session_state.get("n_export_result"):
        res = st.session_state["n_export_result"]
        if res is None:
            st.stop()
        st.success(f"已生成 {res['row_count']} 行，SHA-256 {res['sha256'][:16]}…"
                   + (f" · 发布版本 {res.get('release_tag')}" if res.get("release_tag") else "")
                   + f" · 数据性质 {res.get('data_grade')}")
        if res.get("anomalies"):
            st.warning(f"检测到 {len(res['anomalies'])} 项数据状态异常（冻结导出未被污染，详见导出报告）："
                       + "; ".join(str(a.get("type")) for a in res["anomalies"][:3]))
        if res.get("training_dataset"):
            st.caption(f"训练集版本清单：{res['training_dataset']['dataset_tag']} · "
                       f"内容哈希 {res['training_dataset']['content_hash'][:16]}… · "
                       f"导出规则 {res['training_dataset']['export_rule_version']}")
        if res.get("audit_warnings"):
            st.warning(f"导出存在 {len(res['audit_warnings'])} 条修饰/方向可靠性告警：方向不可靠的 3'→5' 派生列已留空、"
                       "原始修饰记法保留，QC 已写入数据库 qc_issue，完整明细见导出报告 JSON。")
            st.dataframe(res["audit_warnings"][:50], width="stretch", hide_index=True)
        gate_rep = res.get("gate_report") or {}
        if gate_rep.get("excluded_by_gate"):
            st.caption(f"证据准入闸门排除了 {gate_rep['excluded_by_gate']} 个修订（明细见 {res.get('export_report_path')}）")
        st.caption(f"导出报告 JSON：{res.get('export_report_path')}")
        st.download_button("下载 TSV", data=Path(res["path"]).read_bytes(),
                           file_name=Path(res["path"]).name, key="n_exp_dl")


def _render_web_import(store: Store) -> None:
    with st.expander("网页导入 Excel / CSV（字段映射 + 预览 + 导入候选分区）", expanded=False):
        up = st.file_uploader("上传表格文件（.csv / .tsv / .xlsx）", type=["csv", "tsv", "xlsx"],
                              key="n_table_upload")
        if not up:
            return
        suffix = Path(up.name).suffix.lower()
        tmpdir = Path(tempfile.mkdtemp(prefix="helix_import_"))
        tmp_path = tmpdir / up.name
        tmp_path.write_bytes(up.getvalue())
        try:
            parsed = preview_import(tmp_path, limit=20)
        except Exception as exc:
            st.error(f"表格解析失败：{type(exc).__name__}: {exc}")
            return
        cols = parsed["columns"]
        st.caption(f"工作表 {parsed['sheet']} · 总行数 {parsed['total_rows']} · 文件 SHA-256 {parsed['file_sha256'][:16]}…")
        st.markdown("**字段映射**（左侧为原始列名，右侧为 Nucleo 目标字段；不映射的列保留在原始行中）")
        mapping: dict[str, str] = {}
        mapping_cols = st.columns(3)
        for i, col in enumerate(cols[:18]):
            default = parsed["column_map"].get(col, col)
            idx = IMPORT_TARGET_FIELDS.index(default) + 1 if default in IMPORT_TARGET_FIELDS else 0
            choice = mapping_cols[i % 3].selectbox(
                f"{col}", ["(忽略)"] + list(IMPORT_TARGET_FIELDS), index=idx, key=f"n_map_{col}_{i}")
            if choice != "(忽略)":
                mapping[col] = choice
        try:
            preview = preview_import(tmp_path, column_map=mapping, limit=20)
        except Exception as exc:
            st.error(f"映射后重新预览失败：{exc}")
            return
        st.caption(f"映射后缺失必需字段：{preview['missing_required_fields'] or '无'} · 重复行 {preview['duplicate_count']} · 问题记录 {len(preview['error_report'])}")
        st.dataframe([{"源行": p["source_row"], "QC": p["qc_grade"], "风险": str(p["risk_tags"]),
                       **{k: str(v) for k, v in p["mapped"].items()}} for p in preview["preview"]],
                     width="stretch", hide_index=True)
        if preview["error_report"]:
            with st.expander("错误与风险明细"):
                st.json(preview["error_report"][:30])
        if st.button("导入为网页表格候选（参考分区，不自动审核）", key="n_import_candidates"):
            # 重新解析并取全部行（预览默认只保留前 20 行）
            full = preview_import(tmp_path, column_map=mapping, limit=max(parsed["total_rows"], 1))
            res = import_helix_rows([{k: v for k, v in r["mapped"].items()} for r in full["preview"]],
                                    store.path, source_type=SOURCE_WEB_IMPORT, source_name=up.name,
                                    source_sha256=full["file_sha256"])
            st.success(f"已导入候选 {res['imported_rows']} 行（重复跳过 {res['skipped_duplicates']}，失败 {res['failed_rows']}）；状态为未审核，不进入正式表")


def render_extraction_workbench() -> None:
    st.subheader("专利提取工作台")
    store = _store()
    _render_web_import(store)
    left, right = st.columns([1, 1])
    with left:
        preset = st.selectbox("提取预设配置", list(PRESETS.keys()),
                              format_func=lambda k: f"{k} · {PRESETS[k]['name']}", key="n_pre")
        with st.expander("自定义提取配置（无需改代码）"):
            fields = st.multiselect("目标字段", AVAILABLE_FIELDS, default=make_profile(preset)["target_fields"], key="n_fields")
            page_txt = st.text_input("页码范围（如 1-20，留空为全部）", key="n_pages")
            fmt = st.selectbox("输出格式", OUTPUT_FORMATS, key="n_ofmt")
            policy = st.selectbox("审核策略", REVIEW_POLICIES, key="n_policy")
            use_ocr = st.checkbox("启用局部 OCR（独立 OCR 环境；无引擎时标记低置信度）", key="n_ocr")
            ocr_pages_txt = st.text_input("仅 OCR 指定页码（逗号分隔，如 10,11；留空为全部扫描页）", key="n_ocr_pages")
            html_fallback = st.checkbox("允许出版方辅助文本层（扫描件）", value=True, key="n_htmlfb")
            mode = st.selectbox("混合式提取模式", ["hybrid", "rule_first", "local_ocr", "semantic_assist"],
                                key="n_mode", help="真实付费模型默认关闭；semantic_assist 仅启用局部语义候选并需通过证据绑定")
            st.caption(f"来源优先级（当前模式 {mode}）：ST.26 XML → ST.25 → HTML → PDF 原生文本/表格 → 局部 OCR → 语义辅助；冲突保留双来源，不自动覆盖。")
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
                if ocr_pages_txt.strip():
                    profile["ocr_pages"] = [int(x) for x in ocr_pages_txt.replace("，", ",").split(",") if x.strip().isdigit()]
                task_id = f"extract_{pdf_path.stem}_{len(store.find('extraction_task')) + 1}"
                try:
                    if suffix == ".pdf":
                        created = create_task(store, task_id=task_id, profile_key=preset,
                                              profile_overrides=profile, input_paths=[pdf_path])
                        bundle = extract_patent(store, pdf_path=pdf_path, profile=profile,
                                                publisher_html_path=html_path, mode=mode)
                        counts = persist_candidates(store, bundle)
                        st.session_state["n_last_bundle"] = {
                            "task_id": created["task"]["task_id"],
                            "metadata": bundle["metadata"], "counts": counts,
                            "document_type": bundle["document_inspection"]["document_type"],
                            "low_confidence_pages": bundle["low_confidence_pages"],
                            "evidence_keys": len(bundle["evidence_keys"]),
                            "sequence_candidates": len(bundle["sequences"]),
                            "measurement_candidates": len(bundle["measurements"]),
                            "table_issues": bundle.get("table_issues", [])[:10],
                            "source_priority_report": bundle.get("source_priority_report"),
                            "source_conflicts": len(bundle.get("source_conflicts") or []),
                            "relation_verification": bundle.get("relation_verification"),
                            "ocr_tables_detected": len([t for t in bundle.get("tables_detected", [])
                                                        if t.get("ocr")]),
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
            if trow.get("error"):
                st.error(f"任务错误：{trow['error']}")
            logs = store.find("task_log", "task_id=? ORDER BY id DESC LIMIT 20", (trow["id"],))
            for lg in logs:
                st.caption(f"[{lg['level']}] {lg['step']}: {lg['message']}")
            if st.button("中断该任务", key="n_cancel"):
                TaskRunner(store, sel_t).cancel()
                st.warning("已标记取消")
        if st.session_state.get("n_last_bundle"):
            st.success("本次提取完成")
            st.json(st.session_state["n_last_bundle"])
        st.caption("提示：扫描型 PDF 未启用/缺少本地 OCR 时会标记低置信度并进入人工审核，不会作为可信科研数据发布。")
        st.caption("OCR 输出仅作为低置信度候选：保留坐标、页码、引擎版本与缓存；对疑似核苷酸逐字符给出人工核对提示，不自动改写碱基。")


def render_review_workbench() -> None:
    st.subheader("人工审核工作台")
    store = _store()
    with connect(store.path) as conn:
        revs = [dict(r) for r in conn.execute("""
            SELECT cr.id AS revision_id, cr.revision_no, cr.status, cr.qc_grade, cr.risk_tags_json,
                   cr.parent_revision_id, c.source_compound_id, p.publication_number,
                   s.id AS strand_id, s.raw_sequence,
                   COALESCE(s.effective_mod_notation, s.raw_mod_notation) AS effective_mod_notation,
                   s.raw_mod_notation, s.normalized_sequence, s.normalized_direction,
                   m.id AS measurement_id,
                   COALESCE(m.effective_raw_value, m.raw_value) AS effective_raw_value,
                   COALESCE(m.effective_raw_unit, m.raw_unit) AS effective_raw_unit,
                   e.evidence_key, e.raw_text, e.physical_page, e.printed_page,
                   e.table_id, e.confidence
            FROM compound_revision cr
            JOIN compound c ON c.id = cr.compound_id
            LEFT JOIN patent_publication p ON p.id = c.publication_id
            LEFT JOIN strand s ON s.compound_revision_id = cr.id
            LEFT JOIN experiment ex ON ex.compound_revision_id = cr.id
            LEFT JOIN measurement m ON m.experiment_id = ex.id
            LEFT JOIN observation_evidence oe ON oe.entity_type='strand' AND oe.entity_id=s.id
            LEFT JOIN evidence e ON e.id = oe.evidence_id
            WHERE cr.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2
                                    WHERE cr2.compound_id = cr.compound_id)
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
                       format_func=lambda i: f"#{revs[i]['revision_id']} v{revs[i]['revision_no']} {revs[i]['publication_number'] or ''} {revs[i]['source_compound_id'] or ''} [{_origin_label(revs[i]['status'])}] {(revs[i]['raw_sequence'] or '')[:22]}",
                       key="n_rev_sel")
    rec = revs[idx]
    st.caption(f"数据性质：{_origin_label(rec['status'])} · 当前有效 revision v{rec['revision_no']}"
               + (f"（由修订 v{rec['parent_revision_id']} 生成）" if rec.get("parent_revision_id") else ""))
    left, right = st.columns(2)
    with left:
        st.markdown("**原文证据（可反查，与候选结果并排核对）**")
        ev = _evidence_for(store, rec["evidence_key"]) if rec["evidence_key"] else None
        st.caption(f"证据 {rec['evidence_key']} · 物理页 {rec['physical_page']} · 印刷页 {rec['printed_page']} · 表 {rec['table_id']} · 置信度 {rec['confidence']}")
        if ev:
            st.caption(f"原件哈希 {ev['source_version']['sha256'][:16]}… · 库内校验 {'通过' if ev['checksum_ok'] else '失败'} · 原文重放 {ev['status']}")
        st.code((ev["raw_text"] if ev else rec["raw_text"] or "")[:2500])
    with right:
        st.markdown("**提取结果与人工修订**")
        orig_seq = rec["normalized_sequence"] or ""
        st.text_input("原始序列（只读）", value=rec["raw_sequence"] or "", disabled=True, key="n_rev_raw")
        edit_seq = st.text_input("标准化/有效序列（可修改后提交修订）", value=orig_seq, key="n_rev_seq")
        st.text_input("原始修饰记法（只读）", value=rec["raw_mod_notation"] or "", disabled=True, key="n_rev_rawmod")
        edit_mod = st.text_input("有效修饰记法（可修改后提交修订）",
                                 value=rec.get("effective_mod_notation") or rec["raw_mod_notation"] or "",
                                 key="n_rev_mod")
        st.text_input("当前有效测量值（可修改后提交修订）", value=rec.get("effective_raw_value") or "",
                      key="n_rev_mval")
        st.caption(f"方向 {rec['normalized_direction']} · QC {rec['qc_grade']} · 风险 {rec['risk_tags_json']}")
        if edit_mod and edit_seq:
            from nucleic.modifications import ModificationParser
            parsed = ModificationParser().parse_notation(edit_mod, edit_seq)
            st.caption(f"修饰注释 {len(parsed['annotations'])} 条 · 未知 {len(parsed['unknowns'])} · 覆盖 {parsed['coverage']} · 词典 {parsed['dict_version']}")
            st.dataframe([{"位置": a["position"], "token": a["raw_token"], "碱基": a["base"],
                           "标准码": a["standard_code"], "类别": a["category"],
                           "坐标": a["coordinate_type"], "来源": a["rule_source"]}
                          for a in parsed["annotations"][:40]], width="stretch", hide_index=True)
        diff = list(difflib.ndiff((orig_seq or "").upper(), (edit_seq or "").upper()))
        changes = [d for d in diff if d.startswith(("+ ", "- "))]
        st.caption(f"逐字符差异：{len(changes)} 处（序列长度 {len(orig_seq)} → {len(edit_seq or '')}）")
        if changes:
            st.code("".join(changes[:60]))
        reviewer = st.text_input("审核人", value="owner", key="n_reviewer")
        reason = st.text_area("审核依据 / 修改理由", key="n_reason")
        c1, c2, c3, c4 = st.columns(4)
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
        if c4.button("提交人工修订", key="n_revise"):
            fields: dict = {}
            if (edit_seq or "").strip().upper() != (orig_seq or "").strip().upper():
                fields["normalized_sequence"] = (edit_seq or "").strip().upper()
            if (edit_mod or "").strip() != (rec["raw_mod_notation"] or "").strip():
                fields["modification_notation"] = (edit_mod or "").strip()
            new_mval = (st.session_state.get("n_rev_mval") or "").strip()
            if rec.get("measurement_id") and new_mval and new_mval != (rec.get("effective_raw_value") or ""):
                fields["measurements"] = {str(rec["measurement_id"]): {"raw_value": new_mval}}
            if not fields:
                st.warning("未检测到字段修改")
            else:
                try:
                    new_rev = store.revise_revision(rec["revision_id"], reviewer=reviewer,
                                                    reason=reason or "人工修订", revised_fields=fields)
                    st.success(f"已生成新的有效修订版本 revision #{new_rev}（原版本保留为历史，需重新审核）")
                    st.rerun()
                except Exception as exc:
                    st.error(f"修订失败：{exc}")
    st.divider()
    st.markdown("**正式审核准入检查与发布（原件哈希、证据重放、授权、关系确认、审核主体缺一不可）**")
    from nucleic.evidence_gate import evaluate_evidence_gate
    gate = evaluate_evidence_gate(store, "compound_revision", rec["revision_id"])
    st.json({"通过": gate["ok"], "检查": {k: v for k, v in gate["checks"].items() if k != "source_results"},
             "失败项": gate["failures"]})
    with connect(store.path) as conn:
        open_qcs = [dict(r) for r in conn.execute("""
            SELECT q.id, q.entity_type, q.entity_id, q.rule_id, q.severity, q.message
            FROM qc_issue q
            WHERE q.status='open' AND (
              (q.entity_type='compound_revision' AND q.entity_id=?)
              OR (q.entity_type='strand' AND q.entity_id IN (SELECT id FROM strand WHERE compound_revision_id=?))
              OR (q.entity_type='experiment' AND q.entity_id IN (SELECT id FROM experiment WHERE compound_revision_id=?))
            ) ORDER BY CASE WHEN q.severity='blocker' THEN 0 ELSE 1 END, q.id
        """, (rec["revision_id"], rec["revision_id"], rec["revision_id"]))]
    if open_qcs:
        dir_warns = [q for q in open_qcs if q["rule_id"] == "DIRECTION_CONVERSION_UNRELIABLE"]
        unparsed_warns = [q for q in open_qcs if q["rule_id"] == "UNPARSED_MODIFICATION_PRESERVED"]
        st.caption(f"本修订关联的打开态 QC 共 {len(open_qcs)} 条（blocker 会拦截正式审核；warning 如未识别修饰保留提示需人工知悉）")
        if dir_warns:
            st.warning(f"有 {len(dir_warns)} 条 DIRECTION_CONVERSION_UNRELIABLE：反义修饰记法无法可靠转换 3'→5' 方向。"
                       "导出时 Modifications_AntiSense_strand_3_5 将留空、原始修饰列保留原文；训练导出排除该链。"
                       "注意：解除 QC 也不会让不可靠转换变为可靠，只有修正修饰记法解析才会生成 3'→5' 值。")
        if unparsed_warns:
            st.warning(f"有 {len(unparsed_warns)} 条 UNPARSED_MODIFICATION_PRESERVED：含未识别修饰 token，原文已保留，请人工核对。")
        st.dataframe(open_qcs, width="stretch", hide_index=True)
        qc_reason = st.text_input("QC 核对解除理由（必填，写入审核事件）", key="n_qc_resolve_reason")
        if st.button("核对原件后解除本修订 open QC（保留原记录）", key="n_qc_resolve_btn"):
            try:
                rv_val = st.session_state.get("n_formal_reviewer") or "owner"
                ids_strand = [int(r["id"]) for r in store.find("strand", f"compound_revision_id={rec['revision_id']}")]
                n_res = store.resolve_qc_issues("compound_revision", int(rec["revision_id"]),
                                               reviewer=rv_val, reason=qc_reason)
                if ids_strand:
                    n_res += store.resolve_qc_issues("strand", ids_strand, reviewer=rv_val, reason=qc_reason)
                st.success(f"已留痕解除 {n_res} 条 open QC（原 QC 记录保留为 resolved），请重新查看准入检查")
                st.rerun()
            except Exception as exc:
                st.error(f"QC 解除失败：{exc}")
    rv = st.text_input("审核主体（记录到 review_event）", value="owner", key="n_formal_reviewer")
    if st.button("审核通过并发布冻结（需通过全部准入检查）", key="n_formal_release"):
        try:
            if rec["status"] != "approved":
                store.review(entity_type="compound_revision", entity_id=rec["revision_id"],
                             reviewer=rv, decision="approve", reason="人工逐项核对原文证据后通过")
            tag = f"release_{rec['revision_id']}_{int(time.time())}"
            rel_id = store.create_release(release_tag=tag, approved_by=rv, basis="evidence_gate_passed",
                                          entity_ids=[("compound_revision", rec["revision_id"])])
            st.success(f"已冻结发布 {tag}（release #{rel_id}），可据此导出正式 CMsiRNAdb 数据")
        except Exception as exc:
            st.error(f"正式发布被拒绝：{exc}")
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
                  AND cr.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2
                                        WHERE cr2.compound_id=cr.compound_id)
                  AND NOT EXISTS (SELECT 1 FROM strand s2
                                  JOIN qc_issue q ON q.entity_type='strand' AND q.entity_id=s2.id
                                  WHERE s2.compound_revision_id=cr.id AND q.status='open' AND q.severity='blocker')
                  AND NOT EXISTS (SELECT 1 FROM qc_issue qc
                                  WHERE qc.entity_type='compound_revision' AND qc.entity_id=cr.id
                                    AND qc.status='open' AND qc.severity='blocker')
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
                             reviewer=st.session_state.get("n_formal_reviewer", "owner"),
                             decision="approve", reason="批量审核：明确范围内且通过阻塞性 QC")
                done += 1
            except ValueError:
                continue
        st.success(f"批量通过 {done} 条")
    st.caption("审核历史（含修订事件）")
    history = store.find("review_event", "1=1 ORDER BY id DESC LIMIT 20")
    st.dataframe([{k: h[k] for k in ("entity_type", "entity_id", "reviewer", "decision", "reviewed_at", "reason")}
                  for h in history], width="stretch", hide_index=True)


def render_br_batch_workbench() -> None:
    """BR-6 批量提取与审核队列工作台（不绕过 v0.7.3 内容哈希与发布闸门）。"""
    from nucleic.br_batch import BrBatchWorkbench, review_queue_summary
    from nucleic.br_model_assist import UNCERTAINTY_GRADES

    st.header("BR 批量提取与审核队列")
    st.caption("用于课题组批量处理公开专利 PDF；所有结果均为候选，正式导出仍走人工审核与内容哈希绑定。")
    with st.expander("不确定性分级说明", expanded=False):
        st.json(UNCERTAINTY_GRADES)

    wb = BrBatchWorkbench(Store(DEFAULT_NUCLEIC_DB))
    st.subheader("批量入队")
    spec = st.text_area(
        "每行一条：公开号|PDF绝对路径|出版方描述HTML路径（可选）",
        height=110, key="br_batch_spec",
        placeholder="CN112020556A|E://patents//CN112020556A.pdf|E://patents//CN112020556A.html",
    )
    if st.button("加入队列", key="br_batch_enqueue"):
        items = []
        for line in spec.splitlines():
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 2 or not parts[0] or not parts[1]:
                continue
            items.append({"publication": parts[0], "pdf_path": parts[1],
                          "html_aux": parts[2] if len(parts) > 2 and parts[2] else None})
        if items:
            try:
                res = wb.enqueue(items)
                st.success(f"入队完成：新建 {res['created']}，复用 {res['reused']}")
            except Exception as exc:
                st.error(f"入队失败：{type(exc).__name__}: {exc}")
        else:
            st.warning("未识别到有效条目")

    st.subheader("任务进度")
    status = wb.status()
    st.json({k: v for k, v in status.items() if k != "items"})
    if status["items"]:
        st.dataframe(status["items"], width="stretch", hide_index=True)
        col1, col2 = st.columns(2)
        with col1:
            if st.button("执行下一条", key="br_batch_run_next"):
                with st.spinner("正在提取…"):
                    try:
                        out = wb.run_next()
                        st.success(f"已执行：{out.get('task_id')} / {out.get('status')}")
                    except Exception as exc:
                        st.error(f"执行失败：{type(exc).__name__}: {exc}")
        with col2:
            pause_id = st.selectbox("暂停任务", [""] + [i["task_id"] for i in status["items"]],
                                    key="br_batch_pause_id")
            if pause_id and st.button("暂停", key="br_batch_pause"):
                wb.pause(pause_id)
                st.rerun()
        if st.button("恢复失败/已取消任务", key="br_batch_retry"):
            st.write(wb.retry_failed())
            st.rerun()

    st.subheader("审核队列与准入说明")
    summary = review_queue_summary(Store(DEFAULT_NUCLEIC_DB))
    st.json({k: v for k, v in summary.items() if k != "priority_queue"})
    if summary["priority_queue"]:
        st.dataframe(summary["priority_queue"], width="stretch", hide_index=True)
    st.info("正式审核请在「人工审核工作台」页签按内容哈希绑定执行，本页不提供直接发布按钮。")
