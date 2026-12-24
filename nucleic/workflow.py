"""FENNEC 式专利提取工作流（Helix 自研实现）。

核实结论（2026-12-24，官方仓库 marsico-lab/fennec，GPL-3.0）：
FENNEC 官方开源代码是 siRNA 效力预测、HELM⇄Fennec 记法转换与序列设计推理，
helper_scripts 仅含 mRNA/体外数据预处理，不提供专利 PDF/表格/OCR 提取流程。
因此 Helix 不复制其代码，仅借鉴“修饰记法与序列特征显式对齐、特征可解释可回放”的思路，
自行实现多来源优先级、交叉核验、复杂表格与证据化关系提取。
"""

from __future__ import annotations

import re
from typing import Any

from nucleic.db import connect, insert_row, json_dump, sha256_text, utc_now
from nucleic.sequence import reverse_complement_edit_distance

# 来源优先级：数值越小越优先；冲突不自动覆盖，保留全部来源与差异
SOURCE_PRIORITY = {
    "st26_xml": 1,
    "st25_text": 2,
    "pdf_st25_cross_page": 2,
    "publisher_html_parse": 3,
    "publisher_html_table": 3,
    "pdf_text_layer": 4,
    "pdf_native_table": 4,
    "pdf_ocr_local": 5,
    "pdf_ocr_table": 5,
    "pdf_text_layer+ocr_local": 5,
    "semantic_local_assist": 6,
}
MODE_SOURCE_ORDER = {
    "rule_first": ("st26_xml", "st25_text", "pdf_st25_cross_page", "publisher_html_parse",
                   "pdf_text_layer", "pdf_native_table"),
    "local_ocr": ("st26_xml", "st25_text", "pdf_st25_cross_page", "publisher_html_parse",
                  "pdf_text_layer", "pdf_native_table", "pdf_ocr_local", "pdf_ocr_table"),
    "semantic_assist": ("st26_xml", "st25_text", "pdf_st25_cross_page", "publisher_html_parse",
                        "pdf_text_layer", "pdf_native_table", "semantic_local_assist"),
    "hybrid": tuple(SOURCE_PRIORITY),
}
_DUPLEX_EVIDENCE_RE = re.compile(r"(?i)(duplex|double[- ]strand|双链|antisense|sense|反义|正义|seq\s*id)")
_ROLE_LABEL_RE = re.compile(r"(?i)(antisense|sense|反义链|正义链)")


def source_rank(method: str | None) -> int:
    return SOURCE_PRIORITY.get(str(method or ""), 7)


def reconcile_sources(bundle: dict[str, Any], *, mode: str = "hybrid") -> dict[str, Any]:
    """标注来源优先级并检测同编号/同序列的跨来源冲突；绝不自动覆盖。"""
    allowed = set(MODE_SOURCE_ORDER.get(mode, MODE_SOURCE_ORDER["hybrid"]))
    conflicts: list[dict[str, Any]] = []
    by_key: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    seq_counts: dict[str, int] = {}
    for idx, s in enumerate(bundle.get("sequences") or []):
        method = str(s.get("extraction_method") or s.get("source_method") or "")
        rank = source_rank(method)
        s["source_priority"] = rank
        s["extraction_mode"] = mode
        s["source_dominant"] = method in allowed and rank == min(
            (source_rank(str(x.get("extraction_method") or x.get("source_method") or ""))
             for x in (bundle.get("sequences") or [])), default=rank)
        key = ("seq_id", s.get("seq_id_no")) if s.get("seq_id_no") else (
            "compound", s.get("compound_id"))
        if key[1]:
            by_key.setdefault(key, []).append({"index": idx, "sequence": s.get("normalized_sequence"),
                                               "evidence_key": s.get("evidence_key"), "method": method})
        norm = str(s.get("normalized_sequence") or "").upper()
        if norm:
            seq_counts[norm] = seq_counts.get(norm, 0) + 1
    for key, hits in by_key.items():
        distinct = {str(h["sequence"] or "") for h in hits if h["sequence"]}
        if len(distinct) > 1:
            conflicts.append({"key": list(key), "kind": "identifier_sequence_conflict",
                              "variants": hits, "status": "pending_review",
                              "resolution": "kept_all_sources_no_auto_override"})
    for seq, count in seq_counts.items():
        if count > 1:
            evs = [s.get("evidence_key") for s in bundle.get("sequences") or []
                   if str(s.get("normalized_sequence") or "").upper() == seq]
            if len(set(evs)) > 1:
                conflicts.append({"key": ["sequence", sha256_text(seq)[:12]],
                                  "kind": "cross_source_duplicate", "occurrences": count,
                                  "evidence_keys": sorted({str(e) for e in evs if e}),
                                  "status": "pending_review",
                                  "resolution": "kept_both_evidence_no_auto_merge"})
    report = {
        "mode": mode,
        "allowed_methods": sorted(allowed),
        "sequence_candidates": len(bundle.get("sequences") or []),
        "measurement_candidates": len(bundle.get("measurements") or []),
        "conflicts": len(conflicts),
        "priority_counts": {str(k): sum(1 for s in (bundle.get("sequences") or [])
                                        if source_rank(str(s.get("extraction_method") or
                                                          s.get("source_method") or "")) == k)
                            for k in sorted(set(SOURCE_PRIORITY.values()))},
    }
    bundle["source_conflicts"] = conflicts
    bundle["source_priority_report"] = report
    return report


