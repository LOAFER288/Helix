"""B13：Excel/CSV 导入与六类导出（含已核实的 CMsiRNAdb 真实列格式适配器）。

CMsiRNAdb 列顺序来自官网实际下载的 `CMsiRNA_data_update.tsv`（43,153 行、26 列，以实测表头为准）。
若用于课题组指定格式，可通过 column_map 覆盖；绝不覆盖已有正式数据。
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

from nucleic.db import json_dump, sha256_text, utc_now
from nucleic.documents import parse_tabular
from nucleic.modifications import (reverse_notation_direction,
                                   summarize_cm_sirnadb_modifications)
from nucleic.qc import run_qc, quality_grade, risk_tags

# 来自 CMsiRNAdb 官网下载文件表头（逐字核对）
CMSIRNADB_COLUMNS = [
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

# Helix 通用科研模板（与内部模型分离）
HELIX_GENERIC_COLUMNS = [
    "record_id", "patent_publication", "patent_family", "compound_id", "seq_id_no",
    "strand_role",     "raw_sequence", "normalized_sequence", "raw_mod_notation",
    "effective_mod_notation", "modification_summary", "target_gene", "transcript_accession",
    "experiment_id", "measurement_id", "cell_line", "concentration_raw", "time_raw",
    "assay_method", "metric_type", "raw_value", "raw_unit", "effective_raw_value",
    "effective_raw_unit", "numeric_value", "revision_no", "qc_grade", "review_status",
    "reviewer", "evidence_key", "measurement_evidence_key", "physical_page",
    "source_version_sha256", "export_grain",
]

# 常见课题组 Excel 列名 → Helix 内部字段
DEFAULT_COLUMN_MAP = {
    "patent_ID": "patent_publication", "专利号": "patent_publication",
    "patent_number": "patent_publication",
    "Target_Gene": "target_gene", "靶基因": "target_gene", "gene": "target_gene",
    "The_name_of_double_helix": "compound_id", "siRNA": "compound_id", "化合物编号": "compound_id",
    "Antisense_seqence": "antisense_sequence", "反义链": "antisense_sequence",
    "Sense_seqence": "sense_sequence", "正义链": "sense_sequence",
    "Modifications_AntiSense_strand": "antisense_mod_notation",
    "Modifications_sense_strand": "sense_mod_notation",
    "Inhibition": "raw_value", "抑制率": "raw_value", "silencing": "raw_value",
    "SD": "sd", "Cell_Type": "cell_line", "细胞": "cell_line",
    "Concentration": "concentration_raw", "浓度": "concentration_raw",
    "Time_of_administration": "time_raw", "时间": "time_raw",
    "Accession_number": "transcript_accession",
    "SEQ ID NO": "seq_id_no", "seq_id_no": "seq_id_no",
}

REQUIRED_IMPORT_FIELDS = ("raw_sequence", "target_gene", "raw_value")

# 已核实的 CMsiRNAdb 26 列适配：来自官网 CMsiRNA_data_update.tsv 与前 2 行逐字段核对。
# 仅对有明确语义的字段填值；授权状态、Gene_ID、逐位修饰类型/位置等专利提取尚不能可靠提供的字段留空，
# 绝不猜测或编造官方值。
def to_cm_sirnadb_row(rec: dict[str, Any]) -> dict[str, str]:
    """把内部通用行或已包含官方字段的行转成 26 列官方顺序。

    注意：Inhibition 仅在 metric_type 为 silencing_percent（或未提供 metric_type 且明确标注抑制率）时填值，
    不把剩余表达量、相对表达量或 IC50 混作抑制率。
    """
    def pick(*keys: str) -> str:
        for k in keys:
            v = rec.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        return ""

    role = str(rec.get("strand_role") or "").strip().lower()
    explicit_anti = any(str(rec.get(k) or "").strip() for k in
                        ("Antisense_seqence", "antisense_sequence", "Modifications_AntiSense_strand",
                         "antisense_mod_notation"))
    explicit_sense = any(str(rec.get(k) or "").strip() for k in
                         ("Sense_seqence", "sense_sequence", "Modifications_sense_strand",
                          "sense_mod_notation"))
    # 严格按链类型及方向归位：未知链类型不得猜测为反义链，sense 绝不写入 Antisense_seqence。
    # 若输入已带官方成对列（按列名明确归属），直接按列名原样保留，不使用通用序列列回退。
    if role in ("antisense", "sense"):
        is_anti = role == "antisense"
        is_sense = role == "sense"
        # 本链可由通用序列/修饰列填充；对侧链只接受显式命名的对侧字段（来自已核实配对），
        # 绝不从通用列或相反角色推断，避免 sense 落入 Antisense_seqence。
        anti = (pick("Antisense_seqence", "antisense_sequence",
                     "normalized_sequence", "raw_sequence") if is_anti
                else pick("Antisense_seqence", "antisense_sequence"))
        sense = (pick("Sense_seqence", "sense_sequence",
                      "normalized_sequence", "raw_sequence") if is_sense
                 else pick("Sense_seqence", "sense_sequence"))
        anti_mod = (pick("Modifications_AntiSense_strand", "antisense_mod_notation",
                         "effective_mod_notation", "raw_mod_notation") if is_anti
                    else pick("Modifications_AntiSense_strand", "antisense_mod_notation"))
        sense_mod = (pick("Modifications_sense_strand", "sense_mod_notation",
                          "effective_mod_notation", "raw_mod_notation") if is_sense
                     else pick("Modifications_sense_strand", "sense_mod_notation"))
    elif explicit_anti or explicit_sense:
        anti = pick("Antisense_seqence", "antisense_sequence")
        sense = pick("Sense_seqence", "sense_sequence")
        anti_mod = pick("Modifications_AntiSense_strand", "antisense_mod_notation")
        sense_mod = pick("Modifications_sense_strand", "sense_mod_notation")
    else:
        anti = sense = anti_mod = sense_mod = ""
    metric = pick("metric_type")
    raw_value = pick("effective_raw_value", "Inhibition", "raw_value")
    if metric and metric != "silencing_percent":
        raw_value = ""
    elif metric == "" and rec.get("raw_metric_name") and not re.search(
            r"(?i)(inhibition|silencing|knockdown|抑制率|沉默效率)", str(rec["raw_metric_name"])):
        raw_value = ""
    # 官方样例逐行核对：该列是反义链修饰记法的 3'→5' 反向书写，不是互补链；
    # 仅当单元级方向转换可靠时才填充；不可靠时衍生列留空，绝不回退把原文塞入 3'→5' 字段
    dir_rev = reverse_notation_direction(anti_mod or anti) if (anti_mod or anti) else {
        "notation": "", "reliable": True}
    anti_3_5_safe = dir_rev["notation"] if dir_rev["reliable"] else ""
    return {
        "ID": pick("ID", "record_id", "compound_id"),
        "patent_ID": pick("patent_ID", "patent_publication"),
        "Authorization_status": pick("Authorization_status"),
        "Accession_number": pick("Accession_number", "transcript_accession"),
        "Target_Gene": pick("Target_Gene", "target_gene"),
        "Gene_ID": pick("Gene_ID"),
        "The_name_of_double_helix": pick("The_name_of_double_helix", "compound_id"),
        "Antisense_seqence": anti,
        "length_anti_sense_strand": str(float(len(anti))) if anti else "",
        "Modifications_AntiSense_strand": anti_mod,
        "Modification_Types_Antisense_strand": pick("Modification_Types_Antisense_strand"),
        "Modification_locations_Antisense_strand": pick("Modification_locations_Antisense_strand"),
        "position_Antisense_strand": pick("position_Antisense_strand"),
        "Sense_seqence": sense,
        "length_sense_strand": str(float(len(sense))) if sense else "",
        "Modifications_sense_strand": sense_mod,
        "Modification_Types_Sense_strand": pick("Modification_Types_Sense_strand"),
        "Modification_locations_Sense_strand": pick("Modification_locations_Sense_strand"),
        "position_Sense_strand": pick("position_Sense_strand"),
        "Inhibition": raw_value,
        "SD": pick("SD", "sd"),
        "Cell_Type": pick("Cell_Type", "cell_line"),
        "Concentration": pick("Concentration", "concentration_raw"),
        "Time_of_administration": pick("Time_of_administration", "time_raw"),
        "Title": pick("Title"),
        "Modifications_AntiSense_strand_3_5": anti_3_5_safe,
    }


def build_cm_sirnadb_rows(store, *, kind: str = "approved",
                          audit_warnings: list[dict[str, Any]] | None = None,
                          diagnostics: dict[str, Any] | None = None,
                          release_tag: str | None = None) -> list[dict[str, str]]:
    """组装 CMsiRNAdb 风格正式行。

    粒度：一条反义链 × 一条有效测量（保留同一化合物的全部浓度/细胞/时间/方法/重复读数）。
    双链配对仅在存在已确认的 duplex_pair 关系（含证据）时填充 Sense_seqence；
    未知链类型与无证据配对绝不猜测。正式导出只接纳通过证据闸门的修订。
    published 必须指定 release_tag，且只从经校验的冻结快照读取；approved/training 校验实时内容哈希绑定。
    方向转换不可靠时 3'→5' 派生列留空、原文列保留原样、持久化 QC 并输出告警。
    """
    from nucleic.association_guard import (DIRECTION_RELIABILITY_POLICY,
                                           sync_direction_reliability_qc)
    from nucleic.content_hash import CONTENT_MANIFEST_VERSION, EXPORT_RULE_VERSION
    from nucleic.db import connect
    from nucleic.evidence_gate import gate_revisions_for_export
    from nucleic.frozen_view import open_frozen_connection

    frozen_conn = None
    frozen_meta: dict[str, Any] = {}
    if kind == "published" or (kind == "training" and release_tag):
        if not release_tag:
            raise ValueError("published export requires explicit release_tag; silent historical version selection is forbidden")
        frozen_conn, frozen_meta = open_frozen_connection(store, release_tag)
        if diagnostics is not None:
            diagnostics.update(frozen_meta)
        conn = frozen_conn
        allowed_revs = {int(r["id"]) for r in conn.execute("SELECT id FROM compound_revision")}
        gate_report = {
            "gate": "frozen_release_verified", "release_tag": release_tag,
            "release_content_hash": frozen_meta["release_content_hash"],
            "member_content_hashes": frozen_meta["member_content_hashes"],
            "anomalies": frozen_meta["anomalies"], "checked": len(allowed_revs),
            "passed": len(allowed_revs), "excluded_by_gate": 0, "failures": {},
        }
    elif kind in ("approved", "training"):
        allowed_revs, gate_report = gate_revisions_for_export(store, kind)
        conn = None  # 在下方 with connect 中打开实时库
    else:
        allowed_revs, gate_report = set(), {"gate": "not_applicable", "checked": 0, "passed": 0,
                                            "excluded_by_gate": 0, "failures": {}}
        conn = None
    if diagnostics is not None:
        diagnostics["gate_report"] = gate_report
        diagnostics["direction_reliability_policy"] = DIRECTION_RELIABILITY_POLICY
        diagnostics["content_manifest_version"] = CONTENT_MANIFEST_VERSION
        diagnostics["export_rule_version"] = EXPORT_RULE_VERSION
        diagnostics.update(frozen_meta)
    if not allowed_revs:
        if frozen_conn is not None:
            frozen_conn.close()
        return []
    try:
        return _build_cm_rows_with_conn(store, conn, allowed_revs, audit_warnings)
    finally:
        if frozen_conn is not None:
            frozen_conn.close()


def _build_cm_rows_with_conn(store, conn, allowed_revs: set[int],
                             audit_warnings: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    from nucleic.association_guard import sync_direction_reliability_qc
    from nucleic.db import connect
    _own = conn is None
    if _own:
        import sqlite3
        conn = sqlite3.connect(str(store.path))
        conn.row_factory = sqlite3.Row
    # 已确认的双链配对（必须有证据关联，且不跨修订）
    confirmed_pairs = {
        int(r["from_id"]): int(r["to_id"])
        for r in conn.execute("""
            SELECT r.from_id, r.to_id FROM relation r
            JOIN strand sa ON sa.id=r.from_id AND sa.role='antisense'
            JOIN strand ss ON ss.id=r.to_id AND ss.role='sense'
            WHERE r.relation_type='duplex_pair' AND r.status IN ('confirmed','approved')
              AND r.evidence_id IS NOT NULL
              AND sa.compound_revision_id=ss.compound_revision_id
        """)}
    rows = conn.execute("""
        SELECT cr.id AS rev_id, c.source_compound_id, p.publication_number, p.title,
               s.id AS strand_id, s.role,
               COALESCE(NULLIF(s.normalized_sequence,''), s.raw_sequence) AS seq,
               COALESCE(NULLIF(s.effective_mod_notation,''), s.raw_mod_notation) AS mod,
               cr.status, g.symbol AS target_gene, t.accession AS transcript_accession,
               e.id AS experiment_id, e.cell_line_raw, e.concentration_raw, e.time_raw,
               e.assay_method_raw,
               m.id AS measurement_id,
               COALESCE(NULLIF(m.effective_raw_value,''), m.raw_value) AS raw_value,
               COALESCE(NULLIF(m.effective_raw_unit,''), m.raw_unit) AS raw_unit,
               m.metric_type, m.sd
        FROM compound_revision cr
        JOIN compound c ON c.id = cr.compound_id
        LEFT JOIN patent_publication p ON p.id = c.publication_id
        JOIN strand s ON s.compound_revision_id = cr.id
        LEFT JOIN experiment e ON e.compound_revision_id = cr.id
        LEFT JOIN gene g ON g.id = e.gene_id
        LEFT JOIN transcript t ON t.id = e.transcript_id
        LEFT JOIN measurement m ON m.experiment_id = e.id AND m.metric_type='silencing_percent'
        WHERE cr.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2
                                WHERE cr2.compound_id = cr.compound_id)
        ORDER BY cr.id, s.id, e.id, m.id
    """).fetchall()
    sense_by_id = {
        int(r["id"]): (r["seq"], r["mod"])
        for r in conn.execute("SELECT id, COALESCE(NULLIF(normalized_sequence,''), raw_sequence) AS seq, "
                              "COALESCE(NULLIF(effective_mod_notation,''), raw_mod_notation) AS mod "
                              "FROM strand WHERE role='sense'")
    }
    out: list[dict[str, str]] = []
    for r in rows:
        rec = dict(r)
        if int(rec["rev_id"]) not in allowed_revs:
            continue
        role = str(rec["role"] or "").strip().lower()
        if role != "antisense":
            continue  # sense/unknown 不猜测为反义链；sense 只作为已核实配对的一部分
        sense_id = confirmed_pairs.get(int(rec["strand_id"]))
        sense_seq, sense_mod = sense_by_id.get(sense_id, ("", "")) if sense_id else ("", "")
        anti_mod_eff = rec["mod"] or rec["seq"] or ""
        sa_sum = summarize_cm_sirnadb_modifications(anti_mod_eff, rec["seq"] or "")
        ss_sum = summarize_cm_sirnadb_modifications(sense_mod, sense_seq) if (sense_mod or sense_seq) else {
            "types": "", "locations": "", "positions": "", "has_unknown": False}
        # 幂等持久化方向转换/未解析修饰 QC（可在 qc_issue 表直接查询），并返回导出告警
        with connect(store.path) as qc_conn:
            dir_sync = sync_direction_reliability_qc(
                qc_conn, entity_type="strand", entity_id=int(rec["strand_id"]),
                mod_notation=anti_mod_eff, plain_seq=rec["seq"] or "")
        dir_rev = dir_sync["reverse_result"]
        anti_3_5 = dir_rev["notation"] if dir_rev["reliable"] else ""
        if audit_warnings is not None:
            for w in dir_sync["warnings"]:
                audit_warnings.append({
                    **w, "rev_id": int(rec["rev_id"]), "strand_id": int(rec["strand_id"]),
                    "compound_id": rec["source_compound_id"]})
            if str(ss_sum.get("has_unknown")) == "True":
                audit_warnings.append({
                    "rev_id": int(rec["rev_id"]), "strand_id": int(rec["strand_id"]),
                    "compound_id": rec["source_compound_id"],
                    "field": "Modifications_sense_strand",
                    "warning_type": "unparsed_modification_preserved",
                    "reason": "sense 修饰记法含未识别 token，原文保留，训练准入排除",
                    "original_preserved": True,
                    "policy_version": dir_sync["policy_version"],
                    "action": "保留原始字符串并进入人工审核队列"})
        out.append(to_cm_sirnadb_row({
            "ID": f"{rec['publication_number'] or 'UNKNOWN'}-{rec['source_compound_id'] or rec['rev_id']}",
            "patent_ID": rec["publication_number"] or "",
            "Title": rec["title"] or "",
            "The_name_of_double_helix": rec["source_compound_id"] or "",
            "strand_role": "antisense",
            "Antisense_seqence": rec["seq"] or "",
            "Sense_seqence": sense_seq,
            "Modifications_AntiSense_strand": anti_mod_eff,
            "Modifications_sense_strand": sense_mod,
            "Modification_Types_Antisense_strand": sa_sum["types"],
            "Modification_locations_Antisense_strand": sa_sum["locations"],
            "position_Antisense_strand": sa_sum["positions"],
            "Modification_Types_Sense_strand": ss_sum["types"],
            "Modification_locations_Sense_strand": ss_sum["locations"],
            "position_Sense_strand": ss_sum["positions"],
            "Modifications_AntiSense_strand_3_5": anti_3_5,
            "Target_Gene": rec["target_gene"] or "",
            "Accession_number": rec["transcript_accession"] or "",
            "Cell_Type": rec["cell_line_raw"] or "",
            "Concentration": rec["concentration_raw"] or "",
            "Time_of_administration": rec["time_raw"] or "",
            "Inhibition": rec["raw_value"] or "",
            "SD": rec["sd"] if rec["sd"] is not None else "",
            "metric_type": rec["metric_type"] or "",
        }))
    if _own:
        conn.close()
    return out


def preview_import(path: str | Path, *, column_map: dict[str, str] | None = None,
                   sheet: str | None = None, limit: int = 50) -> dict[str, Any]:
    """导入预览：保留原始工作簿信息、字段映射、类型检查、重复检查与错误报告。"""
    parsed = parse_tabular(path)
    mapping = {**DEFAULT_COLUMN_MAP, **(column_map or {})}
    selected = next((s for s in parsed["sheets"] if sheet is None or s["sheet"] == sheet), None)
    if not selected:
        raise ValueError(f"sheet not found: {sheet}")
    headers = selected["headers"]
    mapped = {h: mapping.get(h, h) for h in headers}
    rows = selected["rows"]
    errors: list[dict[str, Any]] = []
    seen: set[str] = set()
    duplicates = 0
    preview: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, start=selected["source_row_offset"]):
        rec = {mapped[h]: (row[i] if i < len(row) else "") for i, h in enumerate(headers)}
        seq = rec.get("raw_sequence") or rec.get("antisense_sequence") or rec.get("sense_sequence") or ""
        qc = run_qc({
            "raw_sequence": seq.strip(), "raw_value": rec.get("raw_value"),
            "numeric_value": None if not str(rec.get("raw_value", "")).replace(".", "", 1).isdigit()
                             else float(rec["raw_value"]),
            "cell_line_raw": rec.get("cell_line"), "concentration_raw": rec.get("concentration_raw"),
            "time_raw": rec.get("time_raw"), "target_gene": rec.get("target_gene"),
            "evidence_text": "external_import",
        })
        key = "|".join(str(rec.get(k, "")) for k in ("patent_publication", "compound_id",
                                                    "raw_sequence", "raw_value", "cell_line"))
        if key in seen:
            duplicates += 1
            errors.append({"row": idx, "type": "duplicate", "message": "与前面行重复"})
        seen.add(key)
        if qc:
            errors.append({"row": idx, "type": "qc", "issues": qc})
        if len(preview) < limit:
            preview.append({"source_row": idx, "mapped": rec, "qc_grade": quality_grade(qc),
                            "risk_tags": risk_tags(qc)})
    available_fields = set(mapped.values())
    missing_required = [f for f in REQUIRED_IMPORT_FIELDS if f not in available_fields
                        and not (f == "raw_sequence" and ("antisense_sequence" in available_fields
                                                          or "sense_sequence" in available_fields))]
    return {
        "path": str(path), "file_sha256": sha256_text(Path(path).read_bytes()),
        "sheet": selected["sheet"], "merged_cells": selected["merged_cells"],
        "total_rows": len(rows), "columns": headers, "column_map": mapped,
        "missing_required_fields": missing_required, "duplicate_count": duplicates,
        "error_report": errors, "preview": preview,
    }


def _export_rows(store, kind: str, *, release_tag: str | None = None,
                 diagnostics: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """从结构化库组装六类导出所需的行（只读）；published 只从冻结快照读取。"""
    from nucleic.db import connect
    from nucleic.frozen_view import open_frozen_connection
    frozen_conn = None
    frozen_meta: dict[str, Any] = {}
    if kind == "published" or (kind == "training" and release_tag):
        if not release_tag:
            raise ValueError("published export requires explicit release_tag; silent historical version selection is forbidden")
        frozen_conn, frozen_meta = open_frozen_connection(store, release_tag)
        conn = frozen_conn
        if diagnostics is not None:
            diagnostics.update(frozen_meta)
    else:
        import sqlite3
        conn = sqlite3.connect(str(store.path))
        conn.row_factory = sqlite3.Row
    if diagnostics is not None and frozen_meta:
        diagnostics["release_content_hash"] = frozen_meta["release_content_hash"]
        diagnostics["anomalies"] = frozen_meta["anomalies"]
    strands = [dict(r) for r in conn.execute("""
        SELECT s.*, cr.status AS revision_status, cr.qc_grade, cr.risk_tags_json,
               cr.revision_no, c.source_compound_id, c.publication_id,
               p.publication_number, p.family_id,
               (SELECT e.evidence_key FROM observation_evidence oe JOIN evidence e ON e.id = oe.evidence_id
                WHERE oe.entity_type='strand' AND oe.entity_id=s.id ORDER BY oe.id LIMIT 1) AS strand_evidence_key,
               (SELECT e.physical_page FROM observation_evidence oe JOIN evidence e ON e.id = oe.evidence_id
                WHERE oe.entity_type='strand' AND oe.entity_id=s.id ORDER BY oe.id LIMIT 1) AS strand_physical_page
        FROM strand s
        JOIN compound_revision cr ON cr.id = s.compound_revision_id
        JOIN compound c ON c.id = cr.compound_id
        LEFT JOIN patent_publication p ON p.id = c.publication_id
        WHERE cr.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2
                                WHERE cr2.compound_id = cr.compound_id)
        ORDER BY s.id
    """)]
    measurements = [dict(r) for r in conn.execute("""
        SELECT m.*, e.compound_revision_id, e.id AS experiment_id,
               e.cell_line_raw, e.concentration_raw, e.time_raw,
               e.assay_method_raw, g.symbol AS target_gene
        FROM measurement m
        JOIN experiment e ON e.id = m.experiment_id
        JOIN compound_revision cr ON cr.id = e.compound_revision_id
        LEFT JOIN gene g ON g.id = e.gene_id
        WHERE cr.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2
                                WHERE cr2.compound_id = cr.compound_id)
        ORDER BY m.id
    """)]
    meas_evidence = {r["entity_id"]: r["evidence_key"] for r in conn.execute("""
        SELECT oe.entity_id, e.evidence_key FROM observation_evidence oe
        JOIN evidence e ON e.id = oe.evidence_id
        WHERE oe.entity_type='measurement' ORDER BY oe.id""")}
    qc_open = [dict(r) for r in conn.execute("SELECT * FROM qc_issue WHERE status='open'")]
    review = [dict(r) for r in conn.execute("SELECT * FROM review_event ORDER BY id")]
    evidence = [dict(r) for r in conn.execute("SELECT * FROM evidence ORDER BY id")]
    releases = [dict(r) for r in conn.execute("SELECT * FROM release ORDER BY id")]
    from nucleic.association_guard import sync_direction_reliability_qc
    from nucleic.evidence_gate import gate_revisions_for_export
    if frozen_conn is not None:
        allowed_revs = {int(r["id"]) for r in conn.execute("SELECT id FROM compound_revision")}
        gate_report = {
            "gate": "frozen_release_verified", "release_tag": release_tag,
            "release_content_hash": frozen_meta["release_content_hash"],
            "member_content_hashes": frozen_meta["member_content_hashes"],
            "anomalies": frozen_meta["anomalies"], "checked": len(allowed_revs),
            "passed": len(allowed_revs), "excluded_by_gate": 0, "failures": {},
        }
    elif kind in ("approved", "training"):
        allowed_revs, gate_report = gate_revisions_for_export(store, kind)
    else:
        allowed_revs, gate_report = set(), {"gate": "not_applicable", "checked": 0, "passed": 0,
                                            "excluded_by_gate": 0, "failures": {}}
    if diagnostics is not None:
        diagnostics["gate_report"] = gate_report
    rows: list[dict[str, Any]] = []
    training_dir_excluded: list[dict[str, Any]] = []
    unreliable_strand_ids: set[int] = set()
    if kind == "training":
        with connect(store.path) as dir_conn:
            for s0 in strands:
                plain0 = s0.get("normalized_sequence") or s0.get("raw_sequence") or ""
                mod0 = s0.get("effective_mod_notation") or s0.get("raw_mod_notation")
                eff0 = s0.get("effective_mod_notation") or s0.get("raw_mod_notation") or plain0
                ds0 = sync_direction_reliability_qc(
                    dir_conn, entity_type="strand", entity_id=int(s0["id"]),
                    mod_notation=eff0, plain_seq=plain0)
                if not ds0["direction_reliable"]:
                    unreliable_strand_ids.add(int(s0["id"]))
    if kind == "training":
        from nucleic.db import connect as _c
        with _c(store.path) as _dc:
            training_dir_excluded = [
                {"strand_id": sid, "reason": "direction_conversion_unreliable_or_unparsed_modification"}
                for sid in sorted(unreliable_strand_ids)]
    if kind in ("raw", "normalized", "approved", "training", "exceptions"):
        # 导出粒度：一条链 × 一条实际测量；同一化合物的全部有效读数逐条保留，不覆盖、不跨条件合并
        meas_by_rev: dict[int, list[dict[str, Any]]] = {}
        for m in measurements:
            meas_by_rev.setdefault(int(m["compound_revision_id"]), []).append(m)
        approved_reviewers = {
            int(r["entity_id"]): str(r["reviewer"])
            for r in review if r.get("decision") == "approve" and r.get("reviewer")
        }
        for s in strands:
            status = s["revision_status"]
            rev_id = int(s["compound_revision_id"])
            if kind in ("approved", "training", "published") and (status not in ("approved", "published")
                                                                 or rev_id not in allowed_revs):
                continue
            all_meas = meas_by_rev.get(rev_id) or []
            meas_list = all_meas if kind in ("raw", "normalized", "approved", "training", "exceptions") else []
            if not meas_list:
                meas_list = [None]
            has_blocker = any(q["entity_type"] == "strand" and q["entity_id"] == s["id"]
                              and q["severity"] == "blocker" for q in qc_open)
            if kind == "exceptions" and not (has_blocker or status in ("pending_review", "conflict", "rejected")):
                continue
            if kind == "training" and int(s["id"]) in unreliable_strand_ids:
                continue  # 训练准入：方向转换不可靠或含未知修饰的链不进入训练集（原始候选仍在 raw/normalized 保留）
            eff_mod = s.get("effective_mod_notation") or s.get("raw_mod_notation") or ""
            for meas in meas_list:
                eff_mval = (meas or {}).get("effective_raw_value") or (meas or {}).get("raw_value") or ""
                eff_munit = (meas or {}).get("effective_raw_unit") or (meas or {}).get("raw_unit") or ""
                rows.append({
                    "record_id": f"strand:{s['id']}" + (f":measurement:{meas['id']}" if meas else ""),
                    "patent_publication": s["publication_number"] or "",
                    "patent_family": s["family_id"] or "",
                    "compound_id": s["source_compound_id"] or "",
                    "seq_id_no": s["seq_id_no"] or "",
                    "strand_role": s["role"] or "unknown",
                    "raw_sequence": s["raw_sequence"],
                    "normalized_sequence": s["normalized_sequence"] or "",
                    "raw_mod_notation": s["raw_mod_notation"] or "",
                    "effective_mod_notation": eff_mod,
                    "modification_summary": "",
                    "target_gene": (meas or {}).get("target_gene") or "",
                    "transcript_accession": "",
                    "experiment_id": (meas or {}).get("experiment_id") or "",
                    "measurement_id": (meas or {}).get("id") or "",
                    "cell_line": (meas or {}).get("cell_line_raw") or "",
                    "concentration_raw": (meas or {}).get("concentration_raw") or "",
                    "time_raw": (meas or {}).get("time_raw") or "",
                    "assay_method": (meas or {}).get("assay_method_raw") or "",
                    "metric_type": (meas or {}).get("metric_type") or "",
                    "raw_value": (meas or {}).get("raw_value") or "",
                    "raw_unit": (meas or {}).get("raw_unit") or "",
                    "effective_raw_value": eff_mval,
                    "effective_raw_unit": eff_munit,
                    "numeric_value": (meas or {}).get("numeric_value") if meas else "",
                    "revision_no": s.get("revision_no") or 1,
                    "qc_grade": s["qc_grade"] or "",
                    "review_status": status,
                    "reviewer": approved_reviewers.get(rev_id, "") if kind in ("approved", "training") else "",
                    "evidence_key": s.get("strand_evidence_key") or "",
                    "measurement_evidence_key": meas_evidence.get((meas or {}).get("id"), "") if meas else "",
                    "physical_page": s.get("strand_physical_page") or "",
                    "source_version_sha256": "",
                    "export_grain": "strand_x_measurement" if meas else "strand_only",
                })
        if kind == "training":
            from nucleic.qc import training_admission
            # 训练准入不再使用虚构的实验方法或证据占位值：必须逐字段真实存在
            rows = [r for r in rows if training_admission({
                **r,
                "raw_value": r["effective_raw_value"],
                "mod_annotations": bool(r["effective_mod_notation"]),
                "assay_definition": r["assay_method"],  # 空值不补造
                "review_status": "approved" if r["review_status"] in ("approved", "published") else r["review_status"],
                "evidence_id": r["evidence_key"],       # 空值不补造
                "qc_grade": r["qc_grade"],
                "numeric_value": r["numeric_value"] if r["numeric_value"] is not None else None,
                "concentration_raw": r["concentration_raw"], "time_raw": r["time_raw"],
                "cell_line_raw": r["cell_line"], "target_gene": r["target_gene"],
                "normalized_sequence": r["normalized_sequence"],
                "reviewer": r["reviewer"],
            })["admitted"]]
    elif kind == "evidence":
        for e in evidence:
            rows.append({"evidence_key": e["evidence_key"], "source_version_id": e["source_version_id"],
                         "physical_page": e["physical_page"] or "", "printed_page": e["printed_page"] or "",
                         "table_id": e["table_id"] or "", "table_row": e["table_row"] or "",
                         "table_col": e["table_col"] or "", "confidence": e["confidence"],
                         "extraction_method": e["extraction_method"], "parser_version": e["parser_version"],
                         "raw_text_sha256": e["raw_text_sha256"], "raw_text": e["raw_text"]})
    if frozen_conn is not None:
        frozen_conn.close()
    else:
        conn.close()
    return rows


def export_rows(rows: list[dict[str, Any]], *, format_name: str = "helix_generic",
                out_path: str | Path, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """写出 CSV/TSV/XLSX；Excel 原始序列列强制文本格式，防止科学计数法破坏。"""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if format_name == "cm_sirnadb_tsv":
        rows = [to_cm_sirnadb_row(r) for r in rows]
    columns = CMSIRNADB_COLUMNS if format_name == "cm_sirnadb_tsv" else (
        HELIX_GENERIC_COLUMNS if format_name == "helix_generic" else (list(rows[0].keys()) if rows else []))
    delimiter = "\t" if out.suffix.lower() in (".tsv", ".txt") else ","
    if out.suffix.lower() == ".xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font
        wb = Workbook()
        ws = wb.active
        ws.title = "HelixExport"
        ws.append(columns)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for row in rows:
            ws.append([str(row.get(c, "")) if row.get(c, "") is not None else "" for c in columns])
            for cell in ws[ws.max_row]:
                cell.number_format = "@"  # 文本单元格，保护原始序列与编号
        wb.save(str(out))
    else:
        with out.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=columns, delimiter=delimiter,
                                    extrasaction="ignore", lineterminator="\n")
            writer.writeheader()
            for row in rows:
                writer.writerow({c: row.get(c, "") if row.get(c, "") is not None else "" for c in columns})
    digest = sha256_text(out.read_bytes())
    return {"path": str(out), "format": format_name, "row_count": len(rows),
            "sha256": digest, "columns": columns, "filters": filters or {}, "created_at": utc_now()}


def export_from_store(store, *, kind: str, out_path: str | Path,
                      format_name: str = "helix_generic", filters: dict[str, Any] | None = None,
                      release_tag: str | None = None) -> dict[str, Any]:
    """六类导出统一入口；published/training 按明确版本与内容哈希可复现，登记 export_run 与训练集版本清单。"""
    from nucleic.association_guard import DIRECTION_RELIABILITY_POLICY
    from nucleic.content_hash import (CONTENT_MANIFEST_VERSION, EXPORT_RULE_VERSION,
                                      aggregate_content_hash)
    from nucleic.db import connect, insert_row
    from nucleic.frozen_view import register_training_dataset
    release_tag = release_tag or (filters or {}).get("release_tag")
    if kind == "published" and not release_tag:
        raise ValueError("published export requires explicit release_tag; silent historical version selection is forbidden")
    audit_warnings: list[dict[str, Any]] = []
    diagnostics: dict[str, Any] = {}
    # CMsiRNAdb 官方格式必须按已核实双链配对组装，不经通用逐链行直接映射，避免 sense/antisense 错配与重复计数
    if format_name == "cm_sirnadb_tsv":
        rows = build_cm_sirnadb_rows(store, kind=kind, audit_warnings=audit_warnings,
                                     diagnostics=diagnostics, release_tag=release_tag)
    else:
        rows = _export_rows(store, kind, release_tag=release_tag, diagnostics=diagnostics)
        # 通用导出同样对导出涉及链的方向不可靠情况给出可查询告警（不篡改其原始 effective_mod_notation）
        from nucleic.modifications import reverse_notation_direction as _r
        seen_s: set[tuple[int, str]] = set()
        for r in rows:
            eff = r.get("effective_mod_notation") or r.get("raw_mod_notation") or r.get("raw_sequence") or ""
            key = (int(str(r.get("record_id", "0")).split(":")[1] or 0) if str(r.get("record_id", "")).startswith("strand:") else 0, str(eff))
            if key in seen_s:
                continue
            seen_s.add(key)
            if key[0] and eff:
                dr = _r(str(eff))
                if not dr["reliable"]:
                    audit_warnings.append({
                        "warning_type": "direction_conversion_unreliable", "record_id": r.get("record_id"),
                        "reason": dr["reason"], "original_preserved": True,
                        "policy_version": DIRECTION_RELIABILITY_POLICY["version"],
                        "action": "原始修饰记法保留；衍生 3'→5' 方向转换判不可靠；训练导出已按策略排除"})
    info = export_rows(rows, format_name=format_name, out_path=out_path, filters=filters)
    out_p = Path(out_path)
    member_hashes = diagnostics.get("member_content_hashes") or []
    if diagnostics.get("release_content_hash") and not member_hashes:
        member_hashes = [diagnostics["release_content_hash"]]
    dataset_manifest: dict[str, Any] | None = None
    if kind == "training":
        content_hash = diagnostics.get("release_content_hash") or aggregate_content_hash(
            [str(v.get("content_hash") or "") for v in (diagnostics.get("gate_report") or {}).get("content_hashes", [])])
        if not content_hash:
            # 对已审核实时版本导出训练集：以通过闸门的修订内容哈希聚合成明确版本
            from nucleic.content_hash import compute_revision_content_hash
            with connect(store.path) as c:
                hashes = [compute_revision_content_hash(store, rid, conn=c)
                          for rid in sorted((diagnostics.get("gate_report") or {}).get("passed_revision_ids", []))]
            content_hash = aggregate_content_hash(hashes)
            member_hashes = hashes
        dataset_tag = f"ds-{release_tag or 'approved'}-{content_hash[:12]}"
        dataset_manifest = register_training_dataset(
            store, dataset_tag=dataset_tag, release_tag=release_tag,
            member_hashes=member_hashes or [content_hash],
            export_rule_version=EXPORT_RULE_VERSION,
            row_count=info["row_count"], file_sha256=info["sha256"], rows=rows)
    release_id = None
    if release_tag:
        with connect(store.path) as c:
            rr = c.execute("SELECT id FROM release WHERE release_tag=?", (release_tag,)).fetchone()
            release_id = int(rr["id"]) if rr else None
    data_grade = {
        "raw": "raw_candidates_not_reviewed", "normalized": "normalized_candidates",
        "approved": "approved_hash_verified", "training": "training_versioned_dataset",
        "published": "published_frozen_snapshot", "exceptions": "exception_queue",
        "evidence": "evidence_catalog",
    }.get(kind, kind)
    report_payload = {
        "export_kind": kind, "data_grade": data_grade, "format_name": format_name,
        "out_path": str(out_p), "release_tag": release_tag,
        "release_content_hash": diagnostics.get("release_content_hash"),
        "member_content_hashes": member_hashes,
        "anomalies": diagnostics.get("anomalies", []),
        "content_manifest_version": CONTENT_MANIFEST_VERSION,
        "export_rule_version": EXPORT_RULE_VERSION,
        "row_count": info["row_count"], "sha256": info["sha256"], "created_at": info["created_at"],
        "direction_reliability_policy": DIRECTION_RELIABILITY_POLICY,
        "audit_warning_count": len(audit_warnings), "audit_warnings": audit_warnings,
        "gate_report": diagnostics.get("gate_report"),
        "training_dataset": dataset_manifest,
        "export_run_registration": "已写入 export_run 表（filter_json 含方向可靠性策略版本与告警计数）",
    }
    report_path = out_p.with_suffix(out_p.suffix + ".export_report.json")
    report_path.write_text(__import__("json").dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    with connect(store.path) as conn:
        insert_row(conn, "export_run", {
            "release_id": release_id, "export_kind": kind, "file_format": format_name,
            "filter_json": json_dump({"filters": filters or {}, "release_tag": release_tag,
                                      "data_grade": data_grade,
                                      "direction_policy_version": DIRECTION_RELIABILITY_POLICY["version"],
                                      "content_manifest_version": CONTENT_MANIFEST_VERSION,
                                      "export_rule_version": EXPORT_RULE_VERSION,
                                      "audit_warning_count": len(audit_warnings),
                                      "export_report_path": str(report_path)}),
            "row_count": info["row_count"],
            "sha256": info["sha256"], "path_ref": str(out_path), "created_at": utc_now(),
        })
    info["audit_warnings"] = audit_warnings
    info["audit_warning_count"] = len(audit_warnings)
    info["direction_reliability_policy"] = DIRECTION_RELIABILITY_POLICY
    info["export_report_path"] = str(report_path)
    info["data_grade"] = data_grade
    info["release_tag"] = release_tag
    info["release_content_hash"] = diagnostics.get("release_content_hash")
    info["content_manifest_version"] = CONTENT_MANIFEST_VERSION
    info["export_rule_version"] = EXPORT_RULE_VERSION
    if dataset_manifest is not None:
        info["training_dataset"] = dataset_manifest
    if diagnostics.get("gate_report") is not None:
        info["gate_report"] = diagnostics["gate_report"]
    if diagnostics.get("anomalies"):
        info["anomalies"] = diagnostics["anomalies"]
    return info


def export_acceptance_workbook(
    *,
    helix_rows: list[dict[str, Any]],
    reference_rows: list[dict[str, Any]],
    eval_report_after: dict[str, Any],
    out_path: str | Path,
    eval_report_before: dict[str, Any] | None = None,
    review_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成供负责人人工核对的标准 .xlsx 验收工作簿（至少 4 表，另附指标口径说明表）。

    工作表：
      1. Helix提取结果     —— CMsiRNAdb 完整 26 列，全部文本格式('@')，保留大小写与特殊符号
      2. 官方参考数据       —— 同专利/同编号官方参考 26 列（仅作对照，未回填 Helix）
      3. 逐字段差异         —— 逐字不完全一致的字段单元格清单（本例 49 格；完全一致格见前两表），
                              含 Helix 值、参考值、差异类型、五类归因与原文证据位置，支持筛选
      4. 人工审核记录       —— 预置化合物与核查维度，空白列供负责人填写核对结论/正确值/问题说明
      5. 指标与口径说明     —— 9 项科研完整性指标前后对照、五类归因汇总与评测边界声明
    """
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from nucleic.integrity_eval import SOURCE_PROVIDED_CORE_FIELDS

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    review_meta = review_meta or {}

    wb = Workbook()
    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="D9EAF7")
    warn_fill = PatternFill("solid", fgColor="FFF2CC")
    bad_fill = PatternFill("solid", fgColor="FCE4D6")
    wrap_align = Alignment(vertical="top", wrap_text=True)

    def write_table(ws, headers: list[str], rows: list[list[Any]], *, widths: dict[int, int] | None = None):
        ws.append(headers)
        for c in ws[1]:
            c.font = header_font
            c.fill = header_fill
            c.alignment = wrap_align
        for row_vals in rows:
            ws.append(["" if v is None else str(v) for v in row_vals])
            r_idx = ws.max_row
            for c_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=r_idx, column=c_idx)
                # 强制文本格式与字符串数据类型，防止科学计数/日期/数字精度破坏序列与修饰记法
                if cell.value is None:
                    cell.value = ""
                cell.value = str(cell.value)
                cell.number_format = "@"
                cell.data_type = "s"
                cell.alignment = wrap_align
        ws.freeze_panes = "A2"
        if headers and ws.max_row >= 1:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"
        for i, h in enumerate(headers, start=1):
            w = (widths or {}).get(i)
            if w is None:
                w = 18 if len(h) < 24 else 28
            ws.column_dimensions[get_column_letter(i)].width = w

    # Sheet 1: Helix提取结果
    ws1 = wb.active
    ws1.title = "Helix提取结果"
    write_table(ws1, CMSIRNADB_COLUMNS,
                [[r.get(c, "") for c in CMSIRNADB_COLUMNS] for r in helix_rows],
                widths={1: 26, 2: 18, 4: 18, 11: 42, 15: 36, 25: 40})

    # Sheet 2: 官方参考数据
    ws2 = wb.create_sheet("官方参考数据")
    write_table(ws2, CMSIRNADB_COLUMNS,
                [[r.get(c, "") for c in CMSIRNADB_COLUMNS] for r in reference_rows],
                widths={1: 30, 2: 18, 11: 42, 15: 36, 25: 40})

    # Sheet 3: 逐字段差异（全部单元格对照，非逐字一致在前，方便负责人优先审核差异）
    ws3 = wb.create_sheet("逐字段差异")
    diffs = list(eval_report_after.get("field_differences") or [])
    diffs.sort(key=lambda d: (0 if not d["exact_equal"] else 1,
                              str(d["compound_name"]),
                              CMSIRNADB_COLUMNS.index(d["field"]) if d["field"] in CMSIRNADB_COLUMNS else 99))
    diff_headers = ["序号", "化合物编号", "字段名", "Helix值", "官方参考值", "逐字一致", "语义一致",
                    "差异类型", "五类归因代码", "五类归因(中文)", "归因说明", "原文证据位置"]
    diff_rows = []
    for i, d in enumerate(diffs, start=1):
        diff_rows.append([
            i, d["compound_name"], d["field"], d["helix_value"], d["reference_value"],
            "是" if d["exact_equal"] else "否", "是" if d["semantic_equal"] else "否",
            d["difference_kind"], d["attribution_5class"] or "（非五类错误）",
            d["attribution_label_cn"], d["reason"], d["source_evidence_location"],
        ])
    write_table(ws3, diff_headers, diff_rows,
                widths={1: 7, 2: 12, 3: 32, 4: 38, 5: 38, 6: 10, 7: 10, 8: 30, 9: 34, 10: 24, 11: 52, 12: 72})
    for r_idx in range(2, ws3.max_row + 1):
        if ws3.cell(row=r_idx, column=6).value == "否":
            fill = bad_fill if ws3.cell(row=r_idx, column=9).value not in ("（非五类错误）", None, "") else warn_fill
            for c_idx in range(1, len(diff_headers) + 1):
                ws3.cell(row=r_idx, column=c_idx).fill = fill

    # Sheet 4: 人工审核记录（供负责人填写）
    ws4 = wb.create_sheet("人工审核记录")
    review_headers = ["序号", "化合物编号", "核查维度", "Helix当前核对值", "官方参考值（仅对照）",
                      "核对结论（负责人填写：正确/错误/部分正确/原文未提供）",
                      "正确值（负责人填写）", "问题说明（负责人填写）",
                      "审核人（负责人填写）", "审核日期（负责人填写）"]
    review_rows = []
    review_dims = [
        ("整体记录与链配对", lambda h, o: f"AS={h.get('Antisense_seqence','')}; SS={h.get('Sense_seqence','')}", lambda h, o: f"AS={o.get('Antisense_seqence','')}; SS={o.get('Sense_seqence','')}"),
        ("正义链化学修饰（原文/类型/作用域/位置）", lambda h, o: f"原文={h.get('Modifications_sense_strand','')}\n类型={h.get('Modification_Types_Sense_strand','')}\n位置={h.get('position_Sense_strand','')} 作用域={h.get('Modification_locations_Sense_strand','')}", lambda h, o: f"原文={o.get('Modifications_sense_strand','')}\n类型={o.get('Modification_Types_Sense_strand','')}\n位置={o.get('position_Sense_strand','')} 作用域={o.get('Modification_locations_Sense_strand','')}"),
        ("反义链修饰与 3'→5' 反向书写", lambda h, o: f"AS_mod={h.get('Modifications_AntiSense_strand','')}\n3_5={h.get('Modifications_AntiSense_strand_3_5','')}", lambda h, o: f"AS_mod={o.get('Modifications_AntiSense_strand','')}\n3_5={o.get('Modifications_AntiSense_strand_3_5','')}"),
        ("靶基因 Target_Gene", lambda h, o: h.get("Target_Gene", ""), lambda h, o: o.get("Target_Gene", "")),
        ("实验条件与抑制率", lambda h, o: f"{h.get('Cell_Type','')}, {h.get('Concentration','')}, {h.get('Time_of_administration','')}, {h.get('Inhibition','')}", lambda h, o: f"{o.get('Cell_Type','')}, {o.get('Concentration','')}, {o.get('Time_of_administration','')}, {o.get('Inhibition','')}"),
        ("标题 Title", lambda h, o: h.get("Title", ""), lambda h, o: o.get("Title", "")),
    ]
    ref_by_key = {(r.get("The_name_of_double_helix") or ""): r for r in reference_rows}
    seq_idx = 0
    for h in helix_rows:
        name = h.get("The_name_of_double_helix", "")
        o = ref_by_key.get(name, {})
        for dim_name, hf, of in review_dims:
            seq_idx += 1
            review_rows.append([seq_idx, name, dim_name, hf(h, o), of(h, o), "", "", "", "", ""])
    write_table(ws4, review_headers, review_rows,
                widths={1: 7, 2: 12, 3: 30, 4: 56, 5: 56, 6: 34, 7: 34, 8: 34, 9: 20, 10: 20})
    input_fill = PatternFill("solid", fgColor="FFFDE7")
    for r_idx in range(2, ws4.max_row + 1):
        for c_idx in range(6, 11):
            ws4.cell(row=r_idx, column=c_idx).fill = input_fill

    # Sheet 5: 指标与口径说明
    ws5 = wb.create_sheet("指标与口径说明")
    m_after = eval_report_after["metrics"]
    m_before = (eval_report_before or {}).get("metrics") or {}
    metric_names_cn = {
        "base_sequence_exact_match_rate": "纯碱基序列完全匹配率",
        "strand_role_accuracy": "链角色正确率",
        "modification_notation_preservation_rate": "化学修饰原文保留率",
        "modification_category_accuracy": "修饰类别准确率",
        "modification_position_accuracy": "修饰位置准确率",
        "experiment_condition_accuracy": "实验条件准确率",
        "sequence_experiment_linkage_accuracy": "序列与实验关联准确率",
        "field_completeness_rate": "字段完整率（26 列全部参考非空格）",
        "full_scientific_record_match_rate": "完整科研记录匹配率",
    }
    m_rows = []
    for k, cn in metric_names_cn.items():
        if k not in m_after:
            continue
        ma = m_after[k]
        mb = m_before.get(k, {})
        bv = f"{mb.get('value')} ({mb.get('numerator')}/{mb.get('denominator')})" if mb else "未提供"
        m_rows.append([cn, bv, f"{ma.get('value')} ({ma.get('numerator')}/{ma.get('denominator')})", ma.get("definition", "")])
    for pk, pcn in (("record_precision", "记录级精确率 Precision（分子：一对一完整匹配记录数；分母：Helix 导出记录数）"),
                    ("record_recall", "记录级召回率 Recall（分子：一对一完整匹配记录数；分母：参考记录数）"),
                    ("record_f1", "记录级 F1（2PR/(P+R)，无有效分母时不可估计）")):
        if pk in m_after:
            ma = m_after[pk]
            mb_f = m_before.get(pk)
            bv_f = (f"{mb_f.get('value')} ({mb_f.get('numerator')}/{mb_f.get('denominator')})"
                    if mb_f else "—（前次报告未计算该新指标）")
            m_rows.append([pcn, bv_f, f"{ma.get('value')} ({ma.get('numerator')}/{ma.get('denominator')})", ma.get("definition", "")])

    def _fmt_num4(v: Any) -> str:
        return f"{v:.4f}" if isinstance(v, (int, float)) else str(v)

    s_a = eval_report_after["summary"]
    s_b = (eval_report_before or {}).get("summary", {})
    verb_b = m_before.get("experiment_condition_accuracy", {}).get("verbatim_all_conditions_match_rate") or {}
    verb_a = m_after["experiment_condition_accuracy"]["verbatim_all_conditions_match_rate"]
    st26_b = m_before.get("full_scientific_record_match_rate", {}).get("strict_all_26_columns_verbatim_match") or {}
    st26_a = m_after["full_scientific_record_match_rate"]["strict_all_26_columns_verbatim_match"]
    cell_b_txt = (f"{s_b['exact_equal_field_cells']}/{s_b['total_compared_field_cells']} = {_fmt_num4(s_b['exact_equal_field_cell_rate'])}"
                  if s_b.get("total_compared_field_cells") else "—（前次报告未计算）")
    verb_b_txt = (f"{verb_b.get('value')} ({verb_b.get('numerator')}/{verb_b.get('denominator')})"
                  if verb_b else "—（前次报告未计算）")
    st26_b_txt = (f"{st26_b.get('value')} ({st26_b.get('numerator')}/{st26_b.get('denominator')})"
                  if st26_b else "—（前次报告未计算）")
    extra_b_txt = (f"{s_b.get('extra_error_record_count')} / {s_b.get('missing_reference_record_count')} / {s_b.get('duplicate_excess_record_count')}"
                   if s_b.get("extra_error_record_count") is not None else "—（前次报告未计算）")
    extra_notes = [
        ["26 列逐字完全一致单元格占比", cell_b_txt, f"{s_a.get('exact_equal_field_cells')}/{s_a.get('total_compared_field_cells')} = {_fmt_num4(s_a.get('exact_equal_field_cell_rate'))}", "官方含数据库自编流水号等外部注释字段，逐字口径会拉低该比例，故必须结合差异归因阅读"],
        ["原文提供字段完整率", f"{m_before.get('field_completeness_rate', {}).get('source_provided_field_completeness_rate', {}).get('value', '')}", f"{m_after['field_completeness_rate']['source_provided_field_completeness_rate']['value']} ({m_after['field_completeness_rate']['source_provided_field_completeness_rate']['numerator']}/{m_after['field_completeness_rate']['source_provided_field_completeness_rate']['denominator']})", f"仅统计专利原文明确提供的 {len(SOURCE_PROVIDED_CORE_FIELDS)} 个核心科研字段中参考非空单元格，不惩罚原文未提供的外部注释字段"],
        ["实验条件逐字完全一致率（严格）", verb_b_txt, f"{verb_a.get('value')} ({verb_a.get('numerator')}/{verb_a.get('denominator')})", "严格字符串口径下 HeLa/Hela 与 88/88.0 不相等；语义口径单独列出"],
        ["26 列全列逐字完全一致记录占比", st26_b_txt, f"{st26_a.get('value')} ({st26_a.get('numerator')}/{st26_a.get('denominator')})", "受 4 个原文未提供字段与格式变体影响，严格 26 列逐字一致单独列示，不以语义口径冒充"],
        ["额外错误记录数 / 缺失参考记录数 / 重复多余记录数", extra_b_txt, f"{s_a.get('extra_error_record_count')} / {s_a.get('missing_reference_record_count')} / {s_a.get('duplicate_excess_record_count')}", "记录级集合核对：额外记录导致 Precision/F1 下降并在此显式计数，绝不静默覆盖或并入完整匹配分子"],
    ]
    write_table(ws5, ["指标/事项", "整改前数值", "整改后数值", "口径与说明"], m_rows + extra_notes,
                widths={1: 34, 2: 30, 3: 30, 4: 80})

    # 边界与复核声明（追加到 Sheet 5 末尾，全部文本格式）
    s_after = eval_report_after["summary"]
    notes = [
        ["五类归因汇总（整改后）", json_dump(s_after["five_category_counts"]), f"等价格式变体 {s_after['format_equivalent_variant_cells']} 格（不计为提取错误）", "五类：原文提供但遗漏/系统提取错误/跨实体关联错误/原文未提供/尚无法可靠解析"],
        ["整改前五类归因汇总", json_dump(s_b.get("five_category_counts", {})), f"整改后原文提供但遗漏 {s_after['five_category_counts'].get('source_provided_but_system_omitted', 0)} 格", f"整改前 {s_b.get('five_category_counts', {}).get('source_provided_but_system_omitted', '—')} 格属于原文提供但系统遗漏"],
        ["官方参考数据使用边界", "官方 CMsiRNAdb 数据仅用于对照评测与本工作簿参考列", "未回填到 Helix 提取/配对/导出结果", "Helix 配对与修饰来自 PDF 原件表2图像 OCR + 专利文本证据"],
        ["复核性质声明", review_meta.get("note", "开发 Agent 对照原件模拟复核流程，非独立人工金标准"), review_meta.get("reviewer", ""), "独立人工金标准须由负责人实际核对并填写“人工审核记录”表后确认"],
    ]
    for row in notes:
        r_idx = ws5.max_row + 1
        ws5.append([str(x) for x in row])
        for c_idx in range(1, 5):
            cell = ws5.cell(row=r_idx, column=c_idx)
            cell.value = str(cell.value if cell.value is not None else "")
            cell.number_format = "@"
            cell.data_type = "s"
            cell.alignment = wrap_align

    wb.save(str(out))
    # 读回校验：所有单元格 number_format='@'；所有非空单元格 data_type='s' 且字符串值逐字不变
    check = load_workbook(str(out))
    sheet_names = check.sheetnames
    text_cell_check = True
    nonempty_checked = 0
    for sname, expected in (("Helix提取结果", helix_rows), ("官方参考数据", reference_rows)):
        s = check[sname]
        for r_off, row_vals in enumerate(expected, start=2):
            for c_off, col in enumerate(CMSIRNADB_COLUMNS, start=1):
                cell = s.cell(row=r_off, column=c_off)
                exp_str = str(row_vals.get(col, "") or "")
                if cell.number_format != "@":
                    text_cell_check = False
                if exp_str:
                    nonempty_checked += 1
                    if cell.data_type != "s" or cell.value != exp_str:
                        text_cell_check = False
                elif cell.value not in (None, ""):
                    text_cell_check = False
    check.close()
    return {
        "path": str(out.resolve()),
        "sheets": sheet_names,
        "helix_rows": len(helix_rows),
        "reference_rows": len(reference_rows),
        "field_diff_rows_written": len(diff_rows),
        "field_non_exact_rows": sum(1 for d in diffs if not d["exact_equal"]),
        "total_compared_cells": int(eval_report_after.get("summary", {}).get("total_compared_field_cells") or 0),
        "human_review_blank_rows": len(review_rows),
        "all_data_cells_text_format": text_cell_check,
        "nonempty_text_cells_verified": nonempty_checked,
        "sha256": sha256_text(out.read_bytes()),
    }
