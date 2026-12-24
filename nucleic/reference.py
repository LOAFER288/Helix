"""B+ 独立参考数据库：官方 CMsiRNAdb TSV 导入、检索与来源分区统计。

设计原则：
- 官方参考数据保存在独立 `reference_record` 表，`source_type='official_reference'`，
  默认 `review_status='unreviewed'`、`training_admitted=0`，绝不自动进入正式审核/训练集；
- Helix 提取候选（`helix_candidate`）与网页表格导入（`web_spreadsheet_import`）
  使用不同的 `source_type`，与负责人审核数据（正式库中 approved/published revision）严格区分；
- 导入按批次提交并记录断点（`reference_import_run.last_row_no`），可中断续跑；
- 统计导入行数、成功行数、重复跳过、失败行数与字段缺失数量，失败原因保留样例。
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from nucleic.db import connect, init_db, sha256_text, utc_now

# 官方 CMsiRNAdb 下载 TSV 的 26 列（2026-12 实测 CMsiRNA_data_update.tsv）
OFFICIAL_TSV_COLUMNS = [
    "ID", "patent_ID", "Authorization_status", "Accession_number", "Target_Gene",
    "Gene_ID", "The_name_of_double_helix", "Antisense_seqence",
    "length_anti_sense_strand", "Modifications_AntiSense_strand",
    "Modification_Types_Antisense_strand", "Modification_locations_Antisense_strand",
    "position_Antisense_strand", "Sense_seqence", "length_sense_strand",
    "Modifications_sense_strand", "Modification_Types_Sense_strand",
    "Modification_locations_Sense_strand", "position_Sense_strand",
    "Inhibition", "SD", "Cell_Type", "Concentration", "Time_of_administration",
    "Title", "Modifications_AntiSense_strand_3_5",
]

SOURCE_OFFICIAL = "official_reference"
SOURCE_HELIX_CANDIDATE = "helix_candidate"
SOURCE_WEB_IMPORT = "web_spreadsheet_import"


def inspect_official_tsv(path: str | Path, *, max_rows: int | None = None) -> dict[str, Any]:
    """核对原始 TSV 的列数、行数与字段完整度，不做任何改写。"""
    p = Path(path)
    with p.open("r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f, delimiter="\t")
        header = next(reader)
        rows = 0
        malformed = 0
        missing_seq = 0
        for row in reader:
            rows += 1
            if len(row) != len(header):
                malformed += 1
            if len(row) >= 15 and not (row[7].strip() or row[13].strip()):
                missing_seq += 1
            if max_rows and rows >= max_rows:
                break
    return {
        "path": str(p), "sha256": sha256_text(p.read_bytes()), "byte_size": p.stat().st_size,
        "column_count": len(header), "columns": header,
        "column_count_matches_expected": len(header) == len(OFFICIAL_TSV_COLUMNS),
        "data_rows": rows, "malformed_rows": malformed, "rows_without_sequence": missing_seq,
    }


def _official_record(row: dict[str, str], row_no: int, source_path: str, source_sha: str,
                     source_kind: str) -> dict[str, Any]:
    canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    dedupe_fields = {k: row.get(k, "") for k in (
        "patent_ID", "Target_Gene", "Accession_number", "The_name_of_double_helix",
        "Antisense_seqence", "Sense_seqence", "Modifications_AntiSense_strand",
        "Modifications_sense_strand", "Inhibition", "SD", "Cell_Type", "Concentration",
        "Time_of_administration")}
    record_key = f"{source_kind}:" + sha256_text(json.dumps(
        dedupe_fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")))[:32]
    return {
        "source_type": SOURCE_OFFICIAL if source_kind == "official_cmsirnadb" else SOURCE_WEB_IMPORT,
        "source_path": source_path, "source_sha256": source_sha, "source_version": source_kind,
        "source_row_no": row_no, "record_key": record_key,
        "patent_id": (row.get("patent_ID") or "").strip(),
        "target_gene": (row.get("Target_Gene") or "").strip(),
        "gene_id": (row.get("Gene_ID") or "").strip(),
        "accession": (row.get("Accession_number") or "").strip(),
        "compound_name": (row.get("The_name_of_double_helix") or "").strip(),
        "antisense_seq": (row.get("Antisense_seqence") or "").strip(),
        "sense_seq": (row.get("Sense_seqence") or "").strip(),
        "antisense_mod": (row.get("Modifications_AntiSense_strand") or "").strip(),
        "sense_mod": (row.get("Modifications_sense_strand") or "").strip(),
        "inhibition_raw": (row.get("Inhibition") or "").strip(),
        "sd_raw": (row.get("SD") or "").strip(),
        "cell_type": (row.get("Cell_Type") or "").strip(),
        "concentration": (row.get("Concentration") or "").strip(),
        "administration_time": (row.get("Time_of_administration") or "").strip(),
        "raw_json": canonical,
        "review_status": "unreviewed", "training_admitted": 0, "created_at": utc_now(),
    }


def import_official_tsv(path: str | Path, db_path: str | Path | None = None, *,
                        batch_size: int = 500, resume: bool = True,
                        source_kind: str = "official_cmsirnadb",
                        max_rows: int | None = None) -> dict[str, Any]:
    """按批次导入官方 TSV 到独立参考表；保留来源哈希、行号与断点，支持失败后恢复。"""
    init_db(db_path)
    p = Path(path)
    sha = sha256_text(p.read_bytes())
    with connect(db_path) as conn:
        run = conn.execute(
            "SELECT * FROM reference_import_run WHERE source_sha256=? AND source_kind=?",
            (sha, source_kind)).fetchone()
        if run is None:
            cur = conn.execute(
                "INSERT INTO reference_import_run(source_path, source_sha256, source_kind, created_at, updated_at) "
                "VALUES (?,?,?,?,?)", (str(p), sha, source_kind, utc_now(), utc_now()))
            run_id = int(cur.lastrowid)
            start_row = 0
        elif resume and run["status"] in ("running", "failed", "paused"):
            run_id, start_row = int(run["id"]), int(run["last_row_no"])
        else:
            return {"run_id": int(run["id"]), "status": run["status"], "skipped_resume": True,
                    "stats": json.loads(run["stats_json"] or "{}"), "source_sha256": sha}

    counters = {"total_rows": 0, "imported_rows": 0, "skipped_duplicates": 0,
                "failed_rows": 0, "missing_fields": 0}
    error_samples: list[dict[str, Any]] = []
    buffer: list[list[Any]] = []
    last_row_no = start_row
    cols = ["source_type", "source_path", "source_sha256", "source_version", "source_row_no",
            "record_key", "patent_id", "target_gene", "gene_id", "accession", "compound_name",
            "antisense_seq", "sense_seq", "antisense_mod", "sense_mod", "inhibition_raw",
            "sd_raw", "cell_type", "concentration", "administration_time", "raw_json",
            "review_status", "training_admitted", "created_at"]
    insert_sql = (f"INSERT OR IGNORE INTO reference_record ({', '.join(cols)}) "
                  f"VALUES ({', '.join('?' for _ in cols)})")
    with p.open("r", encoding="utf-8", newline="") as f, connect(db_path) as conn:
        reader = csv.DictReader(f, delimiter="\t")
        missing_columns = [c for c in ("Antisense_seqence", "Sense_seqence", "Target_Gene",
                                       "Modifications_AntiSense_strand", "Modifications_sense_strand")
                           if c not in (reader.fieldnames or [])]
        if missing_columns:
            conn.execute("UPDATE reference_import_run SET status='failed', updated_at=? WHERE id=?",
                         (utc_now(), run_id))
            raise ValueError(f"TSV 缺少必需列：{missing_columns}")

        def flush(row_no_now: int) -> None:
            nonlocal buffer
            if buffer:
                before = conn.total_changes
                conn.executemany(insert_sql, buffer)
                inserted = conn.total_changes - before
                counters["imported_rows"] += inserted
                counters["skipped_duplicates"] += len(buffer) - inserted
                buffer = []
            conn.execute(
                "UPDATE reference_import_run SET total_rows=?, imported_rows=?, skipped_duplicates=?, "
                "failed_rows=?, missing_fields=?, last_row_no=?, stats_json=?, updated_at=? WHERE id=?",
                (counters["total_rows"], counters["imported_rows"], counters["skipped_duplicates"],
                 counters["failed_rows"], counters["missing_fields"], row_no_now,
                 json.dumps({**counters, "error_samples": error_samples}, ensure_ascii=False),
                 utc_now(), run_id))
            conn.commit()

        for row_no, row in enumerate(reader, start=1):
            if row_no <= start_row:
                continue
            if max_rows is not None and counters["total_rows"] >= max_rows:
                break
            counters["total_rows"] += 1
            try:
                rec = _official_record(row, row_no, str(p), sha, source_kind)
                if not ((rec["antisense_seq"] or rec["sense_seq"]) and rec["target_gene"]):
                    counters["missing_fields"] += 1
                    counters["failed_rows"] += 1
                    if len(error_samples) < 20:
                        error_samples.append({"row": row_no, "error": "missing_sequence_or_target"})
                else:
                    buffer.append([rec[c] for c in cols])
            except Exception as exc:  # 单行失败不中断整个导入
                counters["failed_rows"] += 1
                if len(error_samples) < 20:
                    error_samples.append({"row": row_no, "error": f"{type(exc).__name__}: {exc}"})
            last_row_no = row_no
            if len(buffer) >= batch_size:
                flush(row_no)
        flush(last_row_no)

    status = "completed" if max_rows is None else "paused"
    stats = {**counters, "error_samples": error_samples, "missing_columns": missing_columns}
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE reference_import_run SET total_rows=?, imported_rows=?, skipped_duplicates=?, "
            "failed_rows=?, missing_fields=?, last_row_no=?, status=?, stats_json=?, updated_at=? WHERE id=?",
            (counters["total_rows"], counters["imported_rows"], counters["skipped_duplicates"],
             counters["failed_rows"], counters["missing_fields"], last_row_no, status,
             json.dumps(stats, ensure_ascii=False), utc_now(), run_id))
    return {"run_id": run_id, "status": status, "stats": stats, "source_sha256": sha}


def import_helix_rows(rows: list[dict[str, Any]], db_path: str | Path | None = None, *,
                      source_type: str = SOURCE_HELIX_CANDIDATE, source_name: str = "helix_web_import",
                      source_sha256: str | None = None) -> dict[str, Any]:
    """导入 Helix 候选/网页表格行到参考分区（候选身份，不进入正式审核表、不自动通过）。"""
    if source_type not in (SOURCE_HELIX_CANDIDATE, SOURCE_WEB_IMPORT):
        raise ValueError("候选导入只能使用 helix_candidate 或 web_spreadsheet_import")
    init_db(db_path)
    imported = duplicates = failed = missing = 0
    errors: list[dict[str, Any]] = []
    with connect(db_path) as conn:
        for idx, row in enumerate(rows, start=1):
            try:
                canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                key = f"{source_type}:{sha256_text(canonical)[:32]}"
                rec = {
                    "source_type": source_type, "source_path": source_name,
                    "source_sha256": source_sha256 or "", "source_version": "web_upload",
                    "source_row_no": idx, "record_key": key,
                    "patent_id": str(row.get("patent_publication") or row.get("patent_id") or ""),
                    "target_gene": str(row.get("target_gene") or ""),
                    "gene_id": str(row.get("gene_id") or ""),
                    "accession": str(row.get("transcript_accession") or row.get("accession") or ""),
                    "compound_name": str(row.get("compound_id") or row.get("compound_name") or ""),
                    "antisense_seq": str(row.get("raw_sequence") or row.get("antisense_seq") or ""),
                    "sense_seq": str(row.get("sense_sequence") or row.get("sense_seq") or ""),
                    "antisense_mod": str(row.get("raw_mod_notation") or row.get("antisense_mod") or ""),
                    "sense_mod": str(row.get("sense_mod") or ""),
                    "inhibition_raw": str(row.get("raw_value") or row.get("inhibition") or ""),
                    "sd_raw": str(row.get("sd") or ""),
                    "cell_type": str(row.get("cell_line") or row.get("cell_type") or ""),
                    "concentration": str(row.get("concentration_raw") or row.get("concentration") or ""),
                    "administration_time": str(row.get("time_raw") or row.get("time") or ""),
                    "raw_json": canonical, "review_status": "unreviewed",
                    "training_admitted": 0, "created_at": utc_now(),
                }
                if not ((rec["antisense_seq"] or rec["sense_seq"]) and rec["target_gene"]):
                    missing += 1
                    failed += 1
                    continue
                cols = list(rec)
                cur = conn.execute(
                    f"INSERT OR IGNORE INTO reference_record ({', '.join(cols)}) "
                    f"VALUES ({', '.join('?' for _ in cols)})", [rec[c] for c in cols])
                if cur.lastrowid:
                    imported += 1
                else:
                    duplicates += 1
            except Exception as exc:
                failed += 1
                if len(errors) < 20:
                    errors.append({"row": idx, "error": f"{type(exc).__name__}: {exc}"})
    return {"imported_rows": imported, "skipped_duplicates": duplicates, "failed_rows": failed,
            "missing_fields": missing, "total_rows": imported + duplicates + failed, "error_samples": errors}


def search_reference(db_path: str | Path | None = None, *, source_type: str | None = None,
                     target_gene: str | None = None, sequence: str | None = None,
                     modification: str | None = None, experiment: str | None = None,
                     limit: int = 100) -> list[dict[str, Any]]:
    """按来源类型、靶点、序列、修饰记法与实验条件检索参考区（不含正式审核表）。"""
    clauses = ["1=1"]
    params: list[Any] = []
    if source_type:
        clauses.append("source_type = ?"); params.append(source_type)
    if target_gene:
        clauses.append("UPPER(target_gene) LIKE ?"); params.append(f"%{target_gene.upper()}%")
    if sequence:
        seq = sequence.strip().upper().replace(" ", "")
        clauses.append("(INSTR(UPPER(antisense_seq), ?) > 0 OR INSTR(UPPER(sense_seq), ?) > 0)")
        params.extend([seq, seq])
    if modification:
        clauses.append("(INSTR(UPPER(antisense_mod), ?) > 0 OR INSTR(UPPER(sense_mod), ?) > 0)")
        params.extend([modification.upper(), modification.upper()])
    if experiment:
        clauses.append("(UPPER(cell_type) LIKE ? OR UPPER(concentration) LIKE ? OR UPPER(administration_time) LIKE ?)")
        pat = f"%{experiment.upper()}%"
        params.extend([pat, pat, pat])
    params.append(int(limit))
    with connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT * FROM reference_record WHERE {' AND '.join(clauses)} ORDER BY id LIMIT ?",
            params).fetchall()
    return [dict(r) for r in rows]


def reference_summary(db_path: str | Path | None = None) -> dict[str, Any]:
    """来源分区统计：官方参考 / 网页导入 / Helix 提取候选 / 负责人审核数据分别计数。"""
    init_db(db_path)
    with connect(db_path) as conn:
        by_type = {r["source_type"]: r["c"] for r in conn.execute(
            "SELECT source_type, COUNT(*) AS c FROM reference_record GROUP BY source_type")}
        runs = [dict(r) for r in conn.execute(
            "SELECT id, source_kind, source_path, source_sha256, total_rows, imported_rows, "
            "skipped_duplicates, failed_rows, missing_fields, last_row_no, status "
            "FROM reference_import_run ORDER BY id")]
        formal = {r["status"]: r["c"] for r in conn.execute(
            "SELECT cr.status, COUNT(DISTINCT s.id) AS c FROM strand s "
            "JOIN compound_revision cr ON cr.id=s.compound_revision_id "
            "WHERE cr.revision_no=(SELECT MAX(cr2.revision_no) FROM compound_revision cr2 "
            "WHERE cr2.compound_id=cr.compound_id) GROUP BY cr.status")}
        reviewed = conn.execute(
            "SELECT COUNT(DISTINCT s.id) AS c FROM strand s "
            "JOIN compound_revision cr ON cr.id=s.compound_revision_id "
            "WHERE cr.status IN ('approved','published') AND cr.revision_no="
            "(SELECT MAX(cr2.revision_no) FROM compound_revision cr2 WHERE cr2.compound_id=cr.compound_id)"
        ).fetchone()["c"]
        strand_total = conn.execute("SELECT COUNT(*) AS c FROM strand").fetchone()["c"]
        by_role = [dict(r) for r in conn.execute("""
            SELECT sv.role AS role, COUNT(DISTINCT s.id) AS strands
            FROM strand s
            JOIN observation_evidence oe ON oe.entity_type='strand' AND oe.entity_id=s.id
            JOIN evidence e ON e.id=oe.evidence_id
            JOIN source_version sv ON sv.id=e.source_version_id
            GROUP BY sv.role ORDER BY strands DESC""")]
        official_reviewed = conn.execute(
            "SELECT COUNT(*) AS c FROM reference_record WHERE source_type=? AND review_status='approved'",
            (SOURCE_OFFICIAL,)).fetchone()["c"]
    return {
        "reference_by_source_type": by_type,
        "import_runs": runs,
        "formal_strands_by_revision_status": formal,
        "formal_strand_total": strand_total,
        "owner_reviewed_strands": reviewed,
        "formal_strand_sources": by_role,
        "official_auto_approved": official_reviewed,
    }