def evidence_supports_duplex(store, *, evidence_key: str, seq_a: str, seq_b: str) -> tuple[bool, str]:
    """双链配对确认：必须同时有原文双链表述与互补证据，禁止仅凭相邻编号或行号。"""
    with connect(store.path) as conn:
        row = conn.execute("SELECT raw_text, extraction_method FROM evidence WHERE evidence_key=?",
                           (evidence_key,)).fetchone()
    if not row:
        return False, "evidence_missing"
    text = str(row["raw_text"] or "")
    if not _DUPLEX_EVIDENCE_RE.search(text):
        return False, "no_explicit_duplex_label_in_evidence"
    if seq_a and seq_b:
        dist = reverse_complement_edit_distance(seq_a, seq_b)
        if dist is None:
            return False, "length_mismatch_not_complementary"
        if dist > 6:
            return False, f"complementarity_distance_too_high:{dist}"
        return True, f"explicit_duplex_label_and_complementarity:{dist}"
    return False, "missing_sequence_for_complementarity"


def verify_relations(store, bundle: dict[str, Any]) -> dict[str, Any]:
    """把候选关系升级为已确认关系需要明确证据；否则保持候选/冲突进入审核队列。"""
    seqs = bundle.get("sequences") or []
    by_seqid = {s["seq_id_no"]: s for s in seqs if s.get("seq_id_no")}
    stats = {"confirmed": 0, "candidate": 0, "conflict": 0}
    for rel in bundle.get("relations") or []:
        if "pair" not in rel:
            continue
        sid_a, sid_b = rel["pair"]
        a, b = by_seqid.get(sid_a), by_seqid.get(sid_b)
        ev_key = (a or {}).get("evidence_key") or (b or {}).get("evidence_key")
        if a and b and ev_key:
            ok, basis = evidence_supports_duplex(
                store, evidence_key=ev_key,
                seq_a=str(a.get("normalized_sequence") or ""),
                seq_b=str(b.get("normalized_sequence") or ""))
            if ok:
                rel["status"] = "confirmed"
                rel["match_basis"] = basis
                rel["evidence_key"] = ev_key
        status = rel.get("status") or "candidate"
        stats[status if status in stats else "conflict"] += 1
    return stats


