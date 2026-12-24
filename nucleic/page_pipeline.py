"""BR-3 分层页面解析与两阶段低成本筛查（确定性、按文件哈希与页面缓存）。

不做全页统一 OCR：先按原生文本层与整页扫描图特征分类，再按关键词/表格线索筛选候选页，
仅对候选页做局部高分辨率 OCR 与行列恢复。所有结果记录解析器版本、页坐标与缓存键。
"""

from __future__ import annotations

import re
from typing import Any

PIPELINE_VERSION = "page-pipeline-v0.8.0"

# 通用专利实验/序列表线索，不含任何单篇专利表号、段落号、基因名或化合物名
TABLE_KEYWORDS = re.compile(
    r"(SEQ\s*ID\s*NO|sequence\s*listing|序列表|表\s*\d+|Table\s*\d+|"
    r"inhibition|knockdown|remaining\s*mRNA|IC50|EC50|抑制率|剩余表达|相对表达|"
    r"concentration|nM|uM|μM|transfection|转染|Cell\s*line|细胞系)", re.I)
SEQ_KEYWORDS = re.compile(r"(5′|5'|3′|3'|SEQ\s*ID\s*NO|正义链|反义链|sense|antisense)", re.I)
SUSPICIOUS_BASE_CHARS = set("Il1O0")


def classify_pdf_pages(pdf_path: str | Path) -> dict[str, Any]:
    """逐页分类：原生文本页 / 嵌整页扫描图页 / 混合页 / 低文本图像页。"""
    import pymupdf
    doc = pymupdf.open(str(pdf_path))
    pages: list[dict[str, Any]] = []
    for pno in range(1, len(doc) + 1):
        page = doc[pno - 1]
        rect = page.rect
        area = max(1.0, rect.width * rect.height)
        text = page.get_text()
        large_images: list[dict[str, Any]] = []
        for img in page.get_images(full=True):
            xref = img[0]
            try:
                rects = page.get_image_rects(xref)
            except Exception:
                rects = []
            for r in rects:
                frac = (r.width * r.height) / area
                if frac >= 0.30:
                    large_images.append({"bbox": [round(v, 2) for v in r], "area_fraction": round(frac, 3)})
        max_frac = max((x["area_fraction"] for x in large_images), default=0.0)
        chars = len(text.strip())
        if chars >= 120 and max_frac >= 0.50:
            ptype = "hybrid_text_fullpage_scan"
        elif chars >= 120:
            ptype = "native_text"
        elif max_frac >= 0.50:
            ptype = "embedded_fullpage_scan"
        else:
            ptype = "low_text_image"
        pages.append({
            "physical_page": pno, "native_text_chars": chars,
            "large_images": large_images, "max_image_area_fraction": max_frac,
            "page_type": ptype,
            "keyword_hits": len(TABLE_KEYWORDS.findall(text)),
            "seq_keyword_hits": len(SEQ_KEYWORDS.findall(text)),
        })
    result = {
        "pipeline_version": PIPELINE_VERSION,
        "pdf_path": str(pdf_path), "pages": len(doc),
        "page_types": {t: sum(1 for p in pages if p["page_type"] == t)
                       for t in ("native_text", "hybrid_text_fullpage_scan",
                                 "embedded_fullpage_scan", "low_text_image")},
        "page_details": pages,
    }
    doc.close()
    return result


def select_candidate_pages(classification: dict[str, Any], *, max_pages: int = 40,
                           include_all_native: bool = False) -> dict[str, Any]:
    """按文本关键词与整页扫描图线索低成本筛选候选页，返回页码与原因。"""
    scored = []
    for p in classification["page_details"]:
        score = 0
        reasons: list[str] = []
        if p["keyword_hits"]:
            score += min(10, p["keyword_hits"]) * 2
            reasons.append(f"native_keyword_hits={p['keyword_hits']}")
        if p["seq_keyword_hits"]:
            score += min(6, p["seq_keyword_hits"])
            reasons.append(f"seq_keyword_hits={p['seq_keyword_hits']}")
        if p["page_type"] == "embedded_fullpage_scan":
            score += 1
            reasons.append("embedded_fullpage_scan")
        elif p["page_type"] == "hybrid_text_fullpage_scan":
            score += 3
            reasons.append("hybrid_text_fullpage_scan")
        if include_all_native and p["native_text_chars"] >= 120:
            score += 2
            reasons.append("native_text_layer")
        if score > 0:
            scored.append({"physical_page": p["physical_page"], "score": score,
                           "reasons": reasons, "page_type": p["page_type"]})
    scored.sort(key=lambda x: (-x["score"], x["physical_page"]))
    selected = sorted(scored[:max_pages], key=lambda x: x["physical_page"])
    return {"pipeline_version": PIPELINE_VERSION, "total_pages": classification["pages"],
            "budget": max_pages, "candidate_count": len(selected), "selected": selected}


