"""B2：分层专利文档解析。

层级：
1. 直接读取 PDF 文本层 + 结构化序列表（ST.25 / ST.26 XML）；
2. 版面/表格识别与局部 OCR 接口（默认无 OCR 引擎时仅标记低置信度，不输出可信数据）；
3. 复杂语义与关系提取留出接口（本阶段不调用真实 LLM）。

支持中英文专利；输出统一携带物理页码、印刷页码、bbox、提取方法和置信度。
"""

from __future__ import annotations

import csv
import html as html_mod
import json
from html.parser import HTMLParser
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

from nucleic import PARSER_VERSION

try:
    import pymupdf
except ImportError:  # pragma: no cover - 环境缺依赖时给出清晰错误
    pymupdf = None


class DocumentParseError(Exception):
    pass


def _require_pymupdf() -> None:
    if pymupdf is None:
        raise DocumentParseError("PyMuPDF (pymupdf) is required for PDF parsing")


def printed_page_marker(text: str) -> str | None:
    """从页眉页脚提取印刷页码标记，如 'CN 107365771 B | 10'。"""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in reversed(lines[-4:]):
        m = re.search(r"(?:^|\|\s*)(\d{1,4})(?:\s*/\s*\d+)?\s*$", ln)
        if m:
            return m.group(1)
    return None


def inspect_pdf(path: str | Path, *, min_text_chars: int = 80) -> dict[str, Any]:
    """逐页分类：text / mixed / image_only；不做无差别 OCR。"""
    _require_pymupdf()
    doc = pymupdf.open(str(path))
    pages: list[dict[str, Any]] = []
    for i, page in enumerate(doc, start=1):
        text = page.get_text("text") or ""
        chars = len(text.strip())
        images = len(page.get_images(full=True))
        if chars >= min_text_chars:
            cls = "text"
        elif chars > 0:
            cls = "mixed"
        else:
            cls = "image_only"
        pages.append({
            "physical_page": i,
            "printed_page": printed_page_marker(text),
            "char_count": chars,
            "image_count": images,
            "classification": cls,
            "needs_ocr": cls in ("image_only", "mixed"),
            "confidence": "native" if cls == "text" else ("mixed" if cls == "mixed" else "missing_text"),
        })
    result = {
        "path": str(path), "page_count": len(doc),
        "text_pages": sum(p["classification"] == "text" for p in pages),
        "mixed_pages": sum(p["classification"] == "mixed" for p in pages),
        "image_only_pages": sum(p["classification"] == "image_only" for p in pages),
        "document_type": ("text" if all(p["classification"] == "text" for p in pages)
                          else "scanned" if all(p["classification"] == "image_only" for p in pages)
                          else "mixed"),
        "pages": pages,
        "parser_version": PARSER_VERSION,
    }
    doc.close()
    return result


def _call_ocr_adapter(ocr_adapter: Callable, page: Any, pno: int, path: str | Path) -> Any:
    try:
        return ocr_adapter(page, pno, str(path))
    except TypeError:
        return ocr_adapter(page)


_OCR_TABLE_CAPTION_RE = re.compile(r"(?:^|\n)\s*(?:表|Table)\s*\d+", re.IGNORECASE)
_OCR_CAPTION_LINE_RE = re.compile(r"^\s*(?:表|Table)\s*(\d+)\b", re.IGNORECASE)


