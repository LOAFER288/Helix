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
    "strand_role", "raw_sequence", "normalized_sequence", "raw_mod_notation",
    "effective_mod_notation", "modification_summary", "target_gene", "transcript_accession",
    "cell_line", "concentration_raw", "time_raw", "assay_method", "metric_type",
    "raw_value", "raw_unit", "effective_raw_value", "effective_raw_unit", "numeric_value",
    "revision_no", "qc_grade", "review_status", "evidence_key", "physical_page",
    "source_version_sha256",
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

    anti = pick("Antisense_seqence", "antisense_sequence",
                "normalized_sequence", "raw_sequence") if (
        rec.get("strand_role") in (None, "", "antisense", "unknown")) else pick(
        "Antisense_seqence", "antisense_sequence", "normalized_sequence")
    sense = pick("Sense_seqence", "sense_sequence")
    anti_mod = pick("Modifications_AntiSense_strand", "effective_mod_notation",
                    "antisense_mod_notation", "raw_mod_notation")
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
        "Modifications_sense_strand": pick("Modifications_sense_strand", "sense_mod_notation"),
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


def build_cm_sirnadb_rows(store) -> list[dict[str, str]]:
    """从结构化库组装成对双链的 CMsiRNAdb 风格行（仅已审核且抑制率语义明确的数据）。"""
    from nucleic.db import connect
    with connect(store.path) as conn:
        pairs = conn.execute("""
            SELECT cr.id AS rev_id, c.source_compound_id, p.publication_number, p.title,
                   COALESCE(NULLIF(sa.normalized_sequence,''), sa.raw_sequence) AS anti_seq,
                   COALESCE(NULLIF(sa.effective_mod_notation,''), sa.raw_mod_notation) AS anti_mod,
                   COALESCE(NULLIF(ss.normalized_sequence,''), ss.raw_sequence) AS sense_seq,
                   COALESCE(NULLIF(ss.effective_mod_notation,''), ss.raw_mod_notation) AS sense_mod,
                   cr.status, g.symbol AS target_gene, t.accession AS transcript_accession,
                   e.cell_line_raw, e.concentration_raw, e.time_raw,
                   COALESCE(NULLIF(m.effective_raw_value,''), m.raw_value) AS raw_value,
                   COALESCE(NULLIF(m.effective_raw_unit,''), m.raw_unit) AS raw_unit,
                   m.metric_type, m.sd
                   , ROW_NUMBER() OVER (PARTITION BY e.id ORDER BY m.id) AS rn
            FROM compound_revision cr
            JOIN compound c ON c.id = cr.compound_id
            LEFT JOIN patent_publication p ON p.id = c.publication_id
            JOIN strand sa ON sa.compound_revision_id = cr.id AND sa.role='antisense'
            LEFT JOIN strand ss ON ss.compound_revision_id = cr.id AND ss.role='sense'
            LEFT JOIN experiment e ON e.compound_revision_id = cr.id
            LEFT JOIN gene g ON g.id = e.gene_id
            LEFT JOIN transcript t ON t.id = e.transcript_id
            LEFT JOIN measurement m ON m.experiment_id = e.id AND m.metric_type='silencing_percent'
            WHERE cr.status IN ('approved','published')
              AND cr.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2
                                    WHERE cr2.compound_id = cr.compound_id)
            ORDER BY cr.id, e.id, m.id
        """).fetchall()
    out: list[dict[str, str]] = []
    for r in pairs:
        rec = {k: v for k, v in dict(r).items() if k != "rn"}
        out.append(to_cm_sirnadb_row({
            "ID": f"{rec['publication_number'] or 'UNKNOWN'}-{rec['source_compound_id'] or rec['rev_id']}",
            "patent_ID": rec["publication_number"] or "",
            "Title": rec["title"] or "",
            "The_name_of_double_helix": rec["source_compound_id"] or "",
            "Antisense_seqence": rec["anti_seq"] or "",
            "Sense_seqence": rec["sense_seq"] or "",
            "Modifications_AntiSense_strand": rec["anti_mod"] or "",
            "Modifications_sense_strand": rec["sense_mod"] or "",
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
            SELECT m.*, e.compound_revision_id, e.cell_line_raw, e.concentration_raw, e.time_raw,
                   e.assay_method_raw, g.symbol AS target_gene
            FROM measurement m
            JOIN experiment e ON e.id = m.experiment_id
            JOIN compound_revision cr ON cr.id = e.compound_revision_id
            LEFT JOIN gene g ON g.id = e.gene_id
            WHERE cr.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2
                                    WHERE cr2.compound_id = cr.compound_id)
            ORDER BY m.id
        """)]
        qc_open = [dict(r) for r in conn.execute("SELECT * FROM qc_issue WHERE status='open'")]
        review = [dict(r) for r in conn.execute("SELECT * FROM review_event ORDER BY id")]
        evidence = [dict(r) for r in conn.execute("SELECT * FROM evidence ORDER BY id")]
        releases = [dict(r) for r in conn.execute("SELECT * FROM release ORDER BY id")]
    rows: list[dict[str, Any]] = []
    if kind in ("raw", "normalized", "approved", "training", "exceptions"):
        status_filter = {
            "raw": None, "normalized": None, "approved": "approved",
            "training": "approved", "exceptions": None,
        }[kind]
        rev_by_id = {r["compound_revision_id"]: r for r in measurements}
        for s in strands:
            status = s["revision_status"]
            if kind in ("approved", "training") and status not in ("approved", "published"):
                continue
            meas = rev_by_id.get(s["compound_revision_id"])
            has_blocker = any(q["entity_type"] == "strand" and q["entity_id"] == s["id"]
                              and q["severity"] == "blocker" for q in qc_open)
            if kind == "exceptions" and not (has_blocker or status in ("pending_review", "conflict", "rejected")):
                continue
            eff_mod = s.get("effective_mod_notation") or s.get("raw_mod_notation") or ""
            eff_mval = (meas or {}).get("effective_raw_value") or (meas or {}).get("raw_value") or ""
            eff_munit = (meas or {}).get("effective_raw_unit") or (meas or {}).get("raw_unit") or ""
            rows.append({
                "record_id": f"strand:{s['id']}",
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
                "evidence_key": s.get("strand_evidence_key") or "",
                "physical_page": s.get("strand_physical_page") or "",
                "source_version_sha256": "",
            })
        if kind == "training":
            from nucleic.qc import training_admission
            rows = [r for r in rows if training_admission({
                **r,
                "raw_value": r["effective_raw_value"],
                "mod_annotations": bool(r["effective_mod_notation"]),
                "assay_definition": r["assay_method"],
                "review_status": "approved" if r["review_status"] in ("approved", "published") else r["review_status"],
                "evidence_id": r["evidence_key"],
                "qc_grade": r["qc_grade"],
                "numeric_value": r["numeric_value"] if r["numeric_value"] is not None else None,
                "concentration_raw": r["concentration_raw"], "time_raw": r["time_raw"],
                "cell_line_raw": r["cell_line"], "target_gene": r["target_gene"],
                "normalized_sequence": r["normalized_sequence"],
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
    rows = _export_rows(store, kind)
    info = export_rows(rows, format_name=format_name, out_path=out_path, filters=filters)
    with connect(store.path) as conn:
        insert_row(conn, "export_run", {
            "release_id": None, "export_kind": kind, "file_format": format_name,
            "filter_json": json_dump(filters or {}), "row_count": info["row_count"],
            "sha256": info["sha256"], "path_ref": str(out_path), "created_at": utc_now(),
        })
    return info
