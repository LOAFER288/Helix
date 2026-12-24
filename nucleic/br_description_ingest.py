"""BR-4 出版方描述文本层候选入库（仅生成带证据的 raw 候选，不绕过证据闸门）。

- 逐行登记可重放原文证据（publisher_html_table，含表 ID、行号与 SHA-256）；
- 用 v0.7.3 既有 `_sequence_entries_to_candidates` 与 `ModificationParser` 生成合规候选结构；
- 只做确定性解析，不猜测靶基因、不填补 0、不自动纠错 OCR 字符；
- 上游证据闸门、审核哈希绑定与发布冻结继续有效。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nucleic.db import sha256_text
from nucleic.description_html import DESCRIPTION_PARSER_VERSION, parse_description_tables
from nucleic.extraction import _add_source_and_evidence, _sequence_entries_to_candidates
from nucleic.modifications import ModificationParser

INGEST_VERSION = "br-desc-ingest-v0.8.0"
_BASES = set("ACGUTN")
_CONFUSABLE = set("Il1O0")


def _valid_candidate_sequence(seq: str) -> bool:
    if not (15 <= len(seq) <= 80):
        return False
    up = seq.upper()
    if sum(1 for c in up if c in _BASES) < 15:
        return False
    if any(c in _CONFUSABLE for c in up):
        return False
    return True


def ingest_description_sequences(store: Any, bundle: dict[str, Any], *,
                                 html_aux_path: str | Path,
                                 publication_id: int | None = None,
                                 max_sequences: int = 2000) -> dict[str, Any]:
    """把描述文本层表格序列转成带证据的 raw 候选，追加到 bundle['sequences']。"""
    html_path = Path(html_aux_path)
    html = html_path.read_text(encoding="utf-8", errors="replace")
    parsed = parse_description_tables(html)
    parser = ModificationParser()
    src_id, _ = _add_source_and_evidence(
        store, publication_id=publication_id, role="publisher_html",
        source_namespace="publisher_html_description", path=html_path,
        text=html, confidence="auxiliary_text", extraction_method="publisher_html_description",
        uri=bundle.get("br_pipeline", {}).get("source_url"),
    )
    from nucleic.br_pipeline import _SEQ_ID_RE, _clean_seq_cell
    seen: set[tuple[str, str]] = {(str(s.get("raw_sequence") or "").upper(),
                                   str(s.get("raw_mod_notation") or "")) for s in bundle.get("sequences") or []}
    added = 0
    rows_scanned = 0
    truncated = False
    for table in parsed["tables"]:
        pending_seq_id: int | None = None
        for ridx, row in enumerate(table["rows"], 1):
            rows_scanned += 1
            for cidx, cell in enumerate(row, 1):
                m = _SEQ_ID_RE.search(cell)
                if m and len(cell) < 40:
                    pending_seq_id = int(m.group(1))
                    continue
                seq, sid = _clean_seq_cell(cell)
                if not seq or not _valid_candidate_sequence(seq):
                    continue
                key = (seq.upper(), "")
                if key in seen:
                    continue
                if added >= max_sequences:
                    truncated = True
                    break
                raw_row = " | ".join(row)
                ev_key = store.add_evidence(
                    src_id, raw_text=raw_row, extraction_method="publisher_html_table",
                    confidence="auxiliary_text", table_id=table["table_id"],
                    table_row=ridx, table_col=cidx, parser_version=DESCRIPTION_PARSER_VERSION,
                )
                cand = _sequence_entries_to_candidates(
                    [{"sequence": seq, "seq_id_no": sid or pending_seq_id,
                      "raw_block": raw_row, "physical_page": None}],
                    evidence_key=ev_key, source_version_id=src_id,
                    parser=parser, confidence="auxiliary_text")[0]
                cand.update({
                    "compound_id": f"DESC_{table['table_id']}_r{ridx}c{cidx}",
                    "extraction_method": "publisher_html_table",
                    "role": "unknown", "role_basis": "not_determined_from_description_table",
                    "original_compound_name": None, "table_id": table["table_id"], "table_row": ridx,
                    "raw_mod_notation": seq if any(ch.islower() or ch in "+*()[]" for ch in seq) else None,
                    "br_origin": "publisher_html_description",
                })
                bundle["sequences"].append(cand)
                seen.add(key)
                added += 1
            if truncated:
                break
        if truncated:
            break
    return {"ingest_version": INGEST_VERSION, "source_version_id": src_id,
            "html_sha256": sha256_text(html), "description_tables": len(parsed["tables"]),
            "rows_scanned": rows_scanned, "sequences_added": added,
            "truncated": truncated, "max_sequences": max_sequences}