def _rows_with_cells_from_ocr_lines(lines: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """把 OCR 行按纵坐标聚成行，并保留每个单元格的物理坐标与行/列身份。"""
    if not lines:
        return []
    items = [l for l in lines if str(l.get("text") or "").strip() and l.get("bbox")]
    if not items:
        return []
    heights = [max(1.0, float(l["bbox"][3]) - float(l["bbox"][1])) for l in items]
    med_h = sorted(heights)[len(heights) // 2]
    items.sort(key=lambda l: ((float(l["bbox"][1]) + float(l["bbox"][3])) / 2.0, float(l["bbox"][0])))
    grouped: list[dict[str, Any]] = []
    for line in items:
        cy = (float(line["bbox"][1]) + float(line["bbox"][3])) / 2.0
        if grouped and abs(cy - grouped[-1]["cy"]) <= med_h * 0.6:
            grouped[-1]["lines"].append(line)
            grouped[-1]["cy"] = sum((float(x["bbox"][1]) + float(x["bbox"][3])) / 2.0
                                    for x in grouped[-1]["lines"]) / len(grouped[-1]["lines"])
        else:
            grouped.append({"cy": cy, "lines": [line]})
    out: list[list[dict[str, Any]]] = []
    for r_idx, g in enumerate(grouped, start=1):
        cells = [
            {"text": str(l["text"]).strip(), "bbox": l["bbox"], "row": r_idx, "col": c_idx,
             "score": l.get("score")}
            for c_idx, l in enumerate(sorted(g["lines"], key=lambda l: float(l["bbox"][0])), start=1)
            if str(l["text"]).strip()
        ]
        if cells:
            out.append(cells)
    return out


def _rows_from_ocr_lines(lines: list[dict[str, Any]]) -> list[list[str]]:
    """把 OCR 行按纵坐标聚成行（保留原有文本框文本，不猜测拆分合并单元格）。"""
    return [[c["text"] for c in row] for row in _rows_with_cells_from_ocr_lines(lines)]


def split_ocr_tables_by_caption(lines: list[dict[str, Any]], *, page_no: int,
                                cache_key: str | None = None) -> list[dict[str, Any]]:
    """单页多张 OCR 表格：按表题纵坐标切分，绝不把整页聚合成单张表。

    返回每个表块的 rows（文本）、cells（含 bbox/行列）、caption、bbox 与 cache_key。
    """
    items = [l for l in (lines or []) if str(l.get("text") or "").strip() and l.get("bbox")]
    if not items:
        return []
    captions = []
    for l in items:
        m = _OCR_CAPTION_LINE_RE.match(str(l.get("text") or "").strip())
        if m:
            captions.append({"no": int(m.group(1)), "y": float(l["bbox"][1]),
                             "text": str(l["text"]).strip(), "bbox": l["bbox"]})
    captions.sort(key=lambda c: c["y"])
    if not captions:
        return []
    tables: list[dict[str, Any]] = []
    for idx, cap in enumerate(captions):
        y0 = cap["y"] - 2.0
        y1 = captions[idx + 1]["y"] - 2.0 if idx + 1 < len(captions) else 1e9
        seg = [l for l in items if y0 <= float(l["bbox"][1]) < y1
               and not _OCR_CAPTION_LINE_RE.match(str(l.get("text") or "").strip())]
        cells = _rows_with_cells_from_ocr_lines(seg)
        rows = [[c["text"] for c in row] for row in cells]
        if len(rows) < 3 or sum(1 for r in rows if len(r) >= 2) < 3:
            continue
        boxes = [c["bbox"] for row in cells for c in row]
        bbox = [min(float(b[0]) for b in boxes), min(float(b[1]) for b in boxes),
                max(float(b[2]) for b in boxes), max(float(b[3]) for b in boxes)]
        tables.append({
            "table_id": f"p{page_no}_ocr_t{idx + 1}", "physical_page": page_no,
            "caption": cap["text"], "caption_no": cap["no"], "bbox": bbox,
            "rows": rows, "cells": cells, "ocr": True,
            "ocr_table_count_in_page": len(captions), "cache_key": cache_key,
        })
    return tables


def _call_region_ocr_adapter(adapter: Callable, page: Any, pno: int, path: str | Path,
                             clip_rect: list[float]) -> Any:
    try:
        return adapter(page, pno, str(path), clip_rect)
    except TypeError:
        return adapter(clip_rect)


def extract_pdf_pages(
    path: str | Path,
    *,
    page_range: tuple[int, int] | None = None,
    ocr_adapter: Callable | None = None,
    include_tables: bool = True,
    region_ocr_adapter: Callable | None = None,
) -> dict[str, Any]:
    """提取选定页文本与原生表格；仅对标记缺文本页按需调用局部 OCR，并标低置信度。

    region_ocr_adapter 不为空时，额外对“表题正下方的嵌入位图表格”做区域局部 OCR 并按
    图像网格线切分单元格（解决文字页中图片表格完全漏提的问题），结果存 page['raster_grids']。
    """
    _require_pymupdf()
    doc = pymupdf.open(str(path))
    total = len(doc)
    start, end = page_range if page_range else (1, total)
    start = max(1, start)
    end = min(total, end)
    if start > end:
        raise DocumentParseError("invalid page range")
    pages: list[dict[str, Any]] = []
    for pno in range(start, end + 1):
        page = doc[pno - 1]
        text = page.get_text("text") or ""
        chars = len(text.strip())
        confidence = "native" if chars >= 80 else ("mixed" if chars > 0 else "missing_text")
        ocr_used = False
        ocr_info: dict[str, Any] | None = None
        if chars < 80 and ocr_adapter is not None:
            raw_ocr = _call_ocr_adapter(ocr_adapter, page, pno, path)
            if isinstance(raw_ocr, dict):
                ocr_text = str(raw_ocr.get("text") or "")
                ocr_info = {k: v for k, v in raw_ocr.items() if k != "text"}
            else:
                ocr_text = raw_ocr or ""
                ocr_info = {}
            if ocr_text.strip():
                text = (text + "\n[OCR_LOW_CONFIDENCE]\n" + ocr_text) if text.strip() else ocr_text
                ocr_used = True
                confidence = "ocr_low_confidence"
        tables: list[dict[str, Any]] = []
        if include_tables and chars >= 80:
            try:
                finder = page.find_tables()
                for tidx, tab in enumerate(finder.tables, start=1):
                    extracted = tab.extract() or []
                    bbox = list(tab.bbox) if tab.bbox else None
                    tables.append({
                        "table_id": f"p{pno}_t{tidx}", "physical_page": pno,
                        "bbox": bbox, "rows": [[c if c is not None else "" for c in row] for row in extracted],
                        "ocr": False,
                    })
            except Exception:  # 版面损坏时保留文本，不伪造表格
                tables = []
        if ocr_used and include_tables and ocr_info and ocr_info.get("lines"):
            # 仅在 OCR 页出现明确表题（表N / Table N）且具备多行多列结构时才生成 OCR 表格候选；
            # 按表题纵坐标切分单页多张表，并保留单元格 bbox、行列身份；其余 OCR 行仅作原始证据。
            if _OCR_TABLE_CAPTION_RE.search(ocr_text or ""):
                tables.extend(split_ocr_tables_by_caption(
                    ocr_info["lines"], page_no=pno, cache_key=ocr_info.get("cache_key")))
        raster_grids: list[dict[str, Any]] = []
        if region_ocr_adapter is not None:
            try:
                from nucleic.image_tables import (build_grid_cells, candidate_table_image_regions,
                                                  detect_grid_from_dark, render_gray_array)
                for r_idx, region in enumerate(candidate_table_image_regions(page, text), start=1):
                    clip = region["bbox"]
                    raw_r = _call_region_ocr_adapter(region_ocr_adapter, page, pno, path, clip)
                    if not isinstance(raw_r, dict) or raw_r.get("status") not in (None, "ok") or not raw_r.get("lines"):
                        continue
                    arr, zoom = render_gray_array(page, clip, dpi=300)
                    dark = arr < 128
                    hys, vxs = detect_grid_from_dark(dark, zoom=zoom, origin_x=clip[0], origin_y=clip[1])
                    if len(hys) < 3 or len(vxs) < 4:
                        continue
                    grid = build_grid_cells(raw_r["lines"], hys, vxs, dark=dark, zoom=zoom,
                                            origin_x=clip[0], origin_y=clip[1])
                    if grid["n_rows"] < 2 or grid["n_cols"] < 3:
                        continue
                    tid = f"p{pno}_raster_t{r_idx}"
                    raster_grids.append({
                        "table_id": tid, "physical_page": pno, "caption": region["caption"],
                        "caption_no": region["caption_no"], "bbox": grid["bbox"],
                        "grid": grid,                         "cache_key": raw_r.get("cache_key"), "clip_bbox": list(clip),
                        "ocr_status": raw_r.get("status"), "ocr_engine": raw_r.get("engine"),
                        "ocr_text": raw_r.get("text") or "",
                        "ocr_lines": raw_r["lines"],
                    })
                    # 标记该原生 find_tables 区域已由图像网格替代，避免把空壳表格误当文本表格解析
            except Exception as exc:  # 区域 OCR 失败不中断原生文本提取，记录原因
                raster_grids.append({"table_id": f"p{pno}_raster_error", "physical_page": pno,
                                     "error": f"{type(exc).__name__}: {exc}", "grid": None})
        pages.append({
            "physical_page": pno, "printed_page": printed_page_marker(text),
            "text": text, "confidence": confidence, "ocr_used": ocr_used,
            "needs_review": confidence != "native", "tables": tables,
            "raster_grids": raster_grids,
            "image_count": len(page.get_images(full=True)),
            "ocr": ocr_info,
        })
    doc.close()
    return {"path": str(path), "page_range": [start, end], "pages": pages,
            "parser_version": PARSER_VERSION}


# ---- ST.25 序列表 ----
_ST25_TAG_RE = re.compile(r"<\s*(210|211|212|213|400)\s*>\s*([^\n<]*)")
_SEQ_LINE_RE = re.compile(r"^\s*([acgtuiryswkmbdhvnx Ψψ/]+(?:\s+[acgtuiryswkmbdhvnx Ψψ/]+)*)\s+(\d+)\s*$", re.I)


def parse_st25(text: str, *, page_resolver: Callable[[int], int] | None = None) -> list[dict[str, Any]]:
    """解析 ST.25 文本序列表（含中文专利 PDF 中内嵌的 <210>/<400> 格式）。"""
    tags: list[tuple[int, str, str]] = []
    for m in _ST25_TAG_RE.finditer(text):
        tags.append((m.start(), m.group(1), m.group(2).strip()))
    if not tags:
        # 纯文本 ST.25 常见写法：SEQ ID NO: 1
        result = []
        for m in re.finditer(r"(?i)SEQ\s*ID\s*NO\s*[:.]?\s*(\d+)\s*[:\s]\s*([AUGCTIRYSWKMBDHVNIX/ ]{10,})", text):
            seq = re.sub(r"\s+", "", m.group(2)).upper()
            result.append({"seq_id_no": int(m.group(1)), "sequence": seq,
                           "moltype": None, "declared_length": len(seq),
                           "raw_block": m.group(0), "offset": m.start()})
        return result
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for idx, (offset, tag, val) in enumerate(tags):
        end = tags[idx + 1][0] if idx + 1 < len(tags) else min(len(text), offset + 500)
        block = text[offset:end].strip()
        if tag == "210":
            if current.get("seq_id_no") is not None:
                entries.append(current)
            try:
                sid = int(re.sub(r"\D", "", val))
            except ValueError:
                sid = None
            current = {"seq_id_no": sid, "declared_length": None, "moltype": None,
                       "organism": None, "sequence": "", "raw_block": "", "offset": offset}
        if current.get("seq_id_no") is None:
            continue
        current["raw_block"] += block + "\n"
        if tag == "211":
            current["declared_length"] = int(re.sub(r"\D", "", val)) if re.search(r"\d", val) else None
        elif tag == "212":
            current["moltype"] = val
        elif tag == "213":
            current["organism"] = val
        elif tag == "400":
            marker = re.match(r"<\s*400\s*>\s*", text[offset:])
            tail = text[offset + (marker.end() if marker else 0):end]
            seq_parts = []
            for ln in tail.splitlines():
                sm = _SEQ_LINE_RE.match(ln.strip())
                if sm:
                    seq_parts.append(re.sub(r"\s+", "", sm.group(1)).upper())
                elif re.fullmatch(r"[AUGCTIRYSWKMBDHVNIX/Ψψ\s]+", ln, re.I) and ln.strip():
                    seq_parts.append(re.sub(r"\s+", "", ln).upper())
            current["sequence"] = "".join(seq_parts)
    if current.get("seq_id_no") is not None:
        entries.append(current)
    for e in entries:
        if page_resolver:
            e["physical_page"] = page_resolver(e["offset"])
    return entries


# ---- ST.26 XML 序列表 ----
def parse_st26_xml(source: str | Path | bytes) -> list[dict[str, Any]]:
    """解析 WIPO ST.26 XML 序列表；拒绝含内部实体声明的 XML。"""
    if isinstance(source, bytes):
        data = source.decode("utf-8-sig")
    elif isinstance(source, Path) or (isinstance(source, str) and Path(source).is_file()):
        data = Path(source).read_text(encoding="utf-8-sig")
    else:
        data = source
    if re.search(r"<!ENTITY\b|<!DOCTYPE[^>]*\[", data, re.I):
        raise DocumentParseError("XML entity/DTD declarations are not allowed")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise DocumentParseError(f"invalid ST.26 XML: {exc}") from exc

    def local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1]

    entries: list[dict[str, Any]] = []
    seq_nodes = [n for n in root.iter() if local(n.tag) == "Sequence"]
    for node in seq_nodes:
        fields: dict[str, Any] = {}
        for child in node.iter():
            name = local(child.tag)
            text = (child.text or "").strip()
            if name == "SequenceID" and text.isdigit():
                fields["seq_id_no"] = int(text)
            elif name == "SequenceLength" and text.isdigit():
                fields["declared_length"] = int(text)
            elif name == "SequenceType":
                fields["moltype"] = text
            elif name == "OrganismName":
                fields["organism"] = text
            elif name in ("SequenceData", "INSDSequence") and text:
                fields["sequence"] = re.sub(r"\s+", "", text).upper()
        if fields.get("seq_id_no") is not None and fields.get("sequence"):
            fields["raw_block"] = ET.tostring(node, encoding="unicode")[:3000]
            entries.append(fields)
    return entries


# ---- Google Patents 等出版方文本层（辅助来源） ----
class _PatentHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.tables: list[list[list[str]]] = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._row: list[str] = []
        self._cell: list[str] = []
        self._text: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        if tag == "meta" and d.get("name"):
            self.meta[d["name"]] = d.get("content") or ""
        if tag in ("script", "style"):
            self._skip += 1
        if tag == "table":
            self._in_table = True
            self.tables.append([])
        elif tag == "tr" and self._in_table:
            self._in_row = True
            self._row = []
        elif tag in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if tag in ("td", "th") and self._in_cell:
            self._in_cell = False
            self._row.append(" ".join("".join(self._cell).split()))
        elif tag == "tr" and self._in_row:
            self._in_row = False
            if self.tables:
                self.tables[-1].append(self._row)
        elif tag == "table":
            self._in_table = False
        elif tag in ("p", "div", "br", "li"):
            self._text.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_cell:
            self._cell.append(data)
        self._text.append(data)


def parse_publisher_html(text: str) -> dict[str, Any]:
    """解析 Google Patents 公开文本层；仅作为辅助来源，需与原件版本一起登记。"""
    parser = _PatentHTMLParser()
    parser.feed(text)
    plain = html_mod.unescape("".join(parser._text))
    plain = re.sub(r"[ \t]+", " ", plain)
    plain = re.sub(r"\n{3,}", "\n\n", plain)
    return {
        "meta": parser.meta,
        "text": plain,
        "tables": [rows for rows in parser.tables if rows],
        "publication_number": parser.meta.get("citation_patent_number") or "",
        "title": parser.meta.get("citation_title") or "",
        "publication_date": parser.meta.get("citation_publication_date") or "",
        "assignee": parser.meta.get("citation_assignee_natural") or "",
        "parser_version": PARSER_VERSION,
    }


# ---- Excel / CSV ----
def parse_tabular(path: str | Path, *, max_rows: int = 200000) -> dict[str, Any]:
    """读取 Excel/CSV，保留工作簿名、表头、合并单元格与行号。"""
    p = Path(path)
    suffix = p.suffix.lower()
    sheets: list[dict[str, Any]] = []
    if suffix == ".csv":
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))[:max_rows]
        if rows:
            sheets.append({"sheet": p.stem, "headers": rows[0], "rows": rows[1:],
                           "merged_cells": [], "source_row_offset": 2})
    elif suffix in (".xlsx", ".xlsm"):
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise DocumentParseError("openpyxl is required for .xlsx import") from exc
        wb = load_workbook(str(p), read_only=False, data_only=True)
        for ws in wb.worksheets:
            values = list(ws.iter_rows(values_only=True))[:max_rows]
            if not values:
                continue
            headers = [str(c) if c is not None else "" for c in values[0]]
            rows = [[str(c) if c is not None else "" for c in row] for row in values[1:]]
            sheets.append({
                "sheet": ws.title, "headers": headers, "rows": rows,
                "merged_cells": [str(rng) for rng in ws.merged_cells.ranges],
                "source_row_offset": 2,
            })
        wb.close()
    else:
        raise DocumentParseError(f"unsupported tabular format: {suffix}")
    return {"path": str(p), "sheets": sheets, "parser_version": PARSER_VERSION}


