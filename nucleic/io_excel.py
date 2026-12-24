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
        # 官方样例逐行核对：该列是反义链修饰记法的 3'→5' 反向书写，不是互补链
        "Modifications_AntiSense_strand_3_5": pick("Modifications_AntiSense_strand_3_5")
        or (anti_mod[::-1] if anti_mod else anti[::-1]),
    }


def build_cm_sirnadb_rows(store, *, kind: str = "approved") -> list[dict[str, str]]:
    """组装 CMsiRNAdb 风格正式行。

    粒度：一条反义链 × 一条有效测量（保留同一化合物的全部浓度/细胞/时间/方法/重复读数）。
    双链配对仅在存在已确认的 duplex_pair 关系（含证据）时填充 Sense_seqence；
    未知链类型与无证据配对绝不猜测。正式导出只接纳通过证据闸门的修订。
    """
    from nucleic.db import connect
    from nucleic.evidence_gate import gate_revisions_for_export
    allowed_revs, _ = gate_revisions_for_export(store, kind)
    if not allowed_revs:
        return []
    with connect(store.path) as conn:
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
        out.append(to_cm_sirnadb_row({
            "ID": f"{rec['publication_number'] or 'UNKNOWN'}-{rec['source_compound_id'] or rec['rev_id']}",
            "patent_ID": rec["publication_number"] or "",
            "Title": rec["title"] or "",
            "The_name_of_double_helix": rec["source_compound_id"] or "",
            "strand_role": "antisense",
            "Antisense_seqence": rec["seq"] or "",
            "Sense_seqence": sense_seq,
            "Modifications_AntiSense_strand": rec["mod"] or "",
            "Modifications_sense_strand": sense_mod,
            "Target_Gene": rec["target_gene"] or "",
            "Accession_number": rec["transcript_accession"] or "",
            "Cell_Type": rec["cell_line_raw"] or "",
            "Concentration": rec["concentration_raw"] or "",
            "Time_of_administration": rec["time_raw"] or "",
            "Inhibition": rec["raw_value"] or "",
            "SD": rec["sd"] if rec["sd"] is not None else "",
            "metric_type": rec["metric_type"] or "",
        }))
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


def _export_rows(store, kind: str) -> list[dict[str, Any]]:
    """从结构化库组装六类导出所需的行（只读）。"""
    from nucleic.db import connect
    with connect(store.path) as conn:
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
    from nucleic.evidence_gate import gate_revisions_for_export
    allowed_revs, _ = gate_revisions_for_export(store, kind)
    rows: list[dict[str, Any]] = []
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
            if kind in ("approved", "training") and (status not in ("approved", "published")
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
                      format_name: str = "helix_generic", filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """六类导出统一入口，同时登记 export_run。"""
    from nucleic.db import connect, insert_row
    # CMsiRNAdb 官方格式必须按已核实双链配对组装，不经通用逐链行直接映射，避免 sense/antisense 错配与重复计数
    rows = build_cm_sirnadb_rows(store, kind=kind) if format_name == "cm_sirnadb_tsv" else _export_rows(store, kind)
    info = export_rows(rows, format_name=format_name, out_path=out_path, filters=filters)
    with connect(store.path) as conn:
        insert_row(conn, "export_run", {
            "release_id": None, "export_kind": kind, "file_format": format_name,
            "filter_json": json_dump(filters or {}), "row_count": info["row_count"],
            "sha256": info["sha256"], "path_ref": str(out_path), "created_at": utc_now(),
        })
    return info
