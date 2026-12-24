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

from nucleic.db import connect, insert_row, json_dump, json_load, sha256_text, utc_now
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
    "pdf_raster_table_ocr": 5,
    "pdf_text_layer+ocr_local": 5,
    "semantic_local_assist": 6,
}
MODE_SOURCE_ORDER = {
    "rule_first": ("st26_xml", "st25_text", "pdf_st25_cross_page", "publisher_html_parse",
                   "pdf_text_layer", "pdf_native_table"),
    "local_ocr": ("st26_xml", "st25_text", "pdf_st25_cross_page", "publisher_html_parse",
                  "pdf_text_layer", "pdf_native_table", "pdf_ocr_local", "pdf_ocr_table",
                  "pdf_raster_table_ocr"),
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
        if "strand_index_pair" in rel:
            idx_a, idx_b = rel["strand_index_pair"]
            if 0 <= int(idx_a) < len(seqs) and 0 <= int(idx_b) < len(seqs):
                a, b = seqs[int(idx_a)], seqs[int(idx_b)]
                ev_key = rel.get("evidence_key") or a.get("evidence_key") or b.get("evidence_key")
                if ev_key:
                    ok, basis = evidence_supports_duplex(
                        store, evidence_key=ev_key,
                        seq_a=str(a.get("normalized_sequence") or a.get("raw_sequence") or ""),
                        seq_b=str(b.get("normalized_sequence") or b.get("raw_sequence") or ""))
                    # 双链角色与同行配对还须原文明确 SS/AS 角色表述，避免把纯互补片段误判为完整双链
                    if ok and a.get("role") == "antisense" and b.get("role") == "sense":
                        rel["status"] = "confirmed"
                        rel["match_basis"] = f"{rel.get('match_basis')}|{basis}"
                        rel["evidence_key"] = ev_key
                    else:
                        rel["status"] = "candidate"
                        rel["verify_detail"] = basis if not ok else f"roles:{a.get('role')}/{b.get('role')}"
                status = rel.get("status") or "candidate"
                stats[status if status in stats else "conflict"] += 1
            continue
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
        target_comp_id = int(rev["compound_id"])
        target_comp = conn.execute("SELECT * FROM compound WHERE id=?", (target_comp_id,)).fetchone()
        for tag, st in (("antisense", anti), ("sense", sense)):
            s_rev = conn.execute("SELECT compound_id FROM compound_revision WHERE id=?",
                                 (st["compound_revision_id"],)).fetchone()
            if not s_rev or int(s_rev["compound_id"]) != target_comp_id:
                raise ValueError(f"{tag} strand belongs to compound {s_rev['compound_id'] if s_rev else None}, "
                                 f"not target compound {target_comp_id}; cross-compound merge rejected")
        ev_src_pub = conn.execute("SELECT publication_id FROM source_version WHERE id=?",
                                  (ev["source_version_id"],)).fetchone()["publication_id"]
        if target_comp and ev_src_pub is not None and target_comp["publication_id"] is not None \
                and int(ev_src_pub) != int(target_comp["publication_id"]):
            raise ValueError(f"evidence source publication {ev_src_pub} != compound publication {target_comp['publication_id']}")
        ok, comp_basis = evidence_supports_duplex(
            store, evidence_key=evidence_key,
            seq_a=str(sense["normalized_sequence"] or sense["raw_sequence"]),
            seq_b=str(anti["normalized_sequence"] or anti["raw_sequence"]))
        if not ok:
            raise ValueError(f"duplex not confirmed: {comp_basis}")
        # 若链已属于目标修订，直接更新角色；否则复制该链及其证据/注释到目标修订
        # role_raw 采用合并写入而非整体覆盖，保留 original_compound_name / table_id / table_row 等原始溯源键
        new_ids = {}
        for role, src in (("antisense", anti), ("sense", sense)):
            base_meta = json_load(src["role_raw"], {}) if src["role_raw"] else {}
            if not isinstance(base_meta, dict):
                base_meta = {}
            role_json = json_dump({**base_meta, "basis": f"{basis};{comp_basis}",
                                   "evidence_key": evidence_key, "reviewer": reviewer})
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
        rev_comp = conn.execute("SELECT c.id, c.publication_id FROM compound c "
                                "WHERE c.id=?", (rev["compound_id"],)).fetchone()
        ev_src_pub = conn.execute("SELECT publication_id FROM source_version WHERE id=?",
                                  (ev["source_version_id"],)).fetchone()["publication_id"]
        if rev_comp and ev_src_pub is not None and rev_comp["publication_id"] is not None \
                and int(ev_src_pub) != int(rev_comp["publication_id"]):
            raise ValueError(f"evidence source publication {ev_src_pub} != compound publication {rev_comp['publication_id']}")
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
            s_meta_old = json_load(sense["role_raw"], {}) if sense["role_raw"] else {}
            if not isinstance(s_meta_old, dict):
                s_meta_old = {}
            conn.execute("UPDATE strand SET role='sense', role_raw=? WHERE id=?",
                         (json_dump({**s_meta_old, "basis": comp_basis, "evidence_key": evidence_key,
                                     "reviewer": reviewer}), sense_strand_id))
            _upsert_relation(conn, from_type="strand", from_id=antisense_strand_id,
                             to_type="strand", to_id=sense_strand_id, relation_type="duplex_pair",
                             evidence_id=ev["id"], match_basis=comp_basis,
                             match_method="reviewer_confirmed_complementarity")
        a_meta_old = json_load(anti["role_raw"], {}) if anti["role_raw"] else {}
        if not isinstance(a_meta_old, dict):
            a_meta_old = {}
        conn.execute("UPDATE strand SET role='antisense', role_raw=? WHERE id=?",
                     (json_dump({**a_meta_old, "basis": basis, "evidence_key": evidence_key,
                                 "reviewer": reviewer}), antisense_strand_id))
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


def build_compound_duplex_revision(
    store,
    *,
    compound_id: int,
    antisense_strand_id: int,
    sense_strand_id: int,
    experiment_id: int | None = None,
    reviewer: str,
    duplex_evidence_key: str,
    table_evidence_key: str,
    basis: str,
    experiment_ids: list[int] | None = None,
    exclude_experiment_ids: list[int] | None = None,
    source_mappings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """从已核对的反义链、正义链与实验原件证据组装化合物干净修订（v0.7.2 归属核验与多实验保留）。

    核心保证：
    - 组装前核验反义链、正义链、目标实验及其测量均真实归属 `compound_id` 且来源证据属于同一专利；
      链原始化合物标识（role_raw.original_compound_name）、表2行号、测量所在表格列号与列头化合物必须一致；
      跨化合物或跨专利组装直接抛 ValueError，绝不写入半套数据；
    - 跨修订来源显式可追溯：记录完整 `source_lineage`（新实体 -> 源实体/源修订/源化合物/证据ID/映射依据）
      到 `revision_history`，不把所有来源简单压缩成单一 parent_revision_id；
    - 多实验保留：除指定的目标实验外，同一 `compound_id` 下其他经归属核验合法且非重复副本的实验与全部
      重复读数一并保留进新修订；显式排除、归属异常排除及重复副本合并均在 `experiments_excluded` 写明原因，
      旧修订行不删除、可完整回溯；
    - 复制原始字段与 observation_evidence（含 field_path），补齐必要 confirmed 关系（两端点都在新修订内）；
      方向转换不可靠时保留原始修饰记法、派生 3'→5' 导出留空并持久化 open QC（warning）。
    """
    from nucleic.association_guard import (compound_label_matches, strand_role_meta,
                                           sync_direction_reliability_qc,
                                           verify_experiment_ownership_and_evidence,
                                           verify_strand_ownership_and_evidence)
    from nucleic.modifications import ModificationParser
    if not str(reviewer or "").strip():
        raise ValueError("reviewer is required")
    parser = ModificationParser()
    now = utc_now()
    direction_qc_warnings: list[dict[str, Any]] = []
    with connect(store.path) as conn:
        comp_row = conn.execute("SELECT * FROM compound WHERE id=?", (int(compound_id),)).fetchone()
        anti = conn.execute("SELECT * FROM strand WHERE id=?", (int(antisense_strand_id),)).fetchone()
        sense = conn.execute("SELECT * FROM strand WHERE id=?", (int(sense_strand_id),)).fetchone()
        ev_dup = conn.execute("SELECT * FROM evidence WHERE evidence_key=?", (duplex_evidence_key,)).fetchone()
        ev_tab = conn.execute("SELECT * FROM evidence WHERE evidence_key=?", (table_evidence_key,)).fetchone()
        if not (comp_row and anti and sense and ev_dup and ev_tab):
            raise ValueError("compound/strand/evidence missing")
        comp = dict(comp_row)
        anti_d, sense_d = dict(anti), dict(sense)
        if str(anti_d["role"]) != "antisense" or str(sense_d["role"]) != "sense":
            raise ValueError("strand roles must be explicitly antisense and sense; unknown not allowed")

        # 1) 证据来源专利与目标化合物专利一致
        comp_pub = comp.get("publication_id")
        for label, ev_row in (("duplex", ev_dup), ("table", ev_tab)):
            src_pub = conn.execute("SELECT publication_id FROM source_version WHERE id=?",
                                   (ev_row["source_version_id"],)).fetchone()["publication_id"]
            if src_pub is not None and comp_pub is not None and int(src_pub) != int(comp_pub):
                raise ValueError(f"{label} evidence source publication {src_pub} != compound publication {comp_pub}")

        # 2) 链归属同一目标化合物 + 链来源标识/表行一致性核验
        ok_a, err_a = verify_strand_ownership_and_evidence(conn, anti_d, comp=comp, strict_field_paths=False)
        ok_s, err_s = verify_strand_ownership_and_evidence(conn, sense_d, comp=comp, strict_field_paths=False)
        if not (ok_a and ok_s):
            raise ValueError(f"strand ownership/provenance rejected: {';'.join((err_a + err_s)[:6])}")
        meta_a, meta_s = strand_role_meta(anti_d), strand_role_meta(sense_d)
        if meta_a.get("original_compound_name") and meta_s.get("original_compound_name"):
            na_s = str(meta_a["original_compound_name"])
            ns_s = str(meta_s["original_compound_name"])
            # 同一化合物的原文别名（如 RB-CTN-D1 与 D1）可跨来源配对；但各自都必须匹配目标化合物标识，
            # 不同化合物名（D1 vs D2）绝不可配对（verify_strand_ownership 亦已逐链拦截）
            if not (compound_label_matches(na_s, comp.get("source_compound_id"))
                    and compound_label_matches(ns_s, comp.get("source_compound_id"))):
                raise ValueError(f"antisense and sense original compound names do not both belong to "
                                 f"{comp.get('source_compound_id')}: {na_s} vs {ns_s}")
        if (meta_a.get("table_id") and meta_a.get("table_id") == meta_s.get("table_id")
                and meta_a.get("table_row") is not None and meta_s.get("table_row") is not None
                and int(meta_a["table_row"]) != int(meta_s["table_row"])):
            raise ValueError(f"antisense and sense come from different table rows: "
                             f"{meta_a['table_row']} vs {meta_s['table_row']}")
        anti_rev_id = int(anti_d["compound_revision_id"])
        sense_rev_id = int(sense_d["compound_revision_id"])

        ok, comp_basis = evidence_supports_duplex(
            store, evidence_key=duplex_evidence_key,
            seq_a=str(sense_d["normalized_sequence"] or sense_d["raw_sequence"]),
            seq_b=str(anti_d["normalized_sequence"] or anti_d["raw_sequence"]))
        if not ok:
            raise ValueError(f"duplex not supported by evidence: {comp_basis}")

        # 3) 收集该化合物名下全部候选源实验，核验归属并按显式规则确定保留/排除
        target_ids: list[int] = []
        if experiment_id is not None:
            target_ids.append(int(experiment_id))
        for eid in experiment_ids or []:
            if int(eid) not in target_ids:
                target_ids.append(int(eid))
        all_comp_exps = [dict(r) for r in conn.execute(
            "SELECT e.* FROM experiment e JOIN compound_revision cr ON cr.id=e.compound_revision_id "
            "WHERE cr.compound_id=? ORDER BY e.id", (int(compound_id),))]
        if not target_ids and all_comp_exps:
            target_ids = [int(all_comp_exps[0]["id"])]
        exp_by_id = {int(e["id"]): e for e in all_comp_exps}
        exclude_ids = {int(x) for x in (exclude_experiment_ids or [])}
        if target_ids and set(target_ids) & exclude_ids:
            raise ValueError(f"experiment listed in both target and exclude lists: {sorted(set(target_ids) & exclude_ids)}")

        # 显式 source_mappings（可选）：仅允许映射属于同一 compound_id 的实体，且必须含可追溯说明
        if source_mappings:
            for k_src, m_info in (source_mappings.get("experiments") or {}).items():
                sid_m = int(k_src)
                src_exp_row = conn.execute("SELECT compound_revision_id FROM experiment WHERE id=?", (sid_m,)).fetchone()
                if not src_exp_row or src_exp_row["compound_revision_id"] not in [int(e["compound_revision_id"]) for e in all_comp_exps]:
                    raise ValueError(f"source_mappings experiment {sid_m} not owned by target compound")

        ordered_ids = list(target_ids) + [int(e["id"]) for e in all_comp_exps if int(e["id"]) not in target_ids]
        chosen_exps: list[tuple[dict[str, Any], str]] = []
        excluded_exps: list[dict[str, Any]] = []
        seen_sig: dict[tuple, int] = {}
        for eid in ordered_ids:
            exp_c = exp_by_id.get(eid)
            if exp_c is None:
                if eid in target_ids:
                    raise ValueError(f"experiment {eid} not found or not owned by compound {compound_id}")
                continue
            ok_e, err_e = verify_experiment_ownership_and_evidence(conn, exp_c, comp=comp, strict_field_paths=False)
            role_kind = "target" if eid in target_ids else "retained_existing"
            if eid in exclude_ids:
                excluded_exps.append({"source_experiment_id": eid, "reason": "excluded_by_caller_request",
                                      "detail": "调用方在 exclude_experiment_ids 中显式排除"})
                continue
            if not ok_e:
                if eid in target_ids:
                    raise ValueError(f"target experiment {eid} failed ownership/evidence verification: {err_e[:4]}")
                excluded_exps.append({"source_experiment_id": eid, "reason": "excluded_ownership_or_evidence_mismatch",
                                      "detail": err_e[:4]})
                continue
            ms = [dict(m) for m in conn.execute("SELECT * FROM measurement WHERE experiment_id=? ORDER BY id", (eid,))]
            sig = (str(exp_c.get("source_experiment_id") or ""), str(exp_c.get("cell_line_raw") or ""),
                   str(exp_c.get("concentration_raw") or ""), str(exp_c.get("time_raw") or ""),
                   str(exp_c.get("assay_method_raw") or ""),
                   tuple((m.get("raw_metric_name"), str(m.get("raw_value")), str(m.get("source_location") or "")) for m in ms))
            if sig in seen_sig:
                excluded_exps.append({
                    "source_experiment_id": eid, "reason": "duplicate_source_copy_of_retained_experiment",
                    "duplicate_of_source_experiment_id": seen_sig[sig],
                    "detail": "同一源实验在先修订中的重复副本（条件与测量位置完全相同），保留规范副本避免导出重复行",
                })
                continue
            seen_sig[sig] = eid
            chosen_exps.append((exp_c, role_kind))

        if not chosen_exps:
            raise ValueError("no verified experiment available for assembly")

        prev_rev_id = int(chosen_exps[0][0]["compound_revision_id"])
        max_no = conn.execute("SELECT COALESCE(MAX(revision_no),0) FROM compound_revision WHERE compound_id=?",
                              (int(compound_id),)).fetchone()[0]
        new_rev_id = insert_row(conn, "compound_revision", {
            "compound_id": int(compound_id), "revision_no": int(max_no) + 1,
            "parent_revision_id": prev_rev_id, "status": "normalized",
            "created_at": now,
        })
        source_revision_ids = sorted({anti_rev_id, sense_rev_id, prev_rev_id,
                                      *[int(e["compound_revision_id"]) for e, _ in chosen_exps]})

        new_strand_ids: dict[str, int] = {}
        open_blocker_strand_ids: list[int] = []
        strand_lineage: dict[str, Any] = {}
        for role, src in (("antisense", anti_d), ("sense", sense_d)):
            d = dict(src)
            src_id = int(src["id"])
            d.pop("id", None)
            d["compound_revision_id"] = new_rev_id
            d["role"] = role
            d["created_at"] = now
            mod_eff = d.get("effective_mod_notation") or d.get("raw_mod_notation")
            plain_eff = d.get("normalized_sequence") or d["raw_sequence"]
            mod_res = parser.parse_notation(mod_eff or "", plain_eff) if mod_eff else {"annotations": [], "unknowns": []}
            from nucleic.qc import quality_grade, run_qc
            ev_ids_src = [r["evidence_id"] for r in conn.execute(
                "SELECT evidence_id FROM observation_evidence WHERE entity_type='strand' AND entity_id=?",
                (src_id,))]
            ocr_sourced = str(src["quality_grade"] or "") in ("D_blocked", "B_review", "C_high_risk") and \
                conn.execute("SELECT 1 FROM qc_issue WHERE entity_type='strand' AND entity_id=? "
                             "AND rule_id='OCR_UNTRUSTED' LIMIT 1", (src_id,)).fetchone() is not None
            qc = run_qc({
                "normalized_sequence": plain_eff,
                "direction": d.get("normalized_direction") or "5_to_3",
                "unknown_modifiers": [u["raw_token"] for u in (mod_res.get("unknowns") or [])],
                "mod_sequence_inconsistent": bool(mod_eff) and mod_res.get("coverage") == "mismatch",
                "evidence_id": duplex_evidence_key,
                **({"evidence_confidence": "ocr_low_confidence"} if ocr_sourced else {}),
            }, scope="strand")
            for issue in conn.execute(
                    "SELECT rule_id,severity,message FROM qc_issue WHERE entity_type='strand' AND entity_id=? "
                    "AND rule_id IN ('OCR_UNTRUSTED','UNPARSED_MODIFICATION_PRESERVED')", (src_id,)):
                if not any(q["rule_id"] == issue["rule_id"] for q in qc):
                    qc.append({"rule_id": issue["rule_id"], "severity": issue["severity"],
                               "message": issue["message"]})
            grade = quality_grade(qc)
            d["parse_status"] = grade
            d["quality_grade"] = grade
            sid_new = insert_row(conn, "strand", d)
            new_strand_ids[role] = sid_new

            for a in mod_res.get("annotations") or []:
                insert_row(conn, "mod_annotation", {
                    "strand_id": sid_new, "raw_token": a["raw_token"],
                    "token_start": a["token_start"], "token_end": a["token_end"],
                    "base": a.get("base"), "standard_code": a["standard_code"],
                    "category": a["category"], "coordinate_type": a["coordinate_type"],
                    "position": a["position"], "dict_version": a["dict_version"],
                    "parse_status": "pending_review" if a.get("review_status") != "verified" else "parsed",
                    "evidence_id": ev_tab["id"] if role == "sense" and ev_tab["extraction_method"] == "pdf_raster_table_ocr"
                    else (ev_ids_src[0] if ev_ids_src else ev_tab["id"]),
                })
            src_oe = [dict(r) for r in conn.execute(
                "SELECT evidence_id, field_path FROM observation_evidence WHERE entity_type='strand' AND entity_id=?",
                (src_id,))]
            oe_pairs = {(r["evidence_id"], r["field_path"]) for r in src_oe}
            oe_pairs.add((ev_tab["id"], "raw_sequence"))
            if mod_eff:
                oe_pairs.add((ev_tab["id"], "modification_notation"))
            for ev_id_o, fp in sorted(oe_pairs, key=lambda x: (x[0], str(x[1]))):
                _insert_oe_safe(conn, ev_id_o, "strand", sid_new, fp)
            for q in qc:
                insert_row(conn, "qc_issue", {
                    "entity_type": "strand", "entity_id": sid_new, "rule_id": q["rule_id"],
                    "severity": q["severity"], "message": q["message"],
                    "evidence_id": ev_tab["id"], "created_at": now,
                })
            # 方向可靠性 QC 幂等同步（持久化、可查询）
            dir_sync = sync_direction_reliability_qc(
                conn, entity_type="strand", entity_id=sid_new, mod_notation=mod_eff, plain_seq=plain_eff,
                evidence_id=int(ev_tab["id"]))
            for w in dir_sync["warnings"]:
                direction_qc_warnings.append({**w, "strand_role": role, "new_strand_id": sid_new})
            if any(q["severity"] == "blocker" for q in qc):
                open_blocker_strand_ids.append(sid_new)
            strand_lineage[role] = {
                "new_strand_id": sid_new, "source_strand_id": src_id, "source_revision_id": int(src["compound_revision_id"]),
                "source_compound_id": int(compound_id), "source_publication_id": comp_pub,
                "source_evidence_ids": sorted({int(x) for x in ev_ids_src}),
                "source_table_id": meta_a.get("table_id") if role == "antisense" else meta_s.get("table_id"),
                "source_table_row": meta_a.get("table_row") if role == "antisense" else meta_s.get("table_row"),
                "mapping_basis": f"{basis}; role={role} copied within same compound_id with verified evidence",
            }

        exp_new_ids: list[int] = []
        exp_lineage: list[dict[str, Any]] = []
        exp_ev_link_for_relation: dict[int, int] = {}
        for exp_c, role_kind in chosen_exps:
            src_exp_id = int(exp_c["id"])
            ef = dict(exp_c)
            ef.pop("id", None)
            ef["compound_revision_id"] = new_rev_id
            ef["status"] = "normalized"
            ef["created_at"] = now
            exp_new_id = insert_row(conn, "experiment", ef)
            exp_new_ids.append(exp_new_id)

            src_exp_oes = [dict(r) for r in conn.execute(
                "SELECT evidence_id, field_path FROM observation_evidence WHERE entity_type='experiment' AND entity_id=?",
                (src_exp_id,))]
            for o in src_exp_oes:
                _insert_oe_safe(conn, int(o["evidence_id"]), "experiment", exp_new_id, o.get("field_path") or "experiment_conditions")
            exp_ev_rows = [int(o["evidence_id"]) for o in src_exp_oes if o.get("evidence_id") is not None]
            if not any(o.get("field_path") == "experiment_conditions" for o in src_exp_oes) and exp_ev_rows:
                _insert_oe_safe(conn, exp_ev_rows[0], "experiment", exp_new_id, "experiment_conditions")
            if not exp_ev_rows:
                _insert_oe_safe(conn, int(ev_tab["id"]), "experiment", exp_new_id, "experiment_conditions")

            meas_new_ids_exp: list[int] = []
            exp_ev_link_for_relation[exp_new_id] = int(exp_ev_rows[0]) if exp_ev_rows else int(ev_tab["id"])
            for m in conn.execute("SELECT * FROM measurement WHERE experiment_id=? ORDER BY id", (src_exp_id,)):
                mf = dict(m)
                src_mid = int(m["id"])
                mf.pop("id", None)
                mf["experiment_id"] = exp_new_id
                mf["created_at"] = now
                m_new_id = insert_row(conn, "measurement", mf)
                meas_new_ids_exp.append(m_new_id)
                src_m_oes = [dict(r) for r in conn.execute(
                    "SELECT evidence_id, field_path FROM observation_evidence WHERE entity_type='measurement' AND entity_id=?",
                    (src_mid,))]
                for o in src_m_oes:
                    _insert_oe_safe(conn, int(o["evidence_id"]), "measurement", m_new_id, o.get("field_path") or "raw_value")
                m_evs = [int(o["evidence_id"]) for o in src_m_oes if o.get("evidence_id") is not None]
                if not m_evs:
                    for ev_id_m in (exp_ev_rows or [int(ev_tab["id"])]):
                        _insert_oe_safe(conn, ev_id_m, "measurement", m_new_id, "raw_value")
                raw_val_oes = conn.execute(
                    "SELECT evidence_id FROM observation_evidence WHERE entity_type='measurement' AND entity_id=? "
                    "AND field_path='raw_value' LIMIT 1", (m_new_id,)).fetchone()
                if raw_val_oes and meas_new_ids_exp:
                    exp_ev_link_for_relation[exp_new_id] = int(raw_val_oes["evidence_id"])
            exp_lineage.append({
                "source_experiment_id": src_exp_id, "new_experiment_id": exp_new_id,
                "source_revision_id": int(exp_c["compound_revision_id"]),
                "source_compound_id": int(compound_id), "source_publication_id": comp_pub,
                "retention_role": role_kind, "measurement_count": len(meas_new_ids_exp),
                "new_measurement_ids": meas_new_ids_exp,
                "source_evidence_ids": sorted({int(x) for x in exp_ev_rows}),
                "mapping_basis": f"{basis}; {role_kind} experiment verified for compound {comp['source_compound_id']}",
            })

        # 关系全部绑定本修订内实体、证据非空且已确认
        _upsert_relation(conn, from_type="strand", from_id=new_strand_ids["antisense"],
                         to_type="strand", to_id=new_strand_ids["sense"], relation_type="duplex_pair",
                         evidence_id=ev_dup["id"], match_basis=f"{basis}|{comp_basis}",
                         match_method="reviewer_verified_duplex_with_original_evidence", status="confirmed")
        for exp_new_id in exp_new_ids:
            _upsert_relation(conn, from_type="strand", from_id=new_strand_ids["antisense"],
                             to_type="experiment", to_id=exp_new_id, relation_type="compound_measurement",
                             evidence_id=exp_ev_link_for_relation[exp_new_id], match_basis=basis,
                             match_method="reviewer_verified_compound_experiment_link", status="confirmed")
        for role, sid_new in new_strand_ids.items():
            _upsert_relation(conn, from_type="compound_revision", from_id=new_rev_id,
                             to_type="strand", to_id=sid_new, relation_type="compound_seqid",
                             evidence_id=ev_tab["id"], match_basis=f"{basis}|{role}_strand_verified",
                             match_method="reviewer_verified", status="confirmed")

        retained_summary = [{"source_experiment_id": x["source_experiment_id"],
                             "new_experiment_id": x["new_experiment_id"],
                             "retention_role": x["retention_role"],
                             "measurement_count": x["measurement_count"]} for x in exp_lineage]
        lineage_doc = {
            "target_compound_id": int(compound_id), "target_publication_id": comp_pub,
            "new_revision_id": new_rev_id, "source_revision_ids": source_revision_ids,
            "primary_parent_revision_id": prev_rev_id,
            "strands": strand_lineage, "experiments": exp_lineage,
            "caller_source_mappings": source_mappings or None,
            "assembled_by_reviewer": reviewer, "basis": basis, "assembled_at": now,
            "traceability_note": "所有旧修订与源实体行均保留未删改；本修订 parent_revision_id 仅为首要目标实验源修订，全部来源见 source_revision_ids 与各实体映射",
        }
        insert_row(conn, "revision_history", {
            "entity_type": "compound_revision", "entity_id": new_rev_id,
            "previous_entity_id": prev_rev_id, "revision_no": int(max_no) + 1,
            "field_name": "source_lineage", "raw_value": None, "normalized_value": None,
            "revised_value": json_dump(lineage_doc), "change_basis": basis,
            "evidence_id": int(ev_tab["id"]), "created_at": now,
        })
        insert_row(conn, "revision_history", {
            "entity_type": "compound_revision", "entity_id": new_rev_id,
            "previous_entity_id": prev_rev_id, "revision_no": int(max_no) + 1,
            "field_name": "experiment_retention_report", "raw_value": None, "normalized_value": None,
            "revised_value": json_dump({"retained": retained_summary, "modified": [], "excluded": excluded_exps}),
            "change_basis": basis, "evidence_id": int(ev_tab["id"]), "created_at": now,
        })

    return {
        "new_revision_id": new_rev_id, "antisense_strand_id": new_strand_ids["antisense"],
        "sense_strand_id": new_strand_ids["sense"],
        "experiment_id": exp_new_ids[0], "experiment_ids": exp_new_ids,
        "measurement_ids": [mid for x in exp_lineage for mid in x["new_measurement_ids"]],
        "open_blocker_strand_ids": open_blocker_strand_ids,
        "experiments_retained": retained_summary,
        "experiments_modified": [],  # 本函数不改写实验字段值；字段级修改经 Store.revise_revision 留痕完成
        "experiments_excluded": excluded_exps,
        "source_lineage": lineage_doc,
        "direction_qc_warnings": direction_qc_warnings,
        "reviewer": reviewer, "duplex_basis": comp_basis,
    }


def _insert_oe_safe(conn, evidence_id: int, entity_type: str, entity_id: int, field_path: str) -> None:
    from nucleic.db import insert_row
    row = conn.execute(
        "SELECT id FROM observation_evidence WHERE evidence_id=? AND entity_type=? AND entity_id=? "
        "AND field_path IS ? AND role='supports'", (evidence_id, entity_type, entity_id, field_path)).fetchone()
    if not row:
        insert_row(conn, "observation_evidence", {
            "evidence_id": evidence_id, "entity_type": entity_type, "entity_id": entity_id,
            "field_path": field_path, "role": "supports",
        })