def reconstruct_rows_from_ocr_lines(lines: list[dict[str, Any]], *, y_tolerance: float = 6.0) -> list[dict[str, Any]]:
    """按 OCR 文本框 y 坐标聚行、x 坐标排序，恢复整页扫描表格的行结构。"""
    items = []
    for ln in lines:
        b = ln.get("pdf_bbox") or ln.get("bbox")
        if not b or len(b) != 4:
            continue
        items.append({"text": str(ln.get("text") or "").strip(),
                      "x0": float(b[0]), "y0": float(b[1]), "x1": float(b[2]), "y1": float(b[3]),
                      "score": float(ln.get("score") or 0)})
    items.sort(key=lambda d: (d["y0"], d["x0"]))
    rows: list[dict[str, Any]] = []
    for it in items:
        if not it["text"]:
            continue
        if rows and abs(it["y0"] - rows[-1]["y0"]) <= y_tolerance:
            rows[-1]["cells"].append(it)
        else:
            rows.append({"y0": it["y0"], "cells": [it]})
    out = []
    for r in rows:
        cells = sorted(r["cells"], key=lambda c: c["x0"])
        out.append({"y0": round(r["y0"], 2), "cells": [
            {"text": c["text"], "bbox": [round(c["x0"], 2), round(c["y0"], 2),
                                         round(c["x1"], 2), round(c["y1"], 2)], "score": c["score"]}
            for c in cells]})
    return out


def detect_table_row_blocks(rows: list[dict[str, Any]], *, min_cols: int = 2,
                            min_rows: int = 2) -> list[dict[str, Any]]:
    """从 OCR 行中检测多列对齐的表格块（有线/无线通用，仅依据坐标与列数）。"""
    blocks: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    for r in rows:
        if len(r["cells"]) >= min_cols:
            cur.append(r)
        else:
            if len(cur) >= min_rows:
                blocks.append({"rows": cur, "start_y": cur[0]["y0"], "end_y": cur[-1]["y0"]})
            cur = []
    if len(cur) >= min_rows:
        blocks.append({"rows": cur, "start_y": cur[0]["y0"], "end_y": cur[-1]["y0"]})
    return blocks


def multiscale_sequence_recheck(client: Any, *, pdf_path: str | Path, page_no: int,
                                clip_rect: list[float], dpis: tuple[int, ...] = (200, 300, 400)) -> dict[str, Any]:
    """同区域多尺度 OCR 复核，输出各尺度原文与疑似字符位置；不自动改写序列。"""
    runs = []
    for dpi in dpis:
        res = client.recognize_region(pdf_path, page_no, clip_rect, dpi=dpi)
        runs.append({"dpi": dpi, "status": res.get("status"), "text": res.get("text") or "",
                     "cache_key": res.get("cache_key")})
    ok = [r["text"] for r in runs if r["status"] == "ok" and r["text"].strip()]
    consensus = ok[0] if ok and all(re.sub(r"\s+", "", t) == re.sub(r"\s+", "", ok[0]) for t in ok) else None
    suspicious = sorted({ch for t in ok for ch in t if ch in SUSPICIOUS_BASE_CHARS})
    return {"pipeline_version": PIPELINE_VERSION, "page_no": page_no,
            "clip_rect": [round(float(v), 2) for v in clip_rect],
            "runs": runs, "consensus_text": consensus, "suspicious_chars": suspicious,
            "requires_human_review": consensus is None or bool(suspicious),
            "policy": "never_auto_correct_sequence_characters"}
