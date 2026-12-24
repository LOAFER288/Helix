"""B2/B4：可配置专利提取 Pipeline 与实体关系关联。

确定性优先：原生文本层 → 结构化序列表 → 原生表格；扫描页无 OCR 时标记低置信度；
出版方文本层（Google Patents HTML）作为独立辅助来源并登记证据，不冒充 PDF 文本层。
关系匹配依据局部标识、SEQ ID NO、序列互补证据与表格行列结构，禁止按同页/相邻表格直接确定。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from nucleic import PARSER_VERSION
from nucleic.db import connect, insert_row, json_dump, sha256_text, utc_now
from nucleic.documents import (DocumentParseError, extract_pdf_pages, inspect_pdf,
                               parse_inline_text_table, parse_publisher_html,
                               parse_st25, parse_st26_xml, parse_tabular,
                               semantic_extract_interface)
from nucleic.modifications import ModificationParser
from nucleic.qc import quality_grade, risk_tags, run_qc
from nucleic.sequence import (analyze_sequence, reverse_complement_edit_distance,
                              sequence_fingerprint, strip_modification_notation)
from nucleic.store import Store
from nucleic.workflow import (infer_strand_role, link_cross_page_tables,
                              reconcile_sources, verify_relations)

PUBLICATION_RE = re.compile(
    r"\b(WO\s?\d{8,9}\s?[A-Z]\d?|CN\s?\d{9}\s?[A-Z]|US\s?\d{7,11}\s?[A-Z]\d?|EP\s?\d{7,9}\s?[A-Z]\d?)\b",
    re.I,
)
SEQ_ID_RE = re.compile(r"(?i)SEQ\s*ID\s*NO\s*[:.]?\s*(\d+)")
GENE_RE = re.compile(r"(?i)\b(CTNNB1|PCSK9|AGT|PNPLA3|HSD17B13|LPA|INHBE|APP|MAPT|MARC1|ANGPTL3|PLN|MSTN|ACVR1C|JAK1|APOB|PCSK9)\b")
CELL_RE = re.compile(r"(?i)(?<![A-Za-z])(HeLa|Hep3B|Huh7|HepG2|293T|HEK293[A-Z]?|A549|HUVEC|PHH|U-87\s*MG|CHO)(?![A-Za-z])")
CONC_RE = re.compile(r"(?i)(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(nM|uM|μM|mM|mg/kg|ug/mL|μg/mL)(?![A-Za-z])")
TIME_RE = re.compile(r"(?i)(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(h|hr|hours?|days?|min)(?![A-Za-z])")
MOD_SEQ_RE = re.compile(
    r"(?i)(?:5|3)['′’]\s*-?\s*([A-Za-z0-9()\[\]+\-*/,'′’\s]{15,240}?)\s*-?\s*(?:3|5)['′’]")
METRIC_COL_RE = re.compile(r"(?i)(inhibition|silencing|knockdown|remaining|relative\s*expression|ic50|抑制率|沉默效率|表达量|剩余|半数抑制)")
COMPOUND_ID_RE = re.compile(r"(?i)\b((?:RB-[A-Z]+|TRD\d+|D|AD-|SD-|si)?\d{1,3}[A-Z]?)\b")
_NON_GENE_TOKENS = frozenset({"RNA", "DNA", "PCR", "MRNA", "TRNA", "SIRNA", "MIRNA", "SEQ", "ID", "ATCC", "MIX"})


def _page_explicit_gene(text: str) -> str | None:
    """仅当某页原生文本中明确出现唯一的“<GENE>靶基因”表述时返回该基因，否则 None（不猜测）。"""
    compact = re.sub(r"\s+", "", text or "")
    gs = {m.group(1) for m in re.finditer(r"([A-Z][A-Z0-9]{2,9})靶基因", compact)} - _NON_GENE_TOKENS
    return next(iter(gs)) if len(gs) == 1 else None


def _normalize_publication_number(raw: str) -> str:
    return re.sub(r"\s+", "", raw).upper()


def extract_patent_title(text: str) -> str | None:
    """从专利扉页 INID (54) 发明名称块提取完整标题（合并折行，不跨到 (57) 摘要）。"""
    if not text:
        return None
    m = re.search(r"[（(]\s*54\s*[)）]\s*发明名称\s*\n?(.+?)(?:\n\s*[（(]\s*57\s*[)）]|$)",
                  text, re.S)
    if not m:
        return None
    block = m.group(1)
    # 截断可能混入的公开号页脚（如 CN 107365771 B）
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    kept = [ln for ln in lines if not re.match(r"^CN\s*\d+\s+[A-Z]", ln)]
    title = re.sub(r"\s+", "", "".join(kept)).strip()
    return title or None


def detect_patent_metadata(text: str, filename: str = "") -> dict[str, Any]:
    """从文本与文件名确定性提取专利公开号、靶基因与语言线索。"""
    nums = [_normalize_publication_number(m.group(1)) for m in PUBLICATION_RE.finditer(text)]
    from_name = re.search(r"([A-Z]{2}\d{7,12}[A-Z]\d?)", filename, re.I)
    if from_name:
        nums.insert(0, _normalize_publication_number(from_name.group(1)))
    pub = nums[0] if nums else None
    genes = sorted({m.group(1).upper() for m in GENE_RE.finditer(text)})
    cells = sorted({m.group(1) for m in CELL_RE.finditer(text)})
    zh_ratio = len(re.findall(r"[\u4e00-\u9fff]", text)) / max(1, len(text))
    title = extract_patent_title(text)
    return {
        "publication_number": pub,
        "title": title,
        "authority": pub[:2] if pub else None,
        "target_genes": genes,
        "cell_lines": cells,
        "language": "zh" if zh_ratio > 0.15 else "en",
        "publication_numbers_seen": sorted(set(nums))[:20],
    }


def _add_source_and_evidence(store: Store, *, publication_id: int | None, role: str,
                             source_namespace: str, path: Path | None,
                             text: str, confidence: str, extraction_method: str,
                             page_number: int | None = None, printed_page: str | None = None,
                             raw_bytes: bytes | None = None, uri: str | None = None,
                             license_status: str = "public_patent") -> tuple[int, str]:
    if raw_bytes is None and path is not None:
        raw_bytes = path.read_bytes()
    src_id = store.register_source({
        "publication_id": publication_id, "role": role, "source_namespace": source_namespace,
        "original_uri": uri, "sha256": sha256_text(text) if raw_bytes is None else "",
        "byte_size": len(raw_bytes) if raw_bytes is not None else len(text.encode("utf-8")),
        "media_type": "application/pdf" if role == "pdf_body" else "text/plain",
        "path_ref": str(path) if path else None, "license_status": license_status,
        "access_status": "local_restricted", "extraction_source": extraction_method,
    }, raw_bytes=raw_bytes)
    ev_key = store.add_evidence(src_id, raw_text=text, extraction_method=extraction_method,
                                confidence=confidence, physical_page=page_number,
                                printed_page=printed_page, parser_version=PARSER_VERSION)
    return src_id, ev_key


def _looks_like_header_row(row: list[str]) -> bool:
    cells = [c.strip() for c in row if c and str(c).strip()]
    if not cells:
        return False
    numeric_like = sum(1 for c in cells if re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", c))
    if numeric_like > 0:
        return False
    return len(cells) >= 1 and all(len(c) <= 40 for c in cells)


def _parse_table_rows(rows: list[list[str]]) -> dict[str, Any]:
    """保留多层表头、行列与脚注线索，不合并空单元格、不猜测缺失单元格。"""
    if not rows:
        return {"header": [], "body": [], "footnotes": [], "header_layers": [],
                "row_shift_risk": False, "risks": []}
    header_layers = [rows[0]]
    idx = 1
    while idx < len(rows) and idx <= 3 and _looks_like_header_row(rows[idx]):
        header_layers.append(rows[idx])
        idx += 1
    width = max(len(r) for r in header_layers)
    header: list[str] = []
    for j in range(width):
        parts: list[str] = []
        for layer in header_layers:
            val = (layer[j] if j < len(layer) else "").strip() if layer else ""
            if val and val not in parts:
                parts.append(val)
        header.append(" / ".join(parts))
    body = rows[idx:]
    footnotes = [r for r in body if any(re.search(r"(?i)(note|footnote|sd|standard deviation|注|平均|标准差)", c) for c in r)
                 and sum(bool(re.search(r"\d", c)) for c in r) <= 1]
    data_rows = [r for r in body if r not in footnotes and any(c.strip() for c in r)]
    risks: list[dict[str, Any]] = []
    for r_i, row in enumerate(data_rows, start=idx + 2):
        if len(row) != len(header):
            risks.append({"row": r_i, "reason": "column_count_mismatch",
                          "expected": len(header), "got": len(row), "cells": row})
        elif any(not str(c).strip() for c in row):
            risks.append({"row": r_i, "reason": "empty_cell", "cells": row})
        elif any(str(c).strip() for c in row) and not str(row[0]).strip():
            risks.append({"row": r_i, "reason": "first_cell_empty_possible_shift", "cells": row})
    return {"header": header, "body": data_rows, "footnotes": footnotes,
            "header_layers": header_layers, "row_shift_risk": bool(risks), "risks": risks}


def _metric_type(name: str) -> str:
    low = name.lower()
    if "ic50" in low:
        return "ic50"
    if "remaining" in low or "剩余" in low or "相对表达" in low:
        return "mrna_remaining_percent"
    if "inhibition" in low or "silencing" in low or "knockdown" in low or "抑制率" in low or "沉默效率" in low:
        return "silencing_percent"
    return "other"


def _numeric(value: str) -> float | None:
    m = re.search(r"[-+]?\d+(?:\.\d+)?", value.replace(",", ""))
    return float(m.group(0)) if m else None


def _compound_id_from(text: str) -> str | None:
    for pat in (r"(?i)\b(RB-[A-Z]{2,5}-[A-Z]?\d+)\b", r"(?i)\b(TRD\d{4,})\b",
                r"(?i)\b((?:AD|SD|si)\d{2,5})\b", r"(?i)\b(D\d{1,3})\b"):
        m = re.search(pat, text)
        if m:
            return m.group(1).upper()
    return None


def _strand_candidates_from_text(text: str, *, evidence_key: str,
                                 source_version_id: int, parser: ModificationParser,
                                 default_gene: str | None = None,
                                 evidence_confidence: str = "native") -> list[dict[str, Any]]:
    """从正文/表格文本提取带修饰记法的序列候选（禁止自动纠错）。"""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for m in MOD_SEQ_RE.finditer(text):
        notation = re.sub(r"\s+", "", m.group(1)).strip(",.'′’")
        if len(notation) < 15 or not re.search(r"[AUGCT]", notation, re.I):
            continue
        stripped = strip_modification_notation(notation)
        plain = stripped["plain_bases"]
        canon = [c for c in plain.upper() if c in "AUGCTI"]
        if (len(plain) < 15 or len(canon) < 15 or len(set(canon)) < 3
                or len(canon) / len(plain) < 0.8):
            continue  # 排除引物 poly-A、接头和散文误匹配，不写入候选池
        key = (notation, evidence_key)
        if key in seen:
            continue
        seen.add(key)
        analysis = analyze_sequence(plain, declared_direction="5_to_3", notation=notation)
        mod_result = parser.parse_notation(notation, plain)
        seq_conflict = mod_result["coverage"] == "mismatch"
        qc = run_qc({
            "normalized_sequence": analysis["normalized_sequence"],
            "direction": analysis["direction"],
            "unknown_modifiers": mod_result["unknowns"],
            "mod_sequence_inconsistent": seq_conflict,
            "evidence_id": evidence_key,
            "evidence_confidence": evidence_confidence,
            "relation_basis": None,
            "target_gene": default_gene,
        }, scope="strand")
        out.append({
            "raw_sequence": plain, "raw_mod_notation": notation,
            "normalized_sequence": analysis["normalized_sequence"],
            "direction": analysis["direction"], "polymer_type": analysis["polymer_type"],
            "seq_id_no": None, "compound_id": _compound_id_from(text[max(0, m.start() - 120):m.end()]),
            "mod_result": mod_result, "target_gene": default_gene,
            "evidence_key": evidence_key, "source_version_id": source_version_id,
            "evidence_confidence": evidence_confidence,
            "evidence_text": m.group(0), "qc_issues": qc,
            "qc_grade": quality_grade(qc), "risk_tags": risk_tags(qc), "qc_scope": "strand",
        })
    return out


def _sequence_entries_to_candidates(entries: list[dict[str, Any]], *, evidence_key: str,
                                    source_version_id: int, parser: ModificationParser,
                                    confidence: str = "native") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in entries:
        seq = e.get("sequence") or ""
        if not seq:
            continue
        analysis = analyze_sequence(seq, declared_moltype=e.get("moltype"),
                                    declared_length=e.get("declared_length"),
                                    declared_direction="5_to_3")
        qc = run_qc({
            "normalized_sequence": analysis["normalized_sequence"],
            "declared_length": e.get("declared_length"),
            "direction": analysis["direction"],
            "evidence_id": evidence_key,
            "evidence_confidence": confidence,
        }, scope="strand")
        out.append({
            "raw_sequence": seq, "raw_mod_notation": None,
            "normalized_sequence": analysis["normalized_sequence"],
            "direction": analysis["direction"], "polymer_type": analysis["polymer_type"],
            "seq_id_no": e.get("seq_id_no"), "compound_id": None,
            "declared_length": e.get("declared_length"), "moltype": e.get("moltype"),
            "mod_result": {"annotations": [], "unknowns": [], "coverage": "not_checked", "status": "empty"},
            "evidence_key": evidence_key, "source_version_id": source_version_id,
            "evidence_text": e.get("raw_block") or seq, "physical_page": e.get("physical_page"),
            "qc_issues": qc, "qc_grade": quality_grade(qc), "risk_tags": risk_tags(qc),
        })
    return out


def extract_experiment_context(text: str) -> dict[str, str | None]:
    """从实施例段落确定性提取实验条件上下文（仅原文明确出现时填写）。"""
    conc = CONC_RE.search(text)
    time = TIME_RE.search(text)
    cell = CELL_RE.search(text)
    assay = None
    m = re.search(r"(?i)(Real[-\s]?Time\s*PCR|qPCR|RT-PCR|luciferase|IC50\s*determination|抑制率\s*[=＝]|荧光定量PCR)", text)
    if m:
        assay = m.group(1)
    delivery = None
    md = re.search(r"(?i)(LF2K|riboFECT|lipofectamine|electroporation|transfection|转染)", text)
    if md:
        delivery = md.group(1)
    return {
        "concentration_raw": conc.group(0) if conc else None,
        "time_raw": time.group(0) if time else None,
        "cell_line_raw": cell.group(1) if cell else None,
        "assay_method_raw": assay,
        "delivery_method_raw": delivery,
    }


def _table_measurement_candidates(tables: list[dict[str, Any]], *, evidence_key_fn,
                                  source_version_id: int, profile: dict[str, Any],
                                  default_gene: str | None = None,
                                  default_cell: str | None = None,
                  context: dict[str, Any] | None = None,
                  issues_out: list[dict[str, Any]] | None = None,
                  extraction_method: str = "pdf_native_table") -> list[dict[str, Any]]:
    context = context or {}
    out: list[dict[str, Any]] = []
    for tab in tables:
        parsed = _parse_table_rows(tab["rows"]) if tab.get("rows") else {
            "header": tab.get("header", []), "body": [], "footnotes": [], "row_shift_risk": False, "risks": []}
        if tab.get("row_shift_risk") or parsed.get("row_shift_risk"):
            if issues_out is not None:
                issues_out.append({
                    "table_id": tab.get("table_id"),
                    "physical_page": tab.get("physical_page"),
                    "reason": "row_shift_or_missing_cell_risk",
                    "risks": tab.get("risks") or parsed.get("risks"),
                    "payload": {"header": parsed.get("header"),
                                "rows_preview": (tab.get("rows") or [])[:5],
                                "raw_body": tab.get("raw_body"),
                                "raw_tokens": (tab.get("raw_tokens") or [])[:80]},
                })
            continue  # 不对存在错位风险的表格生成测量数据，转人工审查
        header = parsed["header"]
        caption = tab.get("caption") or ""
        header_text = " | ".join(header)
        context_text = caption + " " + header_text
        # 宽表：多列均为分子编号（如 D1..D7），每列对应一个化合物
        compound_cols = {i: h.strip().upper() for i, h in enumerate(header)
                         if i > 0 and re.fullmatch(r"(?i)(?:RB-[A-Z]+-[A-Z]?\d+|TRD\d{4,}|(?:AD|SD|si)\d{2,5}|D\d{1,3})", h.strip())}
        metric_label = caption or header_text
        metric_type = _metric_type(metric_label)
        is_wide = len(compound_cols) >= 3 and metric_type != "other"
        if is_wide:
            value_cols = sorted(compound_cols)
        else:
            value_cols = [i for i, h in enumerate(header) if METRIC_COL_RE.search(h + " " + caption)]
            if not value_cols:
                value_cols = list(range(1, len(header)))

        for r_idx, row in enumerate(parsed["body"], start=2):
            row_text = " | ".join(row)
            conc = CONC_RE.search(row_text + " " + context_text) or (
                CONC_RE.search(str(context.get("concentration_raw") or "")))
            time = TIME_RE.search(row_text + " " + context_text) or (
                TIME_RE.search(str(context.get("time_raw") or "")))
            cell = CELL_RE.search(row_text + " " + context_text) or (
                CELL_RE.search(str(context.get("cell_line_raw") or "")))
            row_gene = GENE_RE.search(row[0] if row else "")
            gene = row_gene.group(1).upper() if row_gene else default_gene
            for c_idx in value_cols:
                if c_idx >= len(row):
                    continue
                value_text = row[c_idx].strip()
                num = _numeric(value_text)
                if num is None:
                    continue
                col_name = header[c_idx] if c_idx < len(header) else ""
                compound = compound_cols.get(c_idx) if is_wide else (
                    _compound_id_from(col_name) or _compound_id_from(row_text) or _compound_id_from(header_text))
                if not compound:
                    continue
                m_type = metric_type if is_wide else _metric_type(col_name + " " + context_text)
                if m_type == "other" and not METRIC_COL_RE.search(context_text):
                    continue
                raw_name = metric_label if is_wide else col_name
                ev_key = evidence_key_fn(tab, r_idx, c_idx, row_text)
                ev_conf = "ocr_low_confidence" if tab.get("ocr") else "native"
                qc = run_qc({
                    "raw_value": value_text, "numeric_value": num,
                    "raw_unit": "%" if m_type.endswith("percent") else None,
                    "cell_line_raw": cell.group(1) if cell else (
                        context.get("cell_line_raw") or default_cell),
                    "concentration_raw": conc.group(0) if conc else context.get("concentration_raw"),
                    "time_raw": time.group(0) if time else context.get("time_raw"),
                    "assay_method_raw": context.get("assay_method_raw"),
                    "delivery_method_raw": context.get("delivery_method_raw"),
                    "assay_definition": context.get("assay_method_raw"),
                    "target_gene": gene,
                    "evidence_id": ev_key, "evidence_confidence": ev_conf,
                    "relation_basis": "table_column_compound_id",
                    "table_row_shift_risk": bool(tab.get("row_shift_risk")),
                }, scope="measurement")
                out.append({
                    "compound_id": compound, "table_id": tab.get("table_id"),
                    "table_row": r_idx, "table_col": c_idx + 1,
                    "header": header, "caption": caption, "footnotes": parsed["footnotes"],
                    "raw_metric_name": raw_name, "raw_value": value_text,
                    "numeric_value": num, "raw_unit": "%" if m_type.endswith("percent") else None,
                    "metric_type": m_type,
                    "concentration_raw": conc.group(0) if conc else context.get("concentration_raw"),
                    "time_raw": time.group(0) if time else context.get("time_raw"),
                    "cell_line_raw": cell.group(1) if cell else (context.get("cell_line_raw") or default_cell),
                    "assay_definition": context.get("assay_method_raw"),
                    "delivery_method_raw": context.get("delivery_method_raw"),
                    "target_gene": gene,
                    "evidence_key": ev_key, "evidence_text": row_text,
                    "extraction_method": extraction_method,
                    "cell_bbox": ((tab.get("cells") or [])[r_idx - 2][c_idx].get("bbox")
                                  if 0 <= r_idx - 2 < len(tab.get("cells") or [])
                                  and c_idx < len((tab.get("cells") or [])[r_idx - 2]) else None),
                    "evidence_confidence": ev_conf,
                    "qc_issues": qc, "qc_grade": quality_grade(qc), "risk_tags": risk_tags(qc),
                })
    return out


def extract_patent(
    store: Store,
    *,
    pdf_path: str | Path,
    profile: dict[str, Any],
    publication_id: int | None = None,
    publisher_html_path: str | Path | None = None,
    sequence_listing_path: str | Path | None = None,
    st26_path: str | Path | None = None,
    ocr_adapter: Any = None,
    text_fallback: str | None = None,
    mode: str = "hybrid",
    ocr_client: Any = None,
) -> dict[str, Any]:
    """完整执行一份专利的候选提取，返回带证据与 QC 的候选包。"""
    pdf = Path(pdf_path)
    inspection = inspect_pdf(pdf)
    page_range = tuple(profile["page_range"]) if profile.get("page_range") else None
    region_ocr_adapter = None
    client = ocr_client
    if client is None and ocr_adapter is None and profile.get("use_local_ocr"):
        try:
            from nucleic.ocr import OCRClient
            client = OCRClient()
            base_adapter = client.page_adapter(pdf)
            selected_pages = profile.get("ocr_pages") or []
            selected_set = {int(x) for x in selected_pages} if selected_pages else None

            def ocr_adapter(page, pno, path):  # type: ignore[misc]
                if selected_set is not None and int(pno) not in selected_set:
                    return {"text": "", "status": "not_selected", "lines": [],
                            "cache_key": None, "nucleotide_hints": []}
                return base_adapter(page, pno, path)
        except Exception:
            ocr_adapter = None
    # 嵌入图像表格区域 OCR：独立于整页 OCR 的 ocr_pages 限制，仅对表题下方嵌入大图做局部识别
    if client is not None and profile.get("ocr_embedded_tables", True):
        if ocr_adapter is None and profile.get("use_local_ocr") and ocr_client is None:
            client = None  # 上面 OCRClient 初始化失败时不强行做区域 OCR
        else:
            def region_ocr_adapter(page, pno, path, clip, _client=client):  # type: ignore[misc]
                return _client.recognize_region(path, pno, clip, dpi=300)
    pages = extract_pdf_pages(pdf, page_range=page_range, ocr_adapter=ocr_adapter,
                              region_ocr_adapter=region_ocr_adapter)
    all_text = "\n".join(p["text"] for p in pages["pages"])
    meta = detect_patent_metadata(all_text, pdf.name)

    publication_id = _ensure_publication(store, publication_id, meta)
    raw_pdf_bytes = pdf.read_bytes()
    pdf_source_id = store.register_source({
        "publication_id": publication_id, "role": "pdf_body", "source_namespace": "patent_office",
        "sha256": "", "byte_size": len(raw_pdf_bytes), "media_type": "application/pdf",
        "path_ref": str(pdf), "license_status": "public_patent", "access_status": "local_restricted",
        "extraction_source": "native",
        "notes": json_dump({"document_type": inspection["document_type"],
                            "text_pages": inspection["text_pages"],
                            "image_only_pages": inspection["image_only_pages"]}),
    }, raw_bytes=raw_pdf_bytes)
    parser = ModificationParser()
    # 修复：禁止把全专利基因集合按字母序排序后的第一个基因当作默认靶基因（跨基因猜测）。
    # 序列/测量候选的靶基因仅在行首、表头、合并单元格或明确“<GENE>靶基因”上下文有证据时填入。
    gene = None
    cell = meta["cell_lines"][0] if meta["cell_lines"] else None
    running_context = extract_experiment_context(all_text)

    sequences: list[dict[str, Any]] = []
    measurements: list[dict[str, Any]] = []
    evidence_log: list[str] = []
    low_confidence_pages: list[int] = []
    table_issues: list[dict[str, Any]] = []

    # 第一层：PDF 原生文本与表格；ST.25 序列表常跨页，先合并全页文本再按偏移映射回物理页
    native_pages = [p for p in pages["pages"] if p["confidence"] == "native"]
    joined_text = "\n".join(p["text"] for p in native_pages)
    page_offsets: list[tuple[int, int]] = []
    cursor = 0
    for p in native_pages:
        page_offsets.append((cursor, cursor + len(p["text"])))
        cursor += len(p["text"]) + 1

    def _page_of(offset: int) -> int | None:
        for idx, (a, b) in enumerate(page_offsets):
            if a <= offset < b:
                return native_pages[idx]["physical_page"]
        return None

    st25_global = parse_st25(joined_text, page_resolver=_page_of)
    st25_evidence_pages = sorted({_page_of(e["offset"]) or 1 for e in st25_global})
    for pno in st25_evidence_pages:
        ref = next((p for p in native_pages if p["physical_page"] == pno), None)
        if not ref:
            continue
        ev_key = store.add_evidence(
            pdf_source_id, raw_text=ref["text"], extraction_method="pdf_st25_cross_page",
            confidence="native", physical_page=pno, printed_page=ref["printed_page"],
            seq_listing_position="ST.25", parser_version=PARSER_VERSION,
        )
        evidence_log.append(ev_key)
        page_entries = [e for e in st25_global if _page_of(e["offset"]) == pno]
        st25_page_cands = _sequence_entries_to_candidates(
            page_entries, evidence_key=ev_key, source_version_id=pdf_source_id, parser=parser)
        for c in st25_page_cands:
            c["extraction_method"] = "pdf_st25_cross_page"
        sequences.extend(st25_page_cands)

    for page in pages["pages"]:
        pno = page["physical_page"]
        if page["confidence"] != "native":
            low_confidence_pages.append(pno)
        text = page["text"]
        if not text.strip():
            ev_key = store.add_evidence(
                pdf_source_id, raw_text="[NO TEXT LAYER]", extraction_method="pdf_text_layer",
                confidence="missing", physical_page=pno, printed_page=page["printed_page"],
            )
            evidence_log.append(ev_key)
            continue
        ocr_used = bool(page.get("ocr_used"))
        if ocr_used:
            ocr_info = page.get("ocr") or {}
            method = "pdf_text_layer+ocr_local" if "\n[OCR_LOW_CONFIDENCE]\n" in text else "pdf_ocr_local"
            ev_key = store.add_evidence(
                pdf_source_id, raw_text=text, extraction_method=method,
                confidence="ocr_low_confidence", physical_page=pno,
                printed_page=page["printed_page"],
                bbox_json=json_dump({"ocr_cache_key": ocr_info.get("cache_key"),
                                     "ocr_engine": ocr_info.get("engine"),
                                     "ocr_status": ocr_info.get("status"),
                                     "ocr_error": ocr_info.get("error")}),
            )
        else:
            ev_key = store.add_evidence(
                pdf_source_id, raw_text=text, extraction_method="pdf_text_layer",
                confidence="ocr_low_confidence" if page["ocr_used"] else "native",
                physical_page=pno, printed_page=page["printed_page"],
            )
        evidence_log.append(ev_key)
        if page["confidence"] == "native" or ocr_used:
            ev_conf = "ocr_low_confidence" if ocr_used else "native"
            # ST.25 已跨页统一解析；此处仅提取正文/表格中的修饰序列
            page_cands = _strand_candidates_from_text(
                text, evidence_key=ev_key, source_version_id=pdf_source_id,
                parser=parser, default_gene=gene, evidence_confidence=ev_conf)
            page_method = method if ocr_used else "pdf_text_layer"
            for c in page_cands:
                c["extraction_method"] = page_method
                role, basis = infer_strand_role(text, c["normalized_sequence"])
                c["role"] = role
                c["role_basis"] = basis
            sequences.extend(page_cands)
            page_context = {**running_context,
                            **{k: v for k, v in extract_experiment_context(text).items() if v}}
            captions = [ln.strip() for ln in text.splitlines()
                        if re.match(r"(?i)^\s*(表\s*\d+|Table\s*\d+)", ln.strip())]
            caption_cell = CELL_RE.search(" ".join(captions))
            if caption_cell:
                page_context["cell_line_raw"] = caption_cell.group(1)
            # 图像网格表由专门的双链结构化函数处理；空壳原生表格（无有效非空单元格）不作为文本表格解析
            tables = [{"table_id": t["table_id"], "rows": t["rows"], "physical_page": pno,
                       "caption": " | ".join(captions), "ocr": bool(t.get("ocr")),
                       "row_shift_risk": bool(t.get("row_shift_risk"))}
                      for t in page["tables"]
                      if not t.get("raster_grid") and any(str(c).strip() for r in (t.get("rows") or []) for c in r)]
            if not tables and not ocr_used:
                tables = parse_inline_text_table(text, page_no=pno)
            table_ev_method = "pdf_ocr_table" if ocr_used else "pdf_native_table"
            table_ev_conf = "ocr_low_confidence" if ocr_used else "native"
            before_issues = len(table_issues)
            measurements.extend(_table_measurement_candidates(
                tables,
                evidence_key_fn=lambda t, r, c, rt, ek=ev_key, p=pno, ppage=page["printed_page"],
                                       m=table_ev_method, cf=table_ev_conf, sid=pdf_source_id: store.add_evidence(
                    sid, raw_text=rt, extraction_method=m,
                    confidence=cf, physical_page=t.get("physical_page") or p,
                    printed_page=ppage, table_id=t["table_id"], table_row=r, table_col=c),
                source_version_id=pdf_source_id, profile=profile,
                default_gene=_page_explicit_gene(text), default_cell=page_context.get("cell_line_raw") or cell,
                context=page_context, issues_out=table_issues,
                extraction_method=table_ev_method))
            for issue in table_issues[before_issues:]:
                issue["source_version_id"] = pdf_source_id
                issue["publication_id"] = publication_id

    # ST.25 独立文本文件
    seq_path = Path(sequence_listing_path) if sequence_listing_path else None
    if seq_path and seq_path.exists():
        st_text = seq_path.read_text(encoding="utf-8", errors="replace")
        _, ev_key = _add_source_and_evidence(
            store, publication_id=publication_id, role="sequence_listing",
            source_namespace="patent_office", path=seq_path, text=st_text,
            confidence="native", extraction_method="st25_text",
        )
        evidence_log.append(ev_key)
        st25_file_cands = _sequence_entries_to_candidates(
            parse_st25(st_text), evidence_key=ev_key,
            source_version_id=store.replay_evidence(ev_key)["source_version_id"], parser=parser)
        for c in st25_file_cands:
            c["extraction_method"] = "st25_text"
        sequences.extend(st25_file_cands)

    # ST.26 XML
    xml_path = Path(st26_path) if st26_path else None
    if xml_path and xml_path.exists():
        entries = parse_st26_xml(xml_path)
        raw_xml = xml_path.read_bytes()
        _, ev_key = _add_source_and_evidence(
            store, publication_id=publication_id, role="sequence_listing",
            source_namespace="patent_office", path=xml_path, text=raw_xml.decode("utf-8", "replace"),
            confidence="native", extraction_method="st26_xml", raw_bytes=raw_xml,
        )
        evidence_log.append(ev_key)
        xml_cands = _sequence_entries_to_candidates(
            entries, evidence_key=ev_key,
            source_version_id=store.replay_evidence(ev_key)["source_version_id"], parser=parser)
        for c in xml_cands:
            c["extraction_method"] = "st26_xml"
        sequences.extend(xml_cands)

    # 出版方辅助文本层（扫描件场景）；独立来源、独立证据，不冒充 PDF 文本层
    html_path = Path(publisher_html_path) if publisher_html_path else None
    if html_path and html_path.exists() and profile.get("publisher_html_fallback", True):
        parsed_html = parse_publisher_html(html_path.read_text(encoding="utf-8", errors="replace"))
        aux_text = parsed_html["text"]
        _, aux_ev = _add_source_and_evidence(
            store, publication_id=publication_id, role="publisher_html",
            source_namespace="google_patents", path=html_path, text=aux_text,
            confidence="auxiliary_text", extraction_method="publisher_html_parse",
            uri=parsed_html["meta"].get("citation_pdf_url"),
        )
        evidence_log.append(aux_ev)
        aux_src_id = store.replay_evidence(aux_ev)["source_version_id"]
        st25_aux = parse_st25(aux_text)
        aux_cands = _sequence_entries_to_candidates(
            st25_aux, evidence_key=aux_ev, source_version_id=aux_src_id, parser=parser)
        aux_text_cands = _strand_candidates_from_text(
            aux_text, evidence_key=aux_ev, source_version_id=aux_src_id,
            parser=parser, default_gene=gene)
        for c in aux_cands + aux_text_cands:
            c["extraction_method"] = "publisher_html_parse"
        sequences.extend(aux_cands + aux_text_cands)
        html_tables = [{"table_id": f"html_t{idx}", "rows": rows}
                       for idx, rows in enumerate(parsed_html["tables"], start=1)]
        before_html_issues = len(table_issues)
        measurements.extend(_table_measurement_candidates(
            html_tables,
            evidence_key_fn=lambda t, r, c, rt, ek=aux_ev, aid=aux_src_id: store.add_evidence(
                aid, raw_text=rt, extraction_method="publisher_html_table",
                confidence="auxiliary_text", table_id=t["table_id"], table_row=r, table_col=c),
            source_version_id=aux_src_id, profile=profile, default_gene=gene, default_cell=cell,
            issues_out=table_issues, extraction_method="publisher_html_table"))
        for issue in table_issues[before_html_issues:]:
            issue["source_version_id"] = aux_src_id
            issue["publication_id"] = publication_id

    if text_fallback and not sequences and not measurements:
        _, ev_key = _add_source_and_evidence(
            store, publication_id=publication_id, role="text_fallback",
            source_namespace="manual", path=None, text=text_fallback,
            confidence="auxiliary_text", extraction_method="text_fallback",
            raw_bytes=text_fallback.encode("utf-8"),
        )
        evidence_log.append(ev_key)
        src_id = store.replay_evidence(ev_key)["source_version_id"]
        sequences.extend(_strand_candidates_from_text(
            text_fallback, evidence_key=ev_key, source_version_id=src_id,
            parser=parser, default_gene=gene))

    # 第二层补充：嵌入位图双链序列表（如表 2）区域 OCR + 网格切分候选，全部绑定专利原生段落证据
    from nucleic.image_tables import build_duplex_candidates_from_grid
    native_text_pages = [p for p in pages["pages"] if p["confidence"] == "native" and p["text"].strip()]

    def _native_page_evidence(pred) -> str | None:
        for p in native_text_pages:
            norm_t = p["text"].replace("＇", "'").replace("′", "'").replace("’", "'")
            if pred(norm_t):
                return store.add_evidence(
                    pdf_source_id, raw_text=p["text"], extraction_method="pdf_text_layer",
                    confidence="native", physical_page=p["physical_page"], printed_page=p["printed_page"])
        return None

    mod_def_ev = _native_page_evidence(lambda t: "mA" in t and "O-Me修饰" in t)
    duplex_def_ev = _native_page_evidence(lambda t: ("SS正义链" in t or "正义链" in t) and "反义" in t)
    duplex_table_reports: list[dict[str, Any]] = []
    raster_relations: list[dict[str, Any]] = []
    for p in pages["pages"]:
        for rg in (p.get("raster_grids") or []):
            if rg.get("error") or not rg.get("grid"):
                if rg.get("error"):
                    table_issues.append({"table_id": rg.get("table_id"), "physical_page": p["physical_page"],
                                         "reason": "raster_table_region_ocr_failed",
                                         "source_version_id": pdf_source_id, "publication_id": publication_id,
                                         "risks": [rg["error"]]})
                continue
            pno = p["physical_page"]
            grid = rg["grid"]
            ev_ocr = store.add_evidence(
                pdf_source_id,
                raw_text=rg.get("ocr_text") or "\n".join(" | ".join(r) for r in grid["text_rows"]),
                extraction_method="pdf_raster_table_ocr", confidence="ocr_low_confidence",
                physical_page=pno, printed_page=p["printed_page"],
                bbox_json=json_dump({
                    "table_bbox": rg["bbox"], "clip_bbox": rg.get("clip_bbox"),
                    "cache_key": rg.get("cache_key"),
                    "grid_rows": grid["n_rows"], "grid_cols": grid["n_cols"],
                    "caption": rg.get("caption"),
                }), table_id=rg["table_id"])
            evidence_log.append(ev_ocr)
            parsed_grid = build_duplex_candidates_from_grid(
                grid, physical_page=pno, table_id=rg["table_id"],
                caption=rg.get("caption") or "", evidence_key=ev_ocr,
                source_version_id=pdf_source_id, st25_entries=st25_global, patent_text=all_text,
                gene_evidence_key=None, mod_def_evidence_key=mod_def_ev,
                duplex_def_evidence_key=duplex_def_ev, parser=parser, caption_no=rg.get("caption_no"))
            # 为每个确认靶基因单独绑定含 “<GENE>靶基因” 表述的原生页证据（优先本页原生证据）
            gene_ev_cache: dict[str, str | None] = {}
            for c in parsed_grid["candidates"]:
                tg = c.get("target_gene")
                if tg:
                    if tg not in gene_ev_cache:
                        gene_ev_cache[tg] = (
                            _native_page_evidence(lambda t, g=tg: f"{g}靶基因" in t)
                            or next((store.add_evidence(
                                pdf_source_id, raw_text=np["text"], extraction_method="pdf_text_layer",
                                confidence="native", physical_page=np["physical_page"],
                                printed_page=np["printed_page"]) for np in native_text_pages
                                if np["physical_page"] == pno), ev_ocr))
                    c["gene_evidence_key"] = gene_ev_cache[tg]
            offset = len(sequences)
            sequences.extend(parsed_grid["candidates"])
            for pr in parsed_grid["pair_relations"]:
                a_idx, b_idx = pr["strand_index_pair"]
                pr["strand_index_pair"] = [offset + a_idx, offset + b_idx]
                raster_relations.append(pr)
            duplex_table_reports.append({
                "table_id": rg["table_id"], "physical_page": pno, "caption": rg.get("caption"),
                "bbox": rg["bbox"], "cache_key": rg.get("cache_key"),
                "n_grid_rows": grid["n_rows"], "n_grid_cols": grid["n_cols"],
                "issue": parsed_grid.get("issue"), "roles": parsed_grid.get("roles"),
                "parsed_rows": parsed_grid.get("rows") or [],
            })

    # 化合物名称别名归一（如表 2 名称列 RB-CTN-D1 与表 4 列名 D1）：
    # 仅在尾段精确匹配测量表局部编号、映射唯一且同专利无冲突时归并，保留原始全称与依据
    alias_map: dict[str, str] = {}
    alias_issues: list[dict[str, Any]] = []
    meas_cid_lookup = {str(m["compound_id"]).upper(): str(m["compound_id"])
                       for m in measurements if m.get("compound_id")}
    suffix_to_full: dict[str, set[str]] = {}
    for s in sequences:
        cid = str(s.get("compound_id") or "")
        m_sfx = re.search(r"(?:^|[-_])((?:D|AD|SD|si)\d+)$", cid, re.I)
        if cid and m_sfx and cid.upper() not in meas_cid_lookup:
            suffix_to_full.setdefault(m_sfx.group(1).upper(), set()).add(cid)
    for s in sequences:
        cid = str(s.get("compound_id") or "")
        m_sfx = re.search(r"(?:^|[-_])((?:D|AD|SD|si)\d+)$", cid, re.I)
        if not (cid and m_sfx):
            continue
        sfx = m_sfx.group(1).upper()
        target_meas_cid = meas_cid_lookup.get(sfx)
        if target_meas_cid and len(suffix_to_full.get(sfx, ())) == 1:
            s["original_compound_name"] = s.get("original_compound_name") or cid
            s["compound_id"] = target_meas_cid
            s["compound_alias_basis"] = f"table_full_name_suffix_equals_measurement_id:{cid}->{target_meas_cid}"
            alias_map[cid] = target_meas_cid
        elif target_meas_cid and len(suffix_to_full.get(sfx, ())) > 1:
            alias_issues.append({"full_name": cid, "short_alias": target_meas_cid,
                                 "reason": "ambiguous_multiple_full_names_for_alias"})
    result_extra_bundle_flags = {
        "enable_compound_alias_linking": True,
        "compound_alias_map": alias_map,
        "compound_alias_issues": alias_issues,
    }
    for ai in alias_issues:
        table_issues.append({"table_id": "compound_alias_linking", "physical_page": None,
                             "reason": "ambiguous_compound_alias_not_merged",
                             "source_version_id": pdf_source_id, "publication_id": publication_id,
                             "payload": ai})

    relations = match_relations(sequences, measurements) + raster_relations
    linked_tables = link_cross_page_tables([t for p in pages["pages"] for t in p["tables"]])
    semantic = semantic_extract_interface([{"evidence_key": k} for k in evidence_log], mode=mode)

    result = {
        "publication_id": publication_id, "metadata": meta,
        "source_version_id": pdf_source_id,
        "document_inspection": inspection,
        "low_confidence_pages": low_confidence_pages,
        "sequences": sequences, "measurements": measurements,
        "relations": relations, "evidence_keys": evidence_log,
        "table_issues": table_issues,
        "semantic_layer": semantic, "parser_version": PARSER_VERSION,
        "tables_detected": linked_tables,
        "raster_duplex_tables": duplex_table_reports,
        "extraction_mode": mode,
        **result_extra_bundle_flags,
    }
    result["source_priority_report"] = reconcile_sources(result, mode=mode)
    result["relation_verification"] = verify_relations(store, result)
    return result


def _ensure_publication(store: Store, publication_id: int | None, meta: dict[str, Any]) -> int:
    if publication_id is not None:
        return publication_id
    with connect(store.path) as conn:
        if meta["publication_number"]:
            row = conn.execute("SELECT id FROM patent_publication WHERE publication_number=?",
                               (meta["publication_number"],)).fetchone()
            if row:
                if meta.get("title"):
                    conn.execute(
                        "UPDATE patent_publication SET title=COALESCE(NULLIF(title,''), ?) WHERE id=?",
                        (meta["title"], int(row["id"])))
                return int(row["id"])
        return insert_row(conn, "patent_publication", {
            "authority": meta["authority"] or "UNKNOWN",
            "publication_number": meta["publication_number"] or "LOCAL_" + sha256_text(str(meta))[:12],
            "title": meta.get("title"), "language": meta["language"],
            "metadata_json": json_dump(meta),
        })


def match_relations(sequences: list[dict[str, Any]], measurements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """候选关系匹配：局部分子编号 / SEQ ID NO / 互补证据；冲突保留入审核。"""
    relations: list[dict[str, Any]] = []
    by_compound: dict[str, list[int]] = {}
    for idx, s in enumerate(sequences):
        cid = s.get("compound_id")
        if cid:
            by_compound.setdefault(cid, []).append(idx)
    for m in measurements:
        cid = m.get("compound_id")
        candidates = by_compound.get(cid, []) if cid else []
        basis = "local_compound_id" if len(candidates) == 1 else (
            "ambiguous_local_compound_id_multiple_candidates" if len(candidates) > 1 else "unmatched")
        relation = {
            "compound_id": cid, "sequence_candidates": candidates,
            "measurement": m, "match_basis": basis,
            "status": "candidate" if basis == "local_compound_id" else "conflict",
            "conflict": None if basis == "local_compound_id" else (
                "多个序列共享同一分子编号" if len(candidates) > 1 else "无法定位对应序列编号"),
        }
        relations.append(relation)
    # 双链配对候选：按邻近 SEQ ID NO（奇偶）仅生成候选，需互补编辑距离作证据
    by_seqid = {s["seq_id_no"]: s for s in sequences if s.get("seq_id_no")}
    for sid, sense in sorted(by_seqid.items()):
        anti = by_seqid.get(sid + 1)
        if not anti:
            continue
        dist = reverse_complement_edit_distance(sense["normalized_sequence"], anti["normalized_sequence"])
        relations.append({
            "pair": [sid, sid + 1], "match_basis": "adjacent_seq_id_plus_complementarity",
            "edit_distance": dist,
            "status": "candidate" if dist is not None and dist <= 6 else "conflict",
            "conflict": None if dist is not None and dist <= 6 else "相邻序号不满足互补阈值或长度差异过大",
            "note": "仅为候选关系，不自动生成互补链作为真实专利记录",
        })
    return relations


def persist_candidates(store: Store, bundle: dict[str, Any]) -> dict[str, Any]:
    """将候选包写入结构化库（原始值、标准化值、QC 与证据分离）。"""
    from nucleic.workflow import persist_source_conflicts
    counts = {"compound": 0, "strand": 0, "mod_annotation": 0, "experiment": 0,
              "measurement": 0, "relation": 0, "table_audit": 0}
    counts["source_conflicts"] = persist_source_conflicts(store, bundle)
    with connect(store.path) as conn:
        for issue in bundle.get("table_issues") or []:
            insert_row(conn, "table_audit", {
                "source_version_id": issue.get("source_version_id"),
                "publication_id": issue.get("publication_id"),
                "table_id": issue.get("table_id"),
                "physical_page": issue.get("physical_page"),
                "reason": issue.get("reason") or "row_shift_risk",
                "payload_json": json_dump({"risks": issue.get("risks"), **issue.get("payload", {})}),
                "status": "pending_review", "created_at": utc_now(),
            })
            counts["table_audit"] += 1
        def _ev_id_by_key(key: str | None) -> int | None:
            if not key:
                return None
            r = conn.execute("SELECT id FROM evidence WHERE evidence_key=?", (key,)).fetchone()
            return int(r["id"]) if r else None

        def _upsert_gene(symbol: str | None) -> int | None:
            sym = str(symbol or "").strip().upper()
            if not sym:
                return None
            grow = conn.execute("SELECT id FROM gene WHERE symbol=? ORDER BY id LIMIT 1", (sym,)).fetchone()
            if grow:
                return int(grow["id"])
            return insert_row(conn, "gene", {
                "symbol": sym, "taxonomy_id": None, "organism": "human", "source_gene_id": None,
            })

        seq_by_cid: dict[str, list[int]] = {}
        strand_ids_by_seq_index: list[int] = []
        seqid_to_strand: dict[int, int] = {}
        rev_by_cid: dict[str, int] = {}
        for idx, s in enumerate(bundle["sequences"]):
            cid = s.get("compound_id") or f"AUTO_{bundle['publication_id']}_{idx}"
            compound_id = conn.execute(
                "SELECT id FROM compound WHERE publication_id=? AND id_scope='publication' AND source_compound_id=?",
                (bundle["publication_id"], cid)).fetchone()
            if compound_id:
                comp_id = int(compound_id["id"])
            else:
                comp_id = insert_row(conn, "compound", {
                    "publication_id": bundle["publication_id"], "source_compound_id": cid,
                    "id_scope": "publication", "status": "candidate",
                })
                counts["compound"] += 1
            max_rev = conn.execute(
                "SELECT COALESCE(MAX(revision_no), 0) AS n FROM compound_revision WHERE compound_id=?",
                (comp_id,)).fetchone()["n"]
            rev_id = insert_row(conn, "compound_revision", {
                "compound_id": comp_id, "revision_no": int(max_rev) + 1, "status": "normalized",
                "qc_grade": s["qc_grade"], "risk_tags_json": json_dump(s["risk_tags"]),
                "parse_version": PARSER_VERSION, "created_at": utc_now(),
            })
            inferred_role = s.get("role") if s.get("role") in ("antisense", "sense") else "unknown"
            strand_id = insert_row(conn, "strand", {
                "compound_revision_id": rev_id, "role": inferred_role,
                "role_raw": json_dump({"basis": s.get("role_basis"),
                                       "extraction_method": s.get("extraction_method"),
                                       "source_priority": s.get("source_priority"),
                                       "original_compound_name": s.get("original_compound_name"),
                                       "compound_alias_basis": s.get("compound_alias_basis"),
                                       "table_id": s.get("table_id"), "table_row": s.get("table_row"),
                                       "cell_bbox": s.get("cell_bbox"),
                                       "seq_id_basis": s.get("seq_id_basis"),
                                       "target_gene": s.get("target_gene")}),
                "seq_id_no": s.get("seq_id_no"),
                "seq_id_scope": f"source_version:{s.get('source_version_id')}",
                "raw_sequence": s["raw_sequence"], "raw_mod_notation": s.get("raw_mod_notation"),
                "raw_direction": None, "normalized_sequence": s["normalized_sequence"],
                "normalized_direction": s["direction"], "polymer_type": s["polymer_type"],
                "parse_status": s["qc_grade"], "quality_grade": s["qc_grade"],
                "created_at": utc_now(),
            })
            counts["strand"] += 1
            ev_row = conn.execute("SELECT id FROM evidence WHERE evidence_key=?", (s["evidence_key"],)).fetchone()
            if ev_row:
                insert_row(conn, "observation_evidence", {
                    "evidence_id": ev_row["id"], "entity_type": "strand", "entity_id": strand_id,
                    "field_path": "raw_sequence", "role": "supports",
                })
                if s.get("raw_mod_notation"):
                    insert_row(conn, "observation_evidence", {
                        "evidence_id": ev_row["id"], "entity_type": "strand", "entity_id": strand_id,
                        "field_path": "modification_notation", "role": "supports",
                    })
            # 修饰语义定义（如 [0078] mA/mU/mC/mG 为 2'-O-Me 修饰）与靶基因段落证据绑定到对应字段
            mod_def_ev_id = _ev_id_by_key(s.get("mod_definition_evidence_key"))
            if mod_def_ev_id and s.get("raw_mod_notation"):
                insert_row(conn, "observation_evidence", {
                    "evidence_id": mod_def_ev_id, "entity_type": "strand", "entity_id": strand_id,
                    "field_path": "modification_semantics", "role": "supports",
                })
            gene_ev_id = _ev_id_by_key(s.get("gene_evidence_key"))
            if gene_ev_id and s.get("target_gene"):
                insert_row(conn, "observation_evidence", {
                    "evidence_id": gene_ev_id, "entity_type": "strand", "entity_id": strand_id,
                    "field_path": "target_gene", "role": "supports",
                })
            for ann in s["mod_result"]["annotations"]:
                insert_row(conn, "mod_annotation", {
                    "strand_id": strand_id, "raw_token": ann["raw_token"],
                    "token_start": ann["token_start"], "token_end": ann["token_end"],
                    "base": ann["base"], "standard_code": ann["standard_code"],
                    "category": ann["category"], "coordinate_type": ann["coordinate_type"],
                    "position": ann["position"], "dict_version": ann["dict_version"],
                    "parse_status": "pending_review" if ann["review_status"] != "verified" else "parsed",
                    "evidence_id": ev_row["id"] if ev_row else None,
                })
                counts["mod_annotation"] += 1
            for issue in s["qc_issues"]:
                insert_row(conn, "qc_issue", {
                    "entity_type": "strand", "entity_id": strand_id,
                    "rule_id": issue["rule_id"], "severity": issue["severity"],
                    "message": issue["message"], "evidence_id": ev_row["id"] if ev_row else None,
                    "created_at": utc_now(),
                })
            # 方向转换可靠性 QC 在提取持久化阶段即落库（warning 级，原始修饰记法不删除）
            from nucleic.association_guard import sync_direction_reliability_qc
            sync_direction_reliability_qc(
                conn, entity_type="strand", entity_id=strand_id,
                mod_notation=s.get("raw_mod_notation"),
                plain_seq=s.get("normalized_sequence") or s.get("raw_sequence") or "",
                evidence_id=ev_row["id"] if ev_row else None)
            seq_by_cid.setdefault(cid, []).append(strand_id)
            strand_ids_by_seq_index.append(strand_id)
            rev_by_cid[cid] = rev_id
            if s.get("seq_id_no") is not None:
                seqid_to_strand[int(s["seq_id_no"])] = strand_id

        for m in bundle["measurements"]:
            cid = m.get("compound_id")
            # 优先把测量挂到明确角色为 antisense 且属于同一化合物的链所在修订（双链格式以反义链为粒度）
            cands_for_m = seq_by_cid.get(cid, []) if cid else []
            anti_rows = [conn.execute("SELECT id, compound_revision_id FROM strand WHERE id=? AND role='antisense'",
                                      (sid,)).fetchone() for sid in cands_for_m]
            anti_rows = [r for r in anti_rows if r is not None]
            strand_id = int(anti_rows[0]["id"]) if anti_rows else (cands_for_m[0] if cands_for_m else None)
            if strand_id:
                rev_id = conn.execute("SELECT compound_revision_id FROM strand WHERE id=?", (strand_id,)).fetchone()[0]
                comp_row = conn.execute("SELECT compound_id FROM compound_revision WHERE id=?", (rev_id,)).fetchone()
                comp_id = comp_row[0]
            else:
                unlinked = conn.execute(
                    "SELECT id FROM compound WHERE publication_id=? AND id_scope='publication' "
                    "AND source_compound_id='UNLINKED'", (bundle["publication_id"],)).fetchone()
                if unlinked:
                    comp_id = int(unlinked["id"])
                else:
                    comp_id = insert_row(conn, "compound", {
                        "publication_id": bundle["publication_id"],
                        "source_compound_id": "UNLINKED",
                        "id_scope": "publication", "status": "candidate",
                    })
                    counts["compound"] += 1
                max_rev = conn.execute(
                    "SELECT COALESCE(MAX(revision_no), 0) AS n FROM compound_revision WHERE compound_id=?",
                    (comp_id,)).fetchone()["n"]
                rev_id = insert_row(conn, "compound_revision", {
                    "compound_id": comp_id, "revision_no": int(max_rev) + 1, "status": "pending_review",
                    "created_at": utc_now(),
                })
            gene_id_val = _upsert_gene(m.get("target_gene"))
            exp_id = insert_row(conn, "experiment", {
                "compound_revision_id": rev_id, "source_experiment_id": m.get("table_id"),
                "gene_id": gene_id_val,
                "cell_line_raw": m.get("cell_line_raw"),
                "concentration_raw": m.get("concentration_raw"),
                "time_raw": m.get("time_raw"),
                "assay_method_raw": m.get("assay_definition") or m.get("assay_method_raw"),
                "delivery_method_raw": m.get("delivery_method_raw"),
                "header_json": json_dump(m.get("header", [])),
                "footnote": "\n".join(m.get("footnotes", [])) or None,
                "status": "candidate", "created_at": utc_now(),
            })
            counts["experiment"] += 1
            m_ev_row = conn.execute("SELECT id FROM evidence WHERE evidence_key=?", (m["evidence_key"],)).fetchone()
            if m_ev_row:
                insert_row(conn, "observation_evidence", {
                    "evidence_id": m_ev_row["id"], "entity_type": "experiment", "entity_id": exp_id,
                    "field_path": "experiment_conditions", "role": "supports",
                })
                if gene_id_val:
                    insert_row(conn, "observation_evidence", {
                        "evidence_id": m_ev_row["id"], "entity_type": "experiment", "entity_id": exp_id,
                        "field_path": "target_gene", "role": "supports",
                    })
            meas_id = insert_row(conn, "measurement", {
                "experiment_id": exp_id, "source_location": f"{m.get('table_id')}#r{m.get('table_row')}c{m.get('table_col')}",
                "raw_metric_name": m["raw_metric_name"], "raw_value": m["raw_value"],
                "raw_unit": m.get("raw_unit"), "metric_type": m["metric_type"],
                "numeric_value": m["numeric_value"], "unit": m.get("raw_unit"),
                "status": "normalized", "created_at": utc_now(),
            })
            counts["measurement"] += 1
            ev_row = conn.execute("SELECT id FROM evidence WHERE evidence_key=?", (m["evidence_key"],)).fetchone()
            if ev_row:
                insert_row(conn, "observation_evidence", {
                    "evidence_id": ev_row["id"], "entity_type": "measurement", "entity_id": meas_id,
                    "field_path": "raw_value", "role": "supports",
                })
            for issue in m["qc_issues"]:
                insert_row(conn, "qc_issue", {
                    "entity_type": "measurement", "entity_id": meas_id,
                    "rule_id": issue["rule_id"], "severity": issue["severity"],
                    "message": issue["message"], "evidence_id": ev_row["id"] if ev_row else None,
                    "created_at": utc_now(),
                })
            if strand_id:
                insert_row(conn, "relation", {
                    "from_type": "strand", "from_id": strand_id,
                    "to_type": "experiment", "to_id": exp_id,
                    "relation_type": "compound_measurement",
                    "match_basis": "local_compound_id", "match_method": "deterministic",
                    "status": "candidate", "created_at": utc_now(),
                })
                counts["relation"] += 1
        for rel in bundle["relations"]:
            if "strand_index_pair" in rel:
                idx_pair = rel.get("strand_index_pair") or []
                if len(idx_pair) != 2 or not all(0 <= int(i) < len(strand_ids_by_seq_index) for i in idx_pair):
                    continue
                s_from, s_to = (strand_ids_by_seq_index[int(idx_pair[0])],
                                strand_ids_by_seq_index[int(idx_pair[1])])
                ev_id = _ev_id_by_key(rel.get("evidence_key"))
                insert_row(conn, "relation", {
                    "from_type": "strand", "from_id": s_from,
                    "to_type": "strand", "to_id": s_to,
                    "relation_type": rel.get("relation_type") or "duplex_pair",
                    "evidence_id": ev_id,
                    "match_basis": rel.get("match_basis") or "raster_table_row_duplex",
                    "match_method": rel.get("match_method") or "table_row_pair_plus_complementarity",
                    "candidates_json": json_dump({"original_compound_name": rel.get("original_compound_name"),
                                                  "target_gene": rel.get("target_gene"),
                                                  "note": rel.get("note")}),
                    "status": rel.get("status", "candidate"), "created_at": utc_now(),
                })
                counts["relation"] += 1
                continue
            if "pair" in rel:
                sid_pair = rel.get("pair") or []
                s_from = seqid_to_strand.get(int(sid_pair[0])) if len(sid_pair) == 2 else None
                s_to = seqid_to_strand.get(int(sid_pair[1])) if len(sid_pair) == 2 else None
                if not s_from or not s_to:
                    continue
                ev_row_rel = (conn.execute("SELECT id FROM evidence WHERE evidence_key=?",
                                           (rel["evidence_key"],)).fetchone()
                              if rel.get("evidence_key") else None)
                insert_row(conn, "relation", {
                    "from_type": "strand", "from_id": s_from,
                    "to_type": "strand", "to_id": s_to,
                    "relation_type": "duplex_pair",
                    "evidence_id": ev_row_rel["id"] if ev_row_rel else None,
                    "match_basis": rel.get("match_basis") or "adjacent_seq_id_plus_complementarity",
                    "match_method": "deterministic_complementarity",
                    "candidates_json": json_dump({"seq_id_pair": sid_pair,
                                                  "edit_distance": rel.get("edit_distance"),
                                                  "note": rel.get("note")}),
                    "conflict": rel.get("conflict"), "status": rel.get("status", "candidate"),
                    "created_at": utc_now(),
                })
                counts["relation"] += 1
                continue
            cid = rel.get("compound_id")
            cand_ids = seq_by_cid.get(cid, []) if cid else []
            rid = rev_by_cid.get(cid) if cid else None
            if not rid or not cand_ids:
                continue  # 无真实端点时不写占位关系，进入 table_audit 待审
            insert_row(conn, "relation", {
                "from_type": "compound_revision", "from_id": rid,
                "to_type": "strand", "to_id": cand_ids[0],
                "relation_type": "compound_seqid",
                "match_basis": rel["match_basis"], "match_method": "deterministic",
                "candidates_json": json_dump({"compound_id": cid, "strand_ids": cand_ids,
                                              "candidate_indices": rel.get("sequence_candidates", [])}),
                "conflict": rel.get("conflict"), "status": rel.get("status", "candidate"),
                "created_at": utc_now(),
            })
            counts["relation"] += 1
    return counts
