"""Google Patents 描述文本层（<section itemprop="description">）结构化表格解析。

动机：部分公开专利 PDF 为纯扫描图像，但 Google Patents 公开页面提供出版方描述文本层，
其中含真实序列表与实验读数表。本模块只解析 description 节内的表格，避免同页引证/同族表噪声；
结果仅作为辅助证据（publisher_html_table），需登记来源 URL、HTML SHA-256 与可重放原文，
不替代原件 PDF 证据，也不输入官方参考库答案。
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Any

DESCRIPTION_PARSER_VERSION = "desc-html-v0.8.0"
_SEQ_RUN = re.compile(r"(?<![A-Za-z])[ACGUTNacgutnmfsd+*()\[\]0-9\-/\s]{15,}(?![A-Za-z])")
_NUMERIC = re.compile(r"\d+(?:\.\d+)?\s*%?")


class _DescriptionTableParser(HTMLParser):
    """只采集 itemprop=description 节内的表格与紧邻表题文字。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_desc = False
        self._desc_depth = 0
        self._skip = 0
        self.tables: list[dict[str, Any]] = []
        self._cur: dict[str, Any] | None = None
        self._in_cell = False
        self._cell_text: list[str] = []
        self._recent_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        if tag in ("script", "style"):
            self._skip += 1
            return
        if self._skip:
            return
        if not self.in_desc:
            if tag == "section" and d.get("itemprop") == "description":
                self.in_desc = True
                self._desc_depth = 1
            return
        if tag == "section":
            self._desc_depth += 1
        if tag == "table" and self.in_desc:
            self._cur = {"rows": [], "_row": [], "caption": "", "table_index": len(self.tables)}
        elif tag == "tr" and self._cur is not None:
            self._cur["_row"] = []
        elif tag in ("td", "th") and self._cur is not None:
            self._in_cell = True
            self._cell_text = []
        elif tag == "caption" and self._cur is not None:
            self._in_cell = True
            self._cell_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
            return
        if self._skip:
            return
        if not self.in_desc:
            return
        if tag == "section":
            self._desc_depth -= 1
            if self._desc_depth <= 0:
                # HTML5 在 </section> 前可能隐式闭合未显式结束的 <table>，兜底落盘
                if self._cur is not None and self._cur["rows"]:
                    self._flush_table()
                self.in_desc = False
            return
        if tag in ("td", "th", "caption") and self._in_cell and self._cur is not None:
            self._in_cell = False
            text = " ".join("".join(self._cell_text).split())
            if tag == "caption":
                self._cur["caption"] = text
            else:
                self._cur["_row"].append(text)
            self._recent_text.append(text)
        elif tag == "tr" and self._cur is not None:
            if self._cur["_row"]:
                self._cur["rows"].append(self._cur["_row"])
        elif tag == "table" and self._cur is not None:
            self._flush_table()
        elif tag in ("p", "div", "br", "li"):
            self._recent_text.append("\n")

    def _flush_table(self) -> None:
        if self._cur is None:
            return
        self.tables.append({
            "table_id": f"desc_t{self._cur['table_index'] + 1}",
            "caption": self._cur["caption"],
            "rows": self._cur["rows"],
            "preceding_text": " | ".join(self._recent_text[-6:])[:600],
            "section": "description",
            "parser_version": DESCRIPTION_PARSER_VERSION,
        })
        self._cur = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_cell:
            self._cell_text.append(data)
        elif self.in_desc:
            self._recent_text.append(data)


def parse_description_tables(html_text: str) -> dict[str, Any]:
    """解析 description 节内表格；返回表格清单与描述正文长度。"""
    parser = _DescriptionTableParser()
    parser.feed(html_text)
    desc_text = html_text.split('itemprop="description"', 1)[-1] if 'itemprop="description"' in html_text else ""
    return {
        "parser_version": DESCRIPTION_PARSER_VERSION,
        "description_found": parser.in_desc or bool(desc_text),
        "description_html_chars": len(desc_text),
        "tables": [t for t in parser.tables if t["rows"]],
    }


def _looks_like_sequence(text: str) -> bool:
    s = re.sub(r"[\s\u00a0]+", "", text).upper()
    if not (15 <= len(s) <= 80):
        return False
    core = re.sub(r"[^ACGUTN]", "", s)
    return core.count("A") + core.count("C") + core.count("G") + core.count("U") >= 15


def classify_description_table(table: dict[str, Any]) -> dict[str, Any]:
    """通用语义分类：序列表 / 实验读数表 / 其他；不使用任何单篇专利表号或基因硬编码。"""
    rows = table.get("rows") or []
    flat = " ".join(" ".join(r) for r in rows)
    seq_cells = sum(1 for r in rows for c in r if _looks_like_sequence(c))
    numeric_cells = sum(1 for r in rows for c in r if _NUMERIC.fullmatch(str(c).strip()))
    header = " ".join(rows[0]) if rows else ""
    low = (flat + " " + header + " " + table.get("caption", "")).lower()
    kinds: list[str] = []
    if seq_cells >= 2:
        kinds.append("sequence_table")
    if numeric_cells >= 4 and any(k in low for k in ("inhibition", "knockdown", "remaining", "ic50", "抑制", "剩余", "表达")):
        kinds.append("experiment_readout_table")
    if not kinds and numeric_cells >= 6 and len(rows) >= 3:
        kinds.append("numeric_candidate_table")
    return {"table_id": table["table_id"], "kinds": kinds,
            "seq_cells": seq_cells, "numeric_cells": numeric_cells,
            "caption": table.get("caption", ""), "rows": len(rows),
            "cols": max((len(r) for r in rows), default=0)}
