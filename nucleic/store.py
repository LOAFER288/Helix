"""B1/B5/B11/B+：结构化数据库仓储层、证据原文重放、原子审核、有效修订与完整发布冻结。

所有写操作使用单个 SQLite 事务；原始字段通过触发器不可覆盖；
人工修订生成新的有效 revision 行，旧版本保留并可在历史中追溯；
review / 修订事件 / 修订历史 / QC 状态在同一个事务中提交，任一失败整体回滚。
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from nucleic import PARSER_VERSION, SCHEMA_VERSION
from nucleic.db import (connect, db_path, get_row, init_db, insert_row, json_dump,
                        json_load, sha256_bytes, sha256_text, utc_now)
from nucleic.qc import (ALL_STATES, can_transition, quality_grade, risk_tags, run_qc)


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = path
        init_db(path)

    def conn(self) -> sqlite3.Connection:
        target = db_path(self.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    # ---- 来源与证据 ----
    def register_source(self, data: dict[str, Any], *, raw_bytes: bytes | None = None,
                        conn: sqlite3.Connection | None = None) -> int:
        own = conn is None
        conn = conn or self.conn()
        try:
            payload = dict(data)
            payload.setdefault("acquired_at", utc_now())
            if raw_bytes is not None:
                payload["sha256"] = sha256_bytes(raw_bytes)
                payload["byte_size"] = len(raw_bytes)
            elif not payload.get("sha256"):
                raise ValueError("source sha256 or raw_bytes required")
            payload.setdefault("byte_size", 0)
            # 同一原件重复导入时幂等复用既有不可变版本，避免因唯一约束中断提取任务
            existing = conn.execute(
                "SELECT id FROM source_version WHERE source_namespace=? AND sha256=? AND role=?",
                (payload.get("source_namespace"), payload["sha256"], payload.get("role")),
            ).fetchone()
            if existing:
                return int(existing["id"])
            source_id = insert_row(conn, "source_version", payload)
            if own:
                conn.commit()
            return source_id
        finally:
            if own:
                conn.close()

    def add_evidence(self, source_version_id: int, *, raw_text: str,
                     extraction_method: str, evidence_key: str | None = None,
                     confidence: str = "native", parser_version: str = PARSER_VERSION,
                     **location: Any) -> str:
        """写入可回放证据并返回证据键；内容哈希用于库内防篡改校验。"""
        with connect(self.path) as conn:
            key = evidence_key or sha256_text(f"{source_version_id}|{extraction_method}|{location}|{raw_text}")[:24]
            row = conn.execute("SELECT evidence_key FROM evidence WHERE evidence_key=?", (key,)).fetchone()
            if row:
                return row["evidence_key"]
            insert_row(conn, "evidence", {
                "source_version_id": source_version_id, "evidence_key": key,
                "raw_text": raw_text, "raw_text_sha256": sha256_text(raw_text),
                "extraction_method": extraction_method, "parser_version": parser_version,
                "confidence": confidence, "created_at": utc_now(),
                **{k: v for k, v in location.items() if v is not None},
            })
            return key

    @staticmethod
    def _norm_text(text: str | None) -> str:
        return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")

    def _reextract_from_original(self, ev: dict[str, Any], src: dict[str, Any],
                                 path: Path) -> dict[str, Any]:
        """独立重新打开原件，按证据位置重新提取内容；仅支持可确定性定位的方法。"""
        method = ev["extraction_method"]
        page_no = ev.get("physical_page")
        raw_text = ev.get("raw_text") or ""
        try:
            if method in ("pdf_text_layer", "pdf_st25_cross_page"):
                if not page_no:
                    return {"supported": True, "error": "missing_physical_page"}
                import pymupdf
                doc = pymupdf.open(str(path))
                try:
                    page = doc[int(page_no) - 1]
                    bbox = json_load(ev.get("bbox_json"))
                    if bbox and method == "pdf_text_layer":
                        rect = pymupdf.Rect(*bbox[:4])
                        text = page.get_textbox(rect) or ""
                    else:
                        text = page.get_text("text") or ""
                finally:
                    doc.close()
                if raw_text == "[NO TEXT LAYER]":
                    return {"supported": True, "text": "", "expected_placeholder": True}
                return {"supported": True, "text": text}
            if method == "pdf_native_table":
                if not page_no or not ev.get("table_id") or not ev.get("table_row"):
                    return {"supported": True, "error": "missing_table_location"}
                import pymupdf
                from nucleic.documents import parse_inline_text_table
                doc = pymupdf.open(str(path))
                try:
                    page = doc[int(page_no) - 1]
                    tid = str(ev["table_id"])
                    if "_inline_" in tid:
                        page_text = page.get_text("text") or ""
                        tables = parse_inline_text_table(page_text, page_no=int(page_no))
                        tab = next((t for t in tables if t["table_id"] == tid), None)
                        rows = tab["rows"] if tab else None
                    else:
                        rows = None
                        finder = page.find_tables()
                        m = re.search(r"_t(\d+)$", tid)
                        if m:
                            idx = int(m.group(1)) - 1
                            if 0 <= idx < len(finder.tables):
                                rows = [[c if c is not None else "" for c in row]
                                        for row in (finder.tables[idx].extract() or [])]
                finally:
                    doc.close()
                if rows is None:
                    return {"supported": True, "error": "table_not_found"}
                row_idx = int(ev["table_row"]) - 1
                if not (0 <= row_idx < len(rows)):
                    return {"supported": True, "error": "row_not_found"}
                return {"supported": True, "text": " | ".join(rows[row_idx])}
            if method in ("pdf_ocr_local", "pdf_text_layer+ocr_local", "pdf_ocr_table"):
                from nucleic.documents import _rows_from_ocr_lines
                from nucleic.ocr import OCRClient
                if not page_no:
                    return {"supported": True, "error": "missing_physical_page"}
                res = OCRClient().recognize_pdf_page(path, int(page_no))
                if res.get("status") != "ok":
                    return {"supported": True, "error": f"ocr_not_available_or_failed:{res.get('error')}"}
                if method == "pdf_ocr_local":
                    return {"supported": True, "text": res.get("text") or ""}
                if method == "pdf_text_layer+ocr_local":
                    import pymupdf
                    doc = pymupdf.open(str(path))
                    try:
                        native = doc[int(page_no) - 1].get_text("text") or ""
                    finally:
                        doc.close()
                    combined = ((native + "\n[OCR_LOW_CONFIDENCE]\n" + (res.get("text") or ""))
                                if native.strip() else (res.get("text") or ""))
                    return {"supported": True, "text": combined}
                rows = _rows_from_ocr_lines(res.get("lines") or [])
                row_idx = int(ev.get("table_row") or 0) - 1
                if not (0 <= row_idx < len(rows)):
                    return {"supported": True, "error": "ocr_table_row_not_found"}
                return {"supported": True, "text": " | ".join(rows[row_idx])}
            if method == "pdf_raster_table_ocr":
                from nucleic.ocr import OCRClient
                if not page_no:
                    return {"supported": True, "error": "missing_physical_page"}
                info = json_load(ev.get("bbox_json")) or {}
                client = OCRClient()
                clip = info.get("clip_bbox")
                if not clip and info.get("cache_key"):
                    # 兼容历史证据：从区域 OCR 缓存元数据恢复当时的原始裁剪框
                    cf = client._cache_path(str(info["cache_key"]))
                    if cf.exists():
                        cached_meta = json_load(cf.read_text(encoding="utf-8")) or {}
                        clip = cached_meta.get("clip_pdf_rect")
                clip = clip or info.get("table_bbox")
                if not clip or len(clip) < 4:
                    return {"supported": True, "error": "missing_region_clip"}
                res = client.recognize_region(path, int(page_no), clip[:4], dpi=300)
                if res.get("status") != "ok":
                    return {"supported": True,
                            "error": f"region_ocr_not_available_or_failed:{res.get('error')}"}
                return {"supported": True, "text": res.get("text") or ""}
            if method == "publisher_html_parse":
                from nucleic.documents import parse_publisher_html
                text = path.read_text(encoding="utf-8", errors="replace")
                return {"supported": True, "text": parse_publisher_html(text)["text"]}
            if method == "publisher_html_table":
                from nucleic.documents import parse_publisher_html
                text = path.read_text(encoding="utf-8", errors="replace")
                tables = [rows for rows in parse_publisher_html(text)["tables"] if rows]
                m = re.search(r"html_t(\d+)$", str(ev.get("table_id") or ""))
                if not m:
                    return {"supported": True, "error": "missing_table_location"}
                idx = int(m.group(1)) - 1
                row_idx = int(ev.get("table_row") or 0) - 1
                if not (0 <= idx < len(tables)) or not (0 <= row_idx < len(tables[idx])):
                    return {"supported": True, "error": "table_or_row_not_found"}
                return {"supported": True, "text": " | ".join(tables[idx][row_idx])}
            if method == "curated_tsv_row":
                import csv
                with path.open("r", encoding="utf-8-sig", newline="") as f:
                    reader = csv.DictReader(f, delimiter="\t")
                    target = int(ev.get("table_row") or 0) - 2
                    for idx, row in enumerate(reader):
                        if idx == target:
                            return {"supported": True,
                                    "text": "\t".join(f"{k}={v}" for k, v in row.items())}
                return {"supported": True, "error": "row_not_found"}
            if method in ("st25_text", "st26_xml"):
                text = path.read_text(encoding="utf-8", errors="replace")
                extra: dict[str, Any] = {}
                if method == "st25_text":
                    from nucleic.documents import parse_st25
                    extra["entry_count"] = len(parse_st25(text))
                else:
                    from nucleic.documents import parse_st26_xml
                    extra["entry_count"] = len(parse_st26_xml(text))
                return {"supported": True, "text": text, **extra}
            # 其余文本类证据：若原件是文本，直接读取对比；二进制则仅能做哈希核验
            try:
                if path.stat().st_size <= 5_000_000:
                    data = path.read_bytes()
                    if b"\x00" not in data[:4096]:
                        return {"supported": True, "text": data.decode("utf-8", "replace")}
            except OSError:
                pass
            return {"supported": False, "reason": f"no_reextractor_for:{method}"}
        except Exception as exc:  # 原件损坏或解析器异常：明确记为失败而非成功
            return {"supported": True, "error": f"{type(exc).__name__}: {exc}"}

    def replay_evidence(self, evidence_key: str, *, verify_original: bool = True) -> dict[str, Any]:
        """证据回放：库内文本哈希 + 独立重新打开原件按位置重新提取并对比。

        status 取值：
          replayed_ok              原件哈希一致、重新提取内容一致且库内文本校验一致
          text_checksum_failed     库内文本被改动或哈希不一致
          original_missing         原件路径未登记或文件已不存在
          original_changed         原件文件 SHA-256 与登记版本不一致
          parser_changed           原件未变但解析器版本变化导致重新提取内容不同
          original_content_mismatch 原件未变、解析器版本相同但重新提取内容不同
          reextract_failed         重新提取过程出错或位置无法定位
          reextract_unsupported    该方法暂不支持从原件自动重新提取（不宣称重放成功）
        """
        with connect(self.path) as conn:
            row = conn.execute("SELECT * FROM evidence WHERE evidence_key=?", (evidence_key,)).fetchone()
            if not row:
                raise KeyError(f"evidence not found: {evidence_key}")
            ev = dict(row)
            src_row = conn.execute("SELECT * FROM source_version WHERE id=?",
                                   (ev["source_version_id"],)).fetchone()
            src = dict(src_row) if src_row else None
        checksum_ok = sha256_text(ev["raw_text"]) == ev["raw_text_sha256"]
        out: dict[str, Any] = {
            **ev, "bbox": json_load(ev.get("bbox_json")),
            "header_json": None,
            "checksum_ok": checksum_ok,
            "source_version": src,
            "verify_original": verify_original,
        }
        if not verify_original:
            out.update({"replayed_ok": False, "status": "checksum_only",
                        "message": "仅校验库内文本哈希，未核验原件，不宣称为原文重放成功"})
            return out
        if not checksum_ok:
            out.update({"replayed_ok": False, "status": "text_checksum_failed",
                        "message": "库内保存的原始文本与登记哈希不一致"})
            return out
        path_ref = (src or {}).get("path_ref")
        path = Path(path_ref) if path_ref else None
        if not path or not path.exists():
            out.update({"replayed_ok": False, "status": "original_missing",
                        "message": f"原件不可访问：{path_ref or '未登记路径'}"})
            return out
        actual_sha = sha256_bytes(path.read_bytes())
        if actual_sha != (src or {}).get("sha256"):
            out.update({"replayed_ok": False, "status": "original_changed",
                        "message": "原件文件哈希与登记的 source_version 不一致，可能已被替换或修改"})
            return out
        reex = self._reextract_from_original(ev, src or {}, path)
        out["reextract_supported"] = bool(reex.get("supported"))
        if reex.get("error"):
            out.update({"replayed_ok": False, "status": "reextract_failed",
                        "message": f"按证据位置重新提取失败：{reex['error']}"})
            return out
        if not reex.get("supported"):
            out.update({"replayed_ok": False, "status": "reextract_unsupported",
                        "message": reex.get("reason", "unsupported")})
            return out
        if reex.get("expected_placeholder"):
            match = not str(reex.get("text") or "").strip()
        else:
            match = self._norm_text(reex.get("text")) == self._norm_text(ev["raw_text"])
        out["reextracted_text"] = reex.get("text")
        out["reextract_match"] = match
        if reex.get("entry_count") is not None:
            out["reextracted_entries"] = reex["entry_count"]
        if match:
            out.update({"replayed_ok": True, "status": "replayed_ok",
                        "message": "原件哈希、库内文本哈希与重新提取内容全部一致"})
        elif ev.get("parser_version") != PARSER_VERSION:
            out.update({"replayed_ok": False, "status": "parser_changed",
                        "message": f"解析器版本变化：证据记录 {ev.get('parser_version')}，当前 {PARSER_VERSION}"})
        else:
            out.update({"replayed_ok": False, "status": "original_content_mismatch",
                        "message": "原件未变但重新提取内容与历史证据不一致"})
        return out

    # ---- 通用查询 ----
    def get(self, table: str, row_id: int) -> dict[str, Any] | None:
        if table not in self.tables():
            raise ValueError(f"unknown table: {table}")
        with connect(self.path) as conn:
            return get_row(conn, table, row_id)

    def tables(self) -> list[str]:
        with connect(self.path) as conn:
            return [r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]

    def find(self, table: str, where: str = "1=1", params: tuple = ()) -> list[dict[str, Any]]:
        if table not in self.tables():
            raise ValueError(f"unknown table: {table}")
        with connect(self.path) as conn:
            return [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE {where}", params)]

    @staticmethod
    def current_revision_filter(alias: str = "cr") -> str:
        """仅保留每个化合物当前有效 revision（最高 revision_no）。"""
        return (f"{alias}.revision_no = (SELECT MAX(cr2.revision_no) FROM compound_revision cr2 "
                f"WHERE cr2.compound_id = {alias}.compound_id)")

    # ---- 审核与修订 ----
    _STATUS_TABLES = {"compound_revision": "compound_revision", "experiment": "experiment",
                      "measurement": "measurement", "compound": "compound", "relation": "relation"}

    def _set_status_conn(self, conn: sqlite3.Connection, entity_type: str, entity_id: int,
                         status: str) -> None:
        if entity_type not in self._STATUS_TABLES or (status not in ALL_STATES and entity_type != "relation"):
            raise ValueError("invalid entity_type/status")
        table = self._STATUS_TABLES[entity_type]
        row = get_row(conn, table, entity_id)
        if not row:
            raise KeyError(f"{table}#{entity_id} not found")
        if entity_type == "relation" and status not in ALL_STATES | {"candidate", "confirmed", "conflict", "rejected"}:
            raise ValueError("invalid relation status")
        if entity_type in ("compound_revision", "measurement", "experiment") and not can_transition(row["status"], status):
            raise ValueError(f"illegal transition {row['status']} -> {status}")
        conn.execute(f"UPDATE {table} SET status=? WHERE id=?", (status, entity_id))

    def resolve_qc_issues(self, entity_type: str, entity_ids: int | list[int], *,
                          rule_ids: list[str] | None = None, reviewer: str, reason: str) -> int:
        """人工核对后显式解除 QC 问题（保留 QC 记录，不删除，必须记录审核主体、理由与审核事件）。"""
        if not str(reviewer or "").strip() or not str(reason or "").strip():
            raise ValueError("resolve_qc_issues requires reviewer and reason for audit trail")
        ids = [int(entity_ids)] if isinstance(entity_ids, int) else [int(i) for i in entity_ids]
        total = 0
        now = utc_now()
        with connect(self.path) as conn:
            for eid in ids:
                sql = "SELECT id, rule_id, severity FROM qc_issue WHERE entity_type=? AND entity_id=? AND status='open'"
                params: list[Any] = [entity_type, eid]
                if rule_ids:
                    sql += f" AND rule_id IN ({','.join('?' for _ in rule_ids)})"
                    params.extend(rule_ids)
                open_rows = [dict(r) for r in conn.execute(sql, params)]
                if not open_rows:
                    continue
                qids = [r["id"] for r in open_rows]
                conn.execute(
                    f"UPDATE qc_issue SET status='resolved' WHERE id IN ({','.join('?' for _ in qids)})",
                    qids)
                insert_row(conn, "review_event", {
                    "entity_type": entity_type, "entity_id": eid, "reviewer": reviewer,
                    "reviewed_at": now, "decision": "resolve_qc",
                    "reason": reason,
                    "before_json": json_dump({"open_qc": open_rows}),
                    "after_json": json_dump({"resolved_qc_ids": qids, "status": "resolved"}),
                    "evidence_ids_json": json_dump([]), "training_admission": "pending",
                })
                total += len(qids)
        return total

    def set_status(self, entity_type: str, entity_id: int, status: str) -> None:
        # 审核通过/发布只能经 review() 与 create_release() 并过证据闸门，禁止直接改状态绕过审核
        if status in ("approved", "published"):
            raise ValueError(f"cannot set {status} directly; use review()/create_release() with evidence gate")
        with connect(self.path) as conn:
            self._set_status_conn(conn, entity_type, entity_id, status)

    def _revision_blockers(self, conn: sqlite3.Connection, rev_id: int) -> int:
        blockers = conn.execute(
            "SELECT COUNT(*) AS c FROM qc_issue WHERE entity_type='compound_revision' AND entity_id=? "
            "AND status='open' AND severity='blocker'", (rev_id,)).fetchone()["c"]
        blockers += conn.execute("""
            SELECT COUNT(*) AS c FROM strand s JOIN qc_issue q
              ON q.entity_type='strand' AND q.entity_id=s.id
            WHERE s.compound_revision_id=? AND q.status='open' AND q.severity='blocker'""",
            (rev_id,)).fetchone()["c"]
        blockers += conn.execute("""
            SELECT COUNT(*) AS c FROM experiment e JOIN qc_issue q
              ON q.entity_type='experiment' AND q.entity_id=e.id
            WHERE e.compound_revision_id=? AND q.status='open' AND q.severity='blocker'""",
            (rev_id,)).fetchone()["c"]
        blockers += conn.execute("""
            SELECT COUNT(*) AS c FROM measurement m JOIN experiment e ON e.id=m.experiment_id
            JOIN qc_issue q ON q.entity_type='measurement' AND q.entity_id=m.id
            WHERE e.compound_revision_id=? AND q.status='open' AND q.severity='blocker'""",
            (rev_id,)).fetchone()["c"]
        return int(blockers)

    def review(self, *, entity_type: str, entity_id: int, reviewer: str,
               decision: str, reason: str = "", evidence_keys: list[str] | None = None,
               revised_fields: dict[str, Any] | None = None,
               training_admission: str = "pending") -> int:
        """原子审核：状态、审核事件、修订历史与相关 QC 更新在同一事务完成。

        decision='revise' 且提供 revised_fields 时生成新的有效 revision 并返回新 revision id；
        其余决策返回 review_event id。任一步骤失败全部回滚。
        """
        if not str(reviewer or "").strip():
            raise ValueError("review requires non-empty reviewer identity")
        with connect(self.path) as conn:
            row = get_row(conn, entity_type, entity_id)
            if not row:
                raise KeyError(f"{entity_type}#{entity_id} not found")
            if decision == "approve":
                if entity_type == "compound_revision":
                    blockers = self._revision_blockers(conn, entity_id)
                else:
                    blockers = conn.execute(
                        "SELECT COUNT(*) AS c FROM qc_issue WHERE entity_type=? AND entity_id=? "
                        "AND status='open' AND severity='blocker'", (entity_type, entity_id)).fetchone()["c"]
                if blockers:
                    raise ValueError(f"cannot approve: {blockers} open blocker QC issues")
                if entity_type == "compound_revision":
                    from nucleic.evidence_gate import evaluate_evidence_gate
                    gate = evaluate_evidence_gate(self, entity_type, entity_id, require_review=False)
                    if not gate["ok"]:
                        raise ValueError("cannot approve: evidence gate failed: " + "; ".join(gate["failures"][:5]))
            if decision in ("revise",) or (revised_fields and decision == "approve" and entity_type == "compound_revision" and False):
                if entity_type != "compound_revision":
                    raise ValueError("revise currently applies to compound_revision only")
                if not revised_fields:
                    raise ValueError("revise requires revised_fields")
                new_rev_id = self._apply_revision(conn, entity_id, reviewer, reason, revised_fields)
                review_id = insert_row(conn, "review_event", {
                    "entity_type": entity_type, "entity_id": entity_id, "reviewer": reviewer,
                    "reviewed_at": utc_now(), "decision": "revise", "reason": reason,
                    "before_json": json_dump({"status": row["status"], "revision_id": entity_id}),
                    "after_json": json_dump({"status": "revised", "new_revision_id": new_rev_id,
                                             "revised_fields": revised_fields}),
                    "evidence_ids_json": json_dump(evidence_keys or []),
                    "training_admission": training_admission,
                })
                return new_rev_id
            status_map = {"approve": "approved", "reject": "rejected", "conflict": "conflict",
                          "insufficient_evidence": "insufficient_evidence"}
            target = status_map.get(decision, decision)
            self._set_status_conn(conn, entity_type, entity_id, target)
            review_id = insert_row(conn, "review_event", {
                "entity_type": entity_type, "entity_id": entity_id, "reviewer": reviewer,
                "reviewed_at": utc_now(), "decision": decision, "reason": reason,
                "before_json": json_dump({"status": row["status"]}),
                "after_json": json_dump({"status": target, "revised_fields": revised_fields or {}}),
                "evidence_ids_json": json_dump(evidence_keys or []),
                "training_admission": training_admission,
            })
            # 非修订决策若传入 revised_fields，仅记录审计历史，不改变有效版本（有效修订必须 decision='revise'）
            if revised_fields:
                for field_name, value in revised_fields.items():
                    insert_row(conn, "revision_history", {
                        "entity_type": entity_type, "entity_id": entity_id,
                        "revision_no": int(row.get("revision_no") or 1), "field_name": str(field_name),
                        "raw_value": str(row.get(field_name, "")),
                        "normalized_value": str(row.get(field_name, "")),
                        "revised_value": str(value),
                        "change_basis": reason or "manual reviewer note (not applied)",
                        "created_at": utc_now(),
                    })
            return review_id

    def revise_revision(self, revision_id: int, *, reviewer: str, reason: str,
                        revised_fields: dict[str, Any], evidence_keys: list[str] | None = None) -> int:
        """人工修订入口：返回新生成的有效 revision id。"""
        return self.review(entity_type="compound_revision", entity_id=revision_id,
                           reviewer=reviewer, decision="revise", reason=reason,
                           revised_fields=revised_fields, evidence_keys=evidence_keys)

    @staticmethod
    def _parse_numeric(value: str | None) -> float | None:
        m = re.search(r"[-+]?\d+(?:\.\d+)?", str(value or "").replace(",", ""))
        return float(m.group(0)) if m else None

    def _apply_revision(self, conn: sqlite3.Connection, old_rev_id: int, reviewer: str,
                        reason: str, rf: dict[str, Any]) -> int:
        """在既有事务内创建新 revision：原始字段保持，有效值更新并重新 QC。"""
        from nucleic.modifications import ModificationParser
        from nucleic.sequence import analyze_sequence

        old_rev = get_row(conn, "compound_revision", old_rev_id)
        if not old_rev:
            raise KeyError(f"compound_revision#{old_rev_id} not found")
        compound_id = old_rev["compound_id"]
        old_strands = [dict(r) for r in conn.execute(
            "SELECT * FROM strand WHERE compound_revision_id=? ORDER BY id", (old_rev_id,))]
        old_exps = [dict(r) for r in conn.execute(
            "SELECT * FROM experiment WHERE compound_revision_id=? ORDER BY id", (old_rev_id,))]
        next_no = conn.execute(
            "SELECT COALESCE(MAX(revision_no), 0) + 1 AS n FROM compound_revision WHERE compound_id=?",
            (compound_id,)).fetchone()["n"]
        now = utc_now()
        new_rev_id = insert_row(conn, "compound_revision", {
            "compound_id": compound_id, "revision_no": int(next_no),
            "parent_revision_id": old_rev_id, "status": "normalized",
            "parse_version": PARSER_VERSION, "rule_version": old_rev.get("rule_version"),
            "created_at": now,
        })

        history: list[dict[str, Any]] = []
        seq_changes = {k: rf[k] for k in ("normalized_sequence", "effective_mod_notation",
                                          "normalized_direction") if k in rf and rf[k] is not None}
        if "modification_notation" in rf and rf["modification_notation"] is not None:
            seq_changes["effective_mod_notation"] = rf["modification_notation"]
        target_strand_id = rf.get("strand_id")
        if seq_changes and len(old_strands) > 1 and target_strand_id is None:
            raise ValueError("multiple strands in revision: strand_id is required for sequence/modification revision")
        if seq_changes and not old_strands:
            raise ValueError("revision has no strand to revise")
        if target_strand_id is None and old_strands and seq_changes:
            target_strand_id = old_strands[0]["id"]

        # 需要复用的实体映射（旧 -> 新）
        strand_map: dict[int, int] = {}
        exp_map: dict[int, int] = {}
        meas_map: dict[int, int] = {}
        all_qc: list[dict[str, Any]] = []
        parser = ModificationParser()

        for s in old_strands:
            sf = dict(s)
            sf.pop("id", None)
            sf["compound_revision_id"] = new_rev_id
            sf["created_at"] = now
            effective_seq = s.get("normalized_sequence") or s.get("raw_sequence") or ""
            effective_mod = s.get("effective_mod_notation") or s.get("raw_mod_notation")
            effective_dir = s.get("normalized_direction") or "unknown"
            changed_fields: dict[str, tuple[str, str, str]] = {}
            if s["id"] == target_strand_id and seq_changes:
                if "normalized_sequence" in seq_changes:
                    new_seq = re.sub(r"\s+", "", str(seq_changes["normalized_sequence"])).upper()
                    changed_fields["normalized_sequence"] = (
                        s.get("raw_sequence") or "", effective_seq, new_seq)
                    effective_seq = new_seq
                if "effective_mod_notation" in seq_changes:
                    new_mod = str(seq_changes["effective_mod_notation"]).strip()
                    changed_fields["effective_mod_notation"] = (
                        s.get("raw_mod_notation") or "", effective_mod or "", new_mod)
                    effective_mod = new_mod
                if "normalized_direction" in seq_changes:
                    new_dir = str(seq_changes["normalized_direction"])
                    changed_fields["normalized_direction"] = (
                        s.get("raw_direction") or "", effective_dir, new_dir)
                    effective_dir = new_dir
            analysis = analyze_sequence(
                effective_seq,
                declared_direction=(effective_dir if effective_dir in ("5_to_3", "3_to_5") else None))
            mod_result = parser.parse_notation(effective_mod or "", effective_seq) if effective_mod else {
                "annotations": [], "unknowns": [], "coverage": "not_checked", "status": "empty"}
            conflict = bool(effective_mod) and mod_result["coverage"] == "mismatch"
            out_of_range = any((a.get("position") or 0) > len(effective_seq) or (a.get("position") or 0) < 1
                               for a in mod_result.get("annotations", []) if a.get("coordinate_type") == "nucleotide_position")
            strand_ev_key = self._strand_evidence_key(conn, s["id"])
            qc = run_qc({
                "normalized_sequence": effective_seq,
                "direction": analysis["direction"],
                "unknown_modifiers": mod_result.get("unknowns", []),
                "mod_sequence_inconsistent": conflict,
                "annotation_coverage": mod_result["coverage"] if conflict else None,
                "mod_position_out_of_range": out_of_range,
                "evidence_id": strand_ev_key,
            }, scope="strand")
            grade = quality_grade(qc)
            tags = risk_tags(qc)
            sf.update({
                "raw_sequence": s["raw_sequence"],  # 原始值保持
                "raw_mod_notation": s["raw_mod_notation"],
                "normalized_sequence": effective_seq,
                "effective_mod_notation": effective_mod if effective_mod != s.get("raw_mod_notation") else None,
                "normalized_direction": effective_dir if effective_dir != "unknown" else analysis["direction"],
                "polymer_type": analysis["polymer_type"],
                "parse_status": grade, "quality_grade": grade,
            })
            new_strand_id = insert_row(conn, "strand", sf)
            strand_map[s["id"]] = new_strand_id
            all_qc.extend(qc)

            # 复制/重建修饰注释（使用有效记法）
            old_anns = [dict(r) for r in conn.execute(
                "SELECT * FROM mod_annotation WHERE strand_id=? ORDER BY id", (s["id"],))]
            if mod_result.get("annotations"):
                for a in mod_result["annotations"]:
                    insert_row(conn, "mod_annotation", {
                        "strand_id": new_strand_id, "raw_token": a["raw_token"],
                        "token_start": a["token_start"], "token_end": a["token_end"],
                        "base": a.get("base"), "standard_code": a["standard_code"],
                        "category": a["category"], "coordinate_type": a["coordinate_type"],
                        "position": a["position"], "dict_version": a["dict_version"],
                        "parse_status": "pending_review" if a.get("review_status") != "verified" else "parsed",
                        "evidence_id": old_anns[0]["evidence_id"] if old_anns else None,
                    })
            else:
                for a in old_anns:
                    anew = dict(a)
                    anew.pop("id", None)
                    anew["strand_id"] = new_strand_id
                    insert_row(conn, "mod_annotation", anew)

            # 证据关联随新版本保留
            for oe in conn.execute(
                    "SELECT * FROM observation_evidence WHERE entity_type='strand' AND entity_id=?", (s["id"],)):
                oe = dict(oe)
                oe.pop("id", None)
                oe["entity_id"] = new_strand_id
                insert_row(conn, "observation_evidence", oe)

            for issue in qc:
                ev_id = conn.execute("SELECT id FROM evidence WHERE evidence_key=?",
                                     (strand_ev_key,)).fetchone()
                insert_row(conn, "qc_issue", {
                    "entity_type": "strand", "entity_id": new_strand_id,
                    "rule_id": issue["rule_id"], "severity": issue["severity"],
                    "message": issue["message"], "evidence_id": ev_id["id"] if ev_id else None,
                    "created_at": now,
                })
            for field_name, (raw_v, old_v, new_v) in changed_fields.items():
                history.append({"field_name": f"strand:{s['id']}:{field_name}",
                                "raw_value": raw_v, "normalized_value": old_v, "revised_value": new_v})

        exp_rf = rf.get("experiments") if isinstance(rf.get("experiments"), dict) else {}
        flat_exp_id = rf.get("experiment_id")
        flat_exp_fields = {k: rf[k] for k in ("cell_line_raw", "concentration_raw", "time_raw",
                                              "assay_method_raw", "delivery_method_raw")
                           if k in rf and rf[k] is not None}
        for e in old_exps:
            ef = dict(e)
            ef.pop("id", None)
            ef["compound_revision_id"] = new_rev_id
            ef["status"] = "normalized"
            ef["created_at"] = now
            exp_changes = dict(exp_rf.get(str(e["id"]), exp_rf.get(e["id"], {}))) if exp_rf else {}
            if flat_exp_id is not None and int(flat_exp_id) == e["id"]:
                exp_changes.update(flat_exp_fields)
            for k, v in exp_changes.items():
                if k in ("cell_line_raw", "concentration_raw", "time_raw", "assay_method_raw",
                         "delivery_method_raw", "context", "footnote"):
                    if ef.get(k) != v:
                        history.append({"field_name": f"experiment:{e['id']}:{k}",
                                        "raw_value": str(e.get(k) or ""), "normalized_value": str(e.get(k) or ""),
                                        "revised_value": str(v)})
                        ef[k] = v
            new_exp_id = insert_row(conn, "experiment", ef)
            exp_map[e["id"]] = new_exp_id
            for oe in conn.execute(
                    "SELECT * FROM observation_evidence WHERE entity_type='experiment' AND entity_id=?", (e["id"],)):
                oe = dict(oe)
                oe.pop("id", None)
                oe["entity_id"] = new_exp_id
                insert_row(conn, "observation_evidence", oe)

            old_meas = [dict(r) for r in conn.execute(
                "SELECT * FROM measurement WHERE experiment_id=? ORDER BY id", (e["id"],))]
            meas_rf = rf.get("measurements") if isinstance(rf.get("measurements"), dict) else {}
            for m in old_meas:
                mf = dict(m)
                mf.pop("id", None)
                mf["experiment_id"] = new_exp_id
                mf["created_at"] = now
                mf["status"] = "normalized"
                eff_val = m.get("effective_raw_value") or m["raw_value"]
                eff_unit = m.get("effective_raw_unit") or m.get("raw_unit")
                mr = dict(meas_rf.get(str(m["id"]), meas_rf.get(m["id"], {}))) if meas_rf else {}
                if rf.get("measurement_id") is not None and int(rf["measurement_id"]) == m["id"]:
                    for k in ("raw_value", "raw_unit"):
                        if k in rf and rf[k] is not None:
                            mr[k] = rf[k]
                if mr.get("raw_value") is not None and str(mr["raw_value"]) != str(eff_val):
                    history.append({"field_name": f"measurement:{m['id']}:raw_value",
                                    "raw_value": m["raw_value"], "normalized_value": str(eff_val),
                                    "revised_value": str(mr["raw_value"])})
                    eff_val = str(mr["raw_value"])
                    mf["numeric_value"] = self._parse_numeric(eff_val)
                if mr.get("raw_unit") is not None and str(mr["raw_unit"]) != str(eff_unit or ""):
                    history.append({"field_name": f"measurement:{m['id']}:raw_unit",
                                    "raw_value": m.get("raw_unit") or "", "normalized_value": str(eff_unit or ""),
                                    "revised_value": str(mr["raw_unit"])})
                    eff_unit = str(mr["raw_unit"])
                    mf["unit"] = eff_unit
                mf["effective_raw_value"] = eff_val if eff_val != m["raw_value"] else None
                mf["effective_raw_unit"] = eff_unit if eff_unit != m.get("raw_unit") else None
                ev_key = self._measurement_evidence_key(conn, m["id"])
                qc = run_qc({
                    "raw_value": eff_val, "numeric_value": mf.get("numeric_value"),
                    "raw_unit": eff_unit,
                    "cell_line_raw": ef.get("cell_line_raw"),
                    "concentration_raw": ef.get("concentration_raw"),
                    "time_raw": ef.get("time_raw"),
                    "assay_definition": ef.get("assay_method_raw"),
                    "raw_metric_name": m.get("raw_metric_name"),
                    "metric_type": m.get("metric_type"),
                    "target_gene": rf.get("target_gene"),
                    "evidence_id": ev_key, "relation_basis": "preserved_from_revision",
                }, scope="measurement")
                new_meas_id = insert_row(conn, "measurement", mf)
                meas_map[m["id"]] = new_meas_id
                for oe in conn.execute(
                        "SELECT * FROM observation_evidence WHERE entity_type='measurement' AND entity_id=?",
                        (m["id"],)):
                    oe = dict(oe)
                    oe.pop("id", None)
                    oe["entity_id"] = new_meas_id
                    insert_row(conn, "observation_evidence", oe)
                ev_id = conn.execute("SELECT id FROM evidence WHERE evidence_key=?", (ev_key,)).fetchone() if ev_key else None
                for issue in qc:
                    insert_row(conn, "qc_issue", {
                        "entity_type": "measurement", "entity_id": new_meas_id,
                        "rule_id": issue["rule_id"], "severity": issue["severity"],
                        "message": issue["message"], "evidence_id": ev_id["id"] if ev_id else None,
                        "created_at": now,
                    })
                all_qc.extend(qc)

        # 复制并重映射实体关系
        id_map = {("strand", k): v for k, v in strand_map.items()}
        id_map.update({("experiment", k): v for k, v in exp_map.items()})
        id_map.update({("measurement", k): v for k, v in meas_map.items()})
        id_map[("compound_revision", old_rev_id)] = new_rev_id
        for rel in [dict(r) for r in conn.execute("SELECT * FROM relation ORDER BY id")]:
            src_key = (rel["from_type"], rel["from_id"])
            dst_key = (rel["to_type"], rel["to_id"])
            if src_key not in id_map and dst_key not in id_map:
                continue
            rel.pop("id", None)
            rel["from_id"] = id_map.get(src_key, rel["from_id"])
            rel["to_id"] = id_map.get(dst_key, rel["to_id"])
            # 两端均精确映射到新修订的既有确认关系保留其确认状态；否则降级为候选待审
            both_mapped = src_key in id_map and dst_key in id_map
            if not both_mapped and rel["status"] == "confirmed":
                rel["status"] = "candidate"
            rel["created_at"] = now
            insert_row(conn, "relation", rel)

        grade = quality_grade(all_qc)
        tags = risk_tags(all_qc)
        blockers = [i for i in all_qc if i.get("severity") == "blocker"]
        new_status = "normalized" if blockers else "pending_review"
        conn.execute("UPDATE compound_revision SET status=?, qc_grade=?, risk_tags_json=? WHERE id=?",
                     (new_status, grade, json_dump(tags), new_rev_id))
        conn.execute("UPDATE compound_revision SET status='revised', superseded_by_id=? WHERE id=?",
                     (new_rev_id, old_rev_id))
        if blockers:
            for issue in blockers:
                insert_row(conn, "qc_issue", {
                    "entity_type": "compound_revision", "entity_id": new_rev_id,
                    "rule_id": "REVISION_RECHECK_BLOCKED",
                    "severity": "blocker",
                    "message": f"修订后重新 QC 未通过：{issue['rule_id']} {issue['message']}",
                    "created_at": now,
                })
        for h in history:
            insert_row(conn, "revision_history", {
                "entity_type": "compound_revision", "entity_id": new_rev_id,
                "previous_entity_id": old_rev_id, "revision_no": int(next_no),
                "field_name": h["field_name"], "raw_value": h["raw_value"],
                "normalized_value": h["normalized_value"], "revised_value": h["revised_value"],
                "change_basis": reason or "manual reviewer correction",
                "created_at": now,
            })
        # 额外写入以新子实体 ID 为锚点的逐实体修订历史，供证据准入闸门核对“有效值修订有显式人工修订记录”
        for old_s in old_strands:
            new_sid = strand_map[int(old_s["id"])]
            if "normalized_sequence" in seq_changes and int(target_strand_id or 0) == int(old_s["id"]):
                insert_row(conn, "revision_history", {
                    "entity_type": "strand", "entity_id": new_sid, "previous_entity_id": old_s["id"],
                    "revision_no": int(next_no), "field_name": "normalized_sequence",
                    "raw_value": old_s.get("raw_sequence") or "", "normalized_value": old_s.get("normalized_sequence") or "",
                    "revised_value": str(seq_changes["normalized_sequence"]),
                    "change_basis": reason or "manual reviewer correction", "created_at": now,
                })
            if ("modification_notation" in rf or "effective_mod_notation" in seq_changes) and int(target_strand_id or 0) == int(old_s["id"]):
                insert_row(conn, "revision_history", {
                    "entity_type": "strand", "entity_id": new_sid, "previous_entity_id": old_s["id"],
                    "revision_no": int(next_no), "field_name": "effective_mod_notation",
                    "raw_value": old_s.get("raw_mod_notation") or "",
                    "normalized_value": old_s.get("effective_mod_notation") or old_s.get("raw_mod_notation") or "",
                    "revised_value": str(rf.get("modification_notation") or seq_changes.get("effective_mod_notation") or ""),
                    "change_basis": reason or "manual reviewer correction", "created_at": now,
                })
        for old_e in old_exps:
            exp_changes = dict(exp_rf.get(str(old_e["id"]), exp_rf.get(old_e["id"], {}))) if exp_rf else {}
            if flat_exp_id is not None and int(flat_exp_id) == int(old_e["id"]):
                exp_changes.update(flat_exp_fields)
            for k, v in exp_changes.items():
                insert_row(conn, "revision_history", {
                    "entity_type": "experiment", "entity_id": exp_map[int(old_e["id"])],
                    "previous_entity_id": int(old_e["id"]), "revision_no": int(next_no), "field_name": str(k),
                    "raw_value": str(old_e.get(k) or ""), "normalized_value": str(old_e.get(k) or ""),
                    "revised_value": str(v), "change_basis": reason or "manual reviewer correction", "created_at": now,
                })
        for old_e in old_exps:
            meas_rf = rf.get("measurements") if isinstance(rf.get("measurements"), dict) else {}
            for m_old in conn.execute("SELECT id, raw_value FROM measurement WHERE experiment_id=?", (old_e["id"],)):
                m_old_id = int(m_old["id"])
                mr = dict(meas_rf.get(str(m_old_id), meas_rf.get(m_old_id, {}))) if meas_rf else {}
                if rf.get("measurement_id") is not None and int(rf["measurement_id"]) == m_old_id:
                    for k in ("raw_value", "raw_unit"):
                        if k in rf and rf[k] is not None:
                            mr[k] = rf[k]
                if mr.get("raw_value") is not None and str(mr["raw_value"]) != str(m_old["raw_value"]):
                    insert_row(conn, "revision_history", {
                        "entity_type": "measurement", "entity_id": meas_map[m_old_id],
                        "previous_entity_id": m_old_id, "revision_no": int(next_no), "field_name": "raw_value",
                        "raw_value": m_old["raw_value"], "normalized_value": m_old["raw_value"],
                        "revised_value": str(mr["raw_value"]), "change_basis": reason or "manual reviewer correction",
                        "created_at": now,
                    })
        return new_rev_id

    def _strand_evidence_key(self, conn: sqlite3.Connection, strand_id: int) -> str | None:
        row = conn.execute("""
            SELECT e.evidence_key FROM observation_evidence oe JOIN evidence e ON e.id=oe.evidence_id
            WHERE oe.entity_type='strand' AND oe.entity_id=? ORDER BY oe.id LIMIT 1""", (strand_id,)).fetchone()
        return row["evidence_key"] if row else None

    def _measurement_evidence_key(self, conn: sqlite3.Connection, meas_id: int) -> str | None:
        row = conn.execute("""
            SELECT e.evidence_key FROM observation_evidence oe JOIN evidence e ON e.id=oe.evidence_id
            WHERE oe.entity_type='measurement' AND oe.entity_id=? ORDER BY oe.id LIMIT 1""", (meas_id,)).fetchone()
        return row["evidence_key"] if row else None

    def record_qc_issues(self, entity_type: str, entity_id: int,
                         issues: list[dict[str, Any]], evidence_id: int | None = None) -> list[int]:
        ids: list[int] = []
        with connect(self.path) as conn:
            for issue in issues:
                ids.append(insert_row(conn, "qc_issue", {
                    "entity_type": entity_type, "entity_id": entity_id,
                    "rule_id": issue["rule_id"], "severity": issue["severity"],
                    "message": issue["message"], "evidence_id": evidence_id,
                    "created_at": utc_now(),
                }))
        return ids

    # ---- 发布冻结与重放 ----
    def _revision_bundle(self, conn: sqlite3.Connection, root_rev_id: int) -> dict[str, Any]:
        rev = get_row(conn, "compound_revision", root_rev_id)
        if not rev:
            raise KeyError(f"compound_revision#{root_rev_id} not found")
        comp = get_row(conn, "compound", rev["compound_id"])
        strands = [dict(r) for r in conn.execute(
            "SELECT * FROM strand WHERE compound_revision_id=? ORDER BY id", (root_rev_id,))]
        strand_ids = [s["id"] for s in strands]
        mods = []
        occ = []
        exps = []
        meas = []
        rels = []
        ev_ids: set[int] = set()
        if strand_ids:
            q = ",".join("?" for _ in strand_ids)
            mods = [dict(r) for r in conn.execute(
                f"SELECT * FROM mod_annotation WHERE strand_id IN ({q}) ORDER BY id", strand_ids)]
            occ += [dict(r) for r in conn.execute(
                f"SELECT * FROM observation_evidence WHERE entity_type='strand' AND entity_id IN ({q}) ORDER BY id",
                strand_ids)]
        exps = [dict(r) for r in conn.execute(
            "SELECT * FROM experiment WHERE compound_revision_id=? ORDER BY id", (root_rev_id,))]
        exp_ids = [e["id"] for e in exps]
        meas: list[dict[str, Any]] = []
        meas_ids: list[int] = []
        if exp_ids:
            q = ",".join("?" for _ in exp_ids)
            meas = [dict(r) for r in conn.execute(
                f"SELECT * FROM measurement WHERE experiment_id IN ({q}) ORDER BY id", exp_ids)]
            meas_ids = [m["id"] for m in meas]
            if meas_ids:
                qm = ",".join("?" for _ in meas_ids)
                occ += [dict(r) for r in conn.execute(
                    f"SELECT * FROM observation_evidence WHERE entity_type='measurement' AND entity_id IN ({qm}) ORDER BY id",
                    meas_ids)]
        entities = {("compound_revision", root_rev_id), ("compound", rev["compound_id"])}
        entities |= {("strand", i) for i in strand_ids}
        entities |= {("experiment", i) for i in exp_ids}
        entities |= {("measurement", i) for i in meas_ids}
        for rel in conn.execute("SELECT * FROM relation ORDER BY id"):
            if (rel["from_type"], rel["from_id"]) in entities or (rel["to_type"], rel["to_id"]) in entities:
                rels.append(dict(rel))
        for oe in occ:
            ev_ids.add(oe["evidence_id"])
        for m in mods:
            if m.get("evidence_id"):
                ev_ids.add(m["evidence_id"])
        for r in rels:
            if r.get("evidence_id"):
                ev_ids.add(r["evidence_id"])
        evid = []
        if ev_ids:
            q = ",".join("?" for _ in ev_ids)
            evid = [dict(r) for r in conn.execute(
                f"SELECT * FROM evidence WHERE id IN ({q}) ORDER BY id", sorted(ev_ids))]
        return {
            "compound": comp, "compound_revision": rev, "strands": strands,
            "mod_annotations": mods, "experiments": exps, "measurements": meas,
            "relations": rels, "observation_evidence": occ, "evidence": evid,
        }

    def _bundle_root(self, conn: sqlite3.Connection, etype: str, eid: int) -> int:
        if etype == "compound_revision":
            return eid
        if etype == "strand":
            r = conn.execute("SELECT compound_revision_id FROM strand WHERE id=?", (eid,)).fetchone()
            if not r:
                raise KeyError(f"strand#{eid} not found")
            return int(r["compound_revision_id"])
        if etype == "experiment":
            r = conn.execute("SELECT compound_revision_id FROM experiment WHERE id=?", (eid,)).fetchone()
            if not r:
                raise KeyError(f"experiment#{eid} not found")
            return int(r["compound_revision_id"])
        if etype == "measurement":
            r = conn.execute("SELECT e.compound_revision_id AS rid FROM measurement m "
                             "JOIN experiment e ON e.id=m.experiment_id WHERE m.id=?", (eid,)).fetchone()
            if not r:
                raise KeyError(f"measurement#{eid} not found")
            return int(r["rid"])
        raise ValueError(f"unsupported release entity_type: {etype}")

    def create_release(self, *, release_tag: str, approved_by: str, basis: str,
                       entity_ids: list[tuple[str, int]]) -> int:
        """仅允许已最终审核通过的实体冻结发布；冻结完整科研记录包（序列/修饰/实验/测量/关系/证据）。"""
        with connect(self.path) as conn:
            roots: list[tuple[str, int, int]] = []
            for etype, eid in entity_ids:
                try:
                    if etype != "compound_revision":
                        rev_id = self._bundle_root(conn, etype, eid)
                        row = get_row(conn, "compound_revision", rev_id)
                    else:
                        row = get_row(conn, "compound_revision", eid)
                        rev_id = eid
                except (KeyError, ValueError) as exc:
                    raise ValueError(f"invalid release entity {etype}#{eid}: {exc}") from exc
                if not row or row.get("status") != "approved":
                    raise ValueError(f"unapproved entity cannot be released: {etype}#{eid}")
                from nucleic.evidence_gate import evaluate_evidence_gate
                gate = evaluate_evidence_gate(self, "compound_revision", rev_id)
                if not gate["ok"]:
                    raise ValueError(f"release evidence gate failed for {etype}#{eid}: "
                                     + "; ".join(gate["failures"][:5]))
                roots.append((etype, eid, rev_id))
            rid = insert_row(conn, "release", {
                "release_tag": release_tag, "schema_version": SCHEMA_VERSION,
                "approved_by": approved_by, "basis": basis, "created_at": utc_now(),
            })
            for etype, eid, rev_id in roots:
                bundle = self._revision_bundle(conn, rev_id)
                entity = get_row(conn, etype, eid)
                frozen = {"entity_type": etype, "entity_id": eid,
                          "root_revision_id": rev_id, "entity": entity, "bundle": bundle,
                          "frozen_at": utc_now(), "schema_version": SCHEMA_VERSION}
                payload = json_dump(frozen)
                insert_row(conn, "release_member", {
                    "release_id": rid, "entity_type": etype, "entity_id": eid,
                    "frozen_json": payload, "bundle_sha256": sha256_text(payload),
                })
            for _, _, rev_id in roots:
                conn.execute("UPDATE compound_revision SET status='published' WHERE id=?", (rev_id,))
            return rid

    def replay_release(self, release_tag: str) -> dict[str, Any]:
        """读取冻结发布包并校验其完整性；不依赖当前数据库行状态。"""
        with connect(self.path) as conn:
            rel = conn.execute("SELECT * FROM release WHERE release_tag=?", (release_tag,)).fetchone()
            if not rel:
                raise KeyError(f"release not found: {release_tag}")
            members = [dict(r) for r in conn.execute(
                "SELECT * FROM release_member WHERE release_id=? ORDER BY id", (rel["id"],))]
        out_members = []
        for m in members:
            payload = m["frozen_json"]
            digest = sha256_text(payload)
            parsed = json_load(payload, {})
            out_members.append({
                "entity_type": m["entity_type"], "entity_id": m["entity_id"],
                "bundle_sha256": digest, "checksum_ok": digest == m.get("bundle_sha256"),
                "frozen": parsed,
            })
        return {"release": dict(rel), "members": out_members,
                "all_checksums_ok": all(m["checksum_ok"] for m in out_members)}
