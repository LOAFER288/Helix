"""BR-3/BR-4 整页扫描图像 OCR 表格恢复与读数候选入库。

两阶段策略：先由 `page_pipeline.select_candidate_pages` 低成本筛页，再仅对候选页做 150 DPI 整页 OCR；
按 OCR 文本框坐标恢复行列（支持有线/无线表），把多列读数分别建为带字段级证据的测量候选。
严格区分「剩余表达率 remaining」与「抑制率 inhibition」，不合并不同指标，不补 0，不猜条件。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from nucleic.db import json_dump
from nucleic.ocr import OCRClient
from nucleic.page_pipeline import detect_table_row_blocks, reconstruct_rows_from_ocr_lines

SCAN_INGEST_VERSION = "br-scan-ingest-v0.8.0"
_COMPOUND_ID_RE = re.compile(r"^(?:[A-Za-z]{1,5}[-_]?\d+(?:\.\d+)?|D\d+|siRNA[-_]?\d+)$")
_NUMERIC_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_CONC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(nM|uM|μM|mM)", re.I)
_TIME_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(h|hr|hours?|min|d|days?)", re.I)


_HEADER_HINT = re.compile(r"(双链体|名称|化合物|inhibition|remaining|residual|抑制|残留|剩余|nM|IC50|%)", re.I)


def _find_header_rows(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """定位真实表头行范围，跳过页眉/页码等伪多列行。"""
    for i, r in enumerate(rows[:6]):
        txt = " ".join(c["text"] for c in r["cells"])
        if len(r["cells"]) >= 3 and _HEADER_HINT.search(txt):
            end = i
            for j in range(i + 1, min(i + 3, len(rows))):
                nxt = " ".join(c["text"] for c in rows[j]["cells"])
                if _HEADER_HINT.search(nxt) and not _COMPOUND_ID_RE.match(nxt.strip()):
                    end = j
                else:
                    break
            return i, end
    return 0, 0


def _metric_type(header_text: str) -> str:
    low = header_text.lower()
    if "ic50" in low:
        return "ic50_nM"
    if any(k in low for k in ("剩余", "残留", "remaining", "residual")):
        return "remaining_expression_pct"
    if any(k in low for k in ("抑制", "inhibition", "knockdown", "silencing")):
        return "inhibition_pct"
    return "unknown_metric"


def recover_ocr_table_rows(ocr_result: dict[str, Any], *, y_tolerance: float = 5.0) -> dict[str, Any]:
    """从单页 OCR 结果恢复表格块与行列（保留单元格坐标与置信度）。"""
    rows = reconstruct_rows_from_ocr_lines(ocr_result.get("lines") or [], y_tolerance=y_tolerance)
    blocks = detect_table_row_blocks(rows, min_cols=2, min_rows=2)
    return {"rows": rows, "blocks": blocks, "engine": ocr_result.get("engine"),
            "engine_version": ocr_result.get("engine_version"), "dpi": ocr_result.get("dpi")}


def ingest_scan_measurement_tables(store: Any, bundle: dict[str, Any], *, pdf_path: str | Path,
                                   page_numbers: list[int] | None = None, dpi: int = 150,
                                   max_rows_per_page: int = 120) -> dict[str, Any]:
    """对候选扫描页 OCR 并生成带证据的读数候选，追加到 bundle['measurements']。"""
    pdf = Path(pdf_path)
    src_id = int(bundle.get("source_version_id") or 0)
    if not src_id:
        return {"status": "missing_source_version", "measurements_added": 0}
    client = OCRClient(dpi=dpi, timeout_seconds=180)
    pages = sorted({int(p) for p in (page_numbers or []) if p})
    stats = {"ingest_version": SCAN_INGEST_VERSION, "dpi": dpi, "pages_scanned": 0,
             "blocks_found": 0, "measurements_added": 0, "pages": []}
    for pno in pages:
        ocr = client.recognize_pdf_page(pdf, pno)
        stats["pages_scanned"] += 1
        if ocr.get("status") != "ok":
            stats["pages"].append({"page": pno, "status": ocr.get("status"), "error": ocr.get("error")})
            continue
        rec = recover_ocr_table_rows(ocr)
        blocks = rec["blocks"]
        stats["blocks_found"] += len(blocks)
        page_added = 0
        for bidx, block in enumerate(blocks, 1):
            rows = block["rows"]
            table_id = f"ocr_p{pno}_b{bidx}"
            h_start, h_end = _find_header_rows(rows)
            header_rows = rows[h_start:h_end + 1]
            header_text = " ".join(c["text"] for r in header_rows for c in r["cells"])
            metric = _metric_type(header_text)
            conc_m = _CONC_RE.search(header_text)
            time_m = _TIME_RE.search(header_text)
            conc = f"{conc_m.group(1)}{conc_m.group(2).upper()}" if conc_m else None
            tm = f"{time_m.group(1)}{time_m.group(2)}" if time_m else None
            if metric == "unknown_metric":
                continue
            data_rows = rows[h_end + 1:]
            for ridx, row in enumerate(data_rows, h_end + 2):
                if page_added >= max_rows_per_page:
                    break
                cells = row["cells"]
                if not cells:
                    continue
                cid = cells[0]["text"].strip()
                if not _COMPOUND_ID_RE.match(cid):
                    continue
                for cidx, cell in enumerate(cells[1:], 2):
                    val = cell["text"].strip()
                    if not _NUMERIC_RE.match(val):
                        continue
                    # 从对应列的表头（若存在浓度标记）优先取浓度，避免同表多浓度列混淆
                    col_headers = [c["text"] for r in header_rows if len(r["cells"]) >= cidx
                                   for c in [r["cells"][cidx - 1]]]
                    col_conc_m = _CONC_RE.search(" ".join(col_headers))
                    col_conc = f"{col_conc_m.group(1)}{col_conc_m.group(2).upper()}" if col_conc_m else conc
                    raw_row = " | ".join(c["text"] for c in cells)
                    ev_key = store.add_evidence(
                        src_id, raw_text=raw_row, extraction_method="pdf_ocr_table",
                        confidence="ocr_low_confidence", physical_page=pno,
                        table_id=table_id, table_row=ridx, table_col=cidx,
                        bbox_json=json_dump(cell["bbox"]),
                        parser_version=SCAN_INGEST_VERSION,
                    )
                    bundle["measurements"].append({
                        "compound_id": cid, "evidence_key": ev_key,
                        "table_id": table_id, "table_row": ridx, "table_col": cidx,
                        "raw_metric_name": header_text[:160] or metric,
                        "raw_value": val, "raw_unit": "%" if metric.endswith("_pct") else None,
                        "metric_type": metric, "numeric_value": float(val),
                        "concentration_raw": col_conc, "time_raw": tm,
                        "cell_line_raw": None, "target_gene": None, "header": col_headers,
                        "assay_method_raw": None, "delivery_method_raw": None,
                        "footnotes": [], "qc_issues": [], "br_origin": "fullpage_scan_ocr",
                    })
                    page_added += 1
                    stats["measurements_added"] += 1
        stats["pages"].append({"page": pno, "status": "ok", "blocks": len(blocks),
                               "measurements_added": page_added,
                               "nucleotide_hints": len(ocr.get("nucleotide_hints") or [])})
    return stats
