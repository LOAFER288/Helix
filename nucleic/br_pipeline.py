"""BR-3/BR-4 分层专利提取流水线（确定性优先，辅助来源显式登记，不绕过证据闸门）。

组成：
1. 复用 v0.7.3 `extract_patent` 原生/局部 OCR 路径，保持历史行为不回退；
2. 新增出版方描述文本层表格解析（仅用于扫描 PDF 的辅助证据，登记 URL/HTML SHA-256 与可重放原文）；
3. 新增分层页面分类与两阶段候选页筛查（含整页扫描图识别与多尺度 OCR 复核接口）；
4. 新增候选序列—实验关联辅助核验（仅作为候选评分与审核提示，不替代 confirmed 关系证据）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from nucleic.db import sha256_text, utc_now
from nucleic.description_html import DESCRIPTION_PARSER_VERSION, parse_description_tables
from nucleic.page_pipeline import (PIPELINE_VERSION, classify_pdf_pages,
                                   multiscale_sequence_recheck, select_candidate_pages)

BR_PIPELINE_VERSION = "br-pipeline-v0.8.0"
_SEQ_ID_RE = re.compile(r"SEQ\s*ID\s*NO\s*:?\s*(\d+)", re.I)
_SEQ_CELL_RE = re.compile(r"(?:5[\'′]\s*-?\s*)?([ACGUTNacgutnmfsd+*()\[\]0-9\-/ ]{15,90})(?:\s*-?\s*3[\'′])?")
_PLAIN_BASE_RE = re.compile(r"[ACGUTN]{15,}")
_NUM_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?\s*(?:%|nM|uM|μM|mM|h|hr|min|d|days?)?$", re.I)


def _clean_seq_cell(cell: str) -> tuple[str | None, int | None]:
    """从描述表单元格中提取序列与 SEQ ID NO；只做确定性剥离，不猜测或纠错碱基。"""
    seq_match = _SEQ_CELL_RE.search(cell)
    if not seq_match:
        return None, None
    raw = seq_match.group(1)
    core = re.sub(r"[\s\u00a0]", "", raw)
    core = re.sub(r"-?3$", "", core)
    if not _PLAIN_BASE_RE.search(re.sub(r"[^ACGUTN]", "", core.upper())):
        return None, None
    m = _SEQ_ID_RE.search(cell)
    return core, (int(m.group(1)) if m else None)


def extract_description_sequence_entries(html_text: str) -> list[dict[str, Any]]:
    """从描述节表格与相邻 SEQ ID 行提取候选序列（不按单篇专利硬编码）。"""
    parsed = parse_description_tables(html_text)
    entries: list[dict[str, Any]] = []
    for table in parsed["tables"]:
        pending_seq_id: int | None = None
        for row in table["rows"]:
            for cell in row:
                m = _SEQ_ID_RE.search(cell)
                if m and len(cell) < 40:
                    pending_seq_id = int(m.group(1))
                    continue
                seq, sid = _clean_seq_cell(cell)
                if seq:
                    entries.append({
                        "sequence": seq, "seq_id_no": sid or pending_seq_id,
                        "table_id": table["table_id"], "row_text": " | ".join(row),
                        "extraction_method": "publisher_html_table",
                        "parser_version": DESCRIPTION_PARSER_VERSION,
                    })
                    pending_seq_id = None
    return entries


def extract_description_readout_entries(html_text: str) -> list[dict[str, Any]]:
    """从描述节中检测通用敲低/抑制率读数表（表头含抑制/敲低/remaining/IC50）。"""
    parsed = parse_description_tables(html_text)
    out: list[dict[str, Any]] = []
    for table in parsed["tables"]:
        rows = table["rows"]
        if len(rows) < 2:
            continue
        header = " ".join(rows[0]).lower()
        if not any(k in header for k in ("inhibition", "knockdown", "remaining", "ic50", "抑制", "剩余", "表达")):
            continue
        numeric_rows = 0
        for row in rows[1:]:
            if sum(1 for c in row if _NUM_RE.fullmatch(c.strip())) >= 2:
                numeric_rows += 1
        if numeric_rows < 2:
            continue
        out.append({"table": table, "numeric_rows": numeric_rows,
                    "extraction_method": "publisher_html_table",
                    "parser_version": DESCRIPTION_PARSER_VERSION})
    return out


def run_br_extraction(store: Any, *, pdf_path: str | Path,
                      html_aux_path: str | Path | None = None,
                      profile: dict[str, Any] | None = None,
                      use_ocr: bool = False, ocr_budget_pages: int = 0,
                      ingest_description: bool = False,
                      max_description_sequences: int = 2000,
                      mode: str = "hybrid") -> dict[str, Any]:
    """执行 BR 分层提取，返回 v0.7.3 兼容候选包 + BR 诊断与辅助候选。"""
    from nucleic.extraction import extract_patent
    from nucleic.profiles import make_profile

    prof = profile or make_profile("full_experiment")
    if use_ocr:
        prof = dict(prof)
        prof["use_local_ocr"] = True
    base = extract_patent(
        store, pdf_path=pdf_path, profile=prof,
        publisher_html_path=str(html_aux_path) if html_aux_path else None,
        mode=mode)
    classification = classify_pdf_pages(pdf_path)
    selection = select_candidate_pages(classification, max_pages=max(1, ocr_budget_pages)) if ocr_budget_pages else None
    desc_entries: list[dict[str, Any]] = []
    desc_readouts: list[dict[str, Any]] = []
    html_sha = None
    if html_aux_path and Path(html_aux_path).exists():
        html = Path(html_aux_path).read_text(encoding="utf-8", errors="replace")
        html_sha = sha256_text(html)
        desc_entries = extract_description_sequence_entries(html)
        desc_readouts = extract_description_readout_entries(html)
    ingest_stats = None
    if ingest_description and html_aux_path and Path(html_aux_path).exists():
        from nucleic.br_description_ingest import ingest_description_sequences
        ingest_stats = ingest_description_sequences(
            store, base, html_aux_path=html_aux_path,
            max_sequences=max_description_sequences)
    base["br_pipeline"] = {
        "pipeline_version": BR_PIPELINE_VERSION,
        "page_pipeline_version": PIPELINE_VERSION,
        "description_parser_version": DESCRIPTION_PARSER_VERSION,
        "page_classification": {k: v for k, v in classification.items() if k != "page_details"},
        "selected_ocr_pages": selection,
        "description_html_sha256": html_sha,
        "description_sequence_entries": desc_entries,
        "description_readout_tables": [{"table_id": r["table"]["table_id"],
                                        "numeric_rows": r["numeric_rows"]} for r in desc_readouts],
        "description_ingest": ingest_stats,
        "ocr_multiscale_recheck_available": True,
        "policy": "辅助候选不绕过证据闸门；不自动纠错 OCR 序列；不混入官方参考库答案",
        "created_at": utc_now(),
    }
    return base


def br_candidate_diagnostics(bundle: dict[str, Any]) -> dict[str, Any]:
    """汇总 BR 增量诊断（与 v0.7.3 基线可比）。"""
    br = bundle.get("br_pipeline") or {}
    return {
        "pipeline_version": br.get("pipeline_version"),
        "base_sequences": len(bundle.get("sequences") or []),
        "base_measurements": len(bundle.get("measurements") or []),
        "description_sequence_entries": len(br.get("description_sequence_entries") or []),
        "description_readout_tables": len(br.get("description_readout_tables") or []),
        "page_types": br.get("page_classification", {}).get("page_types") or {},
        "selected_ocr_pages": (br.get("selected_ocr_pages") or {}).get("candidate_count", 0),
    }


__all__ = ["BR_PIPELINE_VERSION", "run_br_extraction", "br_candidate_diagnostics",
           "extract_description_sequence_entries", "extract_description_readout_entries",
           "classify_pdf_pages", "select_candidate_pages", "multiscale_sequence_recheck"]