def _split_delimited_row(raw: str) -> list[str]:
    """按显式分隔符（制表符/竖线）保留空单元格，避免缺格导致后续整行错位。"""
    if "\t" in raw:
        return [c.strip() for c in raw.split("\t")]
    if "|" in raw:
        return [c.strip() for c in raw.split("|")]
    return [c.strip() for c in re.split(r"\s{2,}", raw) if c.strip()]


def parse_inline_text_table(text: str, *, page_no: int) -> list[dict[str, Any]]:
    """解析纯文本排版的内联表格（如中文专利说明书中的“表4”数值行）。

    保留表题、表头、行号；遇到缺格/列数不一致时设置 row_shift_risk 并拒绝切分，
    绝不把缺失单元格后的数据静默错位到其他化合物列。
    """
    lines = text.splitlines()
    tables: list[dict[str, Any]] = []
    caption_re = re.compile(r"(?i)^\s*(表\s*\d+|Table\s*\d+)(?![\d])")
    token_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-./%\\")
    is_token = lambda s: bool(s) and all(
        ch in token_chars or "\u4e00" <= ch <= "\u9fff" for ch in s)
    numeric_token = re.compile(r"-?\d+(?:\.\d+)?%?").fullmatch
    for idx, line in enumerate(lines):
        if not caption_re.match(line.strip()):
            continue
        # 在标题后 1–4 行寻找列标题或数值数据行
        best_header: list[str] | None = None
        body: list[list[str]] = []
        risks: list[dict[str, Any]] = []
        delim = "\t" in "\n".join(lines[idx + 1: idx + 8]) or "|" in "\n".join(lines[idx + 1: idx + 8])
        start = idx + 1
        for j in range(idx + 1, min(len(lines), idx + 12)):
            raw = lines[j].strip()
            if not raw or re.match(r"^\[\d{4}\]", raw):
                continue
            cells = _split_delimited_row(raw)
            if len(cells) < 2:
                continue
            numbers = sum(1 for c in cells if re.fullmatch(r"-?\d+(?:\.\d+)?%?", c))
            if best_header is None and numbers <= 1 and len(cells) >= 2:
                if any(not c.strip() for c in cells):
                    risks.append({"line": j + 1, "reason": "missing_header_cell", "cells": cells})
                best_header = cells
                start = j + 1
            elif best_header is not None and (numbers >= 1 or not delim):
                if len(cells) != len(best_header):
                    risks.append({"line": j + 1, "reason": "column_count_mismatch",
                                  "expected": len(best_header), "got": len(cells), "cells": cells})
                    body.append(cells)
                else:
                    if any(not c.strip() for c in cells):
                        # 显式分隔符下出现空单元格：拒绝切分，避免缺失格后数据静默错位
                        risks.append({"line": j + 1, "reason": "missing_cell", "cells": cells})
                    body.append(cells)
            if body and not re.search(r"\d", raw):
                break
        if best_header and body:
            tables.append({
                "table_id": f"p{page_no}_inline_{len(tables) + 1}",
                "physical_page": page_no,
                "caption": line.strip(),
                "header": best_header,
                "rows": [] if risks else [best_header, *body],
                "row_shift_risk": bool(risks),
                "risks": risks,
                "raw_body": body,
                "source_lines": [start, idx + 12],
            })
    # 列式排版：表头由首个含“\”或表头词的行与后续短列标行组成，单元格逐行排列
    for idx, line in enumerate(lines):
        if not caption_re.match(line.strip()):
            continue
        j = idx + 1
        while j < len(lines) and (not lines[j].strip() or re.match(r"^\[\d{4}\]", lines[j].strip())):
            j += 1
        if j >= len(lines):
            continue
        toks: list[str] = []
        k = j
        while k < len(lines) and len(toks) < 120:
            s = lines[k].strip()
            if not s or re.match(r"^\[\d{4}\]", s):
                k += 1
                continue
            if len(s.split()) > 1 or len(s) > 24 or not is_token(s):
                break
            toks.append(s)
            k += 1
        numeric_starts = [i for i, t in enumerate(toks) if numeric_token(t)]
        if not numeric_starts:
            continue
        first_num = numeric_starts[0]
        header_len = first_num - 1 if first_num >= 4 and not numeric_token(toks[first_num - 1]) else first_num
        header = toks[:header_len]
        cells = toks[header_len:]
        if len(header) < 3 or len(header) > 20 or len(cells) < len(header):
            continue
        compound_cols = sum(1 for h in header[1:] if re.fullmatch(r"(?i)(?:D|AD|SD|TRD|si)?\d{1,4}[A-Z]?", h))
        if compound_cols < 2 and not any("基因" in h or "sirna" in h.lower() for h in header):
            continue
        risks = []
        if len(cells) % len(header) != 0:
            risks.append({"line": idx + 1, "reason": "token_count_mismatch",
                          "expected_multiple_of": len(header), "got": len(cells)})
            chunks = []
        else:
            chunks = [cells[i:i + len(header)] for i in range(0, len(cells), len(header))]
            # 每行首列必须是非数值标签；若首列为数字说明很可能缺格错位
            for r_i, chunk in enumerate(chunks):
                if not chunk or numeric_token(chunk[0]):
                    risks.append({"line": idx + 1, "reason": "row_label_missing_or_shifted",
                                  "row_index": r_i, "first_cell": chunk[0] if chunk else ""})
                    break
        tables.append({
            "table_id": f"p{page_no}_col_{len(tables) + 1}",
            "physical_page": page_no,
            "caption": line.strip(),
            "header": header,
            "rows": [] if risks else [list(header), *chunks],
            "row_shift_risk": bool(risks),
            "risks": risks,
            "raw_tokens": cells,
            "source_lines": [j + 1, k],
        })
    return tables


SEMANTIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["records"],
    "properties": {
        "records": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["kind", "fields", "evidence_key", "evidence_quote"],
                "properties": {
                    "kind": {"enum": ["sequence", "modification", "experiment", "measurement", "relation"]},
                    "fields": {"type": "object"},
                    "evidence_key": {"type": "string"},
                    "evidence_quote": {"type": "string"},
                },
            },
        },
    },
}

SEMANTIC_CACHE: dict[str, dict[str, Any]] = {}


class SemanticTimeoutError(TimeoutError):
    pass


def _semantic_normalize(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _semantic_locator(evidence: list[dict[str, Any]], max_chars: int = 1500) -> list[dict[str, str]]:
    """仅向模型提供局部证据窗口（原文片段 + 证据键），不发送整篇文档。"""
    out = []
    for item in evidence:
        text = str(item.get("raw_text") or item.get("text") or "")
        out.append({"evidence_key": str(item.get("evidence_key") or ""),
                    "text": text[:max_chars]})
    return out


def validate_semantic_output(payload: Any, evidence: list[dict[str, Any]]) -> dict[str, Any]:
    """结构化输出校验 + 原文证据绑定；任何字段无法在对应证据片段中逐字定位即拒绝。"""
    errors: list[str] = []
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        return {"valid": False, "errors": ["schema: missing records list"], "records": [], "rejected": []}
    texts = {str(e.get("evidence_key") or ""): _semantic_normalize(e.get("raw_text") or e.get("text"))
             for e in evidence}
    allowed_kinds = set(SEMANTIC_SCHEMA["properties"]["records"]["items"]["properties"]["kind"]["enum"])
    for idx, rec in enumerate(payload["records"]):
        if not isinstance(rec, dict):
            rejected.append({"index": idx, "reason": "record_not_object"}); continue
        missing = [k for k in ("kind", "fields", "evidence_key", "evidence_quote") if k not in rec]
        if missing:
            rejected.append({"index": idx, "reason": f"missing_keys:{missing}"}); continue
        if rec["kind"] not in allowed_kinds:
            rejected.append({"index": idx, "reason": f"invalid_kind:{rec['kind']}"}); continue
        if not isinstance(rec["fields"], dict):
            rejected.append({"index": idx, "reason": "fields_not_object"}); continue
        key = str(rec["evidence_key"])
        if key not in texts:
            rejected.append({"index": idx, "reason": "evidence_key_not_in_input"}); continue
        source = texts[key]
        quote = _semantic_normalize(rec["evidence_quote"])
        if not quote or quote not in source:
            rejected.append({"index": idx, "reason": "evidence_quote_not_found_in_evidence"}); continue
        ungrounded = []
        for fname, fval in rec["fields"].items():
            if fval is None:
                continue
            needle = _semantic_normalize(fval if not isinstance(fval, (dict, list)) else json.dumps(fval, ensure_ascii=False))
            if needle and needle not in source and _semantic_normalize(rec["evidence_quote"]) not in needle:
                ungrounded.append(str(fname))
        if ungrounded:
            rejected.append({"index": idx, "reason": f"ungrounded_fields:{ungrounded}"}); continue
        accepted.append(dict(rec))
    if not accepted and payload["records"]:
        errors.append("no records passed validation/evidence binding")
    return {"valid": not rejected and not errors, "errors": errors, "records": accepted, "rejected": rejected}


class OpenAICompatibleSemanticAdapter:
    """真实模型适配器路径（OpenAI 兼容 chat/completions）；默认不产生任何付费调用。"""

    def __init__(self, *, base_url: str = "https://api.deepseek.com", model: str = "deepseek-chat",
                 api_key_env: str = "DEEPSEEK_API_KEY"):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env

    def __call__(self, prompt: str, schema: dict[str, Any] | None = None) -> str:
        import os
        import urllib.request
        api_key = os.environ.get(self.api_key_env)
        if not api_key:
            raise RuntimeError(f"missing API key env: {self.api_key_env}")
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": "只输出符合 JSON Schema 的 JSON；每个字段值必须逐字来自给定证据片段。"},
                {"role": "user", "content": prompt + "\n输出 JSON Schema:\n" + json.dumps(schema or SEMANTIC_SCHEMA, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0,
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]


def semantic_extract_interface(
    evidence: list[dict[str, Any]],
    model_adapter: Callable | None = None,
    *,
    budget: dict[str, int] | None = None,
    timeout_seconds: float = 30.0,
    max_retries: int = 1,
    cache: dict[str, dict[str, Any]] | None = None,
    model_name: str = "unconfigured",
    extra_instructions: str = "",
    mode: str = "hybrid",
    egress_authorized: bool = False,
    cost_cap_cny: float | None = None,
    cancel_check: Callable | None = None,
    persistent_cache: Any = None,
    source_licenses: list[str] | None = None,
) -> dict[str, Any]:
    """第三层复杂语义提取接口（局部证据 → 结构化输出 → 校验 → 证据绑定 → 缓存/预算/重试）。

    预算默认 0，未显式授权不会调用任何真实付费 API；使用 Mock 适配器验证时
    `model_verified` 明确为 False，不冒充真实模型效果。
    """
    import concurrent.futures
    import time

    from nucleic import PARSER_VERSION
    from nucleic.db import sha256_text

    budget = dict(budget or {})
    max_calls = max(0, int(budget.get("max_calls", 0)))
    calls_used = int(budget.get("calls_used", 0))
    locator = _semantic_locator(evidence)
    prompt = (
        "从以下专利局部证据片段提取结构化科研记录。只能使用片段中逐字出现的文本，"
        "每条记录必须给出 evidence_key 与 evidence_quote（原文连续片段），禁止补全或推断未出现的信息。\n"
        + (extra_instructions + "\n" if extra_instructions else "")
        + json.dumps(locator, ensure_ascii=False)
    )
    cache_store = SEMANTIC_CACHE if cache is None else cache
    cache_key = sha256_text(json.dumps(
        {"model": model_name, "parser": PARSER_VERSION, "prompt": prompt,
         "schema": SEMANTIC_SCHEMA}, ensure_ascii=False, sort_keys=True))[:40]
    base = {"evidence_count": len(evidence), "calls_used": calls_used, "cache_hit": False,
            "cache_key": cache_key, "schema": SEMANTIC_SCHEMA, "parser_version": PARSER_VERSION,
            "model_name": model_name, "model_verified": False}
    cached_entry = cache_store.get(cache_key) or (persistent_cache.get(cache_key) if persistent_cache else None)
    if cached_entry:
        cached = dict(cached_entry)
        cached.update({"cache_hit": True, "calls_used": 0, "network_requests": 0,
                       "status": cached.get("status"), "model_verified": False})
        return cached
    base.update({"mode": mode, "egress_authorized": bool(egress_authorized),
                 "network_requests": 0, "input_tokens": 0, "output_tokens": 0,
                 "cost_cap_cny": cost_cap_cny, "estimated_cost_cny": 0.0})
    if model_adapter is None:
        return {**base, "status": "pending_verification", "validated": False, "records": [], "rejected": [],
                "note": "未提供模型适配器；局部证据输入与 Schema 已就绪，未调用真实模型"}
    from nucleic.semantic_budget import (SemanticBudgetController, check_egress_authorization,
                                         extract_usage)
    if isinstance(model_adapter, OpenAICompatibleSemanticAdapter):
        ok, reason = check_egress_authorization(
            egress_authorized=egress_authorized, source_licenses=source_licenses or [],
            endpoint=model_adapter.base_url)
        if not ok:
            return {**base, "status": "egress_not_authorized", "validated": False,
                    "records": [], "rejected": [], "note": f"资料外发授权校验未通过：{reason}"}
        if not (cost_cap_cny and cost_cap_cny > 0):
            return {**base, "status": "budget_exhausted", "validated": False,
                    "records": [], "rejected": [],
                    "note": "真实付费适配器需要显式金额上限 cost_cap_cny>0，未发起调用"}
    controller = SemanticBudgetController(
        max_calls=max_calls, cost_cap_cny=float(cost_cap_cny or 0.0),
        timeout_seconds=timeout_seconds, max_retries=max_retries, cancel_check=cancel_check)
    controller.network_requests = calls_used
    if cancel_check and cancel_check():
        return {**base, "status": "cancelled", "validated": False, "records": [], "rejected": [],
                "note": "任务已取消，未发起调用"}
    if calls_used >= max_calls:
        return {**base, "status": "budget_exhausted", "validated": False, "records": [], "rejected": [],
                "note": f"预算上限 max_calls={max_calls}，未发起调用（禁止无授权付费调用）"}
    last_error = ""
    attempts = 0
    payload: Any = None
    started = time.time()
    for attempt in range(max_retries + 1):
        attempts += 1
        calls_used += 1
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                fut = ex.submit(model_adapter, prompt, SEMANTIC_SCHEMA)
                raw = fut.result(timeout=timeout_seconds)
            tin, tout, estimated = extract_usage(raw, prompt)
            controller.record(input_tokens=tin, output_tokens=tout)
            if estimated:
                controller.status_log.append("token_usage_estimated_from_mock")
            if isinstance(raw, str):
                payload = json.loads(raw)
            elif isinstance(raw, dict) and "response" in raw:
                payload = json.loads(raw["response"]) if isinstance(raw["response"], str) else raw["response"]
            else:
                payload = raw
            last_error = ""
            break
        except (concurrent.futures.TimeoutError, TimeoutError) as exc:
            last_error = f"timeout:{timeout_seconds}s"
        except Exception as exc:  # 适配器网络/格式错误，有限重试后放弃
            last_error = f"{type(exc).__name__}: {exc}"
        if calls_used >= max_calls:
            break
    elapsed_ms = int((time.time() - started) * 1000)
    if last_error:
        status = "timeout" if last_error.startswith("timeout") else "adapter_error"
        snap = controller.snapshot()
        return {**base, "status": status, "validated": False, "records": [], "rejected": [],
                "calls_used": calls_used, "attempts": attempts, "elapsed_ms": elapsed_ms,
                "network_requests": snap["network_requests"], "input_tokens": snap["input_tokens"],
                "output_tokens": snap["output_tokens"], "estimated_cost_cny": snap["estimated_cost_cny"],
                "status_log": snap["status_log"],
                "note": f"模型调用失败（{last_error}），未生成任何无证据记录"}
    check = validate_semantic_output(payload, evidence)
    if not check["records"] and check["rejected"]:
        status = "evidence_binding_failed"
    elif check["rejected"]:
        status = "partial"
    else:
        status = "ok"
    snap = controller.snapshot()
    result = {**base, "status": status, "validated": bool(check["records"]) if check["valid"] else False,
              "records": check["records"], "rejected": check["rejected"], "errors": check["errors"],
              "calls_used": calls_used, "attempts": attempts, "elapsed_ms": elapsed_ms,
              "network_requests": snap["network_requests"], "input_tokens": snap["input_tokens"],
              "output_tokens": snap["output_tokens"], "estimated_cost_cny": snap["estimated_cost_cny"],
              "status_log": snap["status_log"],
              "note": "Mock/自定义适配器路径验证通过；未经真实模型效果验证" if check["records"] else "校验或证据绑定未通过"}
    if check["records"] and status in ("ok", "partial"):
        cache_store[cache_key] = dict(result)
        if persistent_cache is not None:
            persistent_cache.put(cache_key, result, input_tokens=snap["input_tokens"],
                                 output_tokens=snap["output_tokens"], cost_cny=snap["estimated_cost_cny"])
    return result
