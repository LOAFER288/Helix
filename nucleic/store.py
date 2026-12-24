"""B1/B5/B11：结构化数据库仓储层与证据回放、审核、发布。

所有写操作使用显式 SQLite 事务；原始字段通过触发器不可覆盖，
修订通过新增 revision 行与 revision_history 记录完成。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from nucleic import PARSER_VERSION, SCHEMA_VERSION
from nucleic.db import (connect, db_path, get_row, init_db, insert_row, json_dump,
                        json_load, sha256_bytes, sha256_text, utc_now)
from nucleic.qc import ALL_STATES, can_transition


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
            elif "sha256" not in payload:
                raise ValueError("source sha256 or raw_bytes required")
            payload.setdefault("byte_size", 0)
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
        """写入可回放证据并返回证据键；内容哈希用于防篡改校验。"""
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

    def replay_evidence(self, evidence_key: str) -> dict[str, Any]:
        """按证据键回查原件文本并核对 SHA-256。"""
        with connect(self.path) as conn:
            row = conn.execute("SELECT * FROM evidence WHERE evidence_key=?", (evidence_key,)).fetchone()
            if not row:
                raise KeyError(f"evidence not found: {evidence_key}")
            ev = dict(row)
        recomputed = sha256_text(ev["raw_text"])
        return {
            **ev, "bbox": json_load(ev["bbox_json"]),
            "header_json": None,
            "checksum_ok": recomputed == ev["raw_text_sha256"],
            "source_version": self.get("source_version", ev["source_version_id"]),
        }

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

    # ---- 审核与修订 ----
    def set_status(self, entity_type: str, entity_id: int, status: str) -> None:
        table_map = {"compound_revision": "compound_revision", "experiment": "experiment",
                     "measurement": "measurement", "compound": "compound", "relation": "relation"}
        if entity_type not in table_map or status not in ALL_STATES and entity_type != "relation":
            raise ValueError("invalid entity_type/status")
        table = table_map[entity_type]
        with connect(self.path) as conn:
            row = get_row(conn, table, entity_id)
            if not row:
                raise KeyError(f"{table}#{entity_id} not found")
            if entity_type == "relation" and status not in ALL_STATES | {"candidate", "confirmed", "conflict", "rejected"}:
                raise ValueError("invalid relation status")
            if entity_type in ("compound_revision", "measurement", "experiment") and not can_transition(row["status"], status):
                raise ValueError(f"illegal transition {row['status']} -> {status}")
            conn.execute(f"UPDATE {table} SET status=? WHERE id=?", (status, entity_id))

    def review(self, *, entity_type: str, entity_id: int, reviewer: str,
               decision: str, reason: str = "", evidence_keys: list[str] | None = None,
               revised_fields: dict[str, Any] | None = None,
               training_admission: str = "pending") -> int:
        """审核动作；approve 之前必须通过状态机与 QC 阻塞检查（由调用方或此处复核）。"""
        with connect(self.path) as conn:
            row = get_row(conn, entity_type, entity_id)
            if not row:
                raise KeyError(f"{entity_type}#{entity_id} not found")
            blockers = conn.execute(
                "SELECT COUNT(*) AS c FROM qc_issue WHERE entity_type=? AND entity_id=? AND status='open' AND severity='blocker'",
                (entity_type, entity_id)).fetchone()["c"]
            if entity_type == "compound_revision":
                blockers += conn.execute("""
                    SELECT COUNT(*) AS c FROM strand s JOIN qc_issue q
                      ON q.entity_type='strand' AND q.entity_id=s.id
                    WHERE s.compound_revision_id=? AND q.status='open' AND q.severity='blocker'""",
                    (entity_id,)).fetchone()["c"]
            if decision == "approve" and blockers:
                raise ValueError(f"cannot approve: {blockers} open blocker QC issues")
            status_map = {"approve": "approved", "reject": "rejected", "revise": "revised",
                          "conflict": "conflict", "insufficient_evidence": "insufficient_evidence"}
            target = status_map.get(decision, decision)
            self.set_status(entity_type, entity_id, target)
            review_id = insert_row(conn, "review_event", {
                "entity_type": entity_type, "entity_id": entity_id, "reviewer": reviewer,
                "reviewed_at": utc_now(), "decision": decision, "reason": reason,
                "before_json": json_dump({k: row[k] for k in ("status",) if k in row}),
                "after_json": json_dump({"status": target, "revised_fields": revised_fields or {}}),
                "evidence_ids_json": json_dump(evidence_keys or []),
                "training_admission": training_admission,
            })
            if revised_fields:
                for idx, (field_name, value) in enumerate(revised_fields.items(), start=1):
                    insert_row(conn, "revision_history", {
                        "entity_type": entity_type, "entity_id": entity_id,
                        "revision_no": idx, "field_name": field_name,
                        "raw_value": str(row.get(field_name, "")),
                        "normalized_value": str(row.get(field_name, "")),
                        "revised_value": str(value),
                        "change_basis": reason or "manual reviewer correction",
                        "evidence_id": None, "created_at": utc_now(),
                    })
            return review_id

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

    def create_release(self, *, release_tag: str, approved_by: str, basis: str,
                       entity_ids: list[tuple[str, int]]) -> int:
        """仅允许已审核的测量/化合物冻结到发布版本。"""
        with connect(self.path) as conn:
            for etype, eid in entity_ids:
                row = get_row(conn, etype, eid)
                if not row or row.get("status") != "approved":
                    raise ValueError(f"unapproved entity cannot be released: {etype}#{eid}")
            rid = insert_row(conn, "release", {
                "release_tag": release_tag, "schema_version": SCHEMA_VERSION,
                "approved_by": approved_by, "basis": basis, "created_at": utc_now(),
            })
            for etype, eid in entity_ids:
                insert_row(conn, "release_member", {
                    "release_id": rid, "entity_type": etype, "entity_id": eid,
                    "frozen_json": json_dump(get_row(conn, etype, eid)),
                })
            for etype, eid in entity_ids:
                if etype == "compound_revision":
                    conn.execute("UPDATE compound_revision SET status='published' WHERE id=?", (eid,))
            return rid
