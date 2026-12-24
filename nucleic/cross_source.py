"""多来源交叉校验：将已策展外部 TSV 作为独立来源导入候选区，不覆盖专利提取结果。

同族专利编号、实施例与实验条件可能不同，因此只允许按序列分子指纹建立
“疑似等价候选”，并保留双方证据与冲突，不允许自动合并或按编号跨专利关联。
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from nucleic.db import connect, insert_row, json_dump, sha256_bytes, utc_now
from nucleic.extraction import _ensure_publication, detect_patent_metadata
from nucleic.qc import run_qc, quality_grade, risk_tags
from nucleic.sequence import analyze_sequence, sequence_fingerprint
from nucleic.store import Store


def import_curated_tsv(store: Store, *, tsv_path: str | Path,
                       publication_number: str | None = None,
                       limit: int = 30, source_namespace: str = "cm_sirnadb",
                       review_status: str = "pending_review") -> dict[str, Any]:
    """导入官方策展 TSV 子集（保留原始工作簿/行号与 SHA-256），仅写入候选区。"""
    path = Path(tsv_path)
    raw = path.read_bytes()
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t")
        rows = [r for r in reader if publication_number is None or r.get("patent_ID") == publication_number][:limit]
    if not rows:
        return {"imported": 0, "reason": "no matching rows"}
    first = rows[0]
    meta = detect_patent_metadata(first.get("Title") or "", path.name)
    pub_id = _ensure_publication(store, None, {**meta, "publication_number": publication_number or meta["publication_number"]})
    with connect(store.path) as conn:
        existing_src = conn.execute(
            "SELECT id FROM source_version WHERE source_namespace=? AND sha256=? AND role='curated_import'",
            (source_namespace, sha256_bytes(raw))).fetchone()
        if existing_src:
            return {"imported": 0, "reused": True, "source_version_id": int(existing_src["id"]),
                    "sha256": sha256_bytes(raw), "status": "already_imported"}
    src_id = store.register_source({
        "publication_id": pub_id, "role": "curated_import",
        "source_namespace": source_namespace,
        "original_uri": "https://cellknowledge.com.cn/CMsiRNAdb/download/CMsiRNA_data_update.tsv",
        "sha256": "", "byte_size": len(raw), "media_type": "text/tab-separated-values",
        "path_ref": str(path), "license_status": "non_commercial_academic",
        "access_status": "local_restricted", "extraction_source": "curated_tsv_import",
        "notes": json_dump({"rows": len(rows), "source_sha256": sha256_bytes(raw)}),
    }, raw_bytes=raw)

    # 先写入证据（独立事务），避免与下方主写入事务嵌套导致数据库锁冲突
    evidence_keys = [
        store.add_evidence(
            src_id, raw_text="\t".join(f"{k}={v}" for k, v in row.items()),
            extraction_method="curated_tsv_row", confidence="auxiliary_text",
            table_id=path.name, table_row=idx,
        )
        for idx, row in enumerate(rows, start=2)
    ]
    imported = 0
    conflicts = 0
    with connect(store.path) as conn:
        for (idx, row), ev_key in zip(enumerate(rows, start=2), evidence_keys):
            anti = (row.get("Antisense_seqence") or "").strip()
            sense = (row.get("Sense_seqence") or "").strip()
            if not anti and not sense:
                continue
            ev_row = conn.execute("SELECT id FROM evidence WHERE evidence_key=?", (ev_key,)).fetchone()
            cid = (row.get("The_name_of_double_helix") or f"CURATED_{idx}").strip()
            compound_id = conn.execute(
                "SELECT id FROM compound WHERE publication_id=? AND id_scope=? AND source_compound_id=?",
                (pub_id, "curated_import", cid)).fetchone()
            if compound_id:
                comp_id = int(compound_id["id"])
            else:
                comp_id = insert_row(conn, "compound", {
                    "publication_id": pub_id, "source_compound_id": cid,
                    "id_scope": "curated_import", "status": review_status,
                })
            next_rev = conn.execute(
                "SELECT COALESCE(MAX(revision_no), 0) + 1 AS n FROM compound_revision WHERE compound_id=?",
                (comp_id,)).fetchone()["n"]
            rev_id = insert_row(conn, "compound_revision", {
                "compound_id": comp_id, "revision_no": next_rev, "status": review_status,
                "qc_grade": "B_review", "risk_tags_json": json_dump(["CURATED_SOURCE_REVIEW"]),
                "parse_version": "curated_tsv/1.0", "created_at": utc_now(),
            })
            for role, seq in (("antisense", anti), ("sense", sense)):
                if not seq:
                    continue
                analysis = analyze_sequence(seq, declared_direction="5_to_3")
                qc = run_qc({"normalized_sequence": analysis["normalized_sequence"],
                             "direction": analysis["direction"],
                             "evidence_id": ev_key}, scope="strand")
                strand_id = insert_row(conn, "strand", {
                    "compound_revision_id": rev_id, "role": role, "raw_sequence": seq,
                    "raw_mod_notation": row.get("Modifications_AntiSense_strand" if role == "antisense"
                                                else "Modifications_sense_strand"),
                    "normalized_sequence": analysis["normalized_sequence"],
                    "normalized_direction": "5_to_3", "polymer_type": analysis["polymer_type"],
                    "parse_status": quality_grade(qc), "quality_grade": quality_grade(qc),
                    "created_at": utc_now(),
                })
                if ev_row:
                    insert_row(conn, "observation_evidence", {
                        "evidence_id": ev_row["id"], "entity_type": "strand",
                        "entity_id": strand_id, "field_path": "raw_sequence", "role": "supports",
                    })
                for issue in qc:
                    insert_row(conn, "qc_issue", {
                        "entity_type": "strand", "entity_id": strand_id,
                        "rule_id": issue["rule_id"], "severity": issue["severity"],
                        "message": issue["message"], "evidence_id": ev_row["id"] if ev_row else None,
                        "created_at": utc_now(),
                    })
                # 与专利提取序列比对分子指纹，仅建疑似等价候选，不合并
                fp = sequence_fingerprint(seq)
                matches = conn.execute("SELECT id FROM strand WHERE normalized_sequence=? AND compound_revision_id!=?",
                                       (seq.upper(), rev_id)).fetchall()
                if matches:
                    for m in matches:
                        insert_row(conn, "relation", {
                            "from_type": "strand", "from_id": strand_id,
                            "to_type": "strand", "to_id": m["id"],
                            "relation_type": "cross_source_candidate",
                            "match_basis": f"identical_sequence_fingerprint:{fp}",
                            "match_method": "deterministic_cross_source",
                            "status": "candidate", "created_at": utc_now(),
                        })
                else:
                    conflicts += 1
            imported += 1
    return {"imported": imported, "unmatched_strands": conflicts,
            "source_version_id": src_id, "publication_id": pub_id,
            "sha256": sha256_bytes(raw), "status": review_status}


def cross_source_coverage(store: Store, *, publication_number: str, curated_sequences: list[str]) -> dict[str, Any]:
    """统计专利提取结果对交叉来源序列的覆盖率，按原件内局部编号比较，不跨专利合并。"""
    with connect(store.path) as conn:
        rows = [dict(r) for r in conn.execute("""
            SELECT s.normalized_sequence FROM strand s
            JOIN compound_revision cr ON cr.id=s.compound_revision_id
            JOIN compound c ON c.id=cr.compound_id
            JOIN patent_publication p ON p.id=c.publication_id
            WHERE p.publication_number=? AND c.id_scope='publication'""", (publication_number,))]
    pred = set((r["normalized_sequence"] or "").upper() for r in rows)
    gold = set(s.upper() for s in curated_sequences if s)
    hit = len(pred & gold)
    return {"publication": publication_number, "curated_unique": len(gold),
            "extracted_unique": len(pred), "exact_overlap": hit,
            "recall_vs_curated": round(hit / len(gold), 4) if gold else 0.0}