def link_cross_page_tables(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """标记跨页续表：仅当相邻页表头相同且续页无表题时记录 continued_from，不静默合并。"""
    by_page: dict[int, list[dict[str, Any]]] = {}
    for t in tables:
        by_page.setdefault(int(t.get("physical_page") or 0), []).append(t)
    for pno in sorted(by_page):
        prev = by_page.get(pno - 1) or []
        cur = [t for t in by_page[pno] if not t.get("caption")]
        if not prev or not cur or not cur[0].get("rows"):
            continue
        p_head = [str(c).strip().lower() for c in (prev[-1].get("rows") or [[]])[0][:3]]
        c_head = [str(c).strip().lower() for c in cur[0]["rows"][0][:3]]
        if p_head and p_head == c_head:
            cur[0]["continued_from"] = prev[-1].get("table_id")
            cur[0]["continuation_basis"] = "identical_first_header_row_and_no_caption"
    return tables


def persist_source_conflicts(store, bundle: dict[str, Any]) -> int:
    """将跨来源冲突单独登记为待审审核项，不写入正式数据。"""
    conflicts = bundle.get("source_conflicts") or []
    if not conflicts:
        return 0
    n = 0
    with connect(store.path) as conn:
        for c in conflicts:
            insert_row(conn, "table_audit", {
                "source_version_id": None, "publication_id": bundle.get("publication_id"),
                "table_id": "cross_source_reconciliation",
                "physical_page": None,
                "reason": str(c.get("kind") or "source_conflict"),
                "payload_json": json_dump({"conflict": c}),
                "status": "pending_review", "created_at": utc_now(),
            })
            n += 1
    return n


def assemble_verified_compound_revision(
    store,
    *,
    target_revision_id: int,
    antisense_strand_id: int,
    sense_strand_id: int,
    reviewer: str,
    evidence_key: str,
    basis: str = "reviewer_assembled_duplex_with_original_evidence",
) -> dict[str, Any]:
    """人工复核后把已核实的双链并入目标化合物修订（保留原件证据与角色，不改写原始值）。"""
    if not str(reviewer or "").strip():
        raise ValueError("reviewer is required")
    with connect(store.path) as conn:
        rev = conn.execute("SELECT * FROM compound_revision WHERE id=?", (target_revision_id,)).fetchone()
        anti = conn.execute("SELECT * FROM strand WHERE id=?", (antisense_strand_id,)).fetchone()
        sense = conn.execute("SELECT * FROM strand WHERE id=?", (sense_strand_id,)).fetchone()
        ev = conn.execute("SELECT * FROM evidence WHERE evidence_key=?", (evidence_key,)).fetchone()
        if not (rev and anti and sense and ev):
            raise ValueError("revision/strands/evidence missing")
        ok, comp_basis = evidence_supports_duplex(
            store, evidence_key=evidence_key,
            seq_a=str(sense["normalized_sequence"] or sense["raw_sequence"]),
            seq_b=str(anti["normalized_sequence"] or anti["raw_sequence"]))
        if not ok:
            raise ValueError(f"duplex not confirmed: {comp_basis}")
        role_json = json_dump({"basis": f"{basis};{comp_basis}", "evidence_key": evidence_key,
                               "reviewer": reviewer})
        # 若链已属于目标修订，直接更新角色；否则复制该链及其证据/注释到目标修订
        new_ids = {}
        for role, src in (("antisense", anti), ("sense", sense)):
            if int(src["compound_revision_id"]) == int(target_revision_id):
                sid = int(src["id"])
                conn.execute("UPDATE strand SET role=?, role_raw=? WHERE id=?", (role, role_json, sid))
            else:
                d = dict(src)
                d.pop("id", None)
                d["compound_revision_id"] = target_revision_id
                d["role"] = role
                d["role_raw"] = role_json
                sid = insert_row(conn, "strand", d)
                for oe in conn.execute(
                        "SELECT * FROM observation_evidence WHERE entity_type='strand' AND entity_id=?", (src["id"],)):
                    oe = dict(oe)
                    oe.pop("id", None)
                    oe["entity_id"] = sid
                    insert_row(conn, "observation_evidence", oe)
                for ann in conn.execute("SELECT * FROM mod_annotation WHERE strand_id=?", (src["id"],)):
                    ann = dict(ann)
                    ann.pop("id", None)
                    ann["strand_id"] = sid
                    insert_row(conn, "mod_annotation", ann)
            new_ids[role] = sid
        _upsert_relation(conn, from_type="strand", from_id=new_ids["antisense"],
                         to_type="strand", to_id=new_ids["sense"], relation_type="duplex_pair",
                         evidence_id=ev["id"], match_basis=comp_basis,
                         match_method="reviewer_confirmed_complementarity")
        _upsert_relation(conn, from_type="compound_revision", from_id=target_revision_id,
                         to_type="strand", to_id=new_ids["antisense"], relation_type="compound_seqid",
                         evidence_id=ev["id"], match_basis=basis, match_method="reviewer_confirmed")
        exps = conn.execute("SELECT id FROM experiment WHERE compound_revision_id=?",
                            (target_revision_id,)).fetchall()
        for e in exps:
            _upsert_relation(conn, from_type="strand", from_id=new_ids["antisense"],
                             to_type="experiment", to_id=int(e["id"]),
                             relation_type="compound_measurement", evidence_id=ev["id"],
                             match_basis=basis, match_method="reviewer_confirmed")
    return {"target_revision_id": target_revision_id, "antisense_strand_id": new_ids["antisense"],
            "sense_strand_id": new_ids["sense"], "evidence_key": evidence_key,
            "reviewer": reviewer, "duplex_basis": comp_basis}


def _upsert_relation(conn, *, from_type: str, from_id: int, to_type: str, to_id: int,
                     relation_type: str, evidence_id: int, match_basis: str,
                     match_method: str, status: str = "confirmed") -> None:
    row = conn.execute(
        "SELECT id FROM relation WHERE from_type=? AND from_id=? AND to_type=? AND to_id=? AND relation_type=?",
        (from_type, from_id, to_type, to_id, relation_type)).fetchone()
    if row:
        conn.execute("UPDATE relation SET evidence_id=?, match_basis=?, match_method=?, status=?, "
                     "conflict=NULL WHERE id=?", (evidence_id, match_basis, match_method, status, row["id"]))
    else:
        insert_row(conn, "relation", {
            "from_type": from_type, "from_id": from_id, "to_type": to_type, "to_id": to_id,
            "relation_type": relation_type, "evidence_id": evidence_id, "match_basis": match_basis,
            "match_method": match_method, "status": status, "created_at": utc_now(),
        })


def confirm_compound_association(
    store,
    *,
    compound_revision_id: int,
    experiment_id: int,
    antisense_strand_id: int,
    sense_strand_id: int | None = None,
    reviewer: str,
    evidence_key: str,
    basis: str = "manual_reviewer_confirmed_with_original_evidence",
) -> dict[str, Any]:
    """人工复核后确认化合物-双链-实验关联；核验互补性、证据与审核主体后写 confirmed 关系。"""
    if not str(reviewer or "").strip():
        raise ValueError("reviewer is required")
    with connect(store.path) as conn:
        rev = conn.execute("SELECT * FROM compound_revision WHERE id=?", (compound_revision_id,)).fetchone()
        exp = conn.execute("SELECT * FROM experiment WHERE id=?", (experiment_id,)).fetchone()
        anti = conn.execute("SELECT * FROM strand WHERE id=?", (antisense_strand_id,)).fetchone()
        sense = (conn.execute("SELECT * FROM strand WHERE id=?", (sense_strand_id,)).fetchone()
                 if sense_strand_id else None)
        ev = conn.execute("SELECT * FROM evidence WHERE evidence_key=?", (evidence_key,)).fetchone()
        if not (rev and exp and anti and ev):
            raise ValueError("revision/experiment/antisense strand/evidence missing")
        if int(exp["compound_revision_id"]) != int(compound_revision_id) or \
           int(anti["compound_revision_id"]) != int(compound_revision_id):
            raise ValueError("entities do not share compound_revision")
        if sense and int(sense["compound_revision_id"]) != int(compound_revision_id):
            raise ValueError("sense strand does not share compound_revision")
        if sense:
            ok, comp_basis = evidence_supports_duplex(
                store, evidence_key=evidence_key,
                seq_a=str(sense["normalized_sequence"] or sense["raw_sequence"]),
                seq_b=str(anti["normalized_sequence"] or anti["raw_sequence"]))
            if not ok:
                raise ValueError(f"duplex not confirmed: {comp_basis}")
            conn.execute("UPDATE strand SET role='sense', role_raw=? WHERE id=?",
                         (json_dump({"basis": comp_basis, "evidence_key": evidence_key,
                                     "reviewer": reviewer}), sense_strand_id))
            _upsert_relation(conn, from_type="strand", from_id=antisense_strand_id,
                             to_type="strand", to_id=sense_strand_id, relation_type="duplex_pair",
                             evidence_id=ev["id"], match_basis=comp_basis,
                             match_method="reviewer_confirmed_complementarity")
        conn.execute("UPDATE strand SET role='antisense', role_raw=? WHERE id=?",
                     (json_dump({"basis": basis, "evidence_key": evidence_key, "reviewer": reviewer}),
                      antisense_strand_id))
        _upsert_relation(conn, from_type="compound_revision", from_id=compound_revision_id,
                         to_type="strand", to_id=antisense_strand_id, relation_type="compound_seqid",
                         evidence_id=ev["id"], match_basis=basis, match_method="reviewer_confirmed")
        _upsert_relation(conn, from_type="strand", from_id=antisense_strand_id,
                         to_type="experiment", to_id=experiment_id, relation_type="compound_measurement",
                         evidence_id=ev["id"], match_basis=basis, match_method="reviewer_confirmed")
    return {"confirmed": True, "reviewer": reviewer, "evidence_key": evidence_key,
            "compound_revision_id": compound_revision_id, "experiment_id": experiment_id,
            "antisense_strand_id": antisense_strand_id, "sense_strand_id": sense_strand_id}


def infer_strand_role(text: str, sequence: str) -> tuple[str, str | None]:
    """仅当原文明确标注 Sense/Antisense/正义链/反义链时返回链类型，否则 unknown。"""
    if not sequence:
        return "unknown", None
    m = re.search(r"(?i)(antisense|sense|反义链|正义链)", text or "")
    if not m:
        return "unknown", None
    label = m.group(1).lower()
    role = "sense" if label in ("sense", "正义链") else "antisense"
    return role, f"explicit_label:{label}"
