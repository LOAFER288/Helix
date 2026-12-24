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


def extract_pdf_pages(
    path: str | Path,
    *,
    page_range: tuple[int, int] | None = None,
    ocr_adapter: Callable[[Any], str] | None = None,
    include_tables: bool = True,
) -> dict[str, Any]:
    """提取选定页文本与原生表格；仅对标记缺文本页调用可选局部 OCR，并标低置信度。"""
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
        if chars < 80 and ocr_adapter is not None:
            ocr_text = ocr_adapter(page) or ""
            if ocr_text.strip():
                text = text + "\n[OCR_LOW_CONFIDENCE]\n" + ocr_text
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
                    })
            except Exception:  # 版面损坏时保留文本，不伪造表格
                tables = []
        pages.append({
            "physical_page": pno, "printed_page": printed_page_marker(text),
            "text": text, "confidence": confidence, "ocr_used": ocr_used,
            "needs_review": confidence != "native", "tables": tables,
            "image_count": len(page.get_images(full=True)),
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


def parse_inline_text_table(text: str, *, page_no: int) -> list[dict[str, Any]]:
    """解析纯文本排版的内联表格（如中文专利说明书中的“表4”数值行），保留表题、表头与行号。"""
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
        start = idx + 1
        for j in range(idx + 1, min(len(lines), idx + 7)):
            raw = lines[j].strip()
            if not raw or re.match(r"^\[\d{4}\]", raw):
                continue
            cells = [c.strip() for c in re.split(r"\s*\|\s*|\t|\s{2,}", raw) if c.strip()]
            if len(cells) < 3:
                continue
            numbers = sum(1 for c in cells if re.fullmatch(r"-?\d+(?:\.\d+)?%?", c))
            if numbers >= 2 and best_header:
                body.append(cells)
            elif best_header is None and numbers <= 1 and len(cells) >= 3:
                best_header = cells
                start = j + 1
            elif numbers >= 2 and best_header is None:
                # 无表头行时不能安全建立行列语义，跳过
                break
            if body and not re.search(r"\d", raw):
                break
        if best_header and body:
            tables.append({
                "table_id": f"p{page_no}_inline_{len(tables) + 1}",
                "physical_page": page_no,
                "caption": line.strip(),
                "header": best_header,
                "rows": [best_header, *body],
                "source_lines": [start, idx + 7],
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
        while k < len(lines) and len(toks) < 80:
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
        usable = len(cells) - len(cells) % len(header)
        chunks = [cells[i:i + len(header)] for i in range(0, usable, len(header))]
        tables.append({
            "table_id": f"p{page_no}_col_{len(tables) + 1}",
            "physical_page": page_no,
            "caption": line.strip(),
            "header": header,
            "rows": [list(header), *chunks],
            "source_lines": [j + 1, k],
        })
    return tables


def semantic_extract_interface(evidence: list[dict[str, Any]], model_adapter: Callable | None = None) -> dict[str, Any]:
    """第三层复杂语义提取接口：未接入真实模型时明确返回待验证，不伪造结果。"""
    return {
        "status": "pending_verification" if model_adapter is None else "adapter_not_validated",
        "evidence_count": len(evidence),
        "note": "本阶段不调用真实 LLM；局部证据传入接口已预留，复杂语义提取待验证",
    }
